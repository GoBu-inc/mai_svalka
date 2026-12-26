"""Основной конвейер обработки файла и обёртка Celery-задачи (W5-02)."""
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
    clear_material_applicability_sync,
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

from celery.exceptions import SoftTimeLimitExceeded
from .worker_helpers import (
    INDEX_TASK_MAX_RETRIES,
    MATERIAL_LOCK_RETRY_DELAY,
    MEDIA_TAGS,
    MIN_TEXT_CHARS,
    OCR_DPI,
    OCR_LANG,
    OCR_MAX_PAGES,
    SOFT_TIME_LIMIT_NOTE,
    VISION_ERROR_NOTES,
    VISION_PDF_REVIEW_NOTE,
    VISION_PENDING_NOTE,
    VISION_PII_JOURNAL_NOTE,
    VISION_PII_RESIDUAL_NOTE,
    MaterialLockBusyError,
    _acquire_material_lock,
    _build_vision_meta_payload,
    _detect_source_kind,
    _extract_page_count_from_tags,
    _has_other_file_chunks,
    _is_transient_worker_error,
    _release_material_lock,
    _resolve_file_info,
    _retry_countdown,
)
from .worker_moderation import (
    _current_moderation,
    _is_locked_quarantine,
    _is_pii_quarantined,
    _sanitize_vision_text,
    is_manually_approved,
    is_student_source,
)
from .worker_sanitization import (
    _is_sanitizer_pending_note,
    _resolve_clean_fallback_record,
    _resolve_file_record,
)


def _refresh_applicability_best_effort(material_id: int) -> None:
    """Обновляет `centroid_embedding`/`material_applicability` при раннем выходе `ready`."""
    try:
        with _w()._db_engine().begin() as conn:
            refresh_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — безопасно для mock-движков и не роняет воркер
        logger.warning(
            "Материал %s: не удалось обновить applicability при раннем ready: %s",
            material_id,
            exc,
        )


