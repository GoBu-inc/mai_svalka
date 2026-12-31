"""Блокировки, статусы, контекст и мультифайл-хелперы воркера (W5-02)."""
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
from .db import is_pgbouncer_enabled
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
from .services.ml_client import MLServiceError
from .services.ai_cache import bump_ai_cache_epoch_sync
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
from .services.worker_doc_convert import (
    DocConversionAttemptsExceeded,
    DocConversionError,
    DocConversionOomOrTimeout,
)
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_consts import (
    DEFAULT_VISIBILITY_TIMEOUT,
    VISIBILITY_TIMEOUT,
    _resolve_visibility_timeout,
    PRIVACY_RESIDUAL_NOTE,
    SOFT_TIME_LIMIT_NOTE,
    EMBED_BATCH_SIZE,
    MAX_EMBED_CHUNKS,
    MAX_INDEX_CHUNKS,
    INDEX_SOFT_TIME_LIMIT,
    INDEX_TIME_LIMIT,
    NO_EMBED_BATCH_SIZE,
    OCR_MAX_PAGES,
    OCR_LANG,
    OCR_DPI,
    MIN_TEXT_CHARS,
    MEDIA_TAGS,
    VISION_PENDING_NOTE,
    VISION_META_MIN_CONFIDENCE,
    PDF_COVER_RECHECK_PAGES,
    VISION_PDF_REVIEW_NOTE,
    PDF_RECHECK_PROMPT,
    VISION_PII_JOURNAL_NOTE,
    VISION_PII_RESIDUAL_NOTE,
    STUDENT_UPLOADER_KINDS,
    AUTO_MODERATION_NOTE_PREFIXES,
    PII_QUARANTINE_NOTE_PREFIXES,
    LOCKED_QUARANTINE_NOTE_PREFIXES,
    VISION_ERROR_NOTES,
    RESIDUAL_PII_QUARANTINE_NOTE,
    SANITIZE_PENDING_NOTE_PREFIX,
    _VISUAL_PREVIEW_EXTS,
    BULK_FAST_QUEUE,
    HARD_SAFETY_PDF_PAGES,
    BOOK_EDGE_THRESHOLD_PAGES,
    BOOK_HEAD_PAGES,
    BOOK_TAIL_PAGES,
    MATERIAL_LOCK_PREFIX,
    MATERIAL_LOCK_RETRY_DELAY,
    INDEX_TASK_MAX_RETRIES,
    _RELEASE_LOCK_LUA,
    _TRANSIENT_S3_CODES,
    _TRANSIENT_HTTP_STATUSES,
    _TRANSIENT_PG_SQLSTATES,
    _UNSET,
    _VISION_VALID_SOURCE_KINDS,
    _VISION_LOW_CONF_THRESHOLD,
    _VISION_HIGH_CONF_THRESHOLD,
    _VISION_CONF_DELTA,
    clean_extracted_text,
    split_text,
    _PAGE_MARKER_RE,
    _CONTEXT_HEADER_PREFIX_RE,
)


_engine = None


class MaterialLockBusyError(RuntimeError):
    """Параллельная обработка того же `material_id` уже выполняется другим воркером."""


