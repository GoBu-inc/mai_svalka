"""Интеграция BinarySanitizer и WebP-превью для карантинных файлов (W5-02)."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import uuid
from typing import Any

from sqlalchemy import text

from .services import binary_sanitizer, extractors
from .services.applicability_service import (
    acquire_material_lock_sync,
    refresh_material_applicability_sync,
)
from .services.outbox import stage_delete_minio_object_sync  # noqa: F401 — test mock compatibility
from .services.worker_doc_convert import (
    DocConversionAttemptsExceeded,
    DocConversionError,
    DocConversionOomOrTimeout,
    convert_legacy_doc_to_pdf,
)
from .worker_locks import finalize_terminal_raw_cleanup

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_helpers import (
    SANITIZE_PENDING_NOTE_PREFIX,
    STUDENT_UPLOADER_KINDS,
    _VISUAL_PREVIEW_EXTS,
    _has_other_file_chunks,
)
from .worker_moderation import (
    _current_moderation,
    is_manually_approved,
)


def _resolve_file_record(material_id: int, storage_key: str | None) -> dict | None:
    """Читает строку `material_files` для `(material_id, storage_key | raw_storage_key)` (W2-02a / 1B)."""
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
                        WHERE material_id = :mid AND (storage_key = :key OR raw_storage_key = :key)
                        ORDER BY CASE WHEN storage_key = :key THEN 0 ELSE 1 END, id ASC
                        LIMIT 1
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


def _resolve_clean_fallback_record(
    material_id: int,
    raw_key: str | None,
    *,
    file_id: int | None = None,
) -> dict | None:
    """Ищет уже очищенную запись `material_files` строго для того же `file_id` (или `raw_key`)."""
    if file_id is None and not raw_key:
        return None
    try:
        with _w()._db_engine().begin() as conn:
            if file_id is not None:
                row = (
                    conn.execute(
                        text(
                            """
                            SELECT id, filename, storage_key, raw_storage_key, legacy_storage_key,
                                   mime_type, original_ext, sanitization_status,
                                   preview_status, preview_pages
                            FROM material_files
                            WHERE material_id = :mid
                              AND id = :fid
                              AND sanitization_status IN ('clean', 'skipped_official')
                              AND storage_key IS NOT NULL
                              AND storage_key NOT LIKE 'quarantine-raw/%'
                            LIMIT 1
                            """
                        ),
                        {"mid": int(material_id), "fid": int(file_id)},
                    )
                    .mappings()
                    .first()
                )
            else:
                row = (
                    conn.execute(
                        text(
                            """
                            SELECT id, filename, storage_key, raw_storage_key, legacy_storage_key,
                                   mime_type, original_ext, sanitization_status,
                                   preview_status, preview_pages
                            FROM material_files
                            WHERE material_id = :mid
                              AND raw_storage_key = :raw_key
                              AND sanitization_status IN ('clean', 'skipped_official')
                              AND storage_key IS NOT NULL
                              AND storage_key NOT LIKE 'quarantine-raw/%'
                            ORDER BY id ASC
                            LIMIT 1
                            """
                        ),
                        {"mid": int(material_id), "raw_key": str(raw_key)},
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


def _build_note_and_meta(
    res: binary_sanitizer.SanitizeResult,
    *,
    san_status: str,
    converted_from_doc: bool = False,
    dup_row: bool = False,
) -> tuple[str | None, dict[str, Any], int]:
    """Готовит `sanitization_note`, `sanitization_meta` и `redactions_count` без ПДн."""
    san_meta = dict(getattr(res, "meta", None) or {})
    if converted_from_doc:
        san_meta["converted_from_doc"] = True
        if san_status != "skipped_official" and san_meta.get("mode") != "doc_to_pdf":
            san_meta.setdefault("sub_mode", san_meta.get("mode"))
            san_meta["mode"] = "doc_to_pdf"
    san_meta.setdefault("mode", san_status)
    red_cnt = max(0, int(getattr(res, "redactions_count", 0) or 0))
    san_meta["redactions_count"] = red_cnt
    san_meta.setdefault("categories", [])
    san_meta.setdefault("residual_pii", list(getattr(res, "residual_pii", None) or []))
    cats = [str(c) for c in (san_meta.get("categories") or []) if c]
    mode_val = str(san_meta.get("mode") or san_status or "unknown")
    tail = f"mode={mode_val};red={red_cnt};cats={','.join(cats[:6]) or 'none'}"
    nontrivial = mode_val not in ("vector_pdf", "image", "ooxml", "code", "skipped_official", "clean", "unknown")
    base_note = "duplicate_clean_hash" if dup_row else str(getattr(res, "note", "") or "").strip()
    if base_note:
        note_val: str | None = f"{base_note};{tail}"[:500] if (red_cnt > 0 or nontrivial) else base_note[:500]
    elif red_cnt > 0 or nontrivial:
        note_val = tail[:500]
    else:
        note_val = None
    return note_val, san_meta, red_cnt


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

    raw_ext_val = str(original_ext or "").strip().lstrip(".").lower()
    if not raw_ext_val and "." in filename:
        raw_ext_val = filename.rsplit(".", 1)[1].strip().lower()
    detected_kind = extractors.detect_kind(filename, mime_type, raw_data)
    if detected_kind == extractors.KIND_DOC:
        raw_ext_val = raw_ext_val or "doc"
    source_ext = re.sub(r"[^a-z0-9]", "", raw_ext_val)[:16] or None
    converted_from_doc = False

    san_input = raw_data
    san_filename = filename
    san_mime = mime_type
    san_ext = original_ext
    if detected_kind == extractors.KIND_DOC:
        try:
            san_input = convert_legacy_doc_to_pdf(raw_data, file_id=file_id)
        except DocConversionOomOrTimeout:
            raise
        except (DocConversionAttemptsExceeded, DocConversionError) as exc:
            logger.warning("Материал %s (file=%s): .doc конвертация не удалась: %s", material_id, file_id, exc)
            _mark_doc_legacy_pending(material_id, file_id, context, source_kind=None, source_ext=source_ext or "doc")
            return False, raw_data, old_raw_key, "doc"
        converted_from_doc = True
        stem = filename.rsplit(".", 1)[0] if "." in filename else (filename or "document")
        san_filename = f"{stem}.pdf"
        san_mime = "application/pdf"
        san_ext = "pdf"

    res = binary_sanitizer.BinarySanitizer.sanitize(
        san_input,
        filename=san_filename,
        mime_type=san_mime,
        original_ext=san_ext,
        title=title,
        anonymous=is_student,
        official_source=official,
        file_id=file_id,
    )
    engine = _w()._db_engine()
    if not res.ok or res.clean_bytes is None:
        if str(res.note or "") == "doc_legacy":
            _mark_doc_legacy_pending(material_id, file_id, context, source_ext=source_ext or "doc")
            return False, raw_data, old_raw_key, "doc"
        safe_status = res.status if res.status in ("failed", "manual_review") else "failed"
        safe_note = str(res.note or "redact_error")[:500]
        res_cats = [str(c) for c in (getattr(res, "residual_pii", None) or []) if c]
        fail_meta = dict(getattr(res, "meta", None) or {})
        fail_meta.setdefault("mode", safe_note)
        fail_meta["redactions_count"] = max(0, int(getattr(res, "redactions_count", 0) or 0))
        fail_meta["residual_pii"] = res_cats
        if converted_from_doc:
            fail_meta["converted_from_doc"] = True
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
                            sanitization_meta = CAST(:san_meta AS jsonb),
                            redactions_count = :red_cnt,
                            source_ext = COALESCE(NULLIF(source_ext, ''), :src_ext),
                            preview_status = 'none',
                            preview_pages = 0
                        WHERE id = :fid
                        """
                    ),
                    {
                        "st": safe_status,
                        "note": safe_note,
                        "san_meta": json.dumps(fail_meta, ensure_ascii=False),
                        "red_cnt": fail_meta["redactions_count"],
                        "src_ext": source_ext,
                        "fid": file_id,
                    },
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
            "Материал %s (file=%s): fail-closed карантин санитайзера %s (%s) residual_pii=%s",
            material_id,
            file_id,
            safe_status,
            safe_note,
            ",".join(res_cats) or "none",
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
            san_note_val, san_meta_val, red_cnt_val = _build_note_and_meta(
                res,
                san_status=san_status,
                converted_from_doc=converted_from_doc,
                dup_row=bool(dup_row),
            )
            conn.execute(
                text(
                    """
                    UPDATE material_files
                    SET storage_key = :clean_key,
                        raw_storage_key = COALESCE(raw_storage_key, :old_raw_key),
                        size = :size,
                        mime_type = :mime,
                        original_ext = :ext,
                        file_hash = :fhash,
                        sanitization_status = :san_st,
                        sanitized_at = now(),
                        sanitization_note = :san_note,
                        sanitization_meta = CAST(:san_meta AS jsonb),
                        redactions_count = :red_cnt,
                        source_ext = COALESCE(NULLIF(source_ext, ''), :src_ext),
                        preview_status = :prev_st,
                        preview_pages = :prev_pages
                    WHERE id = :fid
                    """
                ),
                {
                    "clean_key": clean_key,
                    "old_raw_key": old_raw_key or None,
                    "size": clean_size,
                    "mime": clean_mime,
                    "ext": clean_ext,
                    "fhash": new_hash_val,
                    "san_st": san_status,
                    "san_note": san_note_val,
                    "san_meta": json.dumps(san_meta_val, ensure_ascii=False),
                    "red_cnt": red_cnt_val,
                    "src_ext": source_ext,
                    "prev_st": preview_status,
                    "prev_pages": preview_pages,
                    "fid": file_id,
                },
            )
    except Exception:
        for uk in uploaded_keys:
            _w().storage.remove(uk)
        raise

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


