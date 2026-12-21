"""Celery-воркер: индексация файлов материала (PDF/DOCX/TXT → чанки + эмбеддинги).

Пайплайн одного файла:
1. скачать объект из MinIO;
2. определить формат (`app.services.extractors`) и извлечь текст
   (для PDF — с OCR-фолбэком на первые страницы);
3. почистить текст, вытащить метаданные через LLM, нарезать на чанки;
4. записать чанки пачками (короткие транзакции, без «idle in transaction»);
5. проставить `status` + `error_message` в `materials`.

Правила проекта, которые здесь соблюдаются:
* транзакция не держится во время эмбеддингов/HTTP (метаданные коммитятся сразу,
  чанки пишутся пачками по 16 — прогресс виден в БД, локов нет);
* тексты чистятся от NUL и C0 до записи (PostgreSQL такие байты не принимает);
* `acks_late` + `reject_on_worker_lost`: если воркер перезапустили/уронили,
  задача вернётся в очередь, а не потеряется (так в декабре 2026 «пропали» 8 PDF);
* `.doc` (Word 97-2003) не индексируется — в образе нет конвертера. Материал
  получает `status='ready'` + честную пометку в `error_message`, файл доступен
  для скачивания. `python-docx` тоже нет, поэтому DOCX читается стандартной
  библиотекой (`zipfile` + XML) — тяжёлый образ с PyTorch не пересобираем.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone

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

#: Дефолт `visibility_timeout` Redis-брокера Celery (15 минут).
DEFAULT_VISIBILITY_TIMEOUT = 900


def _resolve_visibility_timeout(cfg: object = settings) -> int:
    """Читает `celery_visibility_timeout` (фолбэк на env `CELERY_VISIBILITY_TIMEOUT`/`VISIBILITY_TIMEOUT`), >= 300 с."""
    raw = getattr(cfg, "celery_visibility_timeout", None)
    if (
        cfg is settings
        and "CELERY_VISIBILITY_TIMEOUT" not in os.environ
        and os.environ.get("VISIBILITY_TIMEOUT")
    ):
        raw = os.environ.get("VISIBILITY_TIMEOUT")
    if raw in (None, ""):
        raw = os.environ.get("CELERY_VISIBILITY_TIMEOUT") or os.environ.get(
            "VISIBILITY_TIMEOUT"
        )
    try:
        value = int(raw) if raw not in (None, "") else DEFAULT_VISIBILITY_TIMEOUT
    except (TypeError, ValueError):
        value = DEFAULT_VISIBILITY_TIMEOUT
    return max(300, value)


#: Фаза 23 (P1-1) + W0-03 (P0-01): за сколько секунд Redis возвращает в очередь
#: задачу, которую взял и не подтвердил упавший/перезапущенный воркер.
VISIBILITY_TIMEOUT = _resolve_visibility_timeout()

#: Пометка материала, чей текст не удалось полностью обезличить: файл отдаётся,
#: но в RAG он не попадает (аудит 11.12.2026, P0-1).
PRIVACY_RESIDUAL_NOTE = (
    "Студенческий материал: остаточные персональные данные не удалены — "
    "индексация пропущена, файл доступен для скачивания."
)

#: Мягкий лимит времени сработал ДО индексации (OCR/чистка): не оставляем
#: материал `failed` — файл доступен, индексация будет повторена при reprocess.
SOFT_TIME_LIMIT_NOTE = (
    "Мягкий лимит времени обработки: индексация не завершена, файл доступен для скачивания."
)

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
EMBED_BATCH_SIZE = 16
# Фаза 20: защита от аномальных файлов (4000+ чанков на CPU). Эмбеддинги
# считаем только для первых `MAX_EMBED_CHUNKS` чанков; остальные сохраняются
# с `embedding IS NULL` (поиск по `search_tsv` работает). Сверх
# `MAX_INDEX_CHUNKS` строки чанков не пишем вовсе — сам файл,
# `content_text` и `materials.search_tsv` остаются полными.
MAX_EMBED_CHUNKS = max(1, int(getattr(settings, "max_embed_chunks", 1500) or 1500))
MAX_INDEX_CHUNKS = max(
    MAX_EMBED_CHUNKS, int(getattr(settings, "max_index_chunks", 5000) or 5000)
)
# Таймауты задач индексации (в `.env`: INDEX_TASK_SOFT_TIME_LIMIT/TIME_LIMIT).
# Фаза 24 (аудит P1-1): жёстко согласованы с `VISIBILITY_TIMEOUT=900`. Пока
# софт-лимит был 1800 с, а `visibility_timeout` — 900 с, Redis через 15 минут
# считал задачу потерянной и переотдавал её второму воркеру (лишняя OCR/Vision-
# работа). Теперь задача гарантированно завершается раньше visibility timeout.
INDEX_SOFT_TIME_LIMIT = min(
    VISIBILITY_TIMEOUT - 60,
    max(60, int(getattr(settings, "index_task_soft_time_limit", 840) or 840)),
)
INDEX_TIME_LIMIT = min(
    VISIBILITY_TIMEOUT - 20,
    max(
        INDEX_SOFT_TIME_LIMIT + 20,
        int(getattr(settings, "index_task_time_limit", 880) or 880),
    ),
)
NO_EMBED_BATCH_SIZE = 200
# OCR фото/сканов: страницы рендерятся и распознаются ПО ОДНОЙ (пик RAM — одна
# страница). Для скана без текстового слоя длиннее OCR_MAX_SCAN_PAGES страниц
# распознаём только первые N (защита от OCR-бомб), PDF сохраняется целиком.
OCR_MAX_PAGES = max(1, int(getattr(settings, "ocr_max_scan_pages", 25) or 25))
OCR_LANG = str(getattr(settings, "worker_ocr_lang", "rus+eng") or "rus+eng")
OCR_DPI = max(100, int(getattr(settings, "worker_ocr_dpi", 200)))
# Меньше символов — считаем, что текстового слоя нет и нужен OCR.
MIN_TEXT_CHARS = 100

#: Фаза 21: теги фото/сканов — обязательный Vision-гейт и карантин до вердикта.
MEDIA_TAGS = frozenset({"photo-material", "scan-material"})
#: Пометка материала, который остался `pending`: Vision не дал вердикт
#: (дневной лимит `VISION_MAX_CALLS_PER_DAY`, сбой API или Vision выключен).
VISION_PENDING_NOTE = (
    "Фото/скан ожидает проверки DeepSeek Vision: авто-публикация приостановлена "
    "(лимит Vision или недоступность API)."
)
#: Фаза 22: порог уверенности Vision, с которого его метаданные имеют приоритет
#: над эвристиками scraper (название ветки форума/файла, предмет из ветки ТГ).
#: Ниже порога старые метаданные не перезаписываются.
VISION_META_MIN_CONFIDENCE = 0.55
#: Фаза 23 (P2-6): сколько страниц PDF перепроверять, если первые страницы
#: Vision принял за логотип/обложку (и сколько страниц «смотрим» за раз).
PDF_COVER_RECHECK_PAGES = 2
#: Пометка для ручной проверки: PDF не удалён по вердикту обложки, но и не
#: опубликован автоматически. Маркер `AI Vision:` исключает повторный выбор
#: Vision-аудитом (см. `scraper.repository.VISION_AUDIT_CANDIDATES_SQL`).
VISION_PDF_REVIEW_NOTE = (
    "AI Vision: первые страницы PDF похожи на обложку/логотип, но в остальном "
    "тексте есть учебный материал — требуется ручная проверка."
)
PDF_RECHECK_PROMPT = (
    "Это следующие страницы того же PDF-документа (первая страница — обложка). "
    "Определи, есть ли на них учебный материал: конспект, лекция, формулы, задачи, "
    "чертежи. Ответ — строго JSON по схеме."
)
#: W0-01 (P0-07): Vision вычитал персональный журнал посещаемости/оценок.
VISION_PII_JOURNAL_NOTE = "AI Vision: карантин ПДн (журнал посещаемости/оценок)"
#: W0-01 (P0-07): в описании Vision студенческого материала остались ПДн.
VISION_PII_RESIDUAL_NOTE = "AI Vision: карантин ПДн (остаточные персональные данные в описании)"
#: Источники студенческих загрузок (UGC): полная очистка, как для `anonymous-source`.
STUDENT_UPLOADER_KINDS = frozenset({"web", "bot"})
#: Префиксы автоматических решений модерации (не ручной approve администратора).
AUTO_MODERATION_NOTE_PREFIXES = (
    "AI ",
    "AI-",  # «AI-аудит UGC: учебный материал (…)» — авто-одобрение UGC-аудитом
    "Фото/скан:",
    "Опубликовано без модерации",
)

#: Префиксы принудительного карантина: воркер не снимает его авто-одобрением.
PII_QUARANTINE_NOTE_PREFIXES = (
    "W0-01:",
    "AI Vision: карантин ПДн",
    "Карантин ПДн:",
    "Карантин санитайзера:",
)
LOCKED_QUARANTINE_NOTE_PREFIXES = (
    *PII_QUARANTINE_NOTE_PREFIXES,
    "auto-quarantine:",
    "Карантин ",
)

#: W2-02a (P2-08 / B-2.4): точные заметки причин сбоя Vision.
VISION_ERROR_NOTES: dict[str, str] = {
    "quota_exhausted": "AI Vision [quota_exhausted]: дневной лимит Vision исчерпан, проверка отложена.",
    "disabled": "AI Vision [disabled]: сервис Vision отключён или нет доступа.",
    "bad_json": "AI Vision [bad_json]: получен невалидный ответ модели, требуется повторная проверка.",
    "no_images": "AI Vision [no_images]: не удалось подготовить страницы для проверки.",
    "transient": "AI Vision [transient]: временный сбой API Vision.",
}
RESIDUAL_PII_QUARANTINE_NOTE = "Карантин ПДн: остаточные ПДн после очистки"
SANITIZE_PENDING_NOTE_PREFIX = "Ожидает обезличивания"
_VISUAL_PREVIEW_EXTS = frozenset({"pdf", "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"})

#: W1-04 (P1-06 / B-2.3): распределённый лок и авто-ретраи задач индексации.
MATERIAL_LOCK_PREFIX = "lock:index_material:"
MATERIAL_LOCK_RETRY_DELAY = 20
INDEX_TASK_MAX_RETRIES = 3
_RELEASE_LOCK_LUA = (
    'if redis.call("get", KEYS[1]) == ARGV[1] then '
    'return redis.call("del", KEYS[1]) else return 0 end'
)
_TRANSIENT_S3_CODES = frozenset(
    {"InternalError", "SlowDown", "ServiceUnavailable", "RequestTimeout", "OperationAborted"}
)
_TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_TRANSIENT_PG_SQLSTATES = frozenset(
    {"40P01", "40001", "55P03", "57P01", "57P02", "57P03", "08000", "08003", "08006"}
)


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


def _retry_countdown(retries: int) -> int:
    """Экспоненциальный countdown для Celery retry (15s, 30s, 60s, ..., <= 180s)."""
    return min(180, 15 * (2 ** max(0, int(retries))))


def _is_transient_worker_error(exc: BaseException) -> bool:
    """Классификатор временных сбоев, при которых задачу стоит повторить (P1-06)."""
    if isinstance(
        exc,
        (SoftTimeLimitExceeded, ValueError, TypeError, KeyError, FileNotFoundError),
    ):
        return False
    if isinstance(exc, vision.VisionTransientError):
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


_engine = None


def _db_engine():
    """Один sync-engine на процесс (раньше создавался на каждый вызов статуса)."""
    global _engine
    if _engine is None:
        sync_url = settings.database_url.replace(
            "postgresql+asyncpg://", "postgresql+psycopg2://"
        )
        _engine = create_engine(
            sync_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={"options": "-c statement_timeout=30000"},
        )
    return _engine


_UNSET = object()
_VISION_VALID_SOURCE_KINDS = frozenset({"digital", "photo", "scan", "handwritten", "slides", "archive"})
_VISION_LOW_CONF_THRESHOLD = 0.35
_VISION_HIGH_CONF_THRESHOLD = 0.70
_VISION_CONF_DELTA = 0.20


def classify_indexing_notice_code(
    note: str | None, *, status: str = "ready"
) -> str | None:
    """W2-03: маппинг внутренней пометки/ошибки в стабильный `indexing_notice_code`."""
    raw = str(note or "").strip()
    st = str(status or "ready").strip().lower()
    if not raw:
        return "processing_failed" if st == "failed" else None
    low = raw.lower()
    if "текст на изображении не распознан" in low or "текст не извлечён" in low:
        return "ocr_empty"
    if "распознан ocr только на первых" in low:
        return "ocr_partial_5p"
    if "формат .doc" in low:
        return "doc_legacy"
    if "формат файла не поддерживается" in low:
        return "unsupported_format"
    if st == "failed" or "мягкий лимит времени обработки" in low or "не осталось валидных чанков" in low:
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
        "model": str(vision_meta.get("model") or getattr(settings, "vision_model", "") or "deepseek-flash")[:80],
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
    if "photo-material" in tag_set or kind == extractors.KIND_IMAGE:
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


# Обратная совместимость: воркер исторически экспортировал эти функции.
clean_extracted_text = extractors.clean_extracted_text
split_text = extractors.split_text
_ORIG_SPLIT_TEXT = extractors.split_text


def _download(storage_key: str) -> bytes:
    response = storage.client().get_object(settings.minio_bucket, storage_key)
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
                        SELECT m.title, m.description, m.discipline, m.type, m.course,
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


# W2-01 (P1-07, B-2.3, B-4.2): многофайловая индексация и метаданные чанков.
_PAGE_MARKER_RE = re.compile(r"---\s*Страница\s+(\d+)\s*---", re.IGNORECASE)
_CONTEXT_HEADER_PREFIX_RE = re.compile(r"^Предмет:\s*[^\n]+\.\s*Документ:\s*[^\n]+\.\n\n")


def _resolve_file_info(material_id: int, storage_key: str | None) -> tuple[int | None, int]:
    """Возвращает `(file_id, file_count)` из `material_files` для `(material_id, storage_key)`."""
    if not storage_key:
        return None, 0
    try:
        with _db_engine().begin() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT
                        (SELECT id FROM material_files
                          WHERE material_id = :mid AND storage_key = :key
                          ORDER BY id LIMIT 1) AS file_id,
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
        with _db_engine().begin() as conn:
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
    return extractors.strip_chunk_header(content)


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
    agg_text = "\n\n".join(parts)[: extractors.MAX_EXTRACT_CHARS] if parts else fallback_text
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


# OCR-логика вынесена в `app.services.image_ocr` (без torch): постраничный
# рендер PDF, `--- Страница N ---` и устойчивость к пустым/битым листам.


def _set_moderation_status(
    material_id: int,
    moderation_status: str,
    note: str | None = None,
    *,
    moderated: bool = False,
) -> None:
    """Ставит `moderation_status`/`moderation_note` (без падения воркера).

    W0-01 (P1-08): `rejected` — финальное решение, воркер его не перезаписывает.
    """
    try:
        sets = ["moderation_status = :st", "moderation_note = :note", "updated_at = now()"]
        if moderated:
            sets.append("moderated_at = now()")
        with _db_engine().begin() as conn:
            conn.execute(
                text(
                    f"UPDATE materials SET {', '.join(sets)} WHERE id = :id "
                    "AND COALESCE(moderation_status, '') <> 'rejected'"
                ),
                {
                    "st": str(moderation_status)[:20],
                    "note": (str(note)[:500] if note else None),
                    "id": material_id,
                },
            )
    except Exception as exc:  # noqa: BLE001 — модерация не должна ронять воркер
        logger.error(
            "Не удалось обновить модерацию материала %s на %s: %s",
            material_id,
            moderation_status,
            exc,
        )


def is_student_source(tags: list[str] | None, uploader_kind: str | None) -> bool:
    """W0-01 (P0-09): студенческий источник — `anonymous-source` ИЛИ загрузка web/бот."""
    kind = str(uploader_kind or "").strip().lower()
    return is_anonymous_material(tags) or kind in STUDENT_UPLOADER_KINDS


def _current_moderation(context: dict | None) -> str:
    """Текущий `moderation_status` из контекста материала ('' — неизвестен)."""
    return str((context or {}).get("moderation_status") or "").strip().lower()


def is_manually_approved(context: dict | None) -> bool:
    """W0-01 (P1-08): `approved` вручную (админ), а не авто-вердиктом Vision/UGC-аудита.

    Ручным считаем `approved`, если загрузил админ, либо есть `moderated_at` и
    пометка не начинается с автоматических префиксов (`AI …`, `Фото/скан:`).
    Пустая пометка ручным решением НЕ считается: ручной approve всегда пишет
    note (`Одобрено модератором` по умолчанию), а soak-сброс 17.12.2026 обнулил
    `AI Vision:` у авто-одобренных scraper-материалов (188 строк с `moderated_at`).
    """
    ctx = context or {}
    if _current_moderation(ctx) != "approved":
        return False
    if str(ctx.get("uploader_kind") or "").strip().lower() == "admin":
        return True
    note = str(ctx.get("moderation_note") or "").strip()
    return (
        ctx.get("moderated_at") is not None
        and bool(note)
        and not note.startswith(AUTO_MODERATION_NOTE_PREFIXES)
    )


def _set_pending_if_unmoderated(material_id: int, note: str, context: dict | None) -> None:
    """Карантин `pending` только для ещё не решённых материалов (P1-08).

    Уже `approved` (ручной или авто) и `rejected` при reprocess / недоступности
    Vision не прячем и не «воскрешаем».
    """
    if _current_moderation(context) in ("approved", "rejected"):
        logger.info(
            "Материал %s: статус модерации %s сохранён (pending не ставится)",
            material_id,
            _current_moderation(context),
        )
        return
    _set_moderation_status(material_id, "pending", note)


def _is_pii_quarantined(context: dict | None) -> bool:
    """Материал закрыт в карантине ПДн — фоновый reprocess/Vision его не публикует."""
    ctx = context or {}
    if _current_moderation(ctx) != "pending":
        return False
    note = str(ctx.get("moderation_note") or "").strip()
    return note.startswith(PII_QUARANTINE_NOTE_PREFIXES)


def _is_locked_quarantine(context: dict | None) -> bool:
    """Материал в принудительном карантине (ПДн или жалоба) — авто-approve запрещён."""
    ctx = context or {}
    if _current_moderation(ctx) != "pending":
        return False
    note = str(ctx.get("moderation_note") or "").strip()
    return note.startswith(LOCKED_QUARANTINE_NOTE_PREFIXES)


def _quarantine_pii(material_id: int, note: str, context: dict | None) -> bool:
    """Карантин ПДн (P0-07): `pending`, кроме ручного `approved` и `rejected`.

    Возвращает True, если статус переведён в `pending` (при этом старые чанки удаляются).
    """
    if _current_moderation(context) == "rejected" or is_manually_approved(context):
        logger.warning(
            "Материал %s: карантин ПДн не применён — решение модератора (%s) сохранено",
            material_id,
            _current_moderation(context),
        )
        return False
    _set_moderation_status(material_id, "pending", note)
    try:
        with _db_engine().begin() as conn:
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("UPDATE materials SET chunk_count = 0 WHERE id = :id"),
                {"id": material_id},
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось очистить чанки карантина ПДн материала %s: %s", material_id, exc)
    return True


def _sanitize_vision_text(
    title: str, summary: str, *, student_source: bool
) -> tuple[str, str]:
    """Полная очистка `vision_title`/`vision_summary` ДО любой записи (P0-07, W2-03)."""
    title_value = material_naming.extract_legacy_title_tags(str(title or "")).clean_title
    summary_value = str(summary or "").replace("\x00", "").strip()
    if student_source:
        if title_value:
            title_value = censor_mask(sanitize_title(title_value))
        if summary_value:
            summary_value = censor_mask(sanitize_text(summary_value, strict=True))
    else:
        title_value = censor_mask(sanitize_student_pii(title_value))
        summary_value = censor_mask(sanitize_student_pii(summary_value))
    title_value = re.sub(r"\s+", " ", title_value).strip()
    summary_value = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", summary_value)
    summary_value = re.sub(r"\s+", " ", summary_value).strip()
    return title_value, summary_value[:600]


def _finish_skipped(material_id: int) -> None:
    """Снимает `processing`, не трогая модерацию и `error_message` (rejected при reprocess)."""
    try:
        with _db_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', updated_at = now() "
                    "WHERE id = :id AND status = 'processing'"
                ),
                {"id": material_id},
            )
    except Exception as exc:  # noqa: BLE001 — статус не должен ронять воркер
        logger.error("Не удалось снять processing у материала %s: %s", material_id, exc)


def _resolve_file_record(material_id: int, storage_key: str | None) -> dict | None:
    """Читает строку `material_files` для `(material_id, storage_key)` (W2-02a)."""
    if not storage_key:
        return None
    try:
        with _db_engine().begin() as conn:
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
    storage.upload(clean_key, res.clean_bytes, res.mime_type or "application/octet-stream")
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
                        storage.upload(p_key, webp_bytes, "image/webp")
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
    engine = _db_engine()
    if not res.ok or res.clean_bytes is None:
        safe_status = res.status if res.status in ("failed", "manual_review") else "failed"
        safe_note = str(res.note or "redact_error")[:500]
        q_note = f"Карантин санитайзера: {safe_status} ({safe_note})"[:500]
        try:
            with engine.begin() as conn:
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
            _set_moderation_status(material_id, "pending", q_note)
        update_status(material_id, "ready", None)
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
            storage.remove(uk)
        raise

    if old_raw_key and old_raw_key != clean_key:
        drain_outbox_sync_best_effort(limit=20, engine=engine)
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


def _reject_ugc_material(material_id: int, reason: str) -> None:
    """Пакет F1 / W1-04 / W2-02a: отклоняет UGC-материал — удаление всех MinIO-объектов через Outbox."""
    reason_text = str(reason or "").strip()[:400] or "не учебный материал"
    note = f"AI-аудит UGC: {reason_text}"[:500]
    all_keys: list[str] = []
    engine = _db_engine()
    try:
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                    "FROM material_files WHERE material_id = :id"
                ),
                {"id": material_id},
            ).fetchall()
            file_dicts = []
            for r in rows:
                if hasattr(r, "_mapping"):
                    file_dicts.append(dict(r._mapping))
                elif isinstance(r, dict):
                    file_dicts.append(r)
                elif r:
                    file_dicts.append(
                        {
                            "id": r[0] if len(r) > 1 else None,
                            "storage_key": r[1] if len(r) > 1 else r[0],
                            "raw_storage_key": r[2] if len(r) > 2 else None,
                            "legacy_storage_key": r[3] if len(r) > 3 else None,
                            "preview_pages": r[4] if len(r) > 4 else 0,
                        }
                    )
            primary_keys, aux_keys = collect_file_minio_keys(file_dicts)
            all_keys = primary_keys + aux_keys
            conn.execute(
                text("DELETE FROM material_files WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM material_phashes WHERE material_id = :id"),
                {"id": material_id},
            )
            for key in all_keys:
                stage_delete_minio_object_sync(
                    conn,
                    storage_key=key,
                    material_id=material_id,
                    reason="ugc_audit_reject",
                )
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', moderation_status = 'rejected', "
                    "moderation_note = :note, error_message = :note, "
                    "indexing_notice_code = NULL, chunk_count = 0, "
                    "moderated_at = now(), updated_at = now() WHERE id = :id"
                ),
                {"note": note, "id": material_id},
            )
    except Exception as exc:  # noqa: BLE001 — сбой БД не должен ронять воркер
        logger.error("AI-аудит UGC: не удалось отклонить материал %s: %s", material_id, exc)
        return
    bump_ai_cache_epoch_sync()
    if all_keys:
        drain_outbox_sync_best_effort(limit=max(20, len(all_keys)), engine=engine)
    logger.info(
        "AI-аудит UGC: материал %s отклонён (%s); поставлено удалений MinIO в outbox: %s",
        material_id,
        note,
        len(all_keys),
    )


def _reject_non_educational(
    material_id: int, reason: str, *, note_prefix: str = "AI Vision"
) -> None:
    """Отклоняет неучебное фото/скан по вердикту Vision — удаление всех MinIO-объектов через Outbox."""
    reason_text = str(reason or "").strip()[:400] or "неучебный контент"
    prefix = str(note_prefix or "AI Vision").strip() or "AI Vision"
    note = f"{prefix}: {reason_text}"[:500]
    all_keys: list[str] = []
    engine = _db_engine()
    try:
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                    "FROM material_files WHERE material_id = :id"
                ),
                {"id": material_id},
            ).fetchall()
            file_dicts = []
            for r in rows:
                if hasattr(r, "_mapping"):
                    file_dicts.append(dict(r._mapping))
                elif isinstance(r, dict):
                    file_dicts.append(r)
                elif r:
                    file_dicts.append(
                        {
                            "id": r[0] if len(r) > 1 else None,
                            "storage_key": r[1] if len(r) > 1 else r[0],
                            "raw_storage_key": r[2] if len(r) > 2 else None,
                            "legacy_storage_key": r[3] if len(r) > 3 else None,
                            "preview_pages": r[4] if len(r) > 4 else 0,
                        }
                    )
            primary_keys, aux_keys = collect_file_minio_keys(file_dicts)
            all_keys = primary_keys + aux_keys
            conn.execute(
                text("DELETE FROM material_files WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM material_phashes WHERE material_id = :id"),
                {"id": material_id},
            )
            for key in all_keys:
                stage_delete_minio_object_sync(
                    conn,
                    storage_key=key,
                    material_id=material_id,
                    reason="vision_reject",
                )
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', moderation_status = 'rejected', "
                    "moderation_note = :note, error_message = :note, "
                    "indexing_notice_code = NULL, chunk_count = 0, "
                    "moderated_at = now(), updated_at = now() WHERE id = :id"
                ),
                {"note": note, "id": material_id},
            )
    except Exception as exc:  # noqa: BLE001 — сбой БД не должен ронять воркер
        logger.error("Vision: не удалось отклонить материал %s: %s", material_id, exc)
        return
    bump_ai_cache_epoch_sync()
    if all_keys:
        drain_outbox_sync_best_effort(limit=max(20, len(all_keys)), engine=engine)
    logger.info(
        "Vision: материал %s отклонён (%s); поставлено удалений MinIO в outbox: %s",
        material_id,
        note,
        len(all_keys),
    )


def _resolve_vision_subject(hint: str | None) -> tuple[int | None, str]:
    """Бесплатный матч subject_hint из Vision по справочнику `subjects` (без LLM)."""
    value = str(hint or "").strip()
    if not value:
        return None, ""
    try:
        with _db_engine().begin() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT s.id, s.canonical_name
                    FROM subjects s
                    WHERE lower(s.canonical_name) = lower(:hint)
                       OR EXISTS (
                           SELECT 1 FROM jsonb_array_elements_text(
                               COALESCE(s.aliases, '[]'::jsonb)
                           ) AS alias
                           WHERE lower(alias) = lower(:hint)
                       )
                    ORDER BY s.id
                    LIMIT 1
                    """
                ),
                {"hint": value},
            ).fetchone()
    except Exception as exc:  # noqa: BLE001 — матч подсказки не обязателен
        logger.warning("Vision: не удалось сопоставить subject_hint %r: %s", value, exc)
        return None, ""
    if row:
        return int(row[0]), str(row[1] or "")
    return None, ""