def _acquire_material_lock(material_id: int) -> tuple[bool, str | None]:
    """Берёт Redis-лок `lock:index_material:{id}` (при недоступном Redis — fallback на PG lock)."""
    token = uuid.uuid4().hex
    key = f"{MATERIAL_LOCK_PREFIX}{int(material_id)}"
    try:
        acquired = get_sync_redis().set(key, token, nx=True, ex=VISIBILITY_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — fallback на pg_advisory_xact_lock
        logger.warning(
            "Материал %s: Redis недоступен при взятии лока (%s) — продолжаю под PG advisory lock",
            material_id,
            exc,
        )
        return True, None
    if acquired:
        return True, token
    return False, None


def _release_material_lock(material_id: int, token: str | None) -> None:
    """Атомарно освобождает Redis-лок только если его токен совпадает с нашим."""
    if not token:
        return
    key = f"{MATERIAL_LOCK_PREFIX}{int(material_id)}"
    try:
        get_sync_redis().eval(_RELEASE_LOCK_LUA, 1, key, token)
    except Exception as exc:  # noqa: BLE001 — лок истечёт сам по TTL
        logger.warning("Материал %s: не удалось снять Redis-лок: %s", material_id, exc)


_DEFAULT_ACQUIRE_MATERIAL_LOCK = _acquire_material_lock


def _retry_countdown(retries: int) -> int:
    """Экспоненциальный countdown для Celery retry (15s, 30s, 60s, ..., <= 120s)."""
    return min(120, 15 * (2 ** max(0, int(retries))))


def _is_transient_worker_error(exc: BaseException) -> bool:
    """Классификатор временных сбоев, при которых задачу стоит повторить (P1-06)."""
    if isinstance(exc, DocConversionOomOrTimeout):
        return True
    if isinstance(
        exc,
        (
            SoftTimeLimitExceeded,
            ValueError,
            TypeError,
            KeyError,
            FileNotFoundError,
            DocConversionAttemptsExceeded,
            DocConversionError,
        ),
    ):
        return False
    if isinstance(exc, _w().vision.VisionTransientError):
        return True
    if isinstance(exc, MLServiceError):
        return True
    if isinstance(exc, LLMUnavailable):
        return exc.status is None or exc.status == 429 or exc.status >= 500
    if isinstance(exc, S3Error):
        code = str(getattr(exc, "code", "") or "")
        status = getattr(getattr(exc, "response", None), "status", None)
        if code in _TRANSIENT_S3_CODES:
            return True
        if isinstance(status, int) and status in _TRANSIENT_HTTP_STATUSES:
            return True
        return False
    if isinstance(
        exc, (OperationalError, InterfaceError, DisconnectionError, SATimeoutError)
    ):
        return True
    if isinstance(exc, DBAPIError):
        if getattr(exc, "connection_invalidated", False):
            return True
        orig = getattr(exc, "orig", None)
        sqlstate = str(
            getattr(orig, "pgcode", "") or getattr(orig, "sqlstate", "") or ""
        ).upper()
        if sqlstate in _TRANSIENT_PG_SQLSTATES:
            return True
        if "deadlock detected" in str(exc).lower():
            return True
        return False
    if isinstance(
        exc, (urllib3.exceptions.HTTPError, TimeoutError, ConnectionError, httpx.TransportError)
    ):
        return True
    return False


def _db_engine():
    """Один sync-engine на процесс (раньше создавался на каждый вызов статуса)."""
    global _engine
    if _engine is None:
        sync_url = _w().settings.database_url.replace(
            "postgresql+asyncpg://", "postgresql+psycopg2://"
        )
        connect_args = (
            {}
            if is_pgbouncer_enabled(sync_url)
            else {"options": "-c statement_timeout=30000"}
        )
        _engine = create_engine(
            sync_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            pool_recycle=1800,
            connect_args=connect_args,
        )
    return _engine


def classify_indexing_notice_code(
    note: str | None, *, status: str = "ready"
) -> str | None:
    """W2-03: маппинг внутренней пометки/ошибки в стабильный `indexing_notice_code`."""
    raw = str(note or "").strip()
    st = str(status or "ready").strip().lower()
    if not raw:
        return "processing_failed" if st == "failed" else None
    low = raw.lower()
    if "текст на изображении не распознан" in low:
        return "ocr_empty"
    if "распознан ocr только на первых 25" in low:
        return "ocr_partial_25p"
    if "распознан ocr только на первых" in low:
        return "ocr_partial_5p"
    if "формат .doc" in low:
        return "doc_legacy"
    if "формат файла не поддерживается" in low or "не осталось валидных чанков" in low or "текст не извлечён" in low:
        return "empty_or_unindexable"
    if st == "failed" or "мягкий лимит времени обработки" in low:
        return "processing_failed"
    return None


def should_apply_vision_title(
    *,
    existing_title: str,
    existing_title_source: str = "legacy",
    vision_title: str,
    vision_confidence: float,
    existing_vision_confidence: float | None = None,
    is_educational: bool | None = True,
    is_prohibited: bool = False,
) -> bool:
    """W2-03 (A.1, Баг 2): иерархия перезаписи `materials.title` заголовком Vision."""
    if is_educational is False or is_prohibited:
        return False
    candidate = str(vision_title or "").strip()
    if not candidate:
        return False
    from .services.title_quality import is_garbage_or_broken_title

    if (
        material_naming.is_generic_title(candidate)
        or material_naming.is_noisy_title(candidate)
        or is_garbage_or_broken_title(candidate)
    ):
        return False

    clean_existing = material_naming.extract_legacy_title_tags(existing_title).clean_title
    existing_bad = (
        not clean_existing
        or material_naming.is_generic_title(existing_title)
        or material_naming.is_noisy_title(existing_title)
        or is_garbage_or_broken_title(existing_title)
    )
    src = str(existing_title_source or "legacy").strip().lower()
    conf = float(vision_confidence or 0.0)

    if src == "manual" and not existing_bad:
        return False
    if src in ("vision", "llm"):
        if existing_bad:
            return conf >= _VISION_LOW_CONF_THRESHOLD
        if conf < _VISION_HIGH_CONF_THRESHOLD:
            return False
        if existing_vision_confidence is None:
            return True
        return conf >= float(existing_vision_confidence) + _VISION_CONF_DELTA
    # legacy / filename / heuristic (и битый manual)
    if existing_bad:
        return conf >= _VISION_LOW_CONF_THRESHOLD
    return conf >= VISION_META_MIN_CONFIDENCE


def _build_vision_meta_payload(
    vision_meta: dict | None,
    clean_title: str = "",
    *,
    needs_review: bool = False,
) -> dict | None:
    if not vision_meta:
        return None
    payload: dict = {
        "is_educational": vision_meta.get("is_educational"),
        "is_prohibited": bool(vision_meta.get("is_prohibited")),
        "prohibited_category": str(vision_meta.get("prohibited_category") or "")[:64] or None,
        "confidence": round(float(vision_meta.get("confidence") or 0.0), 4),
        "title_hint": clean_title[:200] if clean_title else None,
        "detected_kind": str(vision_meta.get("material_type") or vision_meta.get("db_type") or "")[:40] or None,
        "model": str(vision_meta.get("model") or getattr(_w().settings, "vision_model", "") or "deepseek-flash")[:80],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if needs_review:
        payload["needs_review"] = True
    return payload


def _extract_page_count_from_tags(tags: list[str]) -> int | None:
    for raw in tags or []:
        m_pg = re.fullmatch(r"photo-pages-(\d{1,4})", str(raw).strip().lower())
        if m_pg and int(m_pg.group(1)) > 0:
            return int(m_pg.group(1))
    return None


def _detect_source_kind(
    *,
    kind: str,
    tags: list[str],
    existing_title: str,
    filename: str = "",
) -> str:
    parsed = material_naming.extract_legacy_title_tags(existing_title)
    if parsed.source_kind in _VISION_VALID_SOURCE_KINDS:
        return str(parsed.source_kind)
    tag_set = {str(t).strip().lower() for t in (tags or [])}
    if "scan-material" in tag_set:
        return "scan"
    if "photo-material" in tag_set or kind == _w().extractors.KIND_IMAGE:
        return "photo"
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else "")
    if ext in ("ppt", "pptx"):
        return "slides"
    if ext in ("zip", "rar", "7z", "tar", "gz"):
        return "archive"
    return "digital"


def update_status(
    material_id: int,
    status: str,
    error_message: str | None = None,
    *,
    indexing_notice_code: str | None | object = _UNSET,
    sync_chunk_count: bool = False,
    vision_summary: str | None = None,
    vision_meta: dict | None = None,
    source_kind: str | None = None,
    page_count: int | None = None,
) -> None:
    """Обновляет статус, `indexing_notice_code`, опционально Vision-поля и `chunk_count`."""
    resolved_notice = (
        classify_indexing_notice_code(error_message, status=status)
        if indexing_notice_code is _UNSET
        else indexing_notice_code
    )
    vm_json = json.dumps(vision_meta, ensure_ascii=False) if vision_meta is not None else None
    safe_source_kind = (
        source_kind if source_kind in _VISION_VALID_SOURCE_KINDS else None
    )
    safe_page_count = int(page_count) if (page_count is not None and int(page_count) > 0) else None
    set_parts = [
        "status = :status",
        "error_message = :err",
        "indexing_notice_code = :notice_code",
        "updated_at = now()",
    ]
    params: dict = {
        "status": status,
        "err": error_message,
        "notice_code": resolved_notice,
        "id": material_id,
    }
    if sync_chunk_count:
        set_parts.append(
            "chunk_count = (SELECT count(*) FROM document_chunks WHERE material_id = :id)"
        )
    if vision_summary is not None:
        set_parts.append(
            "vision_summary = COALESCE(NULLIF(CAST(:vision_summary AS text), ''), vision_summary)"
        )
        params["vision_summary"] = vision_summary
    if vm_json is not None:
        set_parts.append("vision_meta = CAST(:vision_meta_json AS jsonb)")
        params["vision_meta_json"] = vm_json
    if safe_source_kind is not None:
        set_parts.append(
            "source_kind = CASE WHEN :source_kind <> 'digital' OR source_kind = 'digital' "
            "THEN :source_kind ELSE source_kind END"
        )
        params["source_kind"] = safe_source_kind
    if safe_page_count is not None:
        set_parts.append("page_count = COALESCE(:page_count, page_count)")
        params["page_count"] = safe_page_count
    try:
        with _db_engine().begin() as conn:
            conn.execute(
                text(f"UPDATE materials SET {', '.join(set_parts)} WHERE id = :id"),
                params,
            )
    except Exception as exc:  # noqa: BLE001 — из-за статуса воркер падать не должен
        logger.error(
            "Не удалось обновить статус материала %s на %s: %s", material_id, status, exc
        )


def _download(storage_key: str) -> bytes:
    response = _w().storage.client().get_object(_w().settings.minio_bucket, storage_key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def _material_tags(material_id: int) -> list[str]:
    """Теги материала (для `anonymous-source` — очистка текста перед чанками)."""
    try:
        with _db_engine().begin() as conn:
            row = conn.execute(
                text("SELECT tags FROM materials WHERE id = :id"), {"id": material_id}
            ).fetchone()
    except Exception as exc:  # noqa: BLE001 — без тегов индексация всё равно идёт
        logger.warning("Не удалось прочитать теги материала %s: %s", material_id, exc)
        return []
    return [str(tag) for tag in (row[0] or [])] if row else []


def _material_context(material_id: int) -> dict:
    """Публичные поля материала для авто-нейминга (title/description/предмет/тип)."""
    try:
        with _db_engine().begin() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT m.title, m.description, m.discipline, m.type, m.course, m.semester,
                               m.subject_id, m.moderation_status, m.uploader_kind,
                               m.moderated_at, m.moderation_note,
                               m.title_source, m.source_kind, m.page_count,
                               m.vision_summary, m.vision_meta,
                               (SELECT f.filename FROM material_files f
                                 WHERE f.material_id = m.id ORDER BY f.id LIMIT 1) AS filename
                        FROM materials m WHERE m.id = :id
                        """
                    ),
                    {"id": material_id},
                )
                .mappings()
                .first()
            )
    except Exception as exc:  # noqa: BLE001 — без метаданных индексация всё равно идёт
        logger.warning("Не удалось прочитать поля материала %s: %s", material_id, exc)
        return {}
    return dict(row) if row else {}


def _resolve_file_info(material_id: int, storage_key: str | None) -> tuple[int | None, int]:
    """Возвращает `(file_id, file_count)` из `material_files` для `(material_id, storage_key)`."""
    if not storage_key:
        return None, 0
    try:
        with _w()._db_engine().begin() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT
                        (SELECT id FROM material_files
                          WHERE material_id = :mid AND (storage_key = :key OR raw_storage_key = :key)
                          ORDER BY CASE WHEN storage_key = :key THEN 0 ELSE 1 END, id LIMIT 1) AS file_id,
                        (SELECT count(*) FROM material_files
                          WHERE material_id = :mid) AS file_count
                    """
                ),
                {"mid": int(material_id), "key": str(storage_key)},
            ).fetchone()
    except Exception as exc:  # noqa: BLE001 — безопасно для старых/фейковых движков в тестах
        logger.debug("Материал %s: не удалось определить file_id для %s: %s", material_id, storage_key, exc)
        return None, 0
    if not row or len(row) < 2:
        return None, 0
    raw_fid, raw_cnt = row[0], row[1]
    fid = int(raw_fid) if isinstance(raw_fid, int) and not isinstance(raw_fid, bool) else None
    cnt = int(raw_cnt) if isinstance(raw_cnt, int) and not isinstance(raw_cnt, bool) else 0
    return fid, cnt


