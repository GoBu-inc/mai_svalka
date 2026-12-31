"""Константы Celery-воркера, OCR, Vision и карантина (W5-02)."""
from __future__ import annotations

import os
import re

from .config import settings
from .services import extractors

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


VISIBILITY_TIMEOUT = _resolve_visibility_timeout()

PRIVACY_RESIDUAL_NOTE = (
    "Студенческий материал: остаточные персональные данные не удалены — "
    "индексация пропущена, файл доступен для скачивания."
)

SOFT_TIME_LIMIT_NOTE = (
    "Мягкий лимит времени обработки: индексация не завершена, файл доступен для скачивания."
)

EMBED_BATCH_SIZE = 16

MAX_EMBED_CHUNKS = max(1, int(getattr(settings, "max_embed_chunks", 1500) or 1500))

MAX_INDEX_CHUNKS = max(
    MAX_EMBED_CHUNKS, int(getattr(settings, "max_index_chunks", 5000) or 5000)
)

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

OCR_MAX_PAGES = max(1, int(getattr(settings, "ocr_max_scan_pages", 25) or 25))

OCR_LANG = str(getattr(settings, "worker_ocr_lang", "rus+eng") or "rus+eng")

OCR_DPI = max(100, int(getattr(settings, "worker_ocr_dpi", 200)))

MIN_TEXT_CHARS = 100

MEDIA_TAGS = frozenset({"photo-material", "scan-material"})

VISION_PENDING_NOTE = (
    "Фото/скан ожидает проверки DeepSeek Vision: авто-публикация приостановлена "
    "(лимит Vision или недоступность API)."
)

VISION_META_MIN_CONFIDENCE = 0.55

PDF_COVER_RECHECK_PAGES = 2

VISION_PDF_REVIEW_NOTE = (
    "AI Vision: первые страницы PDF похожи на обложку/логотип, но в остальном "
    "тексте есть учебный материал — требуется ручная проверка."
)

PDF_RECHECK_PROMPT = (
    "Это следующие страницы того же PDF-документа (первая страница — обложка). "
    "Определи, есть ли на них учебный материал: конспект, лекция, формулы, задачи, "
    "чертежи. Ответ — строго JSON по схеме."
)

VISION_PII_JOURNAL_NOTE = "AI Vision: карантин ПДн (журнал посещаемости/оценок)"

VISION_PII_RESIDUAL_NOTE = "AI Vision: карантин ПДн (остаточные персональные данные в описании)"

STUDENT_UPLOADER_KINDS = frozenset({"web", "bot"})

AUTO_MODERATION_NOTE_PREFIXES = (
    "AI ",
    "AI-",  # «AI-аудит UGC: учебный материал (…)» — авто-одобрение UGC-аудитом
    "Фото/скан:",
    "Опубликовано без модерации",
)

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
    "reports maintenance:",
)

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

BULK_FAST_QUEUE = "bulk-fast"

HARD_SAFETY_PDF_PAGES = 1500
BOOK_EDGE_THRESHOLD_PAGES = 12
BOOK_HEAD_PAGES = 5
BOOK_TAIL_PAGES = 3

MATERIAL_LOCK_PREFIX = "lock:index_material:"

MATERIAL_LOCK_RETRY_DELAY = 15

INDEX_TASK_MAX_RETRIES = 6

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

_UNSET = object()

_VISION_VALID_SOURCE_KINDS = frozenset({"digital", "photo", "scan", "handwritten", "slides", "archive"})

_VISION_LOW_CONF_THRESHOLD = 0.35

_VISION_HIGH_CONF_THRESHOLD = 0.70

_VISION_CONF_DELTA = 0.20

clean_extracted_text = extractors.clean_extracted_text

split_text = extractors.split_text

_PAGE_MARKER_RE = re.compile(r"---\s*Страница\s+(\d+)\s*---", re.IGNORECASE)

_CONTEXT_HEADER_PREFIX_RE = re.compile(r"^Предмет:\s*[^\n]+\.\s*Документ:\s*[^\n]+\.\n\n")