def _process(
    material_id: int, storage_key: str, *, reraise_transient: bool = False
) -> None:
    """Синхронная обработка одного файла — общая для обеих задач Celery."""
    context = _w()._material_context(material_id)
    if _current_moderation(context) == "rejected":
        logger.info(
            "Материал %s: отклонён модератором (rejected) — обработка пропущена",
            material_id,
        )
        _w()._finish_skipped(material_id)
        return
    if _is_pii_quarantined(context):
        logger.info(
            "Материал %s: закрыт в карантине ПДн (%s) — авто-обработка пропущена",
            material_id,
            context.get("moderation_note"),
        )
        _w()._finish_skipped(material_id)
        return

    file_id, file_count = _w()._resolve_file_info(material_id, storage_key)
    _w().update_status(material_id, "processing")

    try:
        tags = _w()._material_tags(material_id)
        anonymous = is_anonymous_material(tags)
        student_source = is_student_source(tags, context.get("uploader_kind"))
        manual_approved = is_manually_approved(context)
        skip_llm = should_skip_metadata_llm(tags)
        media_tagged = any(tag in MEDIA_TAGS for tag in tags)
        sanitized_ok_for_publish = False
        file_rec = _w()._resolve_file_record(material_id, storage_key)
        try:
            data = _w()._download(storage_key)
        except S3Error as dl_exc:
            if getattr(dl_exc, "code", "") not in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
                raise
            clean_rec = _resolve_clean_fallback_record(material_id, storage_key)
            if clean_rec is None:
                logger.warning(
                    "Материал %s: объект %s не найден в MinIO и clean fallback отсутствует",
                    material_id,
                    storage_key,
                )
                _w().update_status(
                    material_id,
                    "failed",
                    "Исходный файл отсутствует в хранилище (NoSuchKey).",
                )
                return
            clean_key = str(clean_rec["storage_key"])
            try:
                data = _w()._download(clean_key)
            except S3Error as clean_exc:
                if getattr(clean_exc, "code", "") in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
                    _w().update_status(
                        material_id,
                        "failed",
                        "Исходный и очищенный файлы отсутствуют в хранилище.",
                    )
                    return
                raise
            logger.info(
                "Материал %s: идемпотентный retry — исходник %s уже удалён, использую %s",
                material_id,
                storage_key,
                clean_key,
            )
            storage_key = clean_key
            file_rec = clean_rec
            file_id = int(clean_rec["id"])
            sanitized_ok_for_publish = True

        needs_sanitize = (
            not sanitized_ok_for_publish
            and (
                str(storage_key).startswith("quarantine-raw/")
                or bool(file_rec and file_rec.get("raw_storage_key"))
            )
        )
        if needs_sanitize:
            if file_rec is None:
                logger.warning(
                    "Материал %s: файл %s в quarantine-raw/ не найден в material_files — стоп (fail-closed)",
                    material_id,
                    storage_key,
                )
                _w().update_status(material_id, "failed", "Запись файла в карантине не найдена.")
                return
            san_ok, data, storage_key, _san_ext = _w()._sanitize_quarantined_file(
                material_id,
                file_rec,
                data,
                anonymous=anonymous,
                context=context,
            )
            if not san_ok:
                return
            sanitized_ok_for_publish = True
            file_id = int(file_rec["id"])

        kind = _w().extractors.detect_kind(storage_key, None, data)
        # W2-02b (P1-14): переиндексация уже опубликованного (approved) и очищенного
        # файла после апгрейда `.md -> PDF/DOCX/PPTX/IPYNB/TEX` не должна тратить
        # DeepSeek Vision/LLM или переводить карточку обратно в `pending`.
        is_upgraded_clean_reindex = (
            _current_moderation(context) == "approved"
            and not needs_sanitize
            and file_rec is not None
            and str(file_rec.get("sanitization_status") or "").strip().lower()
            in ("clean", "skipped_official")
            and not media_tagged
            and kind != _w().extractors.KIND_IMAGE
        )

        computed_source_kind = _detect_source_kind(
            kind=kind,
            tags=tags,
            existing_title=str(context.get("title") or ""),
            filename=str(context.get("filename") or storage_key),
        )
        computed_page_count: int | None = None
        if kind == _w().extractors.KIND_PDF:
            pdf_pages = _w().extractors.pdf_page_count(data)
            if pdf_pages > 0:
                computed_page_count = pdf_pages
        elif kind == _w().extractors.KIND_IMAGE:
            computed_page_count = 1
        if computed_page_count is None:
            computed_page_count = _extract_page_count_from_tags(tags)
        if computed_page_count is None:
            computed_page_count = material_naming.extract_legacy_title_tags(
                str(context.get("title") or "")
            ).page_count

        if kind == _w().extractors.KIND_DOC:
            # Индексировать нечем, но и «ломать» материал нельзя: он скачивается.
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                _w().update_status(material_id, "ready", None, sync_chunk_count=True)
                logger.info(
                    "Материал %s: файл %s (.doc) не индексируется — чанки других файлов сохранены",
                    material_id,
                    storage_key,
                )
                return
            _w().update_status(
                material_id,
                "ready",
                _w().extractors.DOC_UNSUPPORTED_NOTE,
                indexing_notice_code="doc_legacy",
                sync_chunk_count=True,
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
            _refresh_applicability_best_effort(material_id)
            logger.info("Материал %s: .doc не индексируется (нет конвертера)", material_id)
            return

        if kind == _w().extractors.KIND_OTHER:
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                _w().update_status(material_id, "ready", None, sync_chunk_count=True)
                logger.info(
                    "Материал %s: файл %s (%s) не индексируется — чанки других файлов сохранены",
                    material_id,
                    storage_key,
                    kind,
                )
                return
            _w().update_status(
                material_id,
                "ready",
                _w().extractors.UNSUPPORTED_NOTE,
                indexing_notice_code="unsupported_format",
                sync_chunk_count=True,
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
            _refresh_applicability_best_effort(material_id)
            logger.info("Материал %s: формат не индексируется (%s)", material_id, kind)
            return

        # Фаза 21: фото/сканы и изображения скрыты (pending) до вердикта Vision —
        # даже во время OCR/таймаута они не должны мелькать в поиске и боте.
        # W0-01 (P1-08): уже approved/rejected материалы не сбрасываем в pending.
        if kind == _w().extractors.KIND_IMAGE or (
            media_tagged and kind == _w().extractors.KIND_PDF
        ):
            _w()._set_pending_if_unmoderated(material_id, VISION_PENDING_NOTE, context)

        if kind == _w().extractors.KIND_PDF:
            extracted_text, note = _w().image_ocr.extract_pdf_text(
                data,
                lang=OCR_LANG,
                max_pages=OCR_MAX_PAGES,
                dpi=OCR_DPI,
                min_chars=MIN_TEXT_CHARS,
            )
        elif kind == _w().extractors.KIND_IMAGE:
            extracted_text, note = _w().image_ocr.extract_image_text(data, lang=OCR_LANG)
        else:
            extracted_text, note = _w().extractors.extract_text(kind, data)

        # Фаза 21: Vision обязателен для ВСЕХ фото/сканов (изображения, теги
        # `photo-material`/`scan-material`, сканированные PDF). За один вызов он
        # и описывает материал, и классифицирует контент (`is_educational`).
        vision_meta: dict | None = None
        vision_gated = False
        vision_status: dict = {}
        if kind in (_w().extractors.KIND_PDF, _w().extractors.KIND_IMAGE) and not is_upgraded_clean_reindex:
            is_scanned_pdf = kind == _w().extractors.KIND_PDF and _w().image_ocr.pdf_is_scan(
                data, min_chars=MIN_TEXT_CHARS
            )
            force_media = media_tagged or kind == _w().extractors.KIND_IMAGE
            vision_gated = force_media or is_scanned_pdf
            vision_meta = _w()._vision_for_material(
                material_id,
                data,
                kind,
                extracted_text,
                context,
                force_media=force_media,
                is_scanned_pdf=is_scanned_pdf,
                status_out=vision_status,
            )
            if vision_meta is not None and vision_meta.get("is_educational") is False:
                if manual_approved:
                    logger.warning(
                        "Vision: материал %s вручную approved — авто-отклонение/pending пропущены",
                        material_id,
                    )
                    vision_meta = None
                else:
                    prohibited = bool(vision_meta.get("is_prohibited")) and str(
                        vision_meta.get("prohibited_category") or "none"
                    ) != "none"
                    if prohibited:
                        # Пакет C (Контур 3): запрещённый контент — немедленный reject
                        # с удалением файлов/чанков/объектов MinIO; PDF-rescue отключён.
                        category = str(vision_meta.get("prohibited_category") or "other")
                        reason = str(
                            vision_meta.get("reject_reason") or "запрещённый контент"
                        )
                        _w()._reject_non_educational(
                            material_id,
                            reason,
                            note_prefix=f"AI Vision [CENSORED: {category}]",
                        )
                        logger.info(
                            "Vision: материал %s отклонён цензурой (категория %s)",
                            material_id,
                            category,
                        )
                        return
                    if vision_meta.get("needs_review"):
                        # Фаза 23 (P2-6) + W2-03 (P3-03): PDF с обложкой-логотипом
                        # оставляем в `pending` с `VISION_PDF_REVIEW_NOTE` и НЕ тратим
                        # CPU/RAM на `_index_text` в карантине.
                        review_note = str(
                            vision_meta.get("review_note") or VISION_PDF_REVIEW_NOTE
                        )[:500]
                        _w()._set_moderation_status(material_id, "pending", review_note)
                        try:
                            with _w()._db_engine().begin() as conn:
                                acquire_material_lock_sync(conn, material_id)
                                conn.execute(
                                    text("DELETE FROM document_chunks WHERE material_id = :id"),
                                    {"id": material_id},
                                )
                                conn.execute(
                                    text("UPDATE materials SET centroid_embedding = NULL WHERE id = :id"),
                                    {"id": material_id},
                                )
                                clear_material_applicability_sync(conn, material_id)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Vision: не удалось очистить чанки карантина обложки материала %s: %s",
                                material_id,
                                exc,
                            )
                        _w().update_status(
                            material_id,
                            "ready",
                            None,
                            indexing_notice_code=None,
                            sync_chunk_count=True,
                            vision_meta=_build_vision_meta_payload(
                                vision_meta, "", needs_review=True
                            ),
                            source_kind=computed_source_kind,
                            page_count=computed_page_count,
                        )
                        logger.info(
                            "Vision: материал %s оставлен в pending — обложка PDF, без индексации чанков",
                            material_id,
                        )
                        return
                    else:
                        # Мем/оффтоп/скриншот чата: чистая отбраковка как reject_material.
                        _w()._reject_non_educational(
                            material_id, str(vision_meta.get("reject_reason") or "")
                        )
                        return
            if vision_meta and not vision_meta.get("needs_review"):
                # W0-01 (P0-07): сначала проверяем сырые title/summary на журнал
                # посещаемости/оценок, затем немедленно санитизируем ДО любой записи.
                raw_vision_title = str(vision_meta.get("title") or "").strip()
                raw_vision_summary = str(vision_meta.get("summary") or "").strip()
                if is_personal_journal(raw_vision_title, raw_vision_summary):
                    _w()._quarantine_pii(material_id, VISION_PII_JOURNAL_NOTE, context)
                    logger.warning(
                        "Vision: материал %s — журнал посещаемости/оценок, карантин ПДн без чанков",
                        material_id,
                    )
                    _w().update_status(material_id, "ready", None)
                    return
                clean_title, clean_summary = _sanitize_vision_text(
                    raw_vision_title, raw_vision_summary, student_source=student_source
                )
                if student_source and (
                    residual_pii(clean_summary) or residual_pii(clean_title)
                ):
                    _w()._quarantine_pii(material_id, VISION_PII_RESIDUAL_NOTE, context)
                    logger.warning(
                        "Vision: материал %s — остаточные ПДн в описании, карантин без чанков",
                        material_id,
                    )
                    _w().update_status(material_id, "ready", None)
                    return
                vision_meta = dict(vision_meta)
                vision_meta["title"] = clean_title
                vision_meta["summary"] = clean_summary
                summary = clean_summary or clean_title
                if summary:
                    if extracted_text.strip():
                        extracted_text = f"{extracted_text.strip()}\n\n[DeepSeek Vision] {summary}\n"
                    else:
                        extracted_text = f"Описание изображения (DeepSeek Vision):\n{summary}\n"
                # W2-03 (A.1, Баг 3): НЕ пишем `[Vision: ...]` в `materials.error_message`!
                # Сводка и метаданные Vision сохраняются в `vision_summary` / `vision_meta`.
            elif vision_gated and vision_meta is None:
                # W2-02a (P2-08, B-2.4): различаем причины сбоя Vision.
                err_kind = str(vision_status.get("error_kind") or "").strip()
                if err_kind == "transient" and reraise_transient:
                    raise _w().vision.VisionTransientError(
                        str(vision_status.get("detail") or "transient vision error")
                    )
                err_note = VISION_ERROR_NOTES.get(err_kind, VISION_PENDING_NOTE)
                _w()._set_pending_if_unmoderated(material_id, err_note, context)
                # Не записываем шумный OCR («кракозябры») в document_chunks при сбое Vision.
                if _w().vision.is_noisy_ocr(extracted_text):
                    logger.info(
                        "Материал %s: Vision не отработал (%s) и OCR шумный — пропускаю индексацию чанков",
                        material_id,
                        err_kind or "unknown",
                    )
                    _w().update_status(material_id, "ready", None)
                    return

        if not extracted_text.strip() and kind in (
            _w().extractors.KIND_PDF,
            _w().extractors.KIND_IMAGE,
        ):
            # Пустая/нечитаемая картинка не должна вешать воркер и не должна
            # «терять» файл: материал остаётся ready и доступным для скачивания.
            logger.info("Материал %s: OCR не распознал текст (%s)", material_id, kind)
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                _w().update_status(material_id, "ready", None, sync_chunk_count=True)
                return
            vm_clean_title = str((vision_meta or {}).get("title") or "").strip()
            vm_clean_summary = sanitize_vision_summary(
                (vision_meta or {}).get("summary") or vm_clean_title
            )
            _w().update_status(
                material_id,
                "ready",
                _w().extractors.OCR_EMPTY_NOTE,
                indexing_notice_code="ocr_empty",
                sync_chunk_count=True,
                vision_summary=vm_clean_summary,
                vision_meta=_build_vision_meta_payload(vision_meta, vm_clean_title),
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
            _refresh_applicability_best_effort(material_id)
            return

        auto_approve_sanitized = (
            sanitized_ok_for_publish
            and anonymous
            and str(context.get("uploader_kind") or "").strip().lower() == "scraper"
            and not vision_gated
            and not manual_approved
            and not _is_locked_quarantine(context)
            and _current_moderation(context) != "rejected"
        )
        _w()._index_text(
            material_id,
            storage_key,
            extracted_text,
            note,
            anonymous=anonymous,
            skip_metadata_llm=(skip_llm or is_upgraded_clean_reindex),
            skip_naming_llm=is_upgraded_clean_reindex,
            vision_meta=vision_meta,
            approve_moderation=(
                (
                    bool(vision_meta)
                    and not bool((vision_meta or {}).get("needs_review"))
                    and not manual_approved
                    and not _is_locked_quarantine(context)
                )
                or auto_approve_sanitized
            ),
            file_id=file_id,
            file_count=file_count,
            source_kind=computed_source_kind,
            page_count=computed_page_count,
        )

    except SoftTimeLimitExceeded:
        # Фаза 20: не оставляем аномальный файл `failed` из-за таймаута до
        # индексации: он скачивается, а повторный reprocess попробует снова.
        logger.warning(
            "Материал %s: мягкий лимит времени до индексации — помечаю ready с пометкой",
            material_id,
        )
        _w().update_status(material_id, "ready", SOFT_TIME_LIMIT_NOTE)
    except Exception as exc:  # noqa: BLE001 — транзиентный сбой отдаём на Celery retry
        if reraise_transient and _is_transient_worker_error(exc):
            raise
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        _w().update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])


