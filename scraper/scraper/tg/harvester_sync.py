"""Двухфазная синхронизация Telegram-каналов с единым шлюзом и ретраями медиа (W5-01, M4A)."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..extract.image_dedup import PerceptualIndex
from ..extract.page_grouping import group_photo_series
from ..logging_setup import get_logger
from ..settings import Settings
from . import staging
from .harvester_albums import (
    build_unit_context,
    expand_unit_items,
    load_source_defaults,
    process_staged_entry,
    propose_cloud_folders_in_posts,
)
from .harvester_context import (
    TgPost,
    _mark_censored_queue,
    attach_topic_titles,
    censor_unit,
    channel_ref_target,
    collect_channel_refs,
    ensure_tg_source,
    needs_reference_refresh,
    non_doc_media_kind,
    post_from_view,
    refresh_post_views,
    resolved_chats_path,
)
from .harvester_retries import (
    enqueue_retry_safe,
    finish_due_retries,
    process_due_media_retries,
    stage_due_retries,
)
from .harvester_types import (
    DEFAULT_CHECKPOINT_PATH,
    DEFAULT_MAX_MESSAGES,
    HARD_MAX_FILE_BYTES,
    SyncStats,
    checkpoint_last_id,
    checkpoint_mark,
    deduper_from_checkpoint,
    load_checkpoint,
    save_checkpoint,
)
from .signals import is_advertisement

logger = get_logger("tg.harvester")


def _hv():
    from . import harvester as _mod

    return _mod


@dataclass
class _ChannelBatch:
    handle: str
    chat_id: int
    source_id: int
    last_id: int
    processed_last_id: int
    min_unplanned_id: int | None
    stop_channel: bool
    default_institute_id: int | None
    default_subject_id: int | None
    tmp_dir: Path
    posts: list[TgPost] = field(default_factory=list)
    staged_items: list[dict[str, Any]] = field(default_factory=list)
    new_unique_ids: list[str] = field(default_factory=list)


async def sync_tg_channels(
    settings: Settings,
    *,
    channels: list[str] | None = None,
    dry_run: bool = False,
    max_messages: int = DEFAULT_MAX_MESSAGES,
    max_files: int = 0,
    max_per_channel: int = 0,
    resume: bool = True,
    config_path: str | Path | None = None,
    checkpoint_path: str | Path | None = None,
    chats_path: str | Path | None = None,
    deadline: float | None = None,
    gateway: Any = None,
) -> dict[str, Any]:
    """Сбор из каналов: единый `TelegramGateway` в Фазе A, обработка вне `telegram.lock` в Фазе B."""
    chats_file = resolved_chats_path(settings, chats_path)
    refs = collect_channel_refs(channels, config_path=config_path, chats_path=chats_file)
    checkpoint_target = Path(checkpoint_path) if checkpoint_path else DEFAULT_CHECKPOINT_PATH
    report: dict[str, Any] = {
        "ready": False,
        "dry_run": bool(dry_run),
        "problems": settings.tg_auth_problems(),
        "channels": refs,
        "chats_file": str(chats_file),
        "checkpoint": str(checkpoint_target),
        "stats": {},
        "has_more": False,
        "error": "",
    }
    if report["problems"]:
        return report
    if not refs:
        report["error"] = (
            "нет утверждённых каналов: добавьте @handle в `approved` "
            "(seed/tg_channels.yaml), числовые id в `.state/tg_chats.txt` "
            "или укажите --channels @a,@b,-100…"
        )
        return report

    state = load_checkpoint(checkpoint_target)
    deduper = deduper_from_checkpoint(state)
    stats = SyncStats(channels_total=len(refs))
    max_file_bytes = max(1, min(int(settings.tg_max_file_bytes), HARD_MAX_FILE_BYTES))
    ctx = await asyncio.to_thread(lambda: _hv().TgIndexContext())

    from .telethon import TelegramGateway

    budget = int(max_files) if max_files and int(max_files) > 0 else 0
    per_channel_limit = int(max_per_channel) if max_per_channel and int(max_per_channel) > 0 else 0
    try:
        phash: PerceptualIndex | None = PerceptualIndex(
            settings.image_hash_path, max_distance=settings.image_phash_distance
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Перцептивный индекс недоступен (%s) — дедуп по sha256", exc)
        phash = None

    _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, staging.root(settings))
    batches: list[_ChannelBatch] = []
    retry_staged: list[dict[str, Any]] = []
    retry_summary: dict[str, int] = {"checked": 0, "done": 0, "requeued": 0, "dead": 0}

    async def _run_phase_a(gw: Any) -> None:
        nonlocal retry_staged, retry_summary
        planned_total = 0
        if not dry_run:
            retry_staged, retry_summary = await stage_due_retries(
                gw, settings, tmp_dir=tmp_dir, stats=stats, deadline=deadline
            )
        for index, handle in enumerate(refs):
            if deadline is not None and time.monotonic() >= deadline:
                stats.budget_yield = True
                stats.has_more = True
                logger.info("TG sync: бюджет тика исчерпан перед каналом %s — уступаю", handle)
                break
            if budget and planned_total >= budget:
                stats.has_more = True
                break
            last_id = 0 if not resume else checkpoint_last_id(state, handle)
            batch, planned_total = await _collect_channel_phase_a(
                gw, settings,
                handle=handle, last_id=last_id, max_messages=max_messages,
                max_file_bytes=max_file_bytes, per_channel_limit=per_channel_limit,
                budget=budget, planned_total=planned_total, dry_run=dry_run,
                deduper=deduper, stats=stats, tmp_dir=tmp_dir, deadline=deadline,
            )
            if batch is not None:
                batches.append(batch)
            if stats.budget_yield and index + 1 < len(refs):
                stats.has_more = True
                break

    try:
        if gateway is not None:
            await _run_phase_a(gateway)
        else:
            async with TelegramGateway(settings) as gw:
                await _run_phase_a(gw)

        # --- ФАЗА B: telegram.lock ОСВОБОЖДЁН (PDF, цензура, облака, ingest) ---
        if retry_staged:
            retry_summary = await finish_due_retries(
                retry_staged, retry_summary, hv_mod=_hv(), ctx=ctx, settings=settings,
                stats=stats, phash=phash, tmp_dir=tmp_dir,
                max_file_bytes=max_file_bytes, deadline=deadline,
            )
        for batch in batches:
            ingested_here = 0
            new_documents: list[int] = []
            try:
                for entry in batch.staged_items:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats.budget_yield = True
                        stats.has_more = True
                        batch.stop_channel = True
                        lo = min(int(item.message_id) for item in entry["unit"])
                        if batch.min_unplanned_id is None or lo < batch.min_unplanned_id:
                            batch.min_unplanned_id = lo
                        break
                    unit = entry["unit"]
                    try:
                        outcome = await process_staged_entry(
                            _hv(), ctx, settings, entry,
                            handle=batch.handle, chat_id=batch.chat_id, source_id=batch.source_id,
                            stats=stats, phash=phash, tmp_dir=batch.tmp_dir,
                            max_file_bytes=max_file_bytes,
                            default_institute_id=batch.default_institute_id,
                            default_subject_id=batch.default_subject_id,
                        )
                    except Exception:  # noqa: BLE001
                        stats.errors += 1
                        stats.reject("process_error")
                        logger.exception("Ошибка обработки @%s/%s", batch.handle, entry["head"].message_id)
                        batch.processed_last_id = max(
                            batch.processed_last_id, max(int(i.message_id) for i in unit)
                        )
                        continue
                    if outcome == "ingested":
                        ingested_here += 1
                        for item in unit:
                            deduper.mark_document(batch.chat_id, item.document_id)
                            if item.document_id:
                                new_documents.append(int(item.document_id))
                    batch.processed_last_id = max(
                        batch.processed_last_id, max(int(i.message_id) for i in unit)
                    )
            finally:
                for entry in batch.staged_items:
                    if entry.get("kind") == "document" and isinstance(p := entry.get("path"), Path):
                        p.unlink(missing_ok=True)
                    elif entry.get("kind") == "photo":
                        for p, _post in entry.get("pages") or []:
                            if isinstance(p, Path):
                                p.unlink(missing_ok=True)

            if batch.min_unplanned_id is not None:
                batch.processed_last_id = min(batch.processed_last_id, batch.min_unplanned_id - 1)
            checkpoint_mark(
                state, batch.handle,
                last_msg_id=max(batch.processed_last_id, batch.last_id),
                ingested=ingested_here, document_ids=new_documents, unique_ids=batch.new_unique_ids,
            )
            if not dry_run:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            if not dry_run and batch.posts and not stats.budget_yield:
                try:
                    from .. import discovery

                    if proposed := await asyncio.to_thread(
                        discovery.scan_tg_posts, batch.posts, source_handle=batch.handle, dry_run=False
                    ):
                        logger.info("Снежный ком @%s: новых кандидатов-каналов %s", batch.handle, len(proposed))
                    await asyncio.to_thread(propose_cloud_folders_in_posts, batch.posts, chat_id=batch.chat_id)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Снежный ком @%s недоступен: %s", batch.handle, exc)
            stats.channels_done += 1
            logger.info(
                "Канал @%s: залито %s, пропущено %s%s",
                batch.handle, ingested_here, stats.skipped,
                " (лимит канала/бюджет)" if batch.stop_channel else "",
            )
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Сбор из Telegram-каналов упал")
    finally:
        if not dry_run:
            try:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось сохранить чекпоинт: %s", exc)
        if phash is not None:
            try:
                await asyncio.to_thread(phash.save)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось сохранить индекс dHash: %s", exc)

    report["retries"] = retry_summary
    report["has_more"] = bool(stats.has_more)
    report["stats"] = stats.report()
    report["ready"] = True
    return report


async def _collect_channel_phase_a(
    gateway: Any,
    settings: Settings,
    *,
    handle: str,
    last_id: int,
    max_messages: int,
    max_file_bytes: int,
    per_channel_limit: int,
    budget: int,
    planned_total: int,
    dry_run: bool,
    deduper: Any,
    stats: SyncStats,
    tmp_dir: Path,
    deadline: float | None,
) -> tuple[_ChannelBatch | None, int]:
    """Фаза A по одному каналу (внутри открытого `TelegramGateway`)."""
    target = channel_ref_target(handle)
    try:
        entity = await gateway.resolve_chat(target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Канал %s недоступен: %s", target, exc)
        stats.errors += 1
        stats.reject("channel_unavailable")
        return None, planned_total

    from .collector import entity_title, normalized_chat_id

    chat_id = normalized_chat_id(entity)
    title = entity_title(entity) or handle
    source_id = 0
    default_institute_id: int | None = None
    default_subject_id: int | None = None
    if not dry_run:
        source_id = await asyncio.to_thread(ensure_tg_source, handle, title, chat_id=chat_id)
        default_institute_id, default_subject_id = await asyncio.to_thread(
            load_source_defaults, _hv().repository, source_id
        )

    is_forum = bool(getattr(entity, "forum", False))
    topics: list[Any] = []
    if is_forum:
        try:
            topics = list(await gateway.fetch_topics(entity) or [])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Форум %s: не удалось получить топики: %s", handle, exc)
            topics = []
        stats.topics_seen += len(topics)

    try:
        messages = await gateway.fetch_history(
            entity, limit=int(max_messages), min_id=last_id, reverse=True
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Канал %s: история недоступна: %s", target, exc)
        stats.errors += 1
        stats.reject("history_unavailable")
        return None, planned_total

    if len(messages) >= int(max_messages):
        stats.has_more = True
    stats.messages_scanned += len(messages)
    posts = [post_from_view(item) for item in messages]
    views_fetched_at = time.monotonic()
    if is_forum:
        attach_topic_titles(posts, topics, handle=handle)
    logger.info(
        "Канал %s%s: сообщений %s (с id > %s), топиков %s",
        "@" if not str(handle).startswith("-") else "",
        handle, len(posts), last_id, len(topics) if is_forum else "—",
    )

    batch = _ChannelBatch(
        handle=handle, chat_id=chat_id, source_id=source_id, last_id=int(last_id or 0),
        processed_last_id=int(last_id or 0), min_unplanned_id=None, stop_channel=False,
        default_institute_id=default_institute_id, default_subject_id=default_subject_id,
        tmp_dir=tmp_dir, posts=posts,
    )

    def _mark_processed(unit_items: list[TgPost]) -> None:
        if unit_items:
            batch.processed_last_id = max(
                batch.processed_last_id, max(int(item.message_id) for item in unit_items)
            )

    def _note_unplanned(unit_items: list[TgPost]) -> None:
        if not unit_items:
            return
        lo = min(int(item.message_id) for item in unit_items)
        if batch.min_unplanned_id is None or lo < batch.min_unplanned_id:
            batch.min_unplanned_id = lo

    def _commit_deduper(unit_items: list[TgPost]) -> None:
        for item in unit_items:
            deduper.mark_message(chat_id, item.message_id)
            if item.file_unique_id:
                deduper.mark_unique(chat_id, item.file_unique_id)
                batch.new_unique_ids.append(str(item.file_unique_id))

    units = group_photo_series(
        posts,
        window_minutes=settings.tg_photo_series_minutes,
        max_pages=settings.tg_max_photo_pages,
    )
    index_of = {post.message_id: index for index, post in enumerate(posts)}
    planned_here = 0

    for unit in units:
        if deadline is not None and time.monotonic() >= deadline:
            stats.budget_yield = True
            stats.has_more = True
            batch.stop_channel = True
            _note_unplanned(unit)
            break

        blocked = censor_unit(unit)
        if blocked is not None:
            category, fragment = blocked
            stats.skipped += 1
            stats.reject(f"censored:{category}")
            logger.info(
                "Цензура: пропуск @%s/%s (%s: %r)",
                handle, unit[0].message_id, category, str(fragment)[:60],
            )
            if not dry_run:
                await asyncio.to_thread(
                    _mark_censored_queue,
                    source_id=int(source_id), handle=handle, chat_id=int(chat_id),
                    post=unit[0], category=category, fragment=fragment,
                )
            _mark_processed(unit)
            continue

        group_context = build_unit_context(posts, index_of, unit)
        sub_items = expand_unit_items(
            unit, last_id=last_id, max_file_bytes=max_file_bytes, select_fn=_hv().select_post
        )
        for entry in sub_items:
            sub_kind = str(entry["kind"])
            sub_unit: list[TgPost] = entry["posts"]
            head: TgPost = entry["head"]

            if sub_kind == "skip":
                stats.skipped += 1
                stats.reject(str(entry["reason"]))
                if media_kind := non_doc_media_kind(head):
                    stats.skipped_non_doc_media += 1
                    stats.reject(f"non_doc_media:{media_kind}")
                _mark_processed(sub_unit)
                continue

            if sub_kind == "photo" and any(
                item.text.strip() and is_advertisement(item.text) for item in sub_unit
            ):
                stats.skipped += 1
                stats.reject("advertisement")
                _mark_processed(sub_unit)
                continue

            if any(deduper.message_seen(chat_id, item.message_id) for item in sub_unit):
                stats.deduped += 1
                stats.reject("duplicate_message")
                _mark_processed(sub_unit)
                continue

            if sub_kind == "document" and deduper.document_seen(chat_id, head.document_id):
                stats.deduped += 1
                stats.reject("duplicate_document")
                _mark_processed(sub_unit)
                continue

            unit_unique_id = next(
                (str(item.file_unique_id) for item in sub_unit if item.file_unique_id), ""
            )
            if unit_unique_id:
                seen_here = any(
                    deduper.unique_seen(chat_id, item.file_unique_id)
                    for item in sub_unit
                    if item.file_unique_id
                )
                db_seen = False
                if not seen_here and not dry_run:
                    try:
                        db_seen = bool(
                            await asyncio.to_thread(
                                _hv().repository.find_queue_by_unique_id, unit_unique_id
                            )
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("find_queue_by_unique_id недоступен: %s", exc)
                if seen_here or db_seen:
                    stats.deduped += 1
                    stats.skipped_dup_unique_id += 1
                    stats.reject("duplicate_unique_id")
                    _mark_processed(sub_unit)
                    continue

            if deadline is not None and time.monotonic() >= deadline:
                stats.budget_yield = True
                stats.has_more = True
                batch.stop_channel = True
                _note_unplanned(sub_unit)
                break
            if per_channel_limit and planned_here >= per_channel_limit:
                stats.has_more = True
                batch.stop_channel = True
                _note_unplanned(sub_unit)
                break
            if budget and planned_total >= budget:
                stats.has_more = True
                batch.stop_channel = True
                _note_unplanned(sub_unit)
                break

            if dry_run:
                if sub_kind == "photo":
                    stats.photos_selected += len(sub_unit)
                    stats.photo_groups += 1
                    stats.photo_pages += len(sub_unit)
                elif sub_kind == "document":
                    stats.documents_seen += 1
                    stats.documents_selected += 1
                else:
                    stats.guides_selected += 1
                planned_here += 1
                planned_total += 1
                _commit_deduper(sub_unit)
                for item in sub_unit:
                    deduper.mark_document(chat_id, item.document_id)
                _mark_processed(sub_unit)
                continue

            if needs_reference_refresh(views_fetched_at):
                refreshed = await refresh_post_views(gateway, entity, sub_unit)
                views_fetched_at = time.monotonic()
                if refreshed:
                    logger.info(
                        "Канал @%s: освежено сообщений %s (file_reference)", handle, refreshed
                    )

            extra_album = (
                {"album_grouped_id": entry["album_grouped_id"]}
                if entry.get("album_grouped_id") is not None
                else {}
            )
            if sub_kind == "photo":
                retry_errs: list[tuple[int, str]] = []
                dl_pages, dl_skipped = await _hv()._download_photo_unit_to_tmp(
                    gateway, settings, chat_id=chat_id, posts=sub_unit,
                    stats=stats, entity=entity, tmp_dir=tmp_dir, retryable_errors=retry_errs,
                )
                for msg_id, err in retry_errs:
                    await asyncio.to_thread(
                        enqueue_retry_safe, source_id or None, int(chat_id), msg_id, error=err
                    )
                if dl_pages:
                    batch.staged_items.append({
                        "kind": "photo", "unit": sub_unit, "head": head,
                        "context_text": group_context, "pages": dl_pages,
                        "pre_skipped": dl_skipped, **extra_album,
                    })
                else:
                    _mark_processed(sub_unit)
                    continue
            elif sub_kind == "document":
                stats.documents_seen += 1
                stats.documents_selected += 1
                tmp_path, safe_name, dl_state = await _hv()._download_document_to_tmp(
                    gateway, settings, chat_id=chat_id, post=head,
                    stats=stats, entity=entity, tmp_dir=tmp_dir,
                )
                if tmp_path is not None:
                    batch.staged_items.append({
                        "kind": "document", "unit": sub_unit, "head": head,
                        "context_text": group_context, "path": tmp_path,
                        "filename": safe_name, **extra_album,
                    })
                else:
                    if dl_state.startswith("retryable:"):
                        await asyncio.to_thread(
                            enqueue_retry_safe,
                            source_id or None,
                            int(chat_id),
                            int(head.message_id),
                            error=dl_state[len("retryable:"):],
                        )
                    _mark_processed(sub_unit)
                    continue
            else:
                stats.guides_selected += 1
                batch.staged_items.append({
                    "kind": sub_kind, "unit": sub_unit, "head": head,
                    "context_text": group_context,
                })

            planned_here += 1
            planned_total += 1
            _commit_deduper(sub_unit)

        if batch.stop_channel:
            break

    return batch, planned_total


__all__ = ["process_due_media_retries", "sync_tg_channels"]
