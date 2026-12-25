"""Двухфазная синхронизация Telegram-каналов с суженным telegram.lock (W5-01, W5-02)."""


from __future__ import annotations

import asyncio
import io
import os
import re
import time
from pathlib import Path
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.page_grouping import group_photo_series, is_photo_item
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from . import staging
from .discover import (
    dedupe,
)
from .merge import photos_to_pdf
from .signals import is_advertisement, looks_like_edu_text

logger = get_logger("tg.harvester")



def _hv():
    from . import harvester as _mod

    return _mod



from .harvester_types import (
    ALLOWED_EXT,
    MIN_DOC_BYTES,
    MAX_DOC_BYTES,
    HARD_MAX_FILE_BYTES,
    MIN_PHOTO_BYTES,
    MAX_PHOTO_BYTES,
    GENERAL_TOPIC_ID,
    MIN_GUIDE_CHARS,
    MIN_TEXT_CHARS,
    MIN_BINARY_TEXT_CHARS,
    DEFAULT_MAX_MESSAGES,
    CONTEXT_WINDOW,
    CONTEXT_MAX_CHARS,
    DEFAULT_CHECKPOINT_PATH,
    FILE_REFERENCE_TTL_MINUTES,
    _NON_DOC_MEDIA_ATTRS,
    _NICK_RE,
    _TG_LINK_RE,
    _FORWARD_RE,
    _LESSON_WORD_RE,
    _WORD_RE,
    _CHAT_CAPTION_RE,
    _TRAILING_PREPOSITION_RE,
    _FILE_NAME_RE,
    Deduper,
    empty_checkpoint,
    load_checkpoint,
    save_checkpoint,
    checkpoint_last_id,
    checkpoint_mark,
    deduper_from_checkpoint,
    TgIndexContext,
    SyncStats,
)



from .harvester_context import (
    select_post,
    build_context,
    non_doc_media_kind,
    strip_identities,
    anonymize_text,
    binding_from_context,
    _safe,
    ensure_tg_source,
    _title_hint,
    material_type_from_caption,
    TgPost,
    TgSyncError,
    _mark_censored_queue,
    attach_topic_titles,
    censor_post,
    censor_unit,
    channel_ref_target,
    clean_topic_title,
    collect_channel_refs,
    document_check,
    needs_reference_refresh,
    normalize_channel_ref,
    post_from_view,
    refresh_post_views,
    resolved_chats_path,
)



from .harvester_publish import (
    _mime_for,
    _publish,
    _publish_file,
)



