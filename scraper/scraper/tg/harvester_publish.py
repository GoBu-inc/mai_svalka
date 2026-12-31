"""Публикация и дедуп материалов/файлов из Telegram в backend (W5-02)."""


from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import json
import os
import re
from dataclasses import dataclass, field, replace
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..adapters.github_consts import CODE_EXTS
from ..adapters.github_mai import (
    build_markdown,
    is_technical_stem,
    meaningful_length,
    read_source_text,
)
from ..extract.archive_ingest import code_lang_for_ext, mime_for_ext
from ..censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    SPAM_LINKS_CATEGORY,
    check_parts,
    check_text,
    combine_results,
    hard_block_subcategory,
)
from ..extract.image_utils import IMAGE_EXT, image_extension, image_problem, probe_image
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file
from ..settings import Settings
from . import staging
from .discover import (
    dedupe,
    normalize_handle,
)
from .filters import file_ext
from .harvester_context import (
    _mark_censored_queue,
    _safe,
    _title_hint,
    anonymize_text,
    binding_from_context,
    material_type_from_caption,
)
from .harvester_types import (
    MIN_BINARY_TEXT_CHARS,
    MIN_TEXT_CHARS,
    Deduper,
    SyncStats,
    TgIndexContext,
)
from .merge import page_count as pdf_page_count
from .merge import photos_to_pdf

logger = get_logger("tg.harvester")





def _hv():
    from . import harvester as _mod

    return _mod


def _mime_for(extension: str) -> str:
    """MIME по расширению (для загрузки в staging и письма в библиотеку)."""
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".ipynb": "application/x-ipynb+json",
        ".doc": "application/msword",
    }.get(extension, "text/plain")


_CENSOR_WINDOW = 50_000
_CENSOR_OVERLAP = 256
_CENSOR_STEP = _CENSOR_WINDOW - _CENSOR_OVERLAP


def _check_text_windows(raw_text: str, clean_text: str):
    """Проверяет весь текст скользящими окнами 50_000 симв. с перекрытием 256 (SCR-010)."""
    if len(raw_text) <= _CENSOR_WINDOW and len(clean_text) <= _CENSOR_WINDOW:
        return check_parts(raw_text, clean_text)
    verdicts = []
    for text in (raw_text, clean_text):
        body = str(text or "")
        if not body:
            continue
        total = len(body)
        for offset in range(0, total, _CENSOR_STEP):
            verdicts.append(check_text(body[offset : offset + _CENSOR_WINDOW]))
            if offset + _CENSOR_WINDOW >= total:
                break
    return combine_results(*verdicts) if verdicts else check_text("")


def _ctx_with_defaults(
    ctx: Any, default_institute_id: int | None, default_subject_id: int | None
) -> Any:
    if default_institute_id is None and default_subject_id is None:
        return ctx

    class _CtxProxy:
        def __getattr__(self, name: str) -> Any:
            return getattr(ctx, name)

    proxy = _CtxProxy()
    proxy.default_institute_id = default_institute_id
    proxy.default_subject_id = default_subject_id
    return proxy


def _defaults_kwargs(
    fn: Any, default_institute_id: int | None, default_subject_id: int | None
) -> dict[str, Any]:
    if default_institute_id is None and default_subject_id is None:
        return {}
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    extra: dict[str, Any] = {}
    if has_var_kw or "default_institute_id" in params:
        extra["default_institute_id"] = default_institute_id
    if has_var_kw or "default_subject_id" in params:
        extra["default_subject_id"] = default_subject_id
    return extra


