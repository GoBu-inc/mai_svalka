"""Двухфазная синхронизация Telegram-каналов с суженным telegram.lock (W5-01, W5-02, F.3)."""
from __future__ import annotations

import asyncio
import time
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
) -> dict[str, Any]:
    """Сбор материалов из утверждённых каналов (`approved` + `tg_chats.txt` или `--channels`).

    W5-01 (P1-34): двухфазный обход по каждому каналу — `telegram.lock`
    удерживается ТОЛЬКО на Фазе A (резолв чата, чтение топиков/истории,
    предфильтр цензуры до скачивания и скачивание файлов во временный каталог).
    Фаза B выполняется ПОСЛЕ освобождения `telegram.lock`.
    """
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

    from .collector import entity_title, normalized_chat_id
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

    try:
        for handle in refs:
            if deadline is not None and time.monotonic() >= deadline:
                stats.budget_yield = True
                logger.info("TG sync: бюджет тика исчерпан перед каналом %s — уступаю", handle)
                break
            target = channel_ref_target(handle)
            last_id = 0 if not resume else checkpoint_last_id(state, handle)
            staged_items: list[dict[str, Any]] = []
            posts: list[TgPost] = []
            chat_id, source_id = 0, 0
            default_institute_id: int | None = None
            default_subject_id: int | None = None
            stop_channel = False
            processed_last_id = int(last_id or 0)
            min_unplanned_id: int | None = None
            new_unique_ids: list[str] = []
            _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, staging.root(settings))

            def _mark_processed(unit_items: list[TgPost]) -> None:
                nonlocal processed_last_id
                if unit_items:
                    processed_last_id = max(
                        processed_last_id, max(int(item.message_id) for item in unit_items)
                    )

            def _note_unplanned(unit_items: list[TgPost]) -> None:
                nonlocal min_unplanned_id
                if not unit_items:
                    return
                lo = min(int(item.message_id) for item in unit_items)
                if min_unplanned_id is None or lo < min_unplanned_id:
                    min_unplanned_id = lo

            def _commit_deduper(unit_items: list[TgPost]) -> None:
                for item in unit_items:
                    deduper.mark_message(chat_id, item.message_id)
                    if item.file_unique_id:
                        deduper.mark_unique(chat_id, item.file_unique_id)
                        new_unique_ids.append(str(item.file_unique_id))

            # --- ФАЗА A: короткое удержание telegram.lock (ТОЛЬКО Telethon I/O) ---
            async with TelegramGateway(settings) as gateway:
                try:
                    entity = await gateway.resolve_chat(target)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Канал %s недоступен: %s", target, exc)
                    stats.errors += 1
                    stats.reject("channel_unavailable")
                    continue

                chat_id = normalized_chat_id(entity)
                title = entity_title(entity) or handle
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
                    continue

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
                        stop_channel = True
                        _note_unplanned(unit)
                        break

                    # Пакет C (Контур 3): предфильтр запрещёнки/спама ДО скачивания.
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

                        # Все проверки лимитов, бюджета и дедлайна ДО мутации deduper и чекпоинта.
                        if deadline is not None and time.monotonic() >= deadline:
                            stats.budget_yield = True
                            stop_channel = True
                            _note_unplanned(sub_unit)
                            break
                        if per_channel_limit and planned_here >= per_channel_limit:
                            stop_channel = True
                            _note_unplanned(sub_unit)
                            break
                        if budget and (stats.files_ingested + planned_here) >= budget:
                            stop_channel = True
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

                        if sub_kind == "photo":
                            dl_pages, dl_skipped = await _hv()._download_photo_unit_to_tmp(
                                gateway, settings, chat_id=chat_id, posts=sub_unit,
                                stats=stats, entity=entity, tmp_dir=tmp_dir,
                            )
                            staged_items.append(
                                {
                                    "kind": "photo", "unit": sub_unit, "head": head,
                                    "context_text": group_context, "pages": dl_pages,
                                    "pre_skipped": dl_skipped,
                                }
                            )
                        elif sub_kind == "document":
                            stats.documents_seen += 1
                            stats.documents_selected += 1
                            tmp_path, safe_name, _dl = await _hv()._download_document_to_tmp(
                                gateway, settings, chat_id=chat_id, post=head,
                                stats=stats, entity=entity, tmp_dir=tmp_dir,
                            )
                            if tmp_path is not None:
                                staged_items.append(
                                    {
                                        "kind": "document", "unit": sub_unit, "head": head,
                                        "context_text": group_context, "path": tmp_path,
                                        "filename": safe_name,
                                    }
                                )
                            else:
                                _mark_processed(sub_unit)
                                continue
                        else:
                            stats.guides_selected += 1
                            staged_items.append(
                                {
                                    "kind": sub_kind, "unit": sub_unit, "head": head,
                                    "context_text": group_context,
                                }
                            )

                        planned_here += 1
                        _commit_deduper(sub_unit)

                    if stop_channel:
                        break

            # --- ФАЗА B: telegram.lock ОСВОБОЖДЁН (PDF, цензура, облака, ingest) ---
            ingested_here = 0
            new_documents: list[int] = []
            try:
                for entry in staged_items:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats.budget_yield = True
                        stop_channel = True
                        _note_unplanned(entry["unit"])
                        break
                    unit = entry["unit"]
                    try:
                        outcome = await process_staged_entry(
                            _hv(), ctx, settings, entry,
                            handle=handle, chat_id=chat_id, source_id=source_id,
                            stats=stats, phash=phash, tmp_dir=tmp_dir,
                            max_file_bytes=max_file_bytes,
                            default_institute_id=default_institute_id,
                            default_subject_id=default_subject_id,
                        )
                    except Exception:  # noqa: BLE001
                        stats.errors += 1
                        stats.reject("process_error")
                        logger.exception("Ошибка обработки @%s/%s", handle, entry["head"].message_id)
                        _mark_processed(unit)
                        continue
                    if outcome == "ingested":
                        ingested_here += 1
                        for item in unit:
                            deduper.mark_document(chat_id, item.document_id)
                            if item.document_id:
                                new_documents.append(int(item.document_id))
                    _mark_processed(unit)
            finally:
                for entry in staged_items:
                    if entry.get("kind") == "document" and isinstance(p := entry.get("path"), Path):
                        p.unlink(missing_ok=True)
                    elif entry.get("kind") == "photo":
                        for p, _post in entry.get("pages") or []:
                            if isinstance(p, Path):
                                p.unlink(missing_ok=True)

            if min_unplanned_id is not None:
                processed_last_id = min(processed_last_id, min_unplanned_id - 1)
            checkpoint_mark(
                state, handle,
                last_msg_id=max(processed_last_id, int(last_id or 0)),
                ingested=ingested_here, document_ids=new_documents, unique_ids=new_unique_ids,
            )
            if not dry_run:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            if not dry_run and posts and not stats.budget_yield:
                try:
                    from .. import discovery

                    if proposed := await asyncio.to_thread(
                        discovery.scan_tg_posts, posts, source_handle=handle, dry_run=False
                    ):
                        logger.info("Снежный ком @%s: новых кандидатов-каналов %s", handle, len(proposed))
                    await asyncio.to_thread(propose_cloud_folders_in_posts, posts, chat_id=chat_id)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Снежный ком @%s недоступен: %s", handle, exc)
            stats.channels_done += 1
            logger.info(
                "Канал @%s: залито %s, пропущено %s%s",
                handle, ingested_here, stats.skipped,
                " (лимит канала/бюджет)" if stop_channel else "",
            )
            if budget and stats.files_ingested >= budget:
                logger.info("Бюджет файлов исчерпан (%s) — прогон завершён", budget)
                break
            if stats.budget_yield:
                break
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

    report["stats"] = stats.report()
    report["ready"] = True
    return report
