"""Обработка документов, гайдов и фото-групп Telegram (W5-02)."""


from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..adapters.github_mai import (
    build_markdown,
    infer_material_type,
    is_technical_stem,
    meaningful_length,
    read_source_text,
    teacher_from_text,
)
from ..censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    SPAM_LINKS_CATEGORY,
    check_parts,
    hard_block_subcategory,
)
from ..classify_index import (
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
)
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_utils import IMAGE_EXT, image_extension, image_problem, probe_image
from ..extract.page_grouping import group_photo_series, is_photo_item
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file
from ..settings import Settings
from . import staging
from .discover import (
    DEFAULT_CHATS_PATH,
    SCRAPER_ROOT,
    dedupe,
    load_channels_config,
    load_chat_list,
    normalize_handle,
)
from .filters import file_ext
from .merge import page_count as pdf_page_count
from .merge import photos_to_pdf
from .signals import is_advertisement, looks_like_edu_text
from .telethon_io import is_retryable_download_error
from .types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, TgMessage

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



async def _process_document(
    ctx: Any,
    settings: Settings,
    gateway: Any,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
    entity: Any = None,
) -> str:
    """Скачивает документ **один раз** во временный staging и отдаёт в `_publish`."""
    view = post.raw_view
    if view is None:
        stats.reject("no_raw_message")
        return "skipped"
    # Пакет C: предфильтр до `GetFileRequest` (в т.ч. при прямом вызове).
    blocked = censor_post(post)
    if blocked is not None:
        category, fragment = blocked
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск @%s/%s (%s: %r)",
            handle,
            post.message_id,
            category,
            str(fragment)[:60],
        )
        return "skipped"
    extension = file_ext(post.document_name)
    safe_name = privacy.sanitize_filename(post.document_name) or f"Учебный_материал{extension}"
    if not file_ext(safe_name):
        safe_name = f"{safe_name}{extension}"
    base = staging.root(settings)
    _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, base)
    tmp_path = tmp_dir / f"tg-{chat_id}-{post.message_id}{extension}"
    max_bytes = max(
        1, min(int(getattr(settings, "tg_max_file_bytes", MAX_DOC_BYTES)), HARD_MAX_FILE_BYTES)
    )
    try:
        downloaded_size = await gateway.download_document(
            view, tmp_path, entity=entity, album_ids=[int(post.message_id)]
        )
        if int(downloaded_size or 0) > max_bytes:
            # Защита от OOM: даже если Telegram не сообщил размер в метаданных,
            # слишком большой файл не читаем в память и не заливаем в backend.
            stats.reject("file_too_large")
            logger.info(
                "Пропуск %s: файл %s МБ > лимита %s МБ",
                post.document_name,
                round(int(downloaded_size) / (1024 * 1024), 1),
                round(max_bytes / (1024 * 1024), 1),
            )
            return "skipped"
        data = await asyncio.to_thread(tmp_path.read_bytes)
    except Exception as exc:  # noqa: BLE001 — один файл не рвёт канал
        stats.errors += 1
        stats.reject(f"download_{type(exc).__name__}")
        logger.info("Не удалось скачать %s: %s", post.document_name, exc)
        return "failed"
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return await asyncio.to_thread(
        _hv()._publish,
        ctx,
        settings,
        handle=handle,
        chat_id=chat_id,
        post=post,
        context_text=context_text,
        data=data,
        filename=safe_name,
        source_id=source_id,
        stats=stats,
    )


async def _process_guide(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
) -> str:
    """Длинный учебный текст без файла: обезличивается и уходит как `.md`."""
    filename = f"Учебный_материал_{int(post.message_id)}.md"
    return await asyncio.to_thread(
        _hv()._publish,
        ctx,
        settings,
        handle=handle,
        chat_id=chat_id,
        post=post,
        context_text=context_text,
        data=str(post.text or "").encode("utf-8"),
        filename=filename,
        source_id=source_id,
        stats=stats,
    )