def _publish(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    data: bytes,
    filename: str,
    source_id: int,
    stats: SyncStats,
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
    semester: int | None = None,
    series_key: str | None = None,
    variant_label: str | None = None,
    code_language: str | None = None,
) -> str:
    """Общий финал: текст → обезличивание → привязка → очередь → библиотека.

    Возвращает `ingested` | `skipped` | `failed`. Блокирующая функция: вызывается
    через `asyncio.to_thread`, чтобы не держать event loop Telethon.
    """
    extension = file_ext(filename)
    if extension == ".zip":
        from .harvester_publish_file import publish_zip_archive

        return publish_zip_archive(
            ctx,
            settings,
            handle=handle,
            chat_id=chat_id,
            post=post,
            context_text=context_text,
            data=data,
            filename=filename,
            source_id=source_id,
            stats=stats,
            default_institute_id=default_institute_id,
            default_subject_id=default_subject_id,
            semester=semester,
        )
    is_code = extension in CODE_EXTS
    try:
        raw_text = (
            data.decode("utf-8", errors="replace")
            if is_code
            else _hv().read_source_text(data, extension)
        )
    except Exception as exc:  # noqa: BLE001 — битый PDF/DOCX/скан не рвёт прогон
        stats.reject("unreadable_file")
        logger.info("Пропуск %s: %s", filename, type(exc).__name__)
        return "skipped"

    clean_text = (
        privacy.sanitize_code_text(raw_text, strict=True)
        if is_code
        else anonymize_text(raw_text, handle)
    )
    minimum = (
        40
        if is_code
        else (
            MIN_TEXT_CHARS
            if extension in {".md", ".txt", ".tex", ".ipynb"}
            else MIN_BINARY_TEXT_CHARS
        )
    )
    useful = len(clean_text.strip()) if is_code else meaningful_length(clean_text)
    if useful < minimum:
        # PDF-скан без текстового слоя и изображения НЕ отбрасываем: файл
        # сохраняем, а OCR выполнит worker. Раньше здесь стоял `empty_or_scan` —
        # из-за него терялись сканы билетов и фото-конспекты.
        if extension == ".pdf":
            stats.scans_selected += 1
            try:
                pages = max(1, int(pdf_page_count(data)))
            except Exception:  # noqa: BLE001 — битый PDF всё равно отдадим в OCR
                pages = 1
            pub_ctx = _ctx_with_defaults(ctx, default_institute_id, default_subject_id)
            return _publish_file(
                pub_ctx,
                settings,
                handle=handle,
                chat_id=chat_id,
                post=post,
                context_text=context_text,
                data=data,
                filename=filename,
                mime="application/pdf",
                source_id=source_id,
                stats=stats,
                photo_kind="scan",
                page_count=pages,
                **_defaults_kwargs(_publish_file, default_institute_id, default_subject_id),
            )
        if extension in IMAGE_EXT:
            try:
                pdf_bytes = photos_to_pdf([data], max_pages=1, title="")
            except Exception as exc:  # noqa: BLE001 — битое изображение
                stats.reject("unreadable_image")
                logger.info("Пропуск %s: %s", filename, type(exc).__name__)
                return "skipped"
            stats.photos_selected += 1
            stats.photo_groups += 1
            stats.photo_pages += 1
            stem = filename.rsplit(".", 1)[0] or f"photo-{post.message_id}"
            pub_ctx = _ctx_with_defaults(ctx, default_institute_id, default_subject_id)
            return _publish_file(
                pub_ctx,
                settings,
                handle=handle,
                chat_id=chat_id,
                post=post,
                context_text=context_text,
                data=pdf_bytes,
                filename=f"{stem}.pdf",
                mime="application/pdf",
                source_id=source_id,
                stats=stats,
                photo_kind="photo",
                page_count=1,
                **_defaults_kwargs(_publish_file, default_institute_id, default_subject_id),
            )
        if extension == ".djvu":
            stats.reject("djvu_unsupported_text")
            logger.info("Пропуск %s: djvu без текстового слоя", filename)
            return "skipped"
        stats.reject("empty_or_scan")
        logger.info("Пропуск %s: мало текста (%s симв.)", filename, useful)
        return "skipped"

    binding = binding_from_context(
        ctx,
        text=f"{context_text}\n{_title_hint(post)}".strip(),
        handle=handle,
        filename=filename,
        topic_title=post.topic_title,
        default_institute_id=default_institute_id,
        default_subject_id=default_subject_id,
    )
    material_type = str(binding["material_type"] or "other")
    # M-3: маркеры «ЛК» / «лекц» в подписи/заголовке делают материал лекцией,
    # даже если контекст чата не дал типа (раньше тип оставался `other`).
    material_type = material_type_from_caption(material_type, post)
    title_candidate = privacy.sanitize_title(_title_hint(post))
    if (
        not title_candidate
        or material_naming.is_generic_title(title_candidate)
        or is_technical_stem(title_candidate)
    ):
        title_candidate = ""
    title_value, _description = material_naming.clean_material_fields(
        title=title_candidate,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        material_type=material_type,
        filename=filename,
        course=binding["course"],
        content_text=clean_text,
    )
    # Публичный заголовок: без ников, ссылок, ФИО и шифра группы.
    title_value = privacy.sanitize_title(title_value)

    # W2-02a (P1-14): для богатых форматов (PDF/DOCX/PPTX/XLSX/IPYNB/TEX) шлём оригинал
    # в `quarantine-raw/` под BinarySanitizer; в `.md` упаковываем только подлинные .md/.txt.
    keep_original = extension not in {".md", ".txt"}
    raw_sha256 = hashlib.sha256(data).hexdigest()
    slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
    slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
    if keep_original:
        payload = clean_text.encode("utf-8") if is_code else data
        payload_mime = mime_for_ext(extension) if is_code else _mime_for(extension)
        if not is_code and payload_mime == "application/octet-stream":
            payload_mime = {
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".tex": "application/x-tex",
            }.get(extension, "application/octet-stream")
        payload_filename = (
            privacy.sanitize_filename(filename)
            if is_code
            else f"{slug or 'Учебный_материал'}{extension}"
        )
        if is_code and not code_language:
            code_language = code_lang_for_ext(extension)
    else:
        payload = build_markdown(title_value, clean_text)
        payload_mime = "text/markdown"
        payload_filename = f"{slug or 'Учебный_материал'}.md"
    sha256 = hashlib.sha256(payload).hexdigest()
    md5 = hashlib.md5(payload).hexdigest()
    # Пакет C / W0-02b / SCR-010: цензура подписи/имени и всего тела скользящими окнами.
    censor_verdict = check_parts(post.text, title_value, filename)
    body_verdict = _check_text_windows(raw_text, clean_text)
    meta_rejected = censor_verdict.action == ACTION_REJECT
    body_rejected = (
        body_verdict.action == ACTION_REJECT
        or PROFANITY_CATEGORY in body_verdict.categories
    )
    if meta_rejected or body_rejected:
        reject_verdict = censor_verdict if meta_rejected else body_verdict
        category = hard_block_subcategory(reject_verdict)
        fragment = reject_verdict.matches[0].fragment if reject_verdict.matches else ""
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск @%s/%s (%s: %r)",
            handle,
            post.message_id,
            category,
            str(fragment)[:60],
        )
        _mark_censored_queue(
            source_id=int(source_id),
            handle=handle,
            chat_id=int(chat_id),
            post=post,
            category=category,
            fragment=fragment,
            sha256=sha256,
            md5=md5,
            filename=payload_filename,
            mime=payload_mime,
            size=len(payload),
        )
        return "skipped"
    _find_orig = getattr(repository, "find_existing_file_by_original_sha", None)
    dup_orig = bool(raw_sha256 and callable(_find_orig) and _find_orig(raw_sha256))
    if dup_orig or _hv().repository.find_existing_file(sha256, md5) or _hv().repository.find_queue_by_sha(sha256):
        stats.deduped += 1
        stats.reject("duplicate_content")
        return "skipped"

    pending_links = (
        body_verdict.action == ACTION_PENDING
        or SPAM_LINKS_CATEGORY in body_verdict.categories
        or censor_verdict.action == ACTION_PENDING
        or SPAM_LINKS_CATEGORY in censor_verdict.categories
    )
    auto_approve = not pending_links
    public_handle = normalize_handle(handle)
    # Приватные чаты (id без @username) не оставляют ссылок на личные чаты в БД.
    source_url = (
        f"https://t.me/{public_handle}/{int(post.message_id)}" if public_handle else ""
    )

    classification = {
        "is_educational": True,
        "confidence": 0.9,
        "material_type": material_type,
        "db_type": material_type,
        "canonical_subject": binding["subject_name"] or "new_subject",
        "clean_title": title_value,
        "auto_approve": auto_approve,
        "source_kind": "telegram",
        "deterministic": True,
    }
    if pending_links:
        classification["censored_pending"] = "spam_links"
    payload_json: dict[str, Any] = {
        "source": "tg_mai",
        "channel": normalize_handle(handle),
        "tg_chat_id": int(chat_id),
        "tg_message_id": int(post.message_id),
        "tg_file_unique_id": str(post.file_unique_id or ""),
        "tg_document_id": int(post.document_id),
        "tg_topic_id": post.topic_id,
        "tg_topic_title": post.topic_title[:160],
        "original_filename": privacy.sanitize_filename(filename),
        "material_type": material_type,
        "institute_number": binding["institute_number"],
        "course": binding["course"],
        "subject_id": binding["subject_id"],
        "subject_status": binding["subject_status"],
        "teacher_id": binding["teacher_id"],
    }
    if pending_links:
        # Сохраняем payload в staging для возможной ручной модерации.
        try:
            base = staging.root(settings)
            _incoming, tmp_dir = staging.ensure_dirs(base)
            tmp_file = tmp_dir / f"pending-{int(chat_id)}-{int(post.message_id)}-{sha256[:8]}.md"
            tmp_file.write_bytes(payload)
            _stored, relative = staging.store_file(base, sha256, payload_filename, tmp_file)
            payload_json["staging_path"] = relative
        except Exception as exc:  # noqa: BLE001 — staging best-effort
            logger.debug("Цензура pending: не удалось сохранить staging-файл: %s", exc)
    moderation_status = "approved" if auto_approve else "pending"
    moderation_note = (
        "deterministic anti-noise (tg_mai)"
        if auto_approve
        else "censored:spam_links (требуется проверка)"
    )
    item_id = _hv().repository.insert_queue_item(
        {
            "source_id": int(source_id),
            "item_kind": "material",
            # TG-источник анонимный: ссылок на канал/сообщение в очереди нет.
            "url": "",
            "file_url": "",
            "filename": payload_filename[:300],
            "mime_type": payload_mime,
            "file_size": len(payload),
            "file_sha256": sha256,
            "file_md5": md5,
            "file_unique_id": (post.file_unique_id or None) and str(post.file_unique_id)[:128],
            "title": title_value[:300],
            "payload_json": payload_json,
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": moderation_status,
            "moderation_note": moderation_note,
        }
    )
    if item_id is None:
        stats.deduped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1
    if not auto_approve:
        stats.reject("censored_pending:spam_links")
        logger.info(
            "Цензура: @%s/%s отправлен в карантин pending (spam_links в теле)",
            handle,
            post.message_id,
        )
        return "pending"

    institute_number = binding["institute_number"]
    resolved_institute_id = (
        binding.get("institute_id")
        or (getattr(ctx, "institute_map", {}) or {}).get(int(institute_number or 0))
        or default_institute_id
    )
    resolved_subject_id = (
        binding["subject_id"]
        or (getattr(ctx, "subject_map", {}) or {}).get(binding["subject_name"] or "")
        or default_subject_id
    )
    extra_ingest: dict[str, Any] = {}
    if semester is not None:
        extra_ingest["semester"] = semester
    if series_key:
        extra_ingest["series_key"] = series_key
    if variant_label:
        extra_ingest["variant_label"] = variant_label
    if code_language:
        extra_ingest["code_language"] = code_language
    result = _hv().ingest_file(
        settings,
        fileobj=io.BytesIO(payload),
        filename=payload_filename,
        mime=payload_mime,
        title=title_value,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        institute=f"Институт №{institute_number}" if institute_number else "",
        course=binding["course"],
        teacher=str(binding["teacher_name"] or ""),
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=resolved_institute_id,
        subject_id=resolved_subject_id,
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        original_sha256=raw_sha256,
        quarantine_raw=keep_original,
        **extra_ingest,
    )
    if result and result.get("material_id"):
        _hv().repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested from telegram"
        )
        stats.count_ingested(handle, institute_number, material_type)
        return "ingested"
    if result and (result.get("censored") or result.get("takedown_blocked")):
        reason = str(result.get("reason") or "censored")[:500]
        stats.skipped += 1
        stats.reject(reason)
        try:
            _hv().repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            _hv().repository.mark_item_ingested(int(item_id), None, reason)
        return "skipped"
    stats.ingest_failures += 1
    _hv().repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"

from .harvester_publish_file import _publish_file
