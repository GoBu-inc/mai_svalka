"""Атомарный fail-safe апгрейд `.md`-материалов в оригинальные форматы и откат (W2-02b).

Модуль намеренно не импортирует `torch`, `sentence_transformers` или `app.worker`
на уровне модуля — безопасен для лёгкого CI и вызова из FastAPI (`asyncio.to_thread`).
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .. import storage
from ..config import settings
from . import binary_sanitizer, downloads, extractors
from .ai_cache import bump_ai_cache_epoch_sync
from .outbox import stage_delete_minio_object_sync, stage_index_material_sync
from .privacy import is_anonymous_material, mask_contacts, residual_pii, sanitize_text
from .tsvector import search_tsv_source
from ..worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)

SUPPORTED_UPGRADE_EXTS = frozenset({"pdf", "docx", "pptx", "xlsx", "ipynb", "tex", "txt", "md"})
LEGACY_UNRECOVERABLE_EXTS = frozenset(
    {"doc", "ppt", "xls", "rar", "7z", "djvu", "zip", "tar", "gz", "tgz", "bz2", "xz", "docm", "xlsm", "pptm"}
)
VISUAL_PREVIEW_EXTS = frozenset({"pdf", "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"})

MIN_OLD_TEXT_FOR_DEGRADATION_CHECK = 200
#: Совпадает с `worker.MIN_TEXT_CHARS` (100): гарантирует отсутствие OCR и Vision на апгрейдах.
MIN_NEW_PDF_TEXT_CHARS = 100
MIN_NEW_OTHER_TEXT_CHARS = 50

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FALSE_FORMAT_EXACT_RE = re.compile(r"\s*\((?:PDF|MD|TXT)\)\s*", re.IGNORECASE)
_FALSE_FORMAT_LEAD_RE = re.compile(r"\(\s*(?:PDF|MD|TXT)\s*[,;]\s*", re.IGNORECASE)
_FALSE_FORMAT_TRAIL_RE = re.compile(r"\s*[,;]\s*(?:PDF|MD|TXT)\s*\)", re.IGNORECASE)
_FALSE_FORMAT_DETECT_RE = re.compile(r"\((?:PDF|MD|TXT)(?:[, )]|$)", re.IGNORECASE)
_NON_ALNUM_EXT_RE = re.compile(r"[^a-z0-9]")

_SYNC_ENGINE: Engine | None = None


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _get_engine(engine: Engine | None = None) -> Engine:
    global _SYNC_ENGINE
    if engine is not None:
        return engine
    if _SYNC_ENGINE is None:
        _SYNC_ENGINE = create_engine(
            _sync_db_url(),
            future=True,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={"options": "-c statement_timeout=30000"},
        )
    return _SYNC_ENGINE


@dataclass(slots=True)
class UpgradeResult:
    status: str
    material_id: int
    file_id: int | None = None
    ext: str = ""
    preview_status: str = "none"
    preview_pages: int = 0
    duplicate_of: int | None = None
    note: str = ""
    old_title: str = ""
    new_title: str = ""
    legacy_storage_key: str | None = None
    clean_storage_key: str | None = None
    size_before: int = 0
    size_after: int = 0
    reindexed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "material_id": self.material_id,
            "file_id": self.file_id,
            "ext": self.ext,
            "preview_status": self.preview_status,
            "preview_pages": self.preview_pages,
            "duplicate_of": self.duplicate_of,
            "note": self.note,
            "old_title": self.old_title,
            "new_title": self.new_title,
            "legacy_storage_key": self.legacy_storage_key,
            "clean_storage_key": self.clean_storage_key,
            "size_before": self.size_before,
            "size_after": self.size_after,
            "reindexed": self.reindexed,
        }


def has_false_format_suffix(title: str | None) -> bool:
    return bool(_FALSE_FORMAT_DETECT_RE.search(str(title or "")))


def strip_false_format_suffix(title: str | None) -> str:
    """Аккуратно удаляет ложные форматные пометки `(PDF)`, `(MD)`, `(TXT)` из `materials.title`."""
    original = str(title or "").strip()
    if not original:
        return original
    if not has_false_format_suffix(original):
        return original
    cleaned = _FALSE_FORMAT_EXACT_RE.sub(" ", original)
    cleaned = _FALSE_FORMAT_LEAD_RE.sub("(", cleaned)
    cleaned = _FALSE_FORMAT_TRAIL_RE.sub(")", cleaned)
    cleaned = re.sub(r"\(\s*\)", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;:])", r"\1", cleaned)
    cleaned = cleaned.strip(" -–—,.;:")
    return cleaned or original


def _normalize_ext(original_ext: str | None, original_filename: str | None) -> str:
    raw = str(original_ext or "").strip().lower().lstrip(".")
    if not raw and original_filename and "." in str(original_filename):
        raw = str(original_filename).rsplit(".", 1)[-1].strip().lower()
    raw = _NON_ALNUM_EXT_RE.sub("", raw)[:16]
    if raw == "jpeg":
        return "jpg"
    if raw == "markdown":
        return "md"
    return raw


def compute_safe_filename(
    material_dict: dict[str, Any],
    file_dict: dict[str, Any],
    clean_ext: str,
    mime_type: str,
    *,
    anonymous: bool,
) -> str:
    """Формирует безопасное имя файла для `material_files.filename`."""
    mat_proxy = dict(material_dict)
    mat_proxy["title"] = strip_false_format_suffix(mat_proxy.get("title") or "")
    tags = list(mat_proxy.get("tags") or [])
    if anonymous and "anonymous-source" not in tags:
        tags.append("anonymous-source")
    mat_proxy["tags"] = tags
    file_proxy = {
        "id": file_dict.get("id"),
        "filename": "" if anonymous else (file_dict.get("filename") or ""),
        "original_ext": clean_ext,
        "mime_type": mime_type,
    }
    name, _resolved_ext = downloads.build_public_download_filename(mat_proxy, file_proxy)
    return str(name or f"material_{material_dict.get('id', 0)}.{clean_ext}")[:280]


def _read_minio_bytes(storage_key: str) -> bytes:
    response = storage.client().get_object(settings.minio_bucket, storage_key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def _check_extracted_text(
    *,
    clean_bytes: bytes,
    clean_ext: str,
    mime_type: str,
    old_text_len: int,
    is_anonymous: bool,
) -> tuple[str | None, str, int]:
    """Проверяет извлекаемость текста и отсутствие остаточных ПДн как в `worker._index_text`."""
    kind = extractors.detect_kind(f"doc.{clean_ext}", mime_type, clean_bytes)
    try:
        raw_text, _note = extractors.extract_text(kind, clean_bytes)
    except Exception as exc:  # noqa: BLE001
        return "no_text_layer_skipped", f"extract_error:{type(exc).__name__}", 0

    cleaned = extractors.clean_extracted_text(raw_text)
    cleaned_len = len(cleaned.strip())
    min_chars = MIN_NEW_PDF_TEXT_CHARS if clean_ext == "pdf" else MIN_NEW_OTHER_TEXT_CHARS
    if old_text_len >= MIN_OLD_TEXT_FOR_DEGRADATION_CHECK and cleaned_len < min_chars:
        return "no_text_layer_skipped", f"old={old_text_len},new={cleaned_len}", cleaned_len

    if cleaned_len == 0:
        return "no_text_layer_skipped", f"old={old_text_len},new=0", 0

    if is_anonymous:
        masked = mask_contacts(cleaned)
        sanitized = sanitize_text(masked)
        residual = residual_pii(sanitized)
        if residual:
            sanitized = sanitize_text(sanitized, strict=True)
            residual = residual_pii(sanitized)
        if residual:
            return "extracted_text_residual_pii", ",".join(residual[:10]), cleaned_len
    return None, f"text_len={cleaned_len}", cleaned_len


def _upload_clean_and_previews(
    material_id: int,
    file_id: int,
    clean_bytes: bytes,
    clean_ext: str,
    mime_type: str,
) -> tuple[str, str, int, list[str]]:
    clean_key = f"clean/{uuid.uuid4().hex}/material_{int(material_id)}_{int(file_id)}.{clean_ext}"
    uploaded: list[str] = []
    storage.upload(clean_key, clean_bytes, mime_type or "application/octet-stream")
    uploaded.append(clean_key)

    preview_status = "unsupported"
    preview_pages = 0
    if clean_ext.lower() in VISUAL_PREVIEW_EXTS:
        try:
            previews = binary_sanitizer.generate_webp_previews(
                clean_bytes, clean_ext, max_pages=binary_sanitizer.PREVIEW_MAX_PAGES
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("upgrade материал %s: ошибка генерации WebP-превью: %s", material_id, exc)
            previews = []
            preview_status = "failed"
        else:
            if previews:
                try:
                    for idx, webp_bytes in enumerate(previews, start=1):
                        p_key = f"preview/{int(file_id)}/p{idx}.webp"
                        storage.upload(p_key, webp_bytes, "image/webp")
                        uploaded.append(p_key)
                    preview_pages = len(previews)
                    preview_status = "ready"
                except Exception as exc:  # noqa: BLE001
                    logger.warning("upgrade материал %s: ошибка загрузки WebP-превью: %s", material_id, exc)
                    preview_status = "failed"
                    preview_pages = 0
            else:
                preview_status = "failed"
    return clean_key, preview_status, preview_pages, uploaded


def _cleanup_uploaded_keys(keys: list[str]) -> None:
    for key in keys:
        try:
            storage.remove(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("upgrade compensate remove(%r) failed: %s", key, exc)


def _fetch_target(
    db_engine: Engine, material_id: int, file_id: int | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    with db_engine.connect() as conn:
        mat = (
            conn.execute(
                text(
                    """
                    SELECT id, title, description, discipline, teacher, type, tags,
                           uploader_kind, moderation_status, content_text
                    FROM materials
                    WHERE id = :mid
                    """
                ),
                {"mid": int(material_id)},
            )
            .mappings()
            .first()
        )
        if mat is None:
            return None, None
        if file_id is not None:
            f_row = (
                conn.execute(
                    text(
                        """
                        SELECT id, material_id, filename, storage_key, raw_storage_key,
                               legacy_storage_key, size, mime_type, file_hash,
                               original_sha256, original_ext, sanitization_status,
                               preview_status, preview_pages
                        FROM material_files
                        WHERE id = :fid AND material_id = :mid
                        """
                    ),
                    {"fid": int(file_id), "mid": int(material_id)},
                )
                .mappings()
                .first()
            )
        else:
            f_row = (
                conn.execute(
                    text(
                        """
                        SELECT id, material_id, filename, storage_key, raw_storage_key,
                               legacy_storage_key, size, mime_type, file_hash,
                               original_sha256, original_ext, sanitization_status,
                               preview_status, preview_pages
                        FROM material_files
                        WHERE material_id = :mid
                        ORDER BY
                            CASE WHEN mime_type = 'text/markdown' OR lower(filename) LIKE '%.md' THEN 0 ELSE 1 END,
                            id ASC
                        LIMIT 1
                        """
                    ),
                    {"mid": int(material_id)},
                )
                .mappings()
                .first()
            )
        return dict(mat), (dict(f_row) if f_row is not None else None)


def _is_already_upgraded(file_row: dict[str, Any]) -> bool:
    mime = str(file_row.get("mime_type") or "").lower()
    fname = str(file_row.get("filename") or "").lower()
    san = str(file_row.get("sanitization_status") or "").lower()
    is_md = mime == "text/markdown" or fname.endswith(".md")
    return (not is_md) and san in ("clean", "skipped_official") and bool(file_row.get("legacy_storage_key"))


def upgrade_material_file(
    material_id: int,
    raw_bytes: bytes,
    original_filename: str,
    original_ext: str | None = None,
    *,
    expected_sha256: str | None = None,
    owner_login: str | None = None,
    repo_name: str | None = None,
    enqueue_reindex: bool = True,
    smart_reindex: bool = False,
    file_id: int | None = None,
    force_anonymous: bool = False,
    engine: Engine | None = None,
) -> UpgradeResult:
    """Fail-safe апгрейд существующего `.md`-файла материала в очищенный оригинал."""
    db_engine = _get_engine(engine)
    mat, file_row = _fetch_target(db_engine, material_id, file_id)
    if mat is None or file_row is None:
        return UpgradeResult(
            status="not_found",
            material_id=int(material_id),
            note="material_or_file_not_found",
        )

    fid = int(file_row["id"])
    old_title = str(mat.get("title") or "")
    old_size = int(file_row.get("size") or 0)
    old_storage_key = str(file_row.get("storage_key") or "")

    # 1. Идемпотентность: если уже апгрейднут в не-.md clean-файл с legacy-бэкапом
    if _is_already_upgraded(file_row):
        return UpgradeResult(
            status="already_upgraded",
            material_id=int(material_id),
            file_id=fid,
            ext=str(file_row.get("original_ext") or ""),
            preview_status=str(file_row.get("preview_status") or "none"),
            preview_pages=int(file_row.get("preview_pages") or 0),
            old_title=old_title,
            new_title=old_title,
            legacy_storage_key=file_row.get("legacy_storage_key"),
            clean_storage_key=old_storage_key,
            size_before=old_size,
            size_after=old_size,
        )

    # 2. Проверка SHA-256 исходника (если известен)
    actual_raw_sha = hashlib.sha256(raw_bytes or b"").hexdigest()
    if expected_sha256:
        exp = str(expected_sha256).strip().lower()
        if exp and actual_raw_sha != exp:
            return UpgradeResult(
                status="sha_mismatch",
                material_id=int(material_id),
                file_id=fid,
                note=f"expected={exp[:12]},actual={actual_raw_sha[:12]}",
                old_title=old_title,
                new_title=old_title,
                size_before=old_size,
            )

    # 3. Проверка поддерживаемого формата
    req_ext = _normalize_ext(original_ext, original_filename)
    if (
        not raw_bytes
        or raw_bytes.startswith(_OLE_MAGIC)
        or req_ext in LEGACY_UNRECOVERABLE_EXTS
        or req_ext not in SUPPORTED_UPGRADE_EXTS
    ):
        return UpgradeResult(
            status="unrecoverable_legacy",
            material_id=int(material_id),
            file_id=fid,
            ext=req_ext,
            note=f"ext={req_ext or 'unknown'}",
            old_title=old_title,
            new_title=old_title,
            size_before=old_size,
        )

    # 4. Определение анонимности и прогон BinarySanitizer (ВНЕ транзакции БД)
    tags = list(mat.get("tags") or [])
    uploader_kind = str(mat.get("uploader_kind") or "").strip().lower()
    is_anonymous = bool(
        force_anonymous
        or is_anonymous_material(tags)
        or (owner_login and str(owner_login).strip())
        or uploader_kind in ("web", "bot")
    )
    cleaned_title = strip_false_format_suffix(old_title)

    res = binary_sanitizer.BinarySanitizer.sanitize(
        raw_bytes,
        filename=original_filename or f"doc.{req_ext}",
        original_ext=req_ext,
        title=cleaned_title,
        anonymous=is_anonymous,
        official_source=not is_anonymous,
        owner_login=str(owner_login or ""),
        repo_name=str(repo_name or ""),
    )
    if not res.ok or res.clean_bytes is None:
        return UpgradeResult(
            status=f"sanitizer_{res.status or 'failed'}",
            material_id=int(material_id),
            file_id=fid,
            ext=str(res.ext or req_ext),
            note=str(res.note or "sanitize_failed")[:240],
            old_title=old_title,
            new_title=old_title,
            size_before=old_size,
        )

    clean_bytes = res.clean_bytes
    clean_ext = _normalize_ext(res.ext, f"doc.{req_ext}") or req_ext
    clean_mime = str(res.mime_type or "application/octet-stream")
    san_status = res.status if res.status in ("clean", "skipped_official") else "clean"

    # 5. Проверка извлекаемости текста (защита от деградации RAG и вызова Vision!)
    old_text_len = len(str(mat.get("content_text") or "").strip())
    if old_text_len == 0 and old_storage_key:
        try:
            old_raw = _read_minio_bytes(old_storage_key)
            old_text_len = len(extractors.extract_plain_text(old_raw).strip())
        except Exception:  # noqa: BLE001
            old_text_len = 0

    text_err, text_note, new_text_len = _check_extracted_text(
        clean_bytes=clean_bytes,
        clean_ext=clean_ext,
        mime_type=clean_mime,
        old_text_len=old_text_len,
        is_anonymous=is_anonymous,
    )
    if text_err is not None:
        return UpgradeResult(
            status=text_err,
            material_id=int(material_id),
            file_id=fid,
            ext=clean_ext,
            note=text_note,
            old_title=old_title,
            new_title=old_title,
            size_before=old_size,
        )

    # 6. Проверка дубля по UNIQUE(material_files.file_hash) и original_sha256 ДО заливки в MinIO
    clean_sha256 = hashlib.sha256(clean_bytes).hexdigest()
    with db_engine.connect() as conn:
        dup = (
            conn.execute(
                text(
                    "SELECT id, material_id FROM material_files "
                    "WHERE (file_hash = :h OR original_sha256 = :raw_h) "
                    "AND id <> :fid LIMIT 1"
                ),
                {"h": clean_sha256, "raw_h": actual_raw_sha, "fid": fid},
            )
            .mappings()
            .first()
        )
    if dup is not None:
        return UpgradeResult(
            status="duplicate_clean_hash",
            material_id=int(material_id),
            file_id=fid,
            ext=clean_ext,
            duplicate_of=int(dup["material_id"]),
            note=f"duplicate_file_id={dup['id']}",
            old_title=old_title,
            new_title=old_title,
            size_before=old_size,
        )

    # 7. Заливка в MinIO (clean/ + preview/{fid}/p1..3.webp) ВНЕ транзакции БД
    clean_key, preview_status, preview_pages, uploaded_keys = _upload_clean_and_previews(
        int(material_id), fid, clean_bytes, clean_ext, clean_mime
    )
    safe_filename = compute_safe_filename(
        mat, file_row, clean_ext, clean_mime, anonymous=is_anonymous
    )
    new_title = cleaned_title

    # 8. Короткая атомарная транзакция БД с SELECT ... FOR UPDATE и компенсирующей очисткой
    try:
        with db_engine.begin() as conn:
            locked = (
                conn.execute(
                    text(
                        "SELECT id, storage_key, legacy_storage_key "
                        "FROM material_files WHERE id = :fid FOR UPDATE"
                    ),
                    {"fid": fid},
                )
                .mappings()
                .first()
            )
            if locked is None:
                raise LookupError(f"material_file {fid} vanished")
            dup_locked = (
                conn.execute(
                    text(
                        "SELECT id, material_id FROM material_files "
                        "WHERE (file_hash = :h OR original_sha256 = :raw_h) "
                        "AND id <> :fid LIMIT 1"
                    ),
                    {"h": clean_sha256, "raw_h": actual_raw_sha, "fid": fid},
                )
                .mappings()
                .first()
            )
            if dup_locked is not None:
                _cleanup_uploaded_keys(uploaded_keys)
                return UpgradeResult(
                    status="duplicate_clean_hash",
                    material_id=int(material_id),
                    file_id=fid,
                    ext=clean_ext,
                    duplicate_of=int(dup_locked["material_id"]),
                    note=f"duplicate_file_id={dup_locked['id']}",
                    old_title=old_title,
                    new_title=old_title,
                    size_before=old_size,
                )

            saved_legacy_key = str(locked["legacy_storage_key"] or locked["storage_key"] or "")
            conn.execute(
                text(
                    """
                    UPDATE material_files
                    SET legacy_storage_key = COALESCE(legacy_storage_key, storage_key),
                        storage_key = :clean_key,
                        raw_storage_key = NULL,
                        filename = :safe_fn,
                        size = :size,
                        mime_type = :mime,
                        file_hash = :clean_sha,
                        original_sha256 = :raw_sha,
                        original_ext = :ext,
                        sanitization_status = :san_st,
                        sanitized_at = now(),
                        sanitization_note = NULL,
                        preview_status = :prev_st,
                        preview_pages = :prev_pages
                    WHERE id = :fid
                    """
                ),
                {
                    "clean_key": clean_key,
                    "safe_fn": safe_filename,
                    "size": len(clean_bytes),
                    "mime": clean_mime,
                    "clean_sha": clean_sha256,
                    "raw_sha": actual_raw_sha,
                    "ext": clean_ext,
                    "san_st": san_status,
                    "prev_st": preview_status,
                    "prev_pages": preview_pages,
                    "fid": fid,
                },
            )

            if new_title != old_title:
                tsv_text = search_tsv_source(
                    new_title,
                    mat.get("description") or "",
                    mat.get("discipline") or "",
                    mat.get("teacher") or "",
                    mat.get("content_text") or "",
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET title = :title,
                            search_tsv = to_tsvector('russian', :tsv_text),
                            updated_at = now()
                        WHERE id = :mid
                        """
                    ),
                    {"title": new_title[:200], "tsv_text": tsv_text, "mid": int(material_id)},
                )

            did_enqueue_reindex = False
            if enqueue_reindex:
                need_reindex = True
                if smart_reindex:
                    idx_row = conn.execute(
                        text(
                            """
                            SELECT
                                (m.search_tsv IS NOT NULL) AS has_tsv,
                                EXISTS (
                                    SELECT 1 FROM document_chunks dc
                                    WHERE dc.material_id = :mid
                                      AND dc.file_id = :fid
                                      AND dc.embedding IS NOT NULL
                                ) AS has_embed
                            FROM materials m
                            WHERE m.id = :mid
                            """
                        ),
                        {"mid": int(material_id), "fid": fid},
                    ).mappings().first()
                    has_existing = bool(idx_row and idx_row["has_tsv"] and idx_row["has_embed"])
                    richer_text = new_text_len > max(old_text_len * 2, old_text_len + 2000)
                    if has_existing and not richer_text:
                        need_reindex = False
                if need_reindex:
                    stage_index_material_sync(
                        conn,
                        material_id=int(material_id),
                        storage_key=clean_key,
                        queue="bulk",
                    )
                    did_enqueue_reindex = True
    except Exception:
        _cleanup_uploaded_keys(uploaded_keys)
        raise

    bump_ai_cache_epoch_sync()
    if did_enqueue_reindex:
        drain_outbox_sync_best_effort(limit=20, engine=db_engine)

    logger.info(
        "W2-02b upgrade OK: mid=%s fid=%s %s→%s (%d→%d B, prev=%s/%d, title_fixed=%s, reindexed=%s)",
        material_id,
        fid,
        old_storage_key,
        clean_key,
        old_size,
        len(clean_bytes),
        preview_status,
        preview_pages,
        new_title != old_title,
        did_enqueue_reindex,
    )
    return UpgradeResult(
        status="upgraded",
        material_id=int(material_id),
        file_id=fid,
        ext=clean_ext,
        preview_status=preview_status,
        preview_pages=preview_pages,
        note=text_note,
        old_title=old_title,
        new_title=new_title,
        legacy_storage_key=saved_legacy_key,
        clean_storage_key=clean_key,
        size_before=old_size,
        size_after=len(clean_bytes),
        reindexed=did_enqueue_reindex,
    )