async def _process_photo_unit(
    ctx: Any,
    settings: Settings,
    gateway: Any,
    *,
    handle: str,
    chat_id: int,
    posts: list[TgPost],
    context_text: str,
    source_id: int,
    stats: SyncStats,
    phash: PerceptualIndex | None = None,
    entity: Any = None,
) -> str:
    """Фото/альбом/серия → один (или несколько) многостраничных PDF-«монолитов».

    Скачиваем по одной странице (RAM не растёт на 40 фото), отсекаем мелкие
    превью и перцептивные дубли, склеиваем `photos_to_pdf` в порядке сообщений.
    """
    if not posts:
        return "skipped"
    base = staging.root(settings)
    _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, base)
    album_ids = [int(item.message_id) for item in posts if int(item.message_id or 0)]
    pages: list[tuple[bytes, TgPost]] = []
    skipped = 0
    for index, post in enumerate(posts):
        view = post.raw_view
        if view is None:
            skipped += 1
            stats.reject("no_raw_message")
            continue
        suffix = ".jpg"
        if post.has_document:
            suffix = image_extension(post.document_name) or ".jpg"
        page_path = tmp_dir / f"ph-{chat_id}-{post.message_id}-{index}{suffix}"
        try:
            if post.has_document:
                await gateway.download_document(
                    view, page_path, entity=entity, album_ids=album_ids
                )
            else:
                await gateway.download_photo(
                    view, page_path, entity=entity, album_ids=album_ids
                )
            data = await asyncio.to_thread(page_path.read_bytes)
        except Exception as exc:  # noqa: BLE001 — одна страница не рвёт серию
            stats.errors += 1
            stats.reject(f"download_{type(exc).__name__}")
            logger.info("Не удалось скачать фото %s: %s", post.message_id, exc)
            continue
        finally:
            try:
                page_path.unlink(missing_ok=True)
            except OSError:
                pass

        if len(data) < max(MIN_PHOTO_BYTES, int(settings.image_min_bytes)):
            stats.reject("tiny_image")
            skipped += 1
            continue
        _info, problem = image_problem(data, min_side=settings.tg_photo_min_side)
        if problem:
            stats.reject(problem)
            skipped += 1
            continue
        if phash is not None:
            digest = dhash_from_bytes(data)
            if digest is not None and phash.is_duplicate(digest):
                stats.deduped += 1
                stats.reject("duplicate_photo_phash")
                continue
            phash.add(digest)
        pages.append((data, post))

    if not pages:
        stats.reject("no_usable_photos")
        return "skipped"

    stats.photos_selected += len(pages)
    limit = max(1, int(settings.tg_max_photo_pages))
    chunks = [pages[index : index + limit] for index in range(0, len(pages), limit)]
    outcomes: list[str] = []
    for part, chunk in enumerate(chunks, start=1):
        head = chunk[0][1]
        captions = "\n".join(item[1].text for item in chunk if item[1].text.strip())
        title_post = replace(head, text=captions) if captions else head
        title_hint = (
            privacy.sanitize_title(_title_hint(title_post))[:120]
            or f"Фото {head.message_id}"
        )
        try:
            pdf_bytes = await asyncio.to_thread(
                photos_to_pdf,
                [item[0] for item in chunk],
                max_pages=len(chunk),
                title=title_hint,
            )
        except Exception as exc:  # noqa: BLE001 — битые страницы не рвут канал
            stats.errors += 1
            stats.reject("merge_failed")
            logger.info("Не удалось склеить фото-конспект %s: %s", head.message_id, exc)
            continue
        stats.photo_groups += 1
        stats.photo_pages += len(chunk)
        filename = f"Фотоматериал_{head.message_id}.pdf"
        outcome = await asyncio.to_thread(
            _hv()._publish_file,
            ctx,
            settings,
            handle=handle,
            chat_id=chat_id,
            post=title_post,
            context_text=context_text,
            data=pdf_bytes,
            filename=filename,
            mime="application/pdf",
            source_id=source_id,
            stats=stats,
            photo_kind="photo",
            page_count=len(chunk),
            part=part if len(chunks) > 1 else 0,
        )
        outcomes.append(outcome)
        await asyncio.sleep(max(0.2, float(settings.tg_delay_min) / 3))

    if "ingested" in outcomes:
        return "ingested"
    if "failed" in outcomes:
        return "failed"
    return "skipped" if skipped or outcomes else "skipped"