def vision_meta_priority(vision_meta: dict | None) -> bool:
    """Приоритет метаданных Vision над эвристиками scraper (Фаза 22).

    True только когда Vision дал учебный вердикт (`is_educational != False`) и
    уверенность не ниже `VISION_META_MIN_CONFIDENCE`. Ниже порога (или без
    вердикта) старые `title`/`subject_id`/`discipline`/`type`/`teacher`/
    `description` не перезаписываются.
    """
    if not vision_meta:
        return False
    if vision_meta.get("is_educational") is False or vision_meta.get("is_prohibited"):
        return False
    try:
        confidence = float(vision_meta.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return confidence >= VISION_META_MIN_CONFIDENCE


def _resolve_vision_teacher(
    hint: str | None, *, anonymous: bool
) -> tuple[str | None, int | None]:
    """Сверка `teacher_hint` Vision со справочником `teachers` (без LLM).

    Для `anonymous-source` подпись публикуется ТОЛЬКО при точном совпадении
    (фамилия + имя/инициалы, как в `services.teacher_verify.verify_author`):
    иначе вернётся `(None, None)` и старый `teacher` останется нетронутым.
    Для обычных материалов свободная строка допустима, но `teacher_id`
    заполняется только при подтверждённом совпадении.
    """
    value = clean_placeholder(hint or "")
    if not value:
        return None, None
    identity = parse_author(value)
    canonical: str | None = None
    teacher_id: int | None = None
    if identity is not None:
        try:
            with _db_engine().begin() as conn:
                rows = conn.execute(
                    text(
                        "SELECT id, full_name FROM teachers "
                        "WHERE lower(replace(coalesce(surname, ''), 'ё', 'е')) = :surname "
                        "ORDER BY id LIMIT 25"
                    ),
                    {"surname": identity.surname},
                ).fetchall()
            for row in rows:
                parsed = parse_author(str(row[1] or ""))
                if parsed is not None and same_person(identity, parsed):
                    canonical = str(row[1])
                    teacher_id = int(row[0])
                    break
        except Exception as exc:  # noqa: BLE001 — сверка не должна ронять воркер
            logger.warning("Vision: не удалось сверить teacher_hint %r: %s", value, exc)
    if canonical:
        return canonical, teacher_id
    if anonymous:
        return None, None
    return value, None


def _vision_pdf_cover_rescue(
    material_id: int,
    data: bytes,
    extracted_text: str,
    first_result: dict,
    *,
    pages_already_sent: int,
) -> dict | None:
    """Перепроверка многостраничного PDF, если Vision увидел только обложку.

    Возвращает:
    * новый результат Vision (учебный материал), если на страницах 2–3 нашёлся
      учебный контент;
    * копию `first_result` с `needs_review=True` и понятной пометкой, если
      Vision по-прежнему говорит «не учебный», но в тексте остальных страниц
      PDF уже есть содержательный учебный текст (не удаляем — `pending`);
    * `None` — ложного отказа по обложке нет, вердикт `rejected` остаётся.
    """
    # Пакет C: запрещённый контент (18+, насилие, наркотики, спам) не спасаем
    # ни перепроверкой страниц, ни содержательным текстом остальных страниц.
    if first_result.get("is_prohibited"):
        return None
    page_count = vision.pdf_page_count(data)
    if page_count < 2:
        return None
    extra_checked = False
    if page_count > max(1, int(pages_already_sent)):
        start_page = max(2, int(pages_already_sent) + 1)
        end_page = min(
            max(start_page + PDF_COVER_RECHECK_PAGES - 1, 2), page_count
        )
        extra_pages = vision.prepare_page_images(
            data,
            max_pages=max(1, end_page - start_page + 1),
            max_px=int(getattr(settings, "vision_max_image_px", 1280) or 1280),
            quality=int(getattr(settings, "vision_jpeg_quality", 75) or 75),
            is_pdf=True,
            first_page=start_page,
        )
        if extra_pages:
            extra_checked = True
            recheck = vision.describe_pages(extra_pages, user_text=PDF_RECHECK_PROMPT)
            if (
                recheck
                and recheck.get("is_educational") is not False
                and not recheck.get("is_prohibited")
                and (recheck.get("title") or recheck.get("summary"))
            ):
                recheck["pdf_cover_rescue"] = True
                return recheck
    tail_text = vision.text_beyond_first_page(extracted_text, skip_pages=1)
    if vision.is_substantive_text(tail_text):
        review = dict(first_result)
        review["needs_review"] = True
        review["review_note"] = VISION_PDF_REVIEW_NOTE
        review["review_pages_checked"] = extra_checked
        return review
    return None


def _vision_for_material(
    material_id: int,
    data: bytes,
    kind: str,
    extracted_text: str,
    context: dict,
    *,
    force_media: bool = False,
    is_scanned_pdf: bool | None = None,
    status_out: dict | None = None,
) -> dict | None:
    """DeepSeek Vision: двойной триггер + обязательный гейт для фото/сканов.

    `status_out` (опционально) получает `{"error_kind": ..., "detail": ..., "retryable": ...}`
    для классификации ошибок (W2-02a, P2-08, B-2.4).
    """
    is_image = kind == extractors.KIND_IMAGE
    if is_scanned_pdf is None:
        is_scanned_pdf = kind == extractors.KIND_PDF and image_ocr.pdf_is_scan(
            data, min_chars=MIN_TEXT_CHARS
        )
    subject_id = context.get("subject_id")
    should, reason = vision.vision_trigger(
        settings,
        is_image=is_image,
        is_scanned_pdf=is_scanned_pdf,
        ocr_text=extracted_text,
        subject_id=int(subject_id) if subject_id else None,
        force_media=bool(force_media or is_scanned_pdf),
    )
    if not should:
        logger.debug("Vision не нужен (материал %s): %s", material_id, reason)
        if status_out is not None and reason == "disabled":
            status_out.update({"error_kind": "disabled", "detail": reason, "retryable": False})
        return None
    pages = vision.prepare_page_images(
        data,
        max_pages=int(getattr(settings, "vision_max_pages", 2) or 2),
        max_px=int(getattr(settings, "vision_max_image_px", 1280) or 1280),
        quality=int(getattr(settings, "vision_jpeg_quality", 75) or 75),
        is_pdf=kind == extractors.KIND_PDF,
    )
    if not pages:
        if status_out is not None:
            status_out.update({"error_kind": "no_images", "detail": "empty pages", "retryable": False})
        return None
    title = str(context.get("title") or "").strip()[:200]
    user_text = (
        f"Подпись/название материала: {title}. Опиши учебный материал на изображении. "
        "Ответ — строго JSON по схеме."
        if title
        else "Опиши учебный материал на изображении. Ответ — строго JSON по схеме."
    )
    # Уважаем возможный мок `vision.describe_pages` в существующих тестах.
    if getattr(vision.describe_pages, "__module__", "") == vision.__name__:
        v_res = vision.describe_pages_detailed(pages, user_text=user_text)
        result = v_res.meta
        if status_out is not None:
            status_out.update(
                {
                    "error_kind": v_res.error_kind,
                    "detail": v_res.detail,
                    "retryable": v_res.retryable,
                }
            )
    else:
        result = vision.describe_pages(pages, user_text=user_text)
        if status_out is not None:
            status_out.update(
                {
                    "error_kind": "ok" if result else "bad_json",
                    "detail": "",
                    "retryable": False,
                }
            )
    if not result:
        return None
    if result.get("is_prohibited"):
        # Пакет C: запрещённый контент → принудительно не учебный, без rescue.
        result["is_educational"] = False
    if (
        result.get("is_educational") is False
        and not result.get("is_prohibited")
        and kind == extractors.KIND_PDF
    ):
        # Фаза 23 (P2-6): логотип/обложка на первых страницах ещё не повод
        # удалять весь PDF — перепроверяем страницы 2–3 и текст остальных страниц.
        rescued = _vision_pdf_cover_rescue(
            material_id,
            data,
            extracted_text,
            result,
            pages_already_sent=len(pages),
        )
        if rescued is not None:
            result = rescued
            logger.info(
                "Vision материал %s: PDF не отклонён по обложке (%s)",
                material_id,
                "needs_review" if result.get("needs_review") else "учебный контент далее",
            )
    subject_id, subject_name = _resolve_vision_subject(result.get("subject_hint"))
    result["subject_id"] = subject_id
    # Каноническое название из справочника, а если правила не сматчили подсказку —
    # сама подсказка Vision (она всё равно информативнее ветки форума).
    result["subject_name"] = subject_name or clean_placeholder(
        str(result.get("subject_hint") or "")
    )
    logger.info(
        "Vision материал %s: title=%r, type=%s, subject=%r, educational=%s, confidence=%s",
        material_id,
        result.get("title"),
        result.get("db_type"),
        result.get("subject_hint"),
        result.get("is_educational"),
        result.get("confidence"),
    )
    return result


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
    """Чистит текст, тянет метаданные, пишет чанки и ставит `ready`/`failed`.

    `approve_moderation=True` (вердикт Vision: учебный материал) переводит
    фото/скан из карантина `pending` в `approved` и ставит `moderated_at=now()`
    в той же транзакции, что и метаданные; `rejected` не воскрешается.
    """
    extracted_text = extractors.clean_extracted_text(extracted_text)
    # M-2: контакты (e-mail, телефоны, личные ссылки/ники) вырезаются из ВСЕХ
    # материалов — не только из студенческого архива. ФИО преподавателей
    # сохраняются: правило трогает только контакты и ссылки.
    extracted_text = mask_contacts(extracted_text)
    # W0-01 (P0-09): студенческий источник — `anonymous-source` ИЛИ загрузка
    # web/бот; остальным (практики/методички) — мягкая `sanitize_student_pii`.
    context = _material_context(material_id)
    if file_id is None and file_count == 0 and storage_key:
        file_id, file_count = _resolve_file_info(material_id, storage_key)
    is_multifile = bool(file_id is not None and file_count > 1)
    student_source = anonymous or (
        str(context.get("uploader_kind") or "").strip().lower() in STUDENT_UPLOADER_KINDS
    )
    if not student_source:
        extracted_text = sanitize_student_pii(extracted_text)

    if student_source:
        # Двойная защита (Фаза 6): scraper уже обезличил файл, но перед записью
        # чанков повторно вырезаем ФИО/контакты/ссылки/шифры групп. Если ПДн
        # остались — строгий проход; если и он не помог, чанки НЕ пишем вовсе
        # (аудит 11.12.2026, P0-1: «обезличено 8916 → 8916» было ложным успехом).
        before = len(extracted_text)
        extracted_text = sanitize_text(extracted_text)
        residual = residual_pii(extracted_text)
        if residual:
            extracted_text = sanitize_text(extracted_text, strict=True)
            residual = residual_pii(extracted_text)
        logger.info(
            "Материал %s: студенческий архив — текст обезличен (%s → %s симв.), остаток: %s",
            material_id,
            before,
            len(extracted_text),
            ",".join(residual) or "нет",
        )
        if residual:
            logger.warning(
                "privacy_residual material=%s categories=%s — чанки не записаны",
                material_id,
                ",".join(residual),
            )
            _quarantine_pii(material_id, RESIDUAL_PII_QUARANTINE_NOTE, context)
            update_status(material_id, "ready", PRIVACY_RESIDUAL_NOTE)
            return

    if not extracted_text.strip():
        logger.warning("Материал %s: текст не извлечён вообще", material_id)
        update_status(material_id, "failed", extractors.NO_TEXT_NOTE)
        return

    if skip_metadata_llm:
        # Материалы scraper уже классифицированы на этапе сбора, а
        # anonymous-source вообще не использует teacher из LLM. Повторный вызов
        # DeepSeek в фоне не делаем (см. app/services/metadata_policy.py).
        logger.info(
            "Материал %s: метаданные заданы scraper — LLM не вызывается", material_id
        )
        ai_meta: dict = {}
    else:
        logger.info("Анализ метаданных для материала %s...", material_id)
        ai_meta = extract_metadata_sync(
            extracted_text, provider=metadata_provider(settings.worker_llm_provider)
        )
    ai_title = clean_placeholder(ai_meta.get("title", ""))
    if ai_title and material_naming.is_noisy_title(ai_title):
        ai_title = ""
    ai_disc = clean_placeholder(ai_meta.get("discipline", ""))
    # Для студенческого источника преподавателя из LLM не берём: модель легко
    # подставит сюда автора-студента с титульника.
    ai_teacher = "" if student_source else clean_placeholder(ai_meta.get("teacher", ""))
    ai_course = normalize_course(ai_meta.get("course"))

    # --- Авто-нейминг (Фаза 7D-1): generic title / служебное описание → DeepSeek ---
    # Фон, под дневным стоп-краном (llm_budget); при наличии Vision-описания LLM
    # повторно не вызывается (экономия токенов).
    existing_title = str(context.get("title") or "")
    existing_description = str(context.get("description") or "")
    names = None
    if (
        not skip_naming_llm
        and material_naming.needs_naming(existing_title, existing_description)
        and not vision_meta
    ):
        names = material_naming.suggest_names(
            content_text=extracted_text,
            discipline=str(context.get("discipline") or ""),
            material_type=str(context.get("type") or "other"),
            filename=str(context.get("filename") or ""),
            course=context.get("course"),
            material_id=material_id,
        )
        logger.info(
            "Материал %s: авто-нейминг (%s) → «%s»", material_id, names.source, names.title
        )

    # Пакет F1: автоматический AI-аудит UGC. Студенческая загрузка лежит в
    # `pending` только на время фоновой проверки: воркер сам переводит её в
    # `approved` (с нормализованным заголовком/предметом) или `rejected`
    # (с удалением файлов из MinIO и `material_files`).
    audit_verdict: dict | None = None
    uploader_kind = str(context.get("uploader_kind") or "").strip().lower()
    if (
        str(context.get("moderation_status") or "approved") == "pending"
        and not _is_locked_quarantine(context)
        and uploader_kind in {"web", "bot", "test"}
        and not vision_meta
        and not approve_moderation
    ):
        from .services.ugc_audit import PENDING_BUDGET_NOTE, audit_ugc

        audit_verdict = audit_ugc(
            material_id,
            title=existing_title,
            description=existing_description,
            text=extracted_text,
            filename=str(context.get("filename") or ""),
        )
        if audit_verdict.get("verdict") == "reject":
            _reject_ugc_material(
                material_id, str(audit_verdict.get("reason") or "не учебный материал")
            )
            return
        if audit_verdict.get("verdict") == "approve":
            approve_moderation = True
            logger.info(
                "AI-аудит UGC: материал %s одобрен → «%s» (%s)",
                material_id,
                audit_verdict.get("title"),
                audit_verdict.get("reason"),
            )
        else:
            _set_moderation_status(
                material_id,
                "pending",
                str(audit_verdict.get("reason") or PENDING_BUDGET_NOTE)[:500],
            )
    audit_title = str((audit_verdict or {}).get("title") or "").strip()
    audit_subject = str((audit_verdict or {}).get("subject") or "").strip()
    if audit_subject and not ai_disc:
        ai_disc = audit_subject[:200]

    vision_title = clean_placeholder((vision_meta or {}).get("title") or "")
    vision_title = material_naming.extract_legacy_title_tags(vision_title).clean_title
    if vision_title and (
        material_naming.is_noisy_title(vision_title)
        or material_naming.is_generic_title(vision_title)
    ):
        vision_title = ""
    vision_summary = str((vision_meta or {}).get("summary") or "").strip()[:600]
    vision_subject = clean_placeholder((vision_meta or {}).get("subject_name") or "")
    vision_teacher = clean_placeholder((vision_meta or {}).get("teacher_hint") or "")
    vision_db_type = str((vision_meta or {}).get("db_type") or "").strip() or None
    vision_subject_id = (vision_meta or {}).get("subject_id")
    # W0-01 (P0-07) + W2-03: описание/заголовок Vision ВСЕГДА проходят полную очистку
    # (strict для студенческих источников) — несанитизированный `vision_summary`
    # не попадает ни в `description`, ни в `vision_summary`, ни в `search_tsv`.
    vision_title, vision_summary = _sanitize_vision_text(
        vision_title, vision_summary, student_source=student_source
    )
    if vision_title and (
        material_naming.is_generic_title(vision_title)
        or material_naming.is_noisy_title(vision_title)
    ):
        vision_title = ""
    if student_source and (
        residual_pii(vision_summary) or residual_pii(vision_title)
    ):
        logger.warning("Материал %s: остаточные ПДн в описании Vision — не публикуем", material_id)
        vision_title, vision_summary = "", ""
        approve_moderation = False
    existing_title_source = str(context.get("title_source") or "legacy").strip().lower()
    existing_vm = context.get("vision_meta") if isinstance(context.get("vision_meta"), dict) else {}
    existing_vision_conf = existing_vm.get("confidence") if existing_vm else None
    vision_conf = float((vision_meta or {}).get("confidence") or 0.0)
    vision_priority = vision_meta_priority(vision_meta)
    vision_title_allowed = should_apply_vision_title(
        existing_title=existing_title,
        existing_title_source=existing_title_source,
        vision_title=vision_title,
        vision_confidence=vision_conf,
        existing_vision_confidence=(
            float(existing_vision_conf) if existing_vision_conf is not None else None
        ),
        is_educational=(vision_meta or {}).get("is_educational") if vision_meta else False,
        is_prohibited=bool((vision_meta or {}).get("is_prohibited")) if vision_meta else False,
    )
    vision_meta_db = _build_vision_meta_payload(vision_meta, vision_title)
    vision_meta_json = json.dumps(vision_meta_db, ensure_ascii=False) if vision_meta_db else None
    safe_source_kind = source_kind if source_kind in _VISION_VALID_SOURCE_KINDS else ""
    safe_page_count = int(page_count) if (page_count is not None and int(page_count) > 0) else None
    vision_teacher_id: int | None = None
    vision_teacher_set = False
    if vision_teacher and (student_source or vision_priority):
        resolved_teacher, resolved_teacher_id = _resolve_vision_teacher(
            vision_teacher, anonymous=student_source
        )
        if resolved_teacher:
            vision_teacher = resolved_teacher
            vision_teacher_id = resolved_teacher_id
            vision_teacher_set = bool(vision_priority)
        else:
            # Неподтверждённую подпись не публикуем даже как заполнение пустого поля.
            vision_teacher = ""
    approve_note = None
    if approve_moderation:
        if (audit_verdict or {}).get("verdict") == "approve":
            approve_note = (
                f"AI-аудит UGC: учебный материал ({audit_verdict.get('title') or 'материал'})"
            )[:500]
        else:
            vision_label = vision_title or "учебный материал"
            approve_note = f"AI Vision: учебный материал ({vision_label})"[:500]
    # W2-03 (A.1, Баг 1+2): иерархия title_source и очистка legacy-тегов.
    existing_title_bad = material_naming.is_generic_title(
        existing_title
    ) or material_naming.is_noisy_title(existing_title)
    replace_title = False
    new_title: str | None = None
    new_title_source = ""
    if vision_title_allowed:
        replace_title = True
        new_title = vision_title
        new_title_source = "vision"
    elif audit_title and audit_title != existing_title and existing_title_source != "manual":
        # Пакет F1: AI-аудит UGC нормализовал заголовок (мусор/обрыв → осмысленный).
        replace_title = True
        new_title = audit_title
        new_title_source = "llm"
    elif names and names.title and existing_title_bad and existing_title_source != "manual":
        replace_title = True
        new_title = names.title
        new_title_source = "llm" if names.source == "llm" else "heuristic"
    if not replace_title:
        # Пакет F1: OCR-мусор/оборванный заголовок (в т.ч. из scraper) не должен
        # остаться в approved — детерминированно заменяем из текста/метаданных.
        from .services.title_quality import is_garbage_or_broken_title

        if is_garbage_or_broken_title(existing_title):
            candidate_title = material_naming.title_from_text(extracted_text)
            if not candidate_title or is_garbage_or_broken_title(candidate_title):
                candidate_title = material_naming.fallback_title(
                    discipline=str(context.get("discipline") or ""),
                    material_type=str(context.get("type") or "other"),
                    filename=str(context.get("filename") or ""),
                    course=context.get("course"),
                    material_id=material_id,
                )
            candidate_title = material_naming.extract_legacy_title_tags(candidate_title).clean_title
            if candidate_title and candidate_title != existing_title:
                replace_title = True
                new_title = candidate_title[:200]
                new_title_source = "heuristic"
    if replace_title and new_title:
        new_title = material_naming.extract_legacy_title_tags(new_title).clean_title[:200] or new_title[:200]
    replace_description = False
    new_desc: str | None = None
    if vision_priority and vision_summary:
        replace_description = True
        new_desc = vision_summary
    elif (
        names
        and names.description
        and material_naming.is_service_description(existing_description)
    ):
        replace_description = True
        new_desc = names.description
    # W0-01 (P0-09): описание тоже без шифров групп/студбилетов/подписей студента.
    _desc_clean = (
        (lambda value: sanitize_text(value, strict=True))
        if student_source
        else sanitize_student_pii
    )
    if replace_description and new_desc:
        new_desc = _desc_clean(new_desc)
    elif existing_description:
        cleaned_existing = _desc_clean(existing_description)
        if cleaned_existing != existing_description:
            replace_description = True
            new_desc = cleaned_existing
            existing_description = cleaned_existing
    tsv_title = (
        new_title
        if replace_title and new_title
        else (existing_title or vision_title or ai_title or "")
    )
    tsv_description = (
        new_desc
        if replace_description and new_desc
        else (existing_description or vision_summary)
    )
    tsv_discipline = (
        vision_subject
        if vision_priority and vision_subject
        else (context.get("discipline") or ai_disc)
    )

    if extractors.split_text is not _ORIG_SPLIT_TEXT:
        raw_chunks = extractors.split_text(extracted_text)
        chunk_pieces = [
            extractors.ChunkPiece(text=chunk, page_number=page_num, section_heading=None)
            for chunk, page_num in _annotate_chunks_with_pages(raw_chunks)
        ]
    else:
        chunk_pieces = [
            piece
            for piece in extractors.split_text_with_meta(extracted_text)
            if len(str(piece.text or "").strip()) > 10
        ]
    if not chunk_pieces:
        logger.warning("Материал %s: после нарезки не осталось валидных чанков", material_id)
        update_status(material_id, "failed", "После нарезки не осталось валидных чанков.")
        return

    logger.info("Материал %s: файл разбит на %s чанков", material_id, len(chunk_pieces))

    # Фаза 20: аномальные файлы (десятки МБ → десятки тысяч чанков) не должны
    # вешать CPU/БД. Файл и `materials.search_tsv`/`content_text` сохраняются
    # целиком; в `document_chunks` пишем первые MAX_INDEX_CHUNKS, эмбеддинги
    # считаем только для первых MAX_EMBED_CHUNKS.
    total_chunks = len(chunk_pieces)
    extra_notes: list[str] = []
    if total_chunks > MAX_INDEX_CHUNKS:
        logger.warning(
            "Материал %s: %s чанков — аномально много, в document_chunks пишу первые %s (файл и tsvector целиком)",
            material_id,
            total_chunks,
            MAX_INDEX_CHUNKS,
        )
        chunk_pieces = chunk_pieces[:MAX_INDEX_CHUNKS]
        extra_notes.append(
            f"Очень большой файл: в поисковые чанки взяты первые {len(chunk_pieces)} из {total_chunks}."
        )
    chunks = [piece.text for piece in chunk_pieces]
    chunk_pages = [piece.page_number for piece in chunk_pieces]
    chunk_sections = [piece.section_heading for piece in chunk_pieces]

    engine = _db_engine()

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
                    moderation_status = CASE
                        WHEN :approve_moderation
                             AND COALESCE(moderation_status, 'approved') <> 'rejected'
                            THEN 'approved'
                        ELSE moderation_status END,
                    moderation_note = CASE
                        WHEN :approve_moderation
                             AND COALESCE(moderation_status, 'approved') <> 'rejected'
                            THEN CAST(:approve_note AS text)
                        ELSE moderation_note END,
                    moderated_at = CASE
                        WHEN :approve_moderation
                             AND COALESCE(moderation_status, 'approved') <> 'rejected'
                            THEN now()
                        ELSE moderated_at END,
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
        header = extractors.build_chunk_header(
            discipline=final_disc,
            material_type_label=final_type_label,
            title=final_title,
            section_heading=section_heading,
            page_number=page_num,
        )
        return header + body

    # Эмбеддинги считаем ВНЕ транзакции, чанки пишем пачками (короткий коммит на
    # пачку): прогресс виден в БД, блокировки не держатся, падение не теряет всё.
    embed_limit = min(len(chunks), MAX_EMBED_CHUNKS)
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
        for start in range(0, embed_limit, EMBED_BATCH_SIZE):
            batch_chunks = chunks[start : start + EMBED_BATCH_SIZE]
            batch_pages = chunk_pages[start : start + EMBED_BATCH_SIZE]
            batch_sections = chunk_sections[start : start + EMBED_BATCH_SIZE]
            batch = [
                _chunk_with_header(chunk, page_num, section)
                for chunk, page_num, section in zip(batch_chunks, batch_pages, batch_sections)
            ]
            vectors = get_embeddings(batch)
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
                f"(лимит MAX_EMBED_CHUNKS={MAX_EMBED_CHUNKS})."
            )
        logger.info(
            "Материал %s: %s чанков сохраняются без эмбеддингов (поиск по tsvector работает)",
            material_id,
            len(chunks) - written,
        )
        for start in range(written, len(chunks), NO_EMBED_BATCH_SIZE):
            batch_chunks = chunks[start : start + NO_EMBED_BATCH_SIZE]
            batch_pages = chunk_pages[start : start + NO_EMBED_BATCH_SIZE]
            batch_sections = chunk_sections[start : start + NO_EMBED_BATCH_SIZE]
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

    final_note = " ".join(part for part in [note, *extra_notes] if part) or None
    update_status(
        material_id,
        "ready",
        final_note,
        indexing_notice_code=classify_indexing_notice_code(final_note, status="ready"),
        sync_chunk_count=True,
    )
    bump_ai_cache_epoch_sync()
    logger.info(
        "Файл %s успешно обработан. Всего чанков: %s (эмбеддингов: %s).",
        storage_key,
        len(chunks),
        min(written, embed_limit),
    )