def rollback_upgraded_file(
    material_id: int,
    *,
    file_id: int | None = None,
    enqueue_reindex: bool = True,
    engine: Engine | None = None,
) -> dict[str, Any]:
    """Откатывает апгрейд материала обратно на сохранённый `legacy_storage_key` (14-дневное окно)."""
    db_engine = _get_engine(engine)
    with db_engine.connect() as conn:
        if file_id is not None:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT id, material_id, filename, storage_key, legacy_storage_key,
                               preview_pages
                        FROM material_files
                        WHERE id = :fid AND material_id = :mid
                        """
                    ),
                    {"fid": int(file_id), "mid": int(material_id)},
                )
                .mappings()
                .first()
            )
        else:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT id, material_id, filename, storage_key, legacy_storage_key,
                               preview_pages
                        FROM material_files
                        WHERE material_id = :mid AND legacy_storage_key IS NOT NULL
                        ORDER BY id ASC
                        LIMIT 1
                        """
                    ),
                    {"mid": int(material_id)},
                )
                .mappings()
                .first()
            )
    if row is None or not row.get("legacy_storage_key"):
        return {"status": "no_legacy_backup", "material_id": int(material_id)}

    fid = int(row["id"])
    legacy_key = str(row["legacy_storage_key"])
    try:
        storage.client().stat_object(settings.minio_bucket, legacy_key)
        legacy_bytes = _read_minio_bytes(legacy_key)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "legacy_object_missing",
            "material_id": int(material_id),
            "file_id": fid,
            "legacy_storage_key": legacy_key,
            "note": f"{type(exc).__name__}: {exc}"[:200],
        }

    legacy_sha = hashlib.sha256(legacy_bytes).hexdigest()
    legacy_size = len(legacy_bytes)
    cur_name = str(row.get("filename") or f"material_{material_id}.md")
    stem = cur_name.rsplit(".", 1)[0] if "." in cur_name else cur_name
    restored_name = f"{stem}.md"[:280]

    deleted_keys: list[str] = []
    with db_engine.begin() as conn:
        locked = (
            conn.execute(
                text(
                    """
                    SELECT id, storage_key, legacy_storage_key, preview_pages
                    FROM material_files
                    WHERE id = :fid FOR UPDATE
                    """
                ),
                {"fid": fid},
            )
            .mappings()
            .first()
        )
        if locked is None or not locked.get("legacy_storage_key"):
            return {"status": "no_legacy_backup", "material_id": int(material_id)}

        old_clean_key = str(locked.get("storage_key") or "")
        prev_pages = int(locked.get("preview_pages") or 0)
        if old_clean_key and old_clean_key != legacy_key:
            deleted_keys.append(old_clean_key)
        for pno in range(1, prev_pages + 1):
            deleted_keys.append(f"preview/{fid}/p{pno}.webp")

        dup_hash = conn.execute(
            text("SELECT 1 FROM material_files WHERE file_hash = :h AND id <> :fid LIMIT 1"),
            {"h": legacy_sha, "fid": fid},
        ).fetchone()
        new_hash = None if dup_hash else legacy_sha

        conn.execute(
            text(
                """
                UPDATE material_files
                SET storage_key = :legacy_key,
                    legacy_storage_key = NULL,
                    raw_storage_key = NULL,
                    filename = :fn,
                    size = :sz,
                    mime_type = 'text/markdown',
                    file_hash = :fhash,
                    original_ext = 'md',
                    sanitization_status = 'legacy',
                    sanitized_at = NULL,
                    sanitization_note = 'rolled_back',
                    preview_status = 'none',
                    preview_pages = 0
                WHERE id = :fid
                """
            ),
            {
                "legacy_key": legacy_key,
                "fn": restored_name,
                "sz": legacy_size,
                "fhash": new_hash,
                "fid": fid,
            },
        )
        for d_key in deleted_keys:
            stage_delete_minio_object_sync(
                conn,
                storage_key=d_key,
                material_id=int(material_id),
                reason="w2_02b_rollback",
            )
        if enqueue_reindex:
            stage_index_material_sync(
                conn,
                material_id=int(material_id),
                storage_key=legacy_key,
                queue="bulk",
            )

    bump_ai_cache_epoch_sync()
    drain_outbox_sync_best_effort(limit=max(20, len(deleted_keys) + 2), engine=db_engine)
    logger.info(
        "W2-02b rollback OK: mid=%s fid=%s -> %s (deleted=%d)",
        material_id,
        fid,
        legacy_key,
        len(deleted_keys),
    )
    return {
        "status": "rolled_back",
        "material_id": int(material_id),
        "file_id": fid,
        "storage_key": legacy_key,
        "deleted_keys": deleted_keys,
    }


__all__ = [
    "LEGACY_UNRECOVERABLE_EXTS",
    "MIN_NEW_OTHER_TEXT_CHARS",
    "MIN_NEW_PDF_TEXT_CHARS",
    "MIN_OLD_TEXT_FOR_DEGRADATION_CHECK",
    "SUPPORTED_UPGRADE_EXTS",
    "UpgradeResult",
    "VISUAL_PREVIEW_EXTS",
    "compute_safe_filename",
    "has_false_format_suffix",
    "rollback_upgraded_file",
    "strip_false_format_suffix",
    "upgrade_material_file",
]