async def _download_document_to_tmp(
    gateway: Any,
    settings: Settings,
    *,
    chat_id: int,
    post: TgPost,
    stats: SyncStats,
    entity: Any = None,
    tmp_dir: Path,
) -> tuple[Path | None, str, str]:
    """Фаза A (под `telegram.lock`): только предфильтр цензуры + скачивание на диск."""
    view = post.raw_view
    if view is None:
        stats.reject("no_raw_message")
        return None, "", "skipped"
    blocked = censor_post(post)
    if blocked is not None:
        category, fragment = blocked
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск @%s (%s: %r)", post.message_id, category, str(fragment)[:60]
        )
        return None, "", "skipped"
    extension = file_ext(post.document_name)
    safe_name = privacy.sanitize_filename(post.document_name) or f"Учебный_материал{extension}"
    if not file_ext(safe_name):
        safe_name = f"{safe_name}{extension}"
    tmp_path = tmp_dir / f"tg-{chat_id}-{post.message_id}{extension}"
    max_bytes = max(
        1, min(int(getattr(settings, "tg_max_file_bytes", MAX_DOC_BYTES)), HARD_MAX_FILE_BYTES)
    )
    try:
        downloaded_size = await gateway.download_document(
            view, tmp_path, entity=entity, album_ids=[int(post.message_id)]
        )
        if int(downloaded_size or 0) > max_bytes:
            tmp_path.unlink(missing_ok=True)
            stats.reject("file_too_large")
            return None, safe_name, "skipped"
        return tmp_path, safe_name, "ok"
    except Exception as exc:  # noqa: BLE001
        tmp_path.unlink(missing_ok=True)
        stats.errors += 1
        stats.reject(f"download_{type(exc).__name__}")
        logger.info("Не удалось скачать %s: %s", post.document_name, exc)
        if is_retryable_download_error(exc):
            return None, safe_name, f"retryable:{type(exc).__name__}:{exc}"[:300]
        return None, safe_name, "failed"


async def _download_photo_unit_to_tmp(
    gateway: Any,
    settings: Settings,
    *,
    chat_id: int,
    posts: list[TgPost],
    stats: SyncStats,
    entity: Any = None,
    tmp_dir: Path,
    retryable_errors: list[tuple[int, str]] | None = None,
) -> tuple[list[tuple[Path, TgPost]], int]:
    """Фаза A (под `telegram.lock`): параллельно скачивает фото-страницы (до 3) на диск."""
    album_ids = [int(item.message_id) for item in posts if int(item.message_id or 0)]
    skipped = 0
    tasks: list[tuple[int, TgPost, Path]] = []
    for index, post in enumerate(posts):
        view = post.raw_view
        if view is None:
            skipped += 1
            stats.reject("no_raw_message")
            continue
        suffix = image_extension(post.document_name) or ".jpg" if post.has_document else ".jpg"
        page_path = tmp_dir / f"ph-{chat_id}-{post.message_id}-{index}{suffix}"
        tasks.append((index, post, page_path))

    sem = asyncio.Semaphore(3)

    async def _dl_one(post: TgPost, page_path: Path) -> tuple[Path, TgPost] | None:
        view = post.raw_view
        async with sem:
            try:
                if post.has_document:
                    await gateway.download_document(
                        view, page_path, entity=entity, album_ids=album_ids
                    )
                else:
                    await gateway.download_photo(
                        view, page_path, entity=entity, album_ids=album_ids
                    )
                return (page_path, post)
            except Exception as exc:  # noqa: BLE001
                page_path.unlink(missing_ok=True)
                stats.errors += 1
                stats.reject(f"download_{type(exc).__name__}")
                logger.info("Не удалось скачать фото %s: %s", post.message_id, exc)
                if retryable_errors is not None and is_retryable_download_error(exc):
                    retryable_errors.append((int(post.message_id), f"{type(exc).__name__}: {exc}"[:300]))
                return None

    results = await asyncio.gather(*[_dl_one(post, path) for _idx, post, path in tasks])
    downloaded = [item for item in results if item is not None]
    return downloaded, skipped


