"""Celery-воркер индексации, OCR, Vision и санитизации — фасад (W5-02 / P2-02)."""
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

from celery import Celery
from celery.signals import worker_ready

from .services.worker_doc_convert import purge_orphaned_lo_temps
from .worker_helpers import (
    BULK_FAST_QUEUE,
    DEFAULT_VISIBILITY_TIMEOUT,
    EMBED_BATCH_SIZE,
    INDEX_SOFT_TIME_LIMIT,
    INDEX_TASK_MAX_RETRIES,
    INDEX_TIME_LIMIT,
    LOCKED_QUARANTINE_NOTE_PREFIXES,
    MATERIAL_LOCK_PREFIX,
    MATERIAL_LOCK_RETRY_DELAY,
    MAX_EMBED_CHUNKS,
    MAX_INDEX_CHUNKS,
    MEDIA_TAGS,
    MIN_TEXT_CHARS,
    NO_EMBED_BATCH_SIZE,
    OCR_DPI,
    OCR_LANG,
    OCR_MAX_PAGES,
    PDF_COVER_RECHECK_PAGES,
    PDF_RECHECK_PROMPT,
    PRIVACY_RESIDUAL_NOTE,
    SOFT_TIME_LIMIT_NOTE,
    STUDENT_UPLOADER_KINDS,
    VISION_META_MIN_CONFIDENCE,
    VISION_PDF_REVIEW_NOTE,
    VISION_PENDING_NOTE,
    VISION_PII_JOURNAL_NOTE,
    VISION_PII_RESIDUAL_NOTE,
    VISIBILITY_TIMEOUT,
    _ORIG_SPLIT_TEXT,
    _resolve_visibility_timeout,
    MaterialLockBusyError,
    _acquire_material_lock,
    _release_material_lock,
    _retry_countdown,
    _is_transient_worker_error,
    _db_engine,
    classify_indexing_notice_code,
    should_apply_vision_title,
    _build_vision_meta_payload,
    _extract_page_count_from_tags,
    _detect_source_kind,
    update_status,
    _download,
    _material_tags,
    _material_context,
    _resolve_file_info,
    _has_other_file_chunks,
    _annotate_chunks_with_pages,
    _strip_context_header,
    _refresh_multifile_material_text,
)
from .worker_moderation import (
    _set_moderation_status,
    is_student_source,
    _current_moderation,
    is_manually_approved,
    _set_pending_if_unmoderated,
    _is_pii_quarantined,
    _is_locked_quarantine,
    _quarantine_pii,
    _sanitize_vision_text,
    _finish_skipped,
    _reject_ugc_material,
    _reject_non_educational,
)
from .worker_sanitization import (
    _resolve_file_record,
    _is_sanitizer_pending_note,
    _upload_clean_and_previews,
    _sanitize_quarantined_file,
)
from .worker_vision import (
    _resolve_vision_subject,
    vision_meta_priority,
    _resolve_vision_teacher,
    _vision_pdf_cover_rescue,
    _vision_for_material,
)
from .worker_indexing import _index_text
from .worker_pipeline import _process, _run_bound_index_task


celery_app = Celery("hub", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    # At-least-once: задача подтверждается после выполнения.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    # W0-03 (P0-01): результаты задач не читаются — отключаем накопление
    # `celery-task-meta-*` в Redis (256m) и сбрасываем фрагментацию RAM каждые 100 задач.
    task_ignore_result=True,
    task_store_errors_even_if_ignored=False,
    worker_max_tasks_per_child=100,
    # Реальный PDF на 800 чанков индексируется ~15 минут; час — с запасом.
    task_time_limit=3600,
    task_soft_time_limit=3300,
    broker_connection_retry_on_startup=True,
    # Фаза 23 (P1-1): прерванная при рестарте воркера задача (`unacked`) должна
    # возвращаться в работу через 15 минут, а не через дефолтный час Celery.
    broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT},
    # Фаза 18: две очереди приоритетов. `high` — живые пользователи (сайт/бот),
    # `bulk` — фоновый scraper, тяжёлый OCR, backfill и автохил. Дефолт `high`;
    # старые сообщения из очереди `celery` продолжает слушать worker (-Q high,celery).
    task_default_queue="high",
    task_routes={
        "app.worker.process_document": {"queue": "high"},
        "app.worker.process_pdf_file": {"queue": "high"},
        "app.worker.health_ping": {"queue": "high"},
    },
)

# Батч эмбеддингов: реальные PDF МАИ дают 400–900 чанков, поштучный encode()
# на CPU занимает ~14 с на чанк. Пачка из 16 ускоряет обработку на порядок.


@celery_app.task(
    bind=True,
    max_retries=INDEX_TASK_MAX_RETRIES,
    name="app.worker.process_document",
    soft_time_limit=INDEX_SOFT_TIME_LIMIT,
    time_limit=INDEX_TIME_LIMIT,
)
def process_document(self, material_id: int, storage_key: str) -> None:
    """Единая точка индексации: PDF, DOCX, TXT/MD + честная пометка для .doc."""
    _run_bound_index_task(self, material_id, storage_key)


def enqueue_process_document(
    material_id: int, storage_key: str, *, queue: str = "high"
) -> None:
    """Ставит индексацию в очередь приоритета (`high`, `bulk-fast` или `bulk`)."""
    q = str(queue or "").strip().lower()
    target = q if q in ("bulk", "bulk-fast") else "high"
    process_document.apply_async(args=[int(material_id), str(storage_key)], queue=target)


@worker_ready.connect
def _on_worker_ready(**_kwargs) -> None:
    """Очищает осиротевшие каталоги/файлы LibreOffice `/tmp/lo_*` при старте воркера."""
    removed = purge_orphaned_lo_temps()
    if removed:
        logger.info("worker_ready: очищено осиротевших /tmp/lo_*: %d", removed)


@celery_app.task(
    bind=True,
    max_retries=INDEX_TASK_MAX_RETRIES,
    name="app.worker.process_pdf_file",
    soft_time_limit=INDEX_SOFT_TIME_LIMIT,
    time_limit=INDEX_TIME_LIMIT,
)
def process_pdf_file(self, material_id: int, storage_key: str) -> None:
    """Совместимость: в очереди Redis могли остаться задачи со старым именем."""
    _run_bound_index_task(self, material_id, storage_key)


@celery_app.task(name="app.worker.health_ping")
def health_ping() -> str:
    """Диагностическая задача без БД/сети (проверка живой очереди и task_ignore_result)."""
    return "pong"
