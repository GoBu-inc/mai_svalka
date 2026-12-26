"""Интеграция BinarySanitizer и WebP-превью для карантинных файлов (W5-02)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
import urllib3.exceptions
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from minio.error import S3Error
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from . import storage
from .config import settings
from .llm_client import LLMUnavailable
from .ml_embed import get_embeddings
from .rag_prompts import extract_metadata_sync
from .redis_client import get_sync_redis
from .services import binary_sanitizer
from .services import extractors
from .services import image_ocr
from .services import material_naming
from .services import material_types
from .services import vision
from .services.materials_service import normalize_course
from .services.metadata_policy import metadata_provider, should_skip_metadata_llm
from .services.ai_cache import bump_ai_cache_epoch_sync
from .services.applicability_service import (
    acquire_material_lock_sync,
    refresh_material_applicability_sync,
)
from .services.outbox import collect_file_minio_keys, stage_delete_minio_object_sync
from .services.privacy import (
    clean_placeholder,
    is_anonymous_material,
    is_personal_journal,
    mask_contacts,
    residual_pii,
    sanitize_student_pii,
    sanitize_text,
    sanitize_title,
)
from .services.censorship import censor_mask
from .services.public_sanitize import sanitize_vision_summary
from .services.teacher_verify import parse_author, same_person
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_helpers import (
    SANITIZE_PENDING_NOTE_PREFIX,
    STUDENT_UPLOADER_KINDS,
    _VISUAL_PREVIEW_EXTS,
    _material_tags,
    _resolve_file_info,
    _strip_context_header,
)
from .worker_moderation import (
    _current_moderation,
    _is_locked_quarantine,
    _quarantine_pii,
    _set_moderation_status,
    is_manually_approved,
    is_student_source,
)


def _resolve_file_record(material_id: int, storage_key: str | None) -> dict | None:
    """Читает строку `material_files` для `(material_id, storage_key)` (W2-02a)."""
    if not storage_key:
        return None
    try:
        with _w()._db_engine().begin() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT id, filename, storage_key, raw_storage_key, legacy_storage_key,
                               mime_type, original_ext, sanitization_status,
                               preview_status, preview_pages
                        FROM material_files
                        WHERE material_id = :mid AND storage_key = :key
                        ORDER BY id LIMIT 1
                        """
                    ),
                    {"mid": int(material_id), "key": str(storage_key)},
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001 — безопасно для старых mock-движков в тестах
        logger.debug("Материал %s: не удалось прочитать material_file для %s: %s", material_id, storage_key, exc)
        return None