def _has_other_file_chunks(material_id: int, exclude_file_id: int | None) -> bool:
    """Есть ли у материала уже проиндексированные чанки от других файлов."""
    try:
        with _w()._db_engine().begin() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT 1 FROM document_chunks
                    WHERE material_id = :mid
                      AND (:fid IS NULL OR file_id IS DISTINCT FROM :fid)
                    LIMIT 1
                    """
                ),
                {"mid": int(material_id), "fid": exclude_file_id},
            ).fetchone()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Материал %s: не удалось проверить чанки других файлов: %s", material_id, exc)
        return False
    return bool(row)


def _annotate_chunks_with_pages(raw_chunks: list[str]) -> list[tuple[str, int | None]]:
    """Присваивает чанкам 1-based `page_number` по маркерам `--- Страница N ---`."""
    current_page: int | None = None
    items: list[tuple[str, int | None]] = []
    for chunk in raw_chunks:
        matches = _PAGE_MARKER_RE.findall(str(chunk or ""))
        chunk_page = current_page
        if matches:
            try:
                first_page = int(matches[0])
                if first_page >= 1:
                    chunk_page = first_page
                last_page = int(matches[-1])
                if last_page >= 1:
                    current_page = last_page
            except ValueError:
                pass
        if len(str(chunk or "").strip()) > 10:
            items.append((chunk, chunk_page))
    return items


def _strip_context_header(content: str) -> str:
    return _w().extractors.strip_chunk_header(content)


def _refresh_multifile_material_text(
    conn,  # noqa: ANN001
    material_id: int,
    *,
    fallback_text: str,
    title: str,
    description: str,
    discipline: str,
    vision_summary: str,
) -> None:
    """Агрегирует `content_text` и `search_tsv` по ВСЕМ проиндексированным файлам материала."""
    rows = conn.execute(
        text(
            """
            SELECT content FROM document_chunks
            WHERE material_id = :id
            ORDER BY file_id NULLS LAST, chunk_index ASC, id ASC
            """
        ),
        {"id": int(material_id)},
    ).fetchall()
    parts = [_strip_context_header(row[0]) for row in rows if row and row[0]]
    parts = [part for part in parts if part]
    agg_text = "\n\n".join(parts)[: _w().extractors.MAX_EXTRACT_CHARS] if parts else fallback_text
    if not agg_text:
        return
    conn.execute(
        text(
            """
            UPDATE materials
            SET content_text = :agg_text,
                search_tsv = to_tsvector('russian', :agg_tsv)
            WHERE id = :id
            """
        ),
        {
            "id": int(material_id),
            "agg_text": agg_text,
            "agg_tsv": search_tsv_source(
                title, description, discipline, vision_summary, agg_text
            ),
        },
    )

_ORIG_SPLIT_TEXT = extractors.split_text