def _process(
    material_id: int, storage_key: str, *, reraise_transient: bool = False
) -> None:
    """Синхронная обработка одного файла — общая для обеих задач Celery."""
    context = _material_context(material_id)
    if _current_moderation(context) == "rejected":
        logger.info(
            "Материал %s: отклонён модератором (rejected) — обработка пропущена",
            material_id,
        )
        _finish_skipped(material_id)
        return
    if _is_pii_quarantined(context):
        logger.info(
            "Материал %s: закрыт в карантине ПДн (%s) — авто-обработка пропущена",
            material_id,
            context.get("moderation_note"),
        )
        _finish_skipped(material_id)
        return

    file_id, file_count = _resolve_file_info(material_id, storage_key)
    update_status(material_id, "processing")

    try:
        tags = _material_tags(material_id)
        anonymous = is_anonymous_material(tags)
        student_source = is_student_source(tags, context.get("uploader_kind"))
        manual_approved = is_manually_approved(context)
        skip_llm = should_skip_metadata_llm(tags)
        media_tagged = any(tag in MEDIA_TAGS for tag in tags)
        data = _download(storage_key)
        sanitized_ok_for_publish = False
        file_rec = _resolve_file_record(material_id, storage_key)
        needs_sanitize = str(storage_key).startswith("quarantine-raw/") or bool(
            file_rec and file_rec.get("raw_storage_key")
        )
        if needs_sanitize:
            if file_rec is None:
                logger.warning(
                    "Материал %s: файл %s в quarantine-raw/ не найден в material_files — стоп (fail-closed)",
                    material_id,
                    storage_key,
                )
                update_status(material_id, "failed", "Запись файла в карантине не найдена.")
                return
            san_ok, data, storage_key, _san_ext = _sanitize_quarantined_file(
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

        kind = extractors.detect_kind(storage_key, None, data)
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
            and kind != extractors.KIND_IMAGE
        )

        computed_source_kind = _detect_source_kind(
            kind=kind,
            tags=tags,
            existing_title=str(context.get("title") or ""),
            filename=str(context.get("filename") or storage_key),
        )
        computed_page_count: int | None = None
        if kind == extractors.KIND_PDF:
            pdf_pages = extractors.pdf_page_count(data)
            if pdf_pages > 0:
                computed_page_count = pdf_pages
        elif kind == extractors.KIND_IMAGE:
            computed_page_count = 1
        if computed_page_count is None:
            computed_page_count = _extract_page_count_from_tags(tags)
        if computed_page_count is None:
            computed_page_count = material_naming.extract_legacy_title_tags(
                str(context.get("title") or "")
            ).page_count

        if kind == extractors.KIND_DOC:
            # Индексировать нечем, но и «ломать» материал нельзя: он скачивается.
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                update_status(material_id, "ready", None, sync_chunk_count=True)
                logger.info(
                    "Материал %s: файл %s (.doc) не индексируется — чанки других файлов сохранены",
                    material_id,
                    storage_key,
                )
                return
            update_status(
                material_id,
                "ready",
                extractors.DOC_UNSUPPORTED_NOTE,
                indexing_notice_code="doc_legacy",
                sync_chunk_count=True,
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
            logger.info("Материал %s: .doc не индексируется (нет конвертера)", material_id)
            return

        if kind == extractors.KIND_OTHER:
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                update_status(material_id, "ready", None, sync_chunk_count=True)
                logger.info(
                    "Материал %s: файл %s (%s) не индексируется — чанки других файлов сохранены",
                    material_id,
                    storage_key,
                    kind,
                )
                return
            update_status(
                material_id,
                "ready",
                extractors.UNSUPPORTED_NOTE,
                indexing_notice_code="unsupported_format",
                sync_chunk_count=True,
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
            logger.info("Материал %s: формат не индексируется (%s)", material_id, kind)
            return

        # Фаза 21: фото/сканы и изображения скрыты (pending) до вердикта Vision —
        # даже во время OCR/таймаута они не должны мелькать в поиске и боте.
        # W0-01 (P1-08): уже approved/rejected материалы не сбрасываем в pending.
        if kind == extractors.KIND_IMAGE or (
            media_tagged and kind == extractors.KIND_PDF
        ):
            _set_pending_if_unmoderated(material_id, VISION_PENDING_NOTE, context)

        if kind == extractors.KIND_PDF:
            extracted_text, note = image_ocr.extract_pdf_text(
                data,
                lang=OCR_LANG,
                max_pages=OCR_MAX_PAGES,
                dpi=OCR_DPI,
                min_chars=MIN_TEXT_CHARS,
            )
        elif kind == extractors.KIND_IMAGE:
            extracted_text, note = image_ocr.extract_image_text(data, lang=OCR_LANG)
        else:
            extracted_text, note = extractors.extract_text(kind, data)

        # Фаза 21: Vision обязателен для ВСЕХ фото/сканов (изображения, теги
        # `photo-material`/`scan-material`, сканированные PDF). За один вызов он
        # и описывает материал, и классифицирует контент (`is_educational`).
        vision_meta: dict | None = None
        vision_gated = False
        vision_status: dict = {}
        if kind in (extractors.KIND_PDF, extractors.KIND_IMAGE) and not is_upgraded_clean_reindex:
            is_scanned_pdf = kind == extractors.KIND_PDF and image_ocr.pdf_is_scan(
                data, min_chars=MIN_TEXT_CHARS
            )
            force_media = media_tagged or kind == extractors.KIND_IMAGE
            vision_gated = force_media or is_scanned_pdf
            vision_meta = _vision_for_material(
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
                        _reject_non_educational(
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
                        _set_moderation_status(material_id, "pending", review_note)
                        try:
                            with _db_engine().begin() as conn:
                                conn.execute(
                                    text("DELETE FROM document_chunks WHERE material_id = :id"),
                                    {"id": material_id},
                                )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Vision: не удалось очистить чанки карантина обложки материала %s: %s",
                                material_id,
                                exc,
                            )
                        update_status(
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
                        _reject_non_educational(
                            material_id, str(vision_meta.get("reject_reason") or "")
                        )
                        return
            if vision_meta and not vision_meta.get("needs_review"):
                # W0-01 (P0-07): сначала проверяем сырые title/summary на журнал
                # посещаемости/оценок, затем немедленно санитизируем ДО любой записи.
                raw_vision_title = str(vision_meta.get("title") or "").strip()
                raw_vision_summary = str(vision_meta.get("summary") or "").strip()
                if is_personal_journal(raw_vision_title, raw_vision_summary):
                    _quarantine_pii(material_id, VISION_PII_JOURNAL_NOTE, context)
                    logger.warning(
                        "Vision: материал %s — журнал посещаемости/оценок, карантин ПДн без чанков",
                        material_id,
                    )
                    update_status(material_id, "ready", None)
                    return
                clean_title, clean_summary = _sanitize_vision_text(
                    raw_vision_title, raw_vision_summary, student_source=student_source
                )
                if student_source and (
                    residual_pii(clean_summary) or residual_pii(clean_title)
                ):
                    _quarantine_pii(material_id, VISION_PII_RESIDUAL_NOTE, context)
                    logger.warning(
                        "Vision: материал %s — остаточные ПДн в описании, карантин без чанков",
                        material_id,
                    )
                    update_status(material_id, "ready", None)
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
                    raise vision.VisionTransientError(
                        str(vision_status.get("detail") or "transient vision error")
                    )
                err_note = VISION_ERROR_NOTES.get(err_kind, VISION_PENDING_NOTE)
                _set_pending_if_unmoderated(material_id, err_note, context)
                # Не записываем шумный OCR («кракозябры») в document_chunks при сбое Vision.
                if vision.is_noisy_ocr(extracted_text):
                    logger.info(
                        "Материал %s: Vision не отработал (%s) и OCR шумный — пропускаю индексацию чанков",
                        material_id,
                        err_kind or "unknown",
                    )
                    update_status(material_id, "ready", None)
                    return

        if not extracted_text.strip() and kind in (
            extractors.KIND_PDF,
            extractors.KIND_IMAGE,
        ):
            # Пустая/нечитаемая картинка не должна вешать воркер и не должна
            # «терять» файл: материал остаётся ready и доступным для скачивания.
            logger.info("Материал %s: OCR не распознал текст (%s)", material_id, kind)
            if file_count > 1 and _has_other_file_chunks(material_id, file_id):
                update_status(material_id, "ready", None, sync_chunk_count=True)
                return
            vm_clean_title = str((vision_meta or {}).get("title") or "").strip()
            vm_clean_summary = sanitize_vision_summary(
                (vision_meta or {}).get("summary") or vm_clean_title
            )
            update_status(
                material_id,
                "ready",
                extractors.OCR_EMPTY_NOTE,
                indexing_notice_code="ocr_empty",
                sync_chunk_count=True,
                vision_summary=vm_clean_summary,
                vision_meta=_build_vision_meta_payload(vision_meta, vm_clean_title),
                source_kind=computed_source_kind,
                page_count=computed_page_count,
            )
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
        _index_text(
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
        update_status(material_id, "ready", SOFT_TIME_LIMIT_NOTE)
    except Exception as exc:  # noqa: BLE001 — транзиентный сбой отдаём на Celery retry
        if reraise_transient and _is_transient_worker_error(exc):
            raise
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])


def _run_bound_index_task(task, material_id: int, storage_key: str) -> None:  # noqa: ANN001
    """Обёртка bound-задачи Celery: Redis-лок на `material_id` и авто-ретраи."""
    retries = int(getattr(getattr(task, "request", None), "retries", 0) or 0)
    max_retries = int(getattr(task, "max_retries", INDEX_TASK_MAX_RETRIES) or INDEX_TASK_MAX_RETRIES)

    acquired, lock_token = _acquire_material_lock(material_id)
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
        _process(material_id, storage_key, reraise_transient=(retries < max_retries))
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
        update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])
    finally:
        _release_material_lock(material_id, lock_token)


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
    """Ставит индексацию в очередь приоритета (`high` — живой пользователь, `bulk` — фон)."""
    target = "bulk" if str(queue or "").strip().lower() == "bulk" else "high"
    process_document.apply_async(args=[int(material_id), str(storage_key)], queue=target)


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