def _mark_doc_legacy_pending(
    material_id: int,
    file_id: int | None,
    context: dict,
    *,
    source_kind: str | None = None,
    source_ext: str | None = "doc",
) -> None:
    """Переводит неконвертируемый `.doc` в `ready` + `pending` с `indexing_notice_code='doc_legacy'`."""
    engine = _w()._db_engine()
    if file_id is not None:
        try:
            doc_meta = json.dumps(
                {"mode": "doc_to_pdf", "redactions_count": 0, "categories": [], "residual_pii": [], "converted_from_doc": True},
                ensure_ascii=False,
            )
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE material_files SET sanitization_status = 'manual_review', "
                        "sanitization_note = 'doc_legacy', "
                        "sanitization_meta = CAST(:san_meta AS jsonb), "
                        "source_ext = COALESCE(NULLIF(source_ext, ''), :src_ext) "
                        "WHERE id = :fid"
                    ),
                    {"fid": int(file_id), "san_meta": doc_meta, "src_ext": source_ext},
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Материал %s: не удалось обновить material_files при doc_legacy: %s", material_id, exc)
    if _current_moderation(context) != "rejected" and not is_manually_approved(context):
        _w()._set_moderation_status(material_id, "pending", extractors.DOC_UNSUPPORTED_NOTE)
    _w().update_status(
        material_id,
        "ready",
        extractors.DOC_UNSUPPORTED_NOTE,
        indexing_notice_code="doc_legacy",
        sync_chunk_count=True,
        source_kind=source_kind,
    )