def _run_bound_index_task(task, material_id: int, storage_key: str) -> None:  # noqa: ANN001
    """Обёртка bound-задачи Celery: Redis-лок на `material_id` и авто-ретраи."""
    retries = int(getattr(getattr(task, "request", None), "retries", 0) or 0)
    max_retries = int(getattr(task, "max_retries", INDEX_TASK_MAX_RETRIES) or INDEX_TASK_MAX_RETRIES)

    acquired, lock_token = _w()._acquire_material_lock(material_id)
    if not acquired:
        if retries < max_retries:
            logger.warning(
                "Материал %s: задача уже выполняется другим воркером — retry %d/%d через %ds",
                material_id,
                retries + 1,
                max_retries,
                MATERIAL_LOCK_RETRY_DELAY,
            )
            raise task.retry(
                exc=MaterialLockBusyError(f"material {material_id} is locked"),
                countdown=MATERIAL_LOCK_RETRY_DELAY,
            )
        logger.warning(
            "Материал %s: лок занят после %d попыток — пропускаю дубликат задачи",
            material_id,
            max_retries,
        )
        return

    try:
        _w()._process(material_id, storage_key, reraise_transient=(retries < max_retries))
    except Exception as exc:  # noqa: BLE001
        if retries < max_retries and _is_transient_worker_error(exc):
            countdown = _retry_countdown(retries)
            logger.warning(
                "Материал %s: транзиентный сбой (%s: %s) — retry %d/%d через %ds",
                material_id,
                type(exc).__name__,
                exc,
                retries + 1,
                max_retries,
                countdown,
            )
            raise task.retry(exc=exc, countdown=countdown)
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        _w().update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])
    finally:
        _w()._release_material_lock(material_id, lock_token)
