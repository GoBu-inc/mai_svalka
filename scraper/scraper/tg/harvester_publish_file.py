"""Публикация одного бинарного/текстового файла из TG в backend (W5-02)."""


from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
from dataclasses import dataclass, field, replace
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..adapters.github_mai import (
    build_markdown,
    is_technical_stem,
    meaningful_length,
    read_source_text,
)
from ..censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    SPAM_LINKS_CATEGORY,
    check_parts,
    hard_block_subcategory,
)
from ..extract.archive_ingest import code_lang_for_ext, safe_unpack_zip, zip_series_key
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
from .merge import page_count as pdf_page_count
from .merge import photos_to_pdf

logger = get_logger("tg.harvester")


from .harvester_context import (
    _mark_censored_queue,
    _safe,
    _title_hint,
    anonymize_text,
    binding_from_context,
    material_type_from_caption,
)
from .harvester_publish import _ctx_with_defaults, _mime_for, _publish


def _hv():
    from . import harvester as _mod

    return _mod


def _publish_file(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    data: bytes,
    filename: str,
    mime: str,
    source_id: int,
    stats: SyncStats,
    photo_kind: str = "photo",
    page_count: int = 1,
    part: int = 0,
    semester: int | None = None,
    series_key: str | None = None,
    variant_label: str | None = None,
) -> str:
    """Отправляет фото-PDF/скан в библиотеку без текстового слоя (OCR сделает worker).

    Раньше `_publish()` отбрасывал такие файлы как `empty_or_scan` — из-за этого
    фото-конспекты не попадали в библиотеку. Здесь текст не требуется: файл
    сохраняется, а распознавание идёт в `worker` (tesseract, rus+eng).
    """
    pages = max(1, int(page_count or 1))
    sha256 = hashlib.sha256(data).hexdigest()
    md5 = hashlib.md5(data).hexdigest()
    if _hv().repository.find_existing_file(sha256, md5) or _hv().repository.find_queue_by_sha(sha256):
        stats.deduped += 1
        stats.reject("duplicate_photo")
        return "skipped"

    binding = binding_from_context(
        ctx,
        text=f"{context_text}\n{_title_hint(post)}".strip(),
        handle=handle,
        filename=filename,
        topic_title=post.topic_title,
    )
    material_type = str(binding["material_type"] or "other")
    material_type = material_type_from_caption(material_type, post)
    title_candidate = privacy.sanitize_title(_title_hint(post))
    if (
        not title_candidate
        or material_naming.is_generic_title(title_candidate)
        or is_technical_stem(title_candidate)
    ):
        title_candidate = ""
    title_value, description = material_naming.clean_material_fields(
        title=title_candidate,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        material_type=material_type,
        filename=filename,
        course=binding["course"],
        content_text="",
    )
    title_value = photo_marking.mark_title(
        privacy.sanitize_title(title_value),
        pages,
        kind=photo_kind,
        part=part,
    )
    description = photo_marking.ensure_description(
        description, pages, kind=photo_kind, ocr=True
    )

    slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
    slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
    payload_filename = f"{slug or 'Фотоматериал'}.pdf"
    # Пакет C: цензура подписи/имени до отправки в библиотеку.
    censor_verdict = check_parts(post.text, title_value, filename)
    if censor_verdict.action == ACTION_REJECT:
        category = hard_block_subcategory(censor_verdict)
        fragment = censor_verdict.matches[0].fragment if censor_verdict.matches else ""
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск фото @%s/%s (%s: %r)",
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
            filename=filename,
            mime=mime or "application/pdf",
            size=len(data),
        )
        return "skipped"
    public_handle = normalize_handle(handle)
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
        "auto_approve": True,
        "source_kind": "telegram",
        "deterministic": True,
        "material_kind": "scan" if photo_kind == "scan" else "photo",
    }
    # __PHOTO_PUBLISH_TAIL__
    item_id = _hv().repository.insert_queue_item(
        {
            "source_id": int(source_id),
            "item_kind": "material",
            # TG-источник анонимный: ссылок на канал/сообщение в очереди нет.
            "url": "",
            "file_url": "",
            "filename": payload_filename[:300],
            "mime_type": (mime or "application/pdf")[:120],
            "file_size": len(data),
            "file_sha256": sha256,
            "file_md5": md5,
            "file_unique_id": (post.file_unique_id or None) and str(post.file_unique_id)[:128],
            "title": title_value[:300],
            "payload_json": {
                "source": "tg_mai",
                "channel": normalize_handle(handle),
                "tg_chat_id": int(chat_id),
                "tg_message_id": int(post.message_id),
                "tg_grouped_id": post.grouped_id,
                "tg_file_unique_id": str(post.file_unique_id or ""),
                "tg_document_id": int(post.document_id),
                "tg_topic_id": post.topic_id,
                "tg_topic_title": post.topic_title[:160],
                "original_filename": privacy.sanitize_filename(
                    post.document_name or filename
                ),
                "material_type": material_type,
                "material_kind": "scan" if photo_kind == "scan" else "photo",
                "page_count": pages,
                "part": int(part or 0),
                "institute_number": binding["institute_number"],
                "course": binding["course"],
                "subject_id": binding["subject_id"],
                "subject_status": binding["subject_status"],
                "teacher_id": binding["teacher_id"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": "approved",
            "moderation_note": "deterministic anti-noise (tg_mai photo)",
        }
    )
    if item_id is None:
        stats.deduped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1

    institute_number = binding["institute_number"]
    extra_ingest: dict[str, Any] = {}
    if semester is not None:
        extra_ingest["semester"] = semester
    if series_key:
        extra_ingest["series_key"] = series_key
    if variant_label:
        extra_ingest["variant_label"] = variant_label
    result = _hv().ingest_file(
        settings,
        fileobj=io.BytesIO(data),
        filename=payload_filename,
        mime=mime or "application/pdf",
        title=title_value,
        description=description,
        discipline=str(binding["subject_name"] or ""),
        institute=f"Институт №{institute_number}" if institute_number else "",
        course=binding["course"],
        teacher=str(binding["teacher_name"] or ""),
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=(getattr(ctx, "institute_map", {}) or {}).get(
            int(institute_number or 0)
        ),
        subject_id=(
            binding["subject_id"]
            or (getattr(ctx, "subject_map", {}) or {}).get(binding["subject_name"] or "")
        ),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        tags=photo_marking.photo_tags(pages, kind=photo_kind),
        original_sha256=sha256,
        quarantine_raw=True,
        **extra_ingest,
    )
    if result and result.get("material_id"):
        _hv().repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested from telegram (photo)"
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


def publish_zip_archive(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: Any,
    context_text: str,
    data: bytes,
    filename: str,
    source_id: int,
    stats: Any,
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
    semester: int | None = None,
) -> str:
    """Распаковывает `.zip` из TG и публикует файлы с общим `series_key`."""
    res = safe_unpack_zip(data)
    if not res.ok:
        stats.reject(str(res.reason or "bad_archive"))
        logger.info("Пропуск zip %s: %s", filename, res.reason)
        return "skipped"

    s_key = zip_series_key(hashlib.sha256(data).hexdigest())
    outcomes: list[str] = []
    for idx, entry in enumerate(res.entries[:30]):
        base_uid = str(getattr(post, "file_unique_id", "") or "")
        entry_post = replace(
            post,
            document_name=entry.filename,
            file_unique_id=f"{base_uid}:{idx}" if base_uid else "",
        )
        v_label = privacy.sanitize_filename(entry.rel_path)[:120] or entry.filename[:120]
        if entry.is_image:
            try:
                pdf_bytes = photos_to_pdf([entry.data], max_pages=1, title="")
            except Exception:  # noqa: BLE001
                continue
            stem = entry.filename.rsplit(".", 1)[0] or f"photo-{post.message_id}-{idx}"
            out = _publish_file(
                _ctx_with_defaults(ctx, default_institute_id, default_subject_id),
                settings,
                handle=handle,
                chat_id=chat_id,
                post=entry_post,
                context_text=context_text,
                data=pdf_bytes,
                filename=f"{stem}.pdf",
                mime="application/pdf",
                source_id=source_id,
                stats=stats,
                photo_kind="photo",
                page_count=1,
                semester=semester,
                series_key=s_key,
                variant_label=v_label,
            )
            outcomes.append(out)
            continue

        out = _publish(
            ctx,
            settings,
            handle=handle,
            chat_id=chat_id,
            post=entry_post,
            context_text=context_text,
            data=entry.data,
            filename=entry.filename,
            source_id=source_id,
            stats=stats,
            default_institute_id=default_institute_id,
            default_subject_id=default_subject_id,
            semester=semester,
            series_key=s_key,
            variant_label=v_label,
            code_language=code_lang_for_ext(entry.ext) if entry.is_code else None,
        )
        outcomes.append(out)

    if "ingested" in outcomes:
        return "ingested"
    if "pending" in outcomes:
        return "pending"
    if "failed" in outcomes:
        return "failed"
    return "skipped"