def _handle_official_doc_conversion(
    material_id: int,
    file_id: int | None,
    file_count: int,
    storage_key: str,
    raw_data: bytes,
    *,
    context: dict,
    computed_source_kind: str,
) -> tuple[bool, bytes, str]:
    """Конвертирует официальный `.doc` (`quarantine_raw=False`) → `clean/{mid}_{fid}.pdf` + превью."""
    try:
        pdf_bytes = convert_legacy_doc_to_pdf(raw_data, file_id=int(file_id or 0))
    except DocConversionOomOrTimeout:
        raise
    except (DocConversionAttemptsExceeded, DocConversionError) as exc:
        logger.warning(
            "Материал %s (file=%s): официальный .doc не сконвертирован (%s)",
            material_id,
            file_id,
            exc,
        )
        if file_count > 1 and _has_other_file_chunks(material_id, file_id):
            _w().update_status(material_id, "ready", None, sync_chunk_count=True)
            return False, raw_data, storage_key
        _mark_doc_legacy_pending(
            material_id, file_id, context, source_kind=computed_source_kind
        )
        finalize_terminal_raw_cleanup(material_id, file_id, reason="doc_legacy_failed")
        return False, raw_data, storage_key

    san_res = binary_sanitizer.BinarySanitizer.sanitize(
        pdf_bytes,
        filename=f"doc_{int(material_id)}.pdf",
        mime_type="application/pdf",
        original_ext="pdf",
        title=str(context.get("title") or ""),
        anonymous=False,
        official_source=True,
        file_id=int(file_id or 0),
    )
    effective_pdf = (
        san_res.clean_bytes
        if (san_res.ok and san_res.clean_bytes is not None)
        else pdf_bytes
    )

    fid_part = int(file_id) if file_id is not None else 0
    clean_key = f"clean/{uuid.uuid4().hex}/{int(material_id)}_{fid_part}.pdf"
    uploaded_keys: list[str] = []
    _w().storage.upload(clean_key, effective_pdf, "application/pdf")
    uploaded_keys.append(clean_key)

    preview_pages = 0
    preview_status = "unsupported"
    if file_id is not None:
        try:
            previews = binary_sanitizer.generate_webp_previews(
                effective_pdf, "pdf", max_pages=binary_sanitizer.PREVIEW_MAX_PAGES
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Материал %s: ошибка WebP-превью для .doc->pdf: %s", material_id, exc)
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
                    logger.warning("Материал %s: не удалось залить WebP-превью: %s", material_id, exc)
                    preview_status = "failed"
                    preview_pages = 0
            else:
                preview_status = "failed"

    if file_id is not None:
        clean_hash = hashlib.sha256(effective_pdf).hexdigest()
        engine = _w()._db_engine()
        try:
            with engine.begin() as conn:
                dup_row = conn.execute(
                    text("SELECT id FROM material_files WHERE file_hash = :h AND id <> :fid LIMIT 1"),
                    {"h": clean_hash, "fid": int(file_id)},
                ).fetchone()
                new_hash_val = None if dup_row else clean_hash
                old_key_val = storage_key if (storage_key and storage_key != clean_key) else None
                doc_meta = dict(getattr(san_res, "meta", None) or {})
                doc_meta.update({"mode": "skipped_official", "sub_mode": "doc_to_pdf", "converted_from_doc": True, "redactions_count": 0})
                conn.execute(
                    text(
                        """
                        UPDATE material_files
                        SET storage_key = :clean_key,
                            raw_storage_key = COALESCE(raw_storage_key, :old_key),
                            size = :size,
                            mime_type = 'application/pdf',
                            original_ext = 'pdf',
                            file_hash = :fhash,
                            sanitization_status = 'skipped_official',
                            sanitized_at = now(),
                            sanitization_meta = CAST(:san_meta AS jsonb),
                            redactions_count = 0,
                            source_ext = COALESCE(NULLIF(source_ext, ''), 'doc'),
                            preview_status = :prev_st,
                            preview_pages = :prev_pages
                        WHERE id = :fid
                        """
                    ),
                    {
                        "clean_key": clean_key,
                        "old_key": old_key_val,
                        "size": len(effective_pdf),
                        "fhash": new_hash_val,
                        "san_meta": json.dumps(doc_meta, ensure_ascii=False),
                        "prev_st": preview_status,
                        "prev_pages": preview_pages,
                        "fid": int(file_id),
                    },
                )
        except Exception:
            for uk in uploaded_keys:
                _w().storage.remove(uk)
            raise

    logger.info(
        "Материал %s (file=%s): официальный .doc сконвертирован %s → %s (preview=%s/%s)",
        material_id,
        file_id,
        storage_key,
        clean_key,
        preview_status,
        preview_pages,
    )
    return True, effective_pdf, clean_key