async def _process_photo_files(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    downloaded_pages: list[tuple[Path, TgPost]],
    context_text: str,
    source_id: int,
    stats: SyncStats,
    phash: PerceptualIndex | None = None,
    pre_skipped: int = 0,
    series_key: str | None = None,
) -> str:
    """Фаза B (БЕЗ `telegram.lock`): фильтры, dHash, `photos_to_pdf` и `ingest_file`."""
    pages: list[tuple[bytes, TgPost]] = []
    skipped = int(pre_skipped)
    for page_path, post in downloaded_pages:
        try:
            data = await asyncio.to_thread(page_path.read_bytes)
        finally:
            try:
                page_path.unlink(missing_ok=True)
            except OSError:
                pass
        if len(data) < max(MIN_PHOTO_BYTES, int(settings.image_min_bytes)):
            stats.reject("tiny_image")
            skipped += 1
            continue
        _info, problem = image_problem(data, min_side=settings.tg_photo_min_side)
        if problem:
            stats.reject(problem)
            skipped += 1
            continue
        if phash is not None:
            digest = dhash_from_bytes(data)
            if digest is not None and phash.is_duplicate(digest):
                stats.deduped += 1
                stats.reject("duplicate_photo_phash")
                continue
            phash.add(digest)
        pages.append((data, post))
    if not pages:
        stats.reject("no_usable_photos")
        return "skipped"
    stats.photos_selected += len(pages)
    limit = max(1, int(settings.tg_max_photo_pages))
    chunks = [pages[index : index + limit] for index in range(0, len(pages), limit)]
    outcomes: list[str] = []
    for part, chunk in enumerate(chunks, start=1):
        head = chunk[0][1]
        captions = "\n".join(item[1].text for item in chunk if item[1].text.strip())
        title_post = replace(head, text=captions) if captions else head
        title_hint = (
            privacy.sanitize_title(_title_hint(title_post))[:120]
            or f"Фото {head.message_id}"
        )
        try:
            pdf_bytes = await asyncio.to_thread(
                photos_to_pdf,
                [item[0] for item in chunk],
                max_pages=len(chunk),
                title=title_hint,
            )
        except Exception as exc:  # noqa: BLE001
            stats.errors += 1
            stats.reject("merge_failed")
            logger.info("Не удалось склеить фото-конспект %s: %s", head.message_id, exc)
            continue
        stats.photo_groups += 1
        stats.photo_pages += len(chunk)
        filename = f"Фотоматериал_{head.message_id}.pdf"
        outcome = await asyncio.to_thread(
            _hv()._publish_file,
            ctx,
            settings,
            handle=handle,
            chat_id=chat_id,
            post=title_post,
            context_text=context_text,
            data=pdf_bytes,
            filename=filename,
            mime="application/pdf",
            source_id=source_id,
            stats=stats,
            photo_kind="photo",
            page_count=len(chunk),
            part=part if len(chunks) > 1 else 0,
            **({"series_key": series_key} if series_key else {}),
        )
        outcomes.append(outcome)
    if "ingested" in outcomes:
        return "ingested"
    if "failed" in outcomes:
        return "failed"
    return "skipped"