def _resolve_clean_fallback_record(material_id: int, raw_key: str | None) -> dict | None:
    """Ищет уже очищенную запись `material_files` при повторном запуске после удаления `quarantine-raw/`."""
    try:
        with _w()._db_engine().begin() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT id, filename, storage_key, raw_storage_key, legacy_storage_key,
                               mime_type, original_ext, sanitization_status,
                               preview_status, preview_pages
                        FROM material_files
                        WHERE material_id = :mid
                          AND sanitization_status IN ('clean', 'skipped_official')
                          AND storage_key IS NOT NULL
                          AND storage_key NOT LIKE 'quarantine-raw/%'
                        ORDER BY CASE WHEN raw_storage_key = :raw_key THEN 0 ELSE 1 END, id ASC
                        LIMIT 1
                        """
                    ),
                    {"mid": int(material_id), "raw_key": str(raw_key or "")},
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        logger.debug("Материал %s: ошибка поиска clean fallback: %s", material_id, exc)
        return None


def _is_sanitizer_pending_note(context: dict | None) -> bool:
    note = str((context or {}).get("moderation_note") or "").strip()
    return note.startswith(SANITIZE_PENDING_NOTE_PREFIX)


def _upload_clean_and_previews(
    material_id: int,
    file_id: int,
    res: binary_sanitizer.SanitizeResult,
) -> tuple[str, str, int, list[str]]:
    """Заливает очищенный файл в `clean/` и WebP-превью в `preview/{fid}/pN.webp`."""
    assert res.clean_bytes is not None
    clean_ext = str(res.ext or "bin").lstrip(".") or "bin"
    clean_key = f"clean/{uuid.uuid4().hex}/material_{int(material_id)}_{int(file_id)}.{clean_ext}"
    uploaded_keys: list[str] = []
    _w().storage.upload(clean_key, res.clean_bytes, res.mime_type or "application/octet-stream")
    uploaded_keys.append(clean_key)

    preview_pages = 0
    preview_status = "unsupported"
    if clean_ext.lower() in _VISUAL_PREVIEW_EXTS:
        try:
            previews = binary_sanitizer.generate_webp_previews(
                res.clean_bytes, clean_ext, max_pages=binary_sanitizer.PREVIEW_MAX_PAGES
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Материал %s: ошибка генерации WebP-превью: %s", material_id, exc)
            previews = []
            preview_status = "failed"
        else:
            if previews:
                try:
                    for idx, webp_bytes in enumerate(previews, start=1):
                        p_key = f"preview/{int(file_id)}/p{idx}.webp"
                        _w().storage.upload(p_key, webp_bytes, "image/webp")
                        uploaded_keys.append(p_key)
                    preview_pages = len(previews)
                    preview_status = "ready"
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Материал %s: не удалось залить WebP-превью в MinIO: %s", material_id, exc)
                    preview_status = "failed"
                    preview_pages = 0
            else:
                preview_status = "failed"
    return clean_key, preview_status, preview_pages, uploaded_keys


def _sanitize_quarantined_file(
    material_id: int,
    file_rec: dict,
    raw_data: bytes,
    *,
    anonymous: bool,
    context: dict,
) -> tuple[bool, bytes, str, str]:
    """Прогоняет `quarantine-raw/` файл через `BinarySanitizer` → `clean/` + превью.

    Возвращает `(ok, effective_bytes, effective_storage_key, effective_ext)`.
    При `ok=False` файл НЕ попадает в `clean/`, чанки НЕ индексируются, а материал
    остаётся в карантине `pending` (fail-closed, без воскрешения `rejected`).
    """
    file_id = int(file_rec["id"])
    old_raw_key = str(file_rec.get("raw_storage_key") or file_rec.get("storage_key") or "")
    if (
        str(file_rec.get("sanitization_status") or "").strip().lower()
        in ("clean", "skipped_official")
        and not str(file_rec.get("storage_key") or "").startswith("quarantine-raw/")
    ):
        return (
            True,
            raw_data,
            str(file_rec["storage_key"]),
            str(file_rec.get("original_ext") or ""),
        )
    filename = str(file_rec.get("filename") or "")
    mime_type = str(file_rec.get("mime_type") or "")
    original_ext = file_rec.get("original_ext")
    title = str(context.get("title") or "")
    uploader_kind = str(context.get("uploader_kind") or "").strip().lower()
    is_student = anonymous or uploader_kind in STUDENT_UPLOADER_KINDS
    official = not is_student

    res = binary_sanitizer.BinarySanitizer.sanitize(
        raw_data,
        filename=filename,
        mime_type=mime_type,
        original_ext=original_ext,
        title=title,
        anonymous=is_student,
        official_source=official,
    )
    engine = _w()._db_engine()
    if not res.ok or res.clean_bytes is None:
        safe_status = res.status if res.status in ("failed", "manual_review") else "failed"
        safe_note = str(res.note or "redact_error")[:500]
        q_note = f"Карантин санитайзера: {safe_status} ({safe_note})"[:500]
        try:
            with engine.begin() as conn:
                acquire_material_lock_sync(conn, material_id)
                conn.execute(
                    text(
                        """
                        UPDATE material_files
                        SET sanitization_status = :st,
                            sanitization_note = :note,
                            preview_status = 'none',
                            preview_pages = 0
                        WHERE id = :fid
                        """
                    ),
                    {"st": safe_status, "note": safe_note, "fid": file_id},
                )
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :mid AND file_id = :fid"),
                    {"mid": int(material_id), "fid": file_id},
                )
                conn.execute(
                    text(
                        "UPDATE materials SET chunk_count = "
                        "(SELECT count(*) FROM document_chunks WHERE material_id = :mid) "
                        "WHERE id = :mid"
                    ),
                    {"mid": int(material_id)},
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("Материал %s: ошибка сохранения отказа санитайзера: %s", material_id, exc)
        if _current_moderation(context) != "rejected" and not is_manually_approved(context):
            _w()._set_moderation_status(material_id, "pending", q_note)
        try:
            with engine.begin() as conn:
                refresh_material_applicability_sync(conn, material_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Материал %s: не удалось синхронизировать applicability после отказа санитайзера: %s", material_id, exc)
        _w().update_status(material_id, "ready", None)
        logger.warning(
            "Материал %s (file=%s): fail-closed карантин санитайзера %s (%s)",
            material_id,
            file_id,
            safe_status,
            safe_note,
        )
        return False, raw_data, old_raw_key, str(res.ext or "")

    clean_key, preview_status, preview_pages, uploaded_keys = _upload_clean_and_previews(
        material_id, file_id, res
    )
    clean_hash = hashlib.sha256(res.clean_bytes).hexdigest()
    clean_size = len(res.clean_bytes)
    clean_mime = res.mime_type or mime_type or "application/octet-stream"
    clean_ext = str(res.ext or original_ext or "bin").lstrip(".")[:16]
    san_status = res.status if res.status in ("clean", "skipped_official") else "clean"

    try:
        with engine.begin() as conn:
            # Защита от UniqueViolation на material_files.file_hash после очистки
            dup_row = conn.execute(
                text(
                    "SELECT id FROM material_files WHERE file_hash = :h AND id <> :fid LIMIT 1"
                ),
                {"h": clean_hash, "fid": file_id},
            ).fetchone()
            new_hash_val = None if dup_row else clean_hash
            conn.execute(
                text(
                    """
                    UPDATE material_files
                    SET storage_key = :clean_key,
                        raw_storage_key = NULL,
                        size = :size,
                        mime_type = :mime,
                        original_ext = :ext,
                        file_hash = :fhash,
                        sanitization_status = :san_st,
                        sanitized_at = now(),
                        sanitization_note = :san_note,
                        preview_status = :prev_st,
                        preview_pages = :prev_pages
                    WHERE id = :fid
                    """
                ),
                {
                    "clean_key": clean_key,
                    "size": clean_size,
                    "mime": clean_mime,
                    "ext": clean_ext,
                    "fhash": new_hash_val,
                    "san_st": san_status,
                    "san_note": ("duplicate_clean_hash" if dup_row else (res.note[:500] or None)),
                    "prev_st": preview_status,
                    "prev_pages": preview_pages,
                    "fid": file_id,
                },
            )
            if old_raw_key and old_raw_key != clean_key:
                stage_delete_minio_object_sync(
                    conn,
                    storage_key=old_raw_key,
                    material_id=int(material_id),
                    reason="sanitized_cleanup",
                )
    except Exception:
        for uk in uploaded_keys:
            _w().storage.remove(uk)
        raise

    if old_raw_key and old_raw_key != clean_key:
        _w().drain_outbox_sync_best_effort(limit=20, engine=engine)
    logger.info(
        "Материал %s (file=%s): %s → %s (%s, redactions=%s, preview=%s/%s)",
        material_id,
        file_id,
        old_raw_key,
        clean_key,
        san_status,
        res.redactions_count,
        preview_status,
        preview_pages,
    )
    return True, res.clean_bytes, clean_key, clean_ext
