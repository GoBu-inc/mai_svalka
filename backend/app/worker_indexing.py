"""Нарезка чанков, транзакции pg_advisory_xact_lock, эмбеддинги и запись в БД (W5-02)."""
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
from .services.applicability_service import refresh_material_applicability_sync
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
    EMBED_BATCH_SIZE,
    MAX_EMBED_CHUNKS,
    MAX_INDEX_CHUNKS,
    NO_EMBED_BATCH_SIZE,
    _ORIG_SPLIT_TEXT,
    _annotate_chunks_with_pages,
    _has_other_file_chunks,
    _refresh_multifile_material_text,
    classify_indexing_notice_code,
)
from .worker_indexing_meta import _prepare_index_metadata


def _index_text(
    material_id: int,
    storage_key: str,
    extracted_text: str,
    note: str | None = None,
    *,
    anonymous: bool = False,
    skip_metadata_llm: bool = False,
    skip_naming_llm: bool = False,
    vision_meta: dict | None = None,
    approve_moderation: bool = False,
    file_id: int | None = None,
    file_count: int = 0,
    source_kind: str | None = None,
    page_count: int | None = None,
) -> None:
    _meta = _prepare_index_metadata(material_id, storage_key, extracted_text, note, anonymous=anonymous, skip_metadata_llm=skip_metadata_llm, skip_naming_llm=skip_naming_llm, vision_meta=vision_meta, approve_moderation=approve_moderation, file_id=file_id, file_count=file_count, source_kind=source_kind, page_count=page_count)
    if _meta is None:
        return
    extracted_text = _meta["extracted_text"]
    note = _meta["note"]
    source_kind = _meta["source_kind"]
    page_count = _meta["page_count"]
    anonymous = _meta["anonymous"]
    approve_moderation = _meta["approve_moderation"]
    file_id = _meta["file_id"]
    file_count = _meta["file_count"]
    max_index_chunks = _w().MAX_INDEX_CHUNKS
    max_embed_chunks = _w().MAX_EMBED_CHUNKS
    embed_batch_size = _w().EMBED_BATCH_SIZE
    no_embed_batch_size = _w().NO_EMBED_BATCH_SIZE
    context = _meta.get('context')
    is_multifile = _meta.get('is_multifile')
    ai_disc = _meta.get('ai_disc')
    ai_title = _meta.get('ai_title')
    ai_teacher = _meta.get('ai_teacher')
    ai_course = _meta.get('ai_course')
    title = _meta.get('title')
    description = _meta.get('description')
    discipline = _meta.get('discipline')
    teacher = _meta.get('teacher')
    course = _meta.get('course')
    title_source = _meta.get('title_source')
    vision_summary = _meta.get('vision_summary')
    vision_subject = _meta.get('vision_subject')
    vision_teacher = _meta.get('vision_teacher')
    vision_priority = _meta.get('vision_priority')
    tsv_title = _meta.get('tsv_title')
    tsv_description = _meta.get('tsv_description')
    tsv_discipline = _meta.get('tsv_discipline')
    moderation_status = _meta.get('moderation_status')
    final_title = _meta.get('final_title')
    final_type = _meta.get('final_type')
    subject_id = _meta.get('subject_id')
    teacher_id = _meta.get('teacher_id')
    approve_note = _meta.get('approve_note')
    new_desc = _meta.get('new_desc')
    new_title = _meta.get('new_title')
    new_title_source = _meta.get('new_title_source')
    replace_description = _meta.get('replace_description')
    replace_title = _meta.get('replace_title')
    safe_page_count = _meta.get('safe_page_count')
    safe_source_kind = _meta.get('safe_source_kind')
    vision_db_type = _meta.get('vision_db_type')
    vision_meta_json = _meta.get('vision_meta_json')
    vision_subject_id = _meta.get('vision_subject_id')
    vision_teacher_id = _meta.get('vision_teacher_id')
    vision_teacher_set = _meta.get('vision_teacher_set')
    vision_title = _meta.get('vision_title')
    vision_title_allowed = _meta.get('vision_title_allowed')
    if _w().extractors.split_text is not _ORIG_SPLIT_TEXT:
        raw_chunks = _w().extractors.split_text(extracted_text)
        chunk_pieces = [
            _w().extractors.ChunkPiece(text=chunk, page_number=page_num, section_heading=None)
            for chunk, page_num in _annotate_chunks_with_pages(raw_chunks)
        ]
    else:
        chunk_pieces = [
            piece
            for piece in _w().extractors.split_text_with_meta(extracted_text)
            if len(str(piece.text or "").strip()) > 10
        ]
    if not chunk_pieces:
        logger.warning("Материал %s: после нарезки не осталось валидных чанков", material_id)
        _w().update_status(material_id, "failed", "После нарезки не осталось валидных чанков.")
        return

    logger.info("Материал %s: файл разбит на %s чанков", material_id, len(chunk_pieces))

    # Фаза 20: аномальные файлы (десятки МБ → десятки тысяч чанков) не должны
    # вешать CPU/БД. Файл и `materials.search_tsv`/`content_text` сохраняются
    # целиком; в `document_chunks` пишем первые MAX_INDEX_CHUNKS, эмбеддинги
    # считаем только для первых MAX_EMBED_CHUNKS.
    total_chunks = len(chunk_pieces)
    extra_notes: list[str] = []
    if total_chunks > max_index_chunks:
        logger.warning(
            "Материал %s: %s чанков — аномально много, в document_chunks пишу первые %s (файл и tsvector целиком)",
            material_id,
            total_chunks,
            max_index_chunks,
        )
        chunk_pieces = chunk_pieces[:max_index_chunks]
        extra_notes.append(
            f"Очень большой файл: в поисковые чанки взяты первые {len(chunk_pieces)} из {total_chunks}."
        )
    chunks = [piece.text for piece in chunk_pieces]
    chunk_pages = [piece.page_number for piece in chunk_pieces]
    chunk_sections = [piece.section_heading for piece in chunk_pieces]

    engine = _w()._db_engine()

    # Две КОРОТКИЕ транзакции (правило проекта: не держать транзакцию при долгих
    # операциях). Иначе UPDATE materials висит минутами, пока считаются эмбеддинги,
    # и блокирует backfill/правки (в pg_stat_activity — `idle in transaction`).
    # W1-04 (P1-06): второй рубеж сериализации — транзакционный `pg_advisory_xact_lock`,
    # который автоматически снимается на COMMIT/ROLLBACK и не держит соединение во время ML/OCR.
    # W2-01 (P1-07): для многофайловых материалов удаляем строго чанки текущего file_id.
    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": int(material_id)},
        )
        if file_id is not None and file_count > 1:
            conn.execute(
                text(
                    "DELETE FROM document_chunks "
                    "WHERE material_id = :id AND file_id = :fid"
                ),
                {"id": material_id, "fid": int(file_id)},
            )
        elif file_id is not None:
            conn.execute(
                text(
                    "DELETE FROM document_chunks "
                    "WHERE material_id = :id AND (file_id = :fid OR file_id IS NULL)"
                ),
                {"id": material_id, "fid": int(file_id)},
            )
        else:
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
        vision_teacher_dept_id: int | None = None
        vision_teacher_inst_id: int | None = None
        if vision_teacher_id is not None:
            try:
                t_row = conn.execute(
                    text(
                        "SELECT t.department_id, d.institute_id "
                        "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                        "WHERE t.id = :tid"
                    ),
                    {"tid": int(vision_teacher_id)},
                ).fetchone()
                if t_row is not None and len(t_row) >= 2:
                    vision_teacher_dept_id = int(t_row[0]) if t_row[0] is not None else None
                    vision_teacher_inst_id = int(t_row[1]) if t_row[1] is not None else None
            except Exception:  # noqa: BLE001 — безопасно для mock-движков
                pass
        conn.execute(
            text(
                """
                UPDATE materials
                SET content_text = CASE
                        WHEN :is_multifile AND COALESCE(content_text, '') <> ''
                            THEN content_text
                        ELSE :extracted_text END,
                    title = CASE
                        WHEN :vision_priority
                             AND :vision_title_allowed
                             AND NULLIF(CAST(:vision_title AS text), '') IS NOT NULL
                            THEN CAST(:vision_title AS text)
                        WHEN :replace_title THEN :new_title
                        WHEN title = '' OR title IS NULL
                            THEN COALESCE(NULLIF(CAST(:vision_title AS text), ''), :ai_title)
                        ELSE title END,
                    title_source = CASE
                        WHEN :new_title_source <> '' THEN :new_title_source
                        ELSE title_source END,
                    vision_summary = COALESCE(NULLIF(CAST(:vision_summary AS text), ''), vision_summary),
                    vision_meta = COALESCE(CAST(:vision_meta_json AS jsonb), vision_meta),
                    source_kind = CASE
                        WHEN :source_kind <> '' AND (:source_kind <> 'digital' OR source_kind = 'digital')
                            THEN :source_kind
                        ELSE source_kind END,
                    page_count = COALESCE(:page_count, page_count),
                    description = CASE
                        WHEN :vision_priority
                             AND NULLIF(CAST(:vision_summary AS text), '') IS NOT NULL
                            THEN CAST(:vision_summary AS text)
                        WHEN :replace_description THEN :new_desc
                        WHEN (description = '' OR description IS NULL)
                             AND NULLIF(CAST(:vision_summary AS text), '') IS NOT NULL
                            THEN CAST(:vision_summary AS text)
                        ELSE description END,
                    discipline = CASE
                        WHEN :vision_priority
                             AND NULLIF(CAST(:vision_subject AS text), '') IS NOT NULL
                            THEN CAST(:vision_subject AS text)
                        WHEN discipline = '' OR discipline IS NULL
                            THEN COALESCE(NULLIF(CAST(:vision_subject AS text), ''), :ai_disc)
                        ELSE discipline END,
                    teacher = CASE
                        WHEN :vision_teacher_set THEN CAST(:vision_teacher AS text)
                        WHEN teacher = '' OR teacher IS NULL
                            THEN COALESCE(NULLIF(CAST(:vision_teacher AS text), ''), :ai_teacher)
                        ELSE teacher END,
                    teacher_id = CASE
                        WHEN :vision_teacher_set
                            THEN CAST(:vision_teacher_id AS integer)
                        WHEN teacher_id IS NULL
                             AND CAST(:vision_teacher_id AS integer) IS NOT NULL
                            THEN CAST(:vision_teacher_id AS integer)
                        ELSE teacher_id END,
                    origin_teacher_id = CASE
                        WHEN :vision_teacher_set
                            THEN CAST(:vision_teacher_id AS integer)
                        WHEN origin_teacher_id IS NULL
                             AND CAST(:vision_teacher_id AS integer) IS NOT NULL
                            THEN CAST(:vision_teacher_id AS integer)
                        ELSE origin_teacher_id END,
                    origin_department_id = CASE
                        WHEN :vision_teacher_set
                             AND CAST(:vision_teacher_dept_id AS integer) IS NOT NULL
                            THEN CAST(:vision_teacher_dept_id AS integer)
                        WHEN origin_department_id IS NULL
                             AND CAST(:vision_teacher_dept_id AS integer) IS NOT NULL
                            THEN CAST(:vision_teacher_dept_id AS integer)
                        ELSE origin_department_id END,
                    origin_institute_id = CASE
                        WHEN origin_institute_id IS NULL
                             AND CAST(:vision_teacher_inst_id AS integer) IS NOT NULL
                            THEN CAST(:vision_teacher_inst_id AS integer)
                        ELSE origin_institute_id END,
                    type = CASE
                        WHEN :vision_priority
                             AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                             AND CAST(:vision_db_type AS text) <> 'other'
                            THEN CAST(:vision_db_type AS text)
                        WHEN (type IS NULL OR type = '' OR type = 'other')
                             AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                            THEN CAST(:vision_db_type AS text)
                        ELSE type END,
                    subject_id = CASE
                        WHEN :vision_priority
                             AND CAST(:vision_subject_id AS integer) IS NOT NULL
                            THEN CAST(:vision_subject_id AS integer)
                        WHEN subject_id IS NULL
                             AND CAST(:vision_subject_id AS integer) IS NOT NULL
                            THEN CAST(:vision_subject_id AS integer)
                        ELSE subject_id END,
                    course = CASE WHEN course IS NULL THEN :ai_course ELSE course END,
                    error_message = NULL,
                    indexing_notice_code = NULL,
                    search_tsv = CASE
                        WHEN :is_multifile AND search_tsv IS NOT NULL
                            THEN search_tsv
                        ELSE to_tsvector('russian', :tsv_text) END
                WHERE id = :id
                """
            ),
            {
                "extracted_text": extracted_text,
                "is_multifile": is_multifile,
                "approve_moderation": bool(approve_moderation),
                "approve_note": approve_note,
                "id": material_id,
                "ai_title": ai_title,
                "ai_disc": ai_disc,
                "ai_teacher": ai_teacher,
                "ai_course": ai_course,
                "replace_title": replace_title,
                "new_title": new_title,
                "new_title_source": new_title_source,
                "vision_priority": vision_priority,
                "vision_title_allowed": bool(vision_title_allowed),
                "replace_description": replace_description,
                "new_desc": new_desc,
                "vision_title": vision_title,
                "vision_summary": vision_summary,
                "vision_meta_json": vision_meta_json,
                "source_kind": safe_source_kind,
                "page_count": safe_page_count,
                "vision_subject": vision_subject,
                "vision_teacher": vision_teacher,
                "vision_teacher_id": vision_teacher_id,
                "vision_teacher_dept_id": vision_teacher_dept_id,
                "vision_teacher_inst_id": vision_teacher_inst_id,
                "vision_teacher_set": vision_teacher_set,
                "vision_db_type": vision_db_type,
                "vision_subject_id": int(vision_subject_id) if vision_subject_id else None,
                "tsv_title": tsv_title,
                "tsv_description": tsv_description,
                # Фаза 18: `to_tsvector` не принимает > 1 МБ; режем до ~500 КБ
                # UTF-8 (полная разбивка на `document_chunks` остаётся целиком).
                # Фаза 19: summary Vision обязательно попадает в tsvector и чанки.
                "tsv_text": search_tsv_source(
                    tsv_title,
                    tsv_description,
                    tsv_discipline,
                    vision_summary,
                    extracted_text,
                ),
            },
        )
        meta = conn.execute(
            text(
                "SELECT m.title, "
                "COALESCE("
                "  NULLIF(NULLIF(NULLIF(NULLIF(m.discipline, ''), 'Общее'), 'Другое'), 'new_subject'), "
                "  CASE WHEN m.subject_id IS NOT NULL AND m.subject_id <> 24 THEN s.canonical_name END, "
                "  NULLIF(m.discipline, ''), "
                "  'Общее'"
                ") AS eff_discipline, "
                "m.type "
                "FROM materials m LEFT JOIN subjects s ON s.id = m.subject_id "
                "WHERE m.id = :id"
            ),
            {"id": material_id},
        ).fetchone()

    final_title = (meta[0] if meta and meta[0] else "") or "Без названия"
    final_disc = (meta[1] if meta and meta[1] else "") or "Общее"
    final_type = (
        meta[2] if meta and len(meta) >= 3 and meta[2] else (context.get("type") or "")
    )
    final_type_label = (
        material_types.type_label(final_type)
        if final_type and str(final_type).strip().lower() != "other"
        else ""
    )

    def _chunk_with_header(body: str, page_num: int | None, section_heading: str | None) -> str:
        header = _w().extractors.build_chunk_header(
            discipline=final_disc,
            material_type_label=final_type_label,
            title=final_title,
            section_heading=section_heading,
            page_number=page_num,
        )
        return header + body

    # Эмбеддинги считаем ВНЕ транзакции, чанки пишем пачками (короткий коммит на
    # пачку): прогресс виден в БД, блокировки не держатся, падение не теряет всё.
    embed_limit = min(len(chunks), max_embed_chunks)
    written = 0
    soft_limit_hit = False
    _insert_embed_sql = text(
        """
        INSERT INTO document_chunks (
            material_id, file_id, chunk_index, page_number, section_heading, content, embedding, search_tsv
        )
        VALUES (
            :mid, :file_id, :chunk_index, :page_number, :section_heading, :content, :vec, to_tsvector('russian', :tsv_content)
        )
        ON CONFLICT DO NOTHING
        """
    )
    _insert_no_embed_sql = text(
        """
        INSERT INTO document_chunks (
            material_id, file_id, chunk_index, page_number, section_heading, content, embedding, search_tsv
        )
        VALUES (
            :mid, :file_id, :chunk_index, :page_number, :section_heading, :content, NULL, to_tsvector('russian', :tsv_content)
        )
        ON CONFLICT DO NOTHING
        """
    )
    try:
        for start in range(0, embed_limit, embed_batch_size):
            batch_chunks = chunks[start : start + embed_batch_size]
            batch_pages = chunk_pages[start : start + embed_batch_size]
            batch_sections = chunk_sections[start : start + embed_batch_size]
            batch = [
                _chunk_with_header(chunk, page_num, section)
                for chunk, page_num, section in zip(batch_chunks, batch_pages, batch_sections)
            ]
            vectors = _w().get_embeddings(batch)
            # W1-04 (P2-07 / B-2.3): батчевая вставка (executemany) вместо построчного цикла.
            rows_params = [
                {
                    "mid": material_id,
                    "file_id": file_id,
                    "chunk_index": start + offset,
                    "page_number": page_num,
                    "section_heading": section,
                    "content": chunk,
                    "vec": str(vector),
                    # Даже аномально длинный чанк не уронит вставку в tsvector.
                    "tsv_content": trim_for_tsvector(chunk),
                }
                for offset, (chunk, vector, page_num, section) in enumerate(
                    zip(batch, vectors, batch_pages, batch_sections)
                )
            ]
            if rows_params:
                with engine.begin() as conn:
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:lock_id)"),
                        {"lock_id": int(material_id)},
                    )
                    conn.execute(_insert_embed_sql, rows_params)
            written = start + len(batch_chunks)
    except SoftTimeLimitExceeded:
        soft_limit_hit = True
        logger.warning(
            "Материал %s: мягкий лимит времени на эмбеддингах (%s из %s чанков) — "
            "остальные чанки сохраняю без эмбеддингов",
            material_id,
            written,
            len(chunks),
        )
        try:
            with engine.begin() as conn:
                if file_id is not None:
                    written = int(
                        conn.execute(
                            text(
                                "SELECT count(*) FROM document_chunks "
                                "WHERE material_id = :id AND file_id = :fid"
                            ),
                            {"id": material_id, "fid": int(file_id)},
                        ).scalar()
                        or 0
                    )
                else:
                    written = int(
                        conn.execute(
                            text("SELECT count(*) FROM document_chunks WHERE material_id = :id"),
                            {"id": material_id},
                        ).scalar()
                        or 0
                    )
        except Exception:  # noqa: BLE001 — точное число не критично
            pass
        extra_notes.append(
            f"Мягкий лимит времени: эмбеддинги посчитаны для {written} из {len(chunks)} чанков."
        )

    if written < len(chunks):
        if not soft_limit_hit and embed_limit < len(chunks):
            extra_notes.append(
                f"Эмбеддинги рассчитаны для первых {embed_limit} из {len(chunks)} чанков "
                f"(лимит MAX_EMBED_CHUNKS={max_embed_chunks})."
            )
        logger.info(
            "Материал %s: %s чанков сохраняются без эмбеддингов (поиск по tsvector работает)",
            material_id,
            len(chunks) - written,
        )
        for start in range(written, len(chunks), no_embed_batch_size):
            batch_chunks = chunks[start : start + no_embed_batch_size]
            batch_pages = chunk_pages[start : start + no_embed_batch_size]
            batch_sections = chunk_sections[start : start + no_embed_batch_size]
            batch = [
                _chunk_with_header(chunk, page_num, section)
                for chunk, page_num, section in zip(batch_chunks, batch_pages, batch_sections)
            ]
            rows_params = [
                {
                    "mid": material_id,
                    "file_id": file_id,
                    "chunk_index": start + offset,
                    "page_number": page_num,
                    "section_heading": section,
                    "content": chunk,
                    "tsv_content": trim_for_tsvector(chunk),
                }
                for offset, (chunk, page_num, section) in enumerate(
                    zip(batch, batch_pages, batch_sections)
                )
            ]
            if rows_params:
                with engine.begin() as conn:
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:lock_id)"),
                        {"lock_id": int(material_id)},
                    )
                    conn.execute(_insert_no_embed_sql, rows_params)

    if is_multifile:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": int(material_id)},
            )
            agg_meta = conn.execute(
                text("SELECT title, description, discipline FROM materials WHERE id = :id"),
                {"id": material_id},
            ).fetchone()
            agg_title = (agg_meta[0] if agg_meta and len(agg_meta) > 0 and agg_meta[0] else tsv_title)
            agg_desc = (agg_meta[1] if agg_meta and len(agg_meta) > 1 and agg_meta[1] else tsv_description)
            agg_disc = (agg_meta[2] if agg_meta and len(agg_meta) > 2 and agg_meta[2] else tsv_discipline)
            _refresh_multifile_material_text(
                conn,
                material_id,
                fallback_text=extracted_text,
                title=agg_title,
                description=agg_desc,
                discipline=agg_disc,
                vision_summary=vision_summary,
            )

    # Финальная проверка на конкурентный reject/takedown и перевод в approved ПОСЛЕ эмбеддингов (CORE-204, CORE-210).
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": int(material_id)})
        mod_row = conn.execute(
            text("SELECT moderation_status FROM materials WHERE id = :id"),
            {"id": material_id},
        ).fetchone()
        if mod_row is not None and str(mod_row[0] or "").lower() == "rejected":
            conn.execute(text("DELETE FROM document_chunks WHERE material_id = :id"), {"id": material_id})
            logger.info("Материал %s: отклонён во время индексации — чанки очищены", material_id)
            return
        if approve_moderation:
            conn.execute(
                text(
                    "UPDATE materials SET moderation_status = 'approved', "
                    "moderation_note = CAST(:approve_note AS text), moderated_at = now() "
                    "WHERE id = :id AND COALESCE(moderation_status, 'approved') NOT IN ('rejected')"
                ),
                {"id": material_id, "approve_note": approve_note},
            )

    # Трек A.2: инкрементальный пересчёт centroid_embedding и material_applicability
    # под pg_advisory_xact_lock (берётся внутри refresh_material_applicability_sync)
    # без новых HTTP/LLM/ML-вызовов.
    try:
        with engine.begin() as conn:
            refresh_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — не ломаем индексацию при mock-движках или сбое
        logger.warning(
            "Материал %s: не удалось обновить centroid/material_applicability: %s",
            material_id,
            exc,
        )

    final_note = " ".join(part for part in [note, *extra_notes] if part) or None
    _w().update_status(
        material_id,
        "ready",
        final_note,
        indexing_notice_code=classify_indexing_notice_code(final_note, status="ready"),
        sync_chunk_count=True,
    )
    _w().bump_ai_cache_epoch_sync()
    logger.info(
        "Файл %s успешно обработан. Всего чанков: %s (эмбеддингов: %s).",
        storage_key,
        len(chunks),
        min(written, embed_limit),
    )