from .harvester_media import (
    _process_document,
    _process_guide,
    _process_photo_unit,
    _download_document_to_tmp,
    _download_photo_unit_to_tmp,
    _process_photo_files,
)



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
    Фаза B (`photos_to_pdf`, `wait_for_worker_slot`, HTTP `ingest_file`,
    `discovery.scan_tg_posts`, чекпоинт) выполняется ПОСЛЕ освобождения
    `telegram.lock`, чтобы `tg_discovery` и точечный синк не ждали часами.
    """
    chats_file = resolved_chats_path(settings, chats_path)
    refs = collect_channel_refs(
        channels, config_path=config_path, chats_path=chats_file
    )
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
    max_file_bytes = max(
        1, min(int(settings.tg_max_file_bytes), HARD_MAX_FILE_BYTES)
    )
    ctx = await asyncio.to_thread(lambda: _hv().TgIndexContext())

    from .collector import entity_title, normalized_chat_id  # без Telethon-импортов
    from .telethon import TelegramGateway

    budget = int(max_files) if max_files and int(max_files) > 0 else 0
    per_channel_limit = (
        int(max_per_channel) if max_per_channel and int(max_per_channel) > 0 else 0
    )
    try:
        phash: PerceptualIndex | None = PerceptualIndex(
            settings.image_hash_path,
            max_distance=settings.image_phash_distance,
        )
    except Exception as exc:  # noqa: BLE001 — дедуп-индекс не должен рвать прогон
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
            chat_id = 0
            source_id = 0
            stop_channel = False
            processed_last_id = int(last_id or 0)
            new_unique_ids: list[str] = []
            base_dir = staging.root(settings)
            _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, base_dir)

            def _mark_processed(unit_items: list[TgPost]) -> None:
                nonlocal processed_last_id
                if unit_items:
                    processed_last_id = max(
                        processed_last_id, max(int(item.message_id) for item in unit_items)
                    )

            # --- ФАЗА A: короткое удержание telegram.lock (ТОЛЬКО Telethon I/O) ---
            async with TelegramGateway(settings) as gateway:
                try:
                    entity = await gateway.resolve_chat(target)
                except Exception as exc:  # noqa: BLE001 — один канал не рвёт прогон
                    logger.warning("Канал %s недоступен: %s", target, exc)
                    stats.errors += 1
                    stats.reject("channel_unavailable")
                    continue

                chat_id = normalized_chat_id(entity)
                title = entity_title(entity) or handle
                if not dry_run:
                    source_id = await asyncio.to_thread(
                        ensure_tg_source, handle, title, chat_id=chat_id
                    )

                is_forum = bool(getattr(entity, "forum", False))
                topics: list[Any] = []
                if is_forum:
                    try:
                        topics = list(await gateway.fetch_topics(entity) or [])
                    except Exception as exc:  # noqa: BLE001 — названия веток не критичны
                        logger.warning("Форум %s: не удалось получить топики: %s", handle, exc)
                        topics = []
                    stats.topics_seen += len(topics)

                try:
                    messages = await gateway.fetch_history(
                        entity,
                        limit=int(max_messages),
                        min_id=last_id,
                        reverse=True,
                    )
                except Exception as exc:  # noqa: BLE001 — один чат не рвёт прогон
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
                    handle,
                    len(posts),
                    last_id,
                    len(topics) if is_forum else "—",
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
                        break
                    head = unit[0]
                    take, reason, kind = _hv().select_post(
                        head,
                        last_msg_id=last_id,
                        max_doc_bytes=max_file_bytes,
                        max_photo_bytes=max_file_bytes,
                    )
                    if not take:
                        stats.skipped += 1
                        stats.reject(reason)
                        media_kind = non_doc_media_kind(head)
                        if media_kind:
                            stats.skipped_non_doc_media += 1
                            stats.reject(f"non_doc_media:{media_kind}")
                        _mark_processed(unit)
                        continue
                    if kind == "photo" and any(
                        item.text.strip() and is_advertisement(item.text) for item in unit
                    ):
                        stats.skipped += 1
                        stats.reject("advertisement")
                        _mark_processed(unit)
                        continue
                    # Пакет C (Контур 3): предфильтр запрещёнки/спама ДО скачивания.
                    blocked = censor_unit(unit)
                    if blocked is not None:
                        category, fragment = blocked
                        stats.skipped += 1
                        stats.reject(f"censored:{category}")
                        logger.info(
                            "Цензура: пропуск @%s/%s (%s: %r)",
                            handle,
                            head.message_id,
                            category,
                            str(fragment)[:60],
                        )
                        if not dry_run:
                            await asyncio.to_thread(
                                _mark_censored_queue,
                                source_id=int(source_id),
                                handle=handle,
                                chat_id=int(chat_id),
                                post=head,
                                category=category,
                                fragment=fragment,
                            )
                        _mark_processed(unit)
                        continue
                    if any(
                        deduper.message_seen(chat_id, item.message_id) for item in unit
                    ):
                        stats.deduped += 1
                        stats.reject("duplicate_message")
                        _mark_processed(unit)
                        continue
                    if kind == "document" and deduper.document_seen(
                        chat_id, head.document_id
                    ):
                        stats.deduped += 1
                        stats.reject("duplicate_document")
                        _mark_processed(unit)
                        continue
                    unit_unique_id = next(
                        (str(item.file_unique_id) for item in unit if item.file_unique_id), ""
                    )
                    if unit_unique_id:
                        seen_here = any(
                            deduper.unique_seen(chat_id, item.file_unique_id)
                            for item in unit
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
                            _mark_processed(unit)
                            continue
                    if kind == "photo":
                        if dry_run:
                            stats.photos_selected += len(unit)
                            stats.photo_groups += 1
                            stats.photo_pages += len(unit)
                    elif kind == "document":
                        stats.documents_seen += 1
                        stats.documents_selected += 1
                    else:
                        stats.guides_selected += 1

                    for item in unit:
                        deduper.mark_message(chat_id, item.message_id)
                        if item.file_unique_id:
                            deduper.mark_unique(chat_id, item.file_unique_id)
                            new_unique_ids.append(str(item.file_unique_id))
                    if dry_run:
                        for item in unit:
                            deduper.mark_document(chat_id, item.document_id)
                        _mark_processed(unit)
                        continue
                    if per_channel_limit and planned_here >= per_channel_limit:
                        stop_channel = True
                        break
                    if budget and (stats.files_ingested + planned_here) >= budget:
                        stop_channel = True
                        break
                    if needs_reference_refresh(views_fetched_at):
                        refreshed = await refresh_post_views(gateway, entity, unit)
                        views_fetched_at = time.monotonic()
                        if refreshed:
                            logger.info(
                                "Канал @%s: освежено сообщений %s (file_reference)",
                                handle,
                                refreshed,
                            )

                    context_text = build_context(
                        posts, index_of.get(head.message_id, 0)
                    )
                    captions = "\n".join(
                        item.text for item in unit if item.text.strip()
                    )
                    topic_line = f"Ветка: {head.topic_title}" if head.topic_title else ""
                    context_text = "\n".join(
                        part for part in (topic_line, captions, context_text) if part
                    ).strip()

                    if kind == "photo":
                        dl_pages, dl_skipped = await _hv()._download_photo_unit_to_tmp(
                            gateway,
                            settings,
                            chat_id=chat_id,
                            posts=unit,
                            stats=stats,
                            entity=entity,
                            tmp_dir=tmp_dir,
                        )
                        staged_items.append(
                            {
                                "kind": "photo",
                                "unit": unit,
                                "head": head,
                                "context_text": context_text,
                                "pages": dl_pages,
                                "pre_skipped": dl_skipped,
                            }
                        )
                    elif kind == "document":
                        tmp_path, safe_name, dl_status = await _hv()._download_document_to_tmp(
                            gateway,
                            settings,
                            chat_id=chat_id,
                            post=head,
                            stats=stats,
                            entity=entity,
                            tmp_dir=tmp_dir,
                        )
                        if tmp_path is not None:
                            staged_items.append(
                                {
                                    "kind": "document",
                                    "unit": unit,
                                    "head": head,
                                    "context_text": context_text,
                                    "path": tmp_path,
                                    "filename": safe_name,
                                }
                            )
                        else:
                            _mark_processed(unit)
                            continue
                    else:
                        staged_items.append(
                            {
                                "kind": "guide",
                                "unit": unit,
                                "head": head,
                                "context_text": context_text,
                            }
                        )
                    planned_here += 1

            # --- ФАЗА B: telegram.lock ОСВОБОЖДЁН (PDF, цензура, ingest, discovery) ---
            ingested_here = 0
            new_documents: list[int] = []
            try:
                for entry in staged_items:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats.budget_yield = True
                        stop_channel = True
                        break
                    unit = entry["unit"]
                    head = entry["head"]
                    kind = entry["kind"]
                    context_text = entry["context_text"]
                    try:
                        if kind == "photo":
                            outcome = await _hv()._process_photo_files(
                                ctx,
                                settings,
                                handle=handle,
                                chat_id=chat_id,
                                downloaded_pages=entry["pages"],
                                context_text=context_text,
                                source_id=source_id,
                                stats=stats,
                                phash=phash,
                                pre_skipped=entry["pre_skipped"],
                            )
                        elif kind == "document":
                            doc_path: Path = entry["path"]
                            try:
                                data = await asyncio.to_thread(doc_path.read_bytes)
                            finally:
                                try:
                                    doc_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            outcome = await asyncio.to_thread(
                                _publish,
                                ctx,
                                settings,
                                handle=handle,
                                chat_id=chat_id,
                                post=head,
                                context_text=context_text,
                                data=data,
                                filename=entry["filename"],
                                source_id=source_id,
                                stats=stats,
                            )
                        else:
                            outcome = await _hv()._process_guide(
                                ctx,
                                settings,
                                handle=handle,
                                chat_id=chat_id,
                                post=head,
                                context_text=context_text,
                                source_id=source_id,
                                stats=stats,
                            )
                    except Exception:  # noqa: BLE001 — материал не рвёт канал
                        stats.errors += 1
                        stats.reject("process_error")
                        logger.exception(
                            "Ошибка обработки @%s/%s", handle, head.message_id
                        )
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
                # Гарантированно убираем недообработанные временные файлы.
                for entry in staged_items:
                    if entry.get("kind") == "document":
                        p = entry.get("path")
                        if isinstance(p, Path):
                            p.unlink(missing_ok=True)
                    elif entry.get("kind") == "photo":
                        for p, _post in entry.get("pages") or []:
                            if isinstance(p, Path):
                                p.unlink(missing_ok=True)

            last_message_id = max(processed_last_id, int(last_id or 0))
            checkpoint_mark(
                state,
                handle,
                last_msg_id=last_message_id,
                ingested=ingested_here,
                document_ids=new_documents,
                unique_ids=new_unique_ids,
            )
            if not dry_run:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            # Пакет D: «снежный ком» выполняется БЕЗ telegram.lock.
            if not dry_run and posts and not stats.budget_yield:
                try:
                    from .. import discovery

                    proposed = await asyncio.to_thread(
                        discovery.scan_tg_posts,
                        posts,
                        source_handle=handle,
                        dry_run=False,
                    )
                    if proposed:
                        logger.info(
                            "Снежный ком @%s: новых кандидатов-каналов %s",
                            handle,
                            len(proposed),
                        )
                except Exception as exc:  # noqa: BLE001 — снежный ком не рвёт канал
                    logger.debug("Снежный ком @%s недоступен: %s", handle, exc)
            stats.channels_done += 1
            logger.info(
                "Канал @%s: залито %s, пропущено %s%s",
                handle,
                ingested_here,
                stats.skipped,
                " (лимит канала/бюджет)" if stop_channel else "",
            )
            if budget and stats.files_ingested >= budget:
                logger.info("Бюджет файлов исчерпан (%s) — прогон завершён", budget)
                break
            if stats.budget_yield:
                break
    except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Сбор из Telegram-каналов упал")
    finally:
        if not dry_run:
            try:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            except Exception as exc:  # noqa: BLE001 — чекпоинт не должен маскировать ошибку
                logger.warning("Не удалось сохранить чекпоинт: %s", exc)
        if phash is not None:
            try:
                await asyncio.to_thread(phash.save)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось сохранить индекс dHash: %s", exc)

    report["stats"] = stats.report()
    report["ready"] = True
    return report
