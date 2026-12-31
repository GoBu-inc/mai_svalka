"""Публичная санитизация ответов API: карточки преподавателей, отзывы, OG, error_message (P2-15).

Чистый лёгкий модуль (stdlib + `privacy` + `censorship`), без FastAPI/SQLAlchemy/torch.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

from ..config import settings
from ..redis_client import AsyncRedisProxy
from .censorship import ACTION_REJECT, PROFANITY_CATEGORY, censor_mask, check_text
from .privacy import (
    REDACTED,
    SanitizeContext,
    mask_contacts,
    mask_public_contacts,
    residual_pii,
    sanitize_student_pii,
    sanitize_text,
)
from .teacher_name_index import TeacherNameIndex, get_teacher_name_index
from .title_quality import clean_glyph_artifacts, is_junk_text_content

SAFE_PROCESSING_ERROR_MESSAGE = (
    "Не удалось автоматически обработать файл. Файл сохранён — "
    "попробуйте скачать его или обратитесь к модератору."
)

#: W2-03 (A.1, Баг 3): безопасные русские уведомления по `materials.indexing_notice_code`.
INDEXING_NOTICE_MESSAGES: dict[str, str] = {
    "ocr_empty": "Текст на изображении не распознан — файл доступен для скачивания.",
    "ocr_partial_5p": (
        "Документ распознан OCR частично (первые страницы) — материал участвует в поиске."
    ),
    "ocr_partial_25p": (
        "Документ распознан OCR частично (первые 25 страниц) — материал участвует в поиске."
    ),
    "unsupported_format": (
        "Формат файла не поддерживается для индексации — файл доступен для скачивания."
    ),
    "doc_legacy": "Формат .doc (Word 97–2003) не индексируется — файл доступен для скачивания.",
    "empty_or_unindexable": "Файл пуст или не содержит индексируемого текста — материал на проверке модератора.",
    "processing_failed": SAFE_PROCESSING_ERROR_MESSAGE,
}

_PASSPORT_CONTEXT_RE = re.compile(
    r"(?P<lead>(?i:паспорт\w*(?:\s+рф)?\s*(?:сери[яи]\s*)?(?:№|N)?\s*[:#]?\s*"
    r"|сери[яи]\s*(?:и\s+номер\s+)?(?:паспорт\w*\s*)?[:№#]?\s*))"
    r"\d{2}\s?\d{2}[\s,№#\-–—]*(?:(?i:номер|№|N)\s*)?\d{6}(?!\d)"
)
_PASSPORT_BARE_RE = re.compile(
    r"(?<!\d)(?:\d{4}\s+\d{6}|\d{2}\s+\d{2}\s+\d{6})(?!\d)"
)
_GIT_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org"
    r"|raw\.githubusercontent\.com|codeload\.github\.com|habr\.com/users)/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)

_FORBIDDEN_URL_HOSTS = frozenset(
    {
        "t.me",
        "telegram.me",
        "vk.com",
        "vk.ru",
        "ok.ru",
        "instagram.com",
        "tiktok.com",
        "facebook.com",
        "wa.me",
        "whatsapp.com",
        "discord.gg",
        "discord.com",
    }
)

_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_PLACEHOLDER_STRIP_RE = re.compile(
    r"\[(?:скрыто|\*{3}|телефон скрыт|контакт скрыт)\]|[^\wа-яёА-ЯЁ]+",
    re.UNICODE,
)

_VISION_TAG_RE = re.compile(r"\[Vision:[^\]]*\]")
_VISION_BLOCK_RE = re.compile(r"(\[Vision:\s*)([^\]]*)(\])")

_RAW_TECH_ERROR_PREFIXES = (
    "enqueue_failed:",
    "fix_library_quality:",
)
_RAW_TECH_ERROR_RE = re.compile(
    r"(?:"
    r"Traceback\s*\(most recent call last\)"
    r"|S3\s+operation\s+failed"
    r"|NoSuchKey"
    r"|\b[A-Z][A-Za-z0-9_]*(?:Error|Exception|Warning|Timeout|Fault)\s*:"
    r"|\b(?:psycopg2|sqlalchemy|asyncpg|urllib3|minio|celery|httpx|redis)\.[A-Za-z_.]+"
    r"|/(?:app|tmp|opt|usr|var|home|etc)/[^\s]+"
    r"|[A-Za-z]:\\[^\s]+"
    r"|\bSELECT\b.+\bFROM\b"
    r"|\bINSERT\s+INTO\b"
    r"|\bUPDATE\s+\w+\s+SET\b"
    r"|\bDELETE\s+FROM\b"
    r"|\b(?:DETAIL|CONTEXT)\s*:"
    r")",
    re.IGNORECASE | re.DOTALL,
)

_SAFE_NOTE_PREFIXES = (
    "Формат .doc",
    "Формат файла не поддерживается",
    "Текст на изображении не распознан",
    "Документ распознан OCR",
    "Текст не извлечён",
    "Текст обрезан до",
    "Мягкий лимит времени",
    "Индексация для ИИ-поиска пропущена",
    "[Vision:",
)


def mask_passports(text: str | None) -> str:
    """Маскирует серии и номера паспортов РФ в `[скрыто]`."""
    value = str(text or "")
    if not value:
        return ""
    value = _PASSPORT_CONTEXT_RE.sub(lambda m: f"{m.group('lead')}{REDACTED}", value)
    return _PASSPORT_BARE_RE.sub(REDACTED, value)


def _is_raw_technical_error(text: str) -> bool:
    stripped = text.strip()
    lower = stripped.lower()
    if any(lower.startswith(prefix) for prefix in _RAW_TECH_ERROR_PREFIXES):
        return True
    return bool(_RAW_TECH_ERROR_RE.search(stripped))


def _is_known_safe_note(text: str) -> bool:
    stripped = text.strip()
    if any(stripped.startswith(prefix) for prefix in _SAFE_NOTE_PREFIXES):
        return True
    return "[Vision:" in stripped


def _is_forbidden_url_host(hostname: str) -> bool:
    host = hostname.strip().strip(".").lower()
    return any(host == blocked or host.endswith("." + blocked) for blocked in _FORBIDDEN_URL_HOSTS)


def _is_meaningful_cleaned(cleaned: str) -> bool:
    if not cleaned:
        return False
    residual = _PLACEHOLDER_STRIP_RE.sub("", cleaned)
    return bool(residual)


def sanitize_teacher_text(value: str | None) -> str | None:
    """Санитизация текстовых полей преподавателя с сохранением `@mai.ru`, ФИО и учёных."""
    if value is None:
        return None
    raw = str(value)
    if not raw:
        return ""
    cleaned = mask_passports(raw)
    cleaned = _GIT_LINK_RE.sub(REDACTED, cleaned)
    cleaned = mask_public_contacts(
        cleaned,
        strict=False,
        phone_placeholder=REDACTED,
        contact_placeholder=REDACTED,
    )
    return censor_mask(cleaned)


def _normalize_subject_dedup_key(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower().replace("ё", "е")


def sanitize_teacher_list(items: list[str] | None) -> list[str]:
    """Санитизация списков `aliases`/`subjects_json`: отбрасывает пустые, мат, `hard_block` и дубли."""
    result: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        if not isinstance(item, str):
            raw = str(item or "").strip()
        else:
            raw = item.strip()
        if not raw:
            continue
        verdict = check_text(raw)
        if verdict.action == ACTION_REJECT or PROFANITY_CATEGORY in verdict.categories:
            continue
        cleaned = censor_mask(mask_contacts(raw)).strip()
        if not _is_meaningful_cleaned(cleaned):
            continue
        norm_key = _normalize_subject_dedup_key(cleaned)
        if norm_key not in seen:
            seen.add(norm_key)
            result.append(cleaned)
    return result


def sanitize_official_url(url: str | None) -> str | None:
    """Пропускает только валидные http(s)-ссылки без userinfo, соцсетей, контактов и цензуры."""
    if url is None:
        return None
    cleaned = str(url).strip()
    if not cleaned or _CONTROL_OR_SPACE_RE.search(cleaned):
        return None
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    hostname = parsed.hostname or ""
    if not hostname or _is_forbidden_url_host(hostname):
        return None
    if mask_contacts(cleaned) != cleaned:
        return None
    verdict = check_text(cleaned)
    if verdict.action == ACTION_REJECT or PROFANITY_CATEGORY in verdict.categories:
        return None
    return cleaned


def sanitize_review_source_url(url: str | None) -> str:
    """Сохраняет `bot:review` и чистые http(s)-URL сайтов отзывов; иначе пустая строка."""
    cleaned = str(url or "").strip()
    if cleaned == "bot:review":
        return "bot:review"
    return sanitize_official_url(cleaned) or ""


def sanitize_review_text(raw_text: str | None) -> str:
    """Маскирует паспорта, студбилеты, группы, контакты, подписи студентов и мат.

    Не вырезает одиночные фамилии, чтобы сохранялись ФИО преподавателя и фамилии учёных.
    """
    value = str(raw_text or "")
    if not value:
        return ""
    cleaned = mask_passports(value)
    cleaned = sanitize_student_pii(cleaned)
    return censor_mask(cleaned)


def sanitize_og_text(value: object) -> str:
    """Очистка динамических строк для OG-превью ДО `html.escape(..., quote=True)`."""
    text = str(value if value is not None else "")
    if not text:
        return ""
    text = _VISION_TAG_RE.sub(" ", text)
    if _is_raw_technical_error(text):
        return ""
    cleaned = mask_passports(text)
    cleaned = sanitize_student_pii(cleaned)
    return censor_mask(cleaned)


def _sanitize_vision_marker_body(
    body: str,
    *,
    teacher_index: TeacherNameIndex | None = None,
) -> str:
    t_idx = teacher_index if teacher_index is not None else get_teacher_name_index()
    cleaned = mask_passports(body)
    cleaned = sanitize_text(
        cleaned,
        strict=True,
        body_mode=True,
        redact_student_names=True,
        context=SanitizeContext(body_mode=True, protected_teachers=t_idx),
    )
    return censor_mask(cleaned)


def sanitize_public_error_message(
    error_message: str | None,
    *,
    status: str | None = None,
) -> str | None:
    """Скрывает сырые исключения/пути/SQL в публичном `MaterialOut.error_message`."""
    if error_message is None:
        return None
    raw = str(error_message).strip()
    if not raw:
        return None
    if _is_raw_technical_error(raw):
        return SAFE_PROCESSING_ERROR_MESSAGE
    is_failed = (status or "").strip().lower() == "failed"
    if is_failed and not _is_known_safe_note(raw):
        return SAFE_PROCESSING_ERROR_MESSAGE
    if _is_known_safe_note(raw):
        if "[Vision:" in raw:
            cleaned = _VISION_BLOCK_RE.sub(
                lambda m: f"{m.group(1)}{_sanitize_vision_marker_body(m.group(2))}{m.group(3)}",
                raw,
            )
            cleaned = mask_passports(cleaned)
            cleaned = sanitize_student_pii(cleaned)
            return censor_mask(cleaned)
        return censor_mask(sanitize_student_pii(mask_passports(raw)))
    return SAFE_PROCESSING_ERROR_MESSAGE


def format_indexing_notice(code: str | None) -> str | None:
    """W2-03: безопасный русский текст по коду `materials.indexing_notice_code`."""
    key = str(code or "").strip().lower()
    if not key:
        return None
    return INDEXING_NOTICE_MESSAGES.get(key)


def resolve_public_material_error(
    *,
    status: str | None = None,
    indexing_notice_code: str | None = None,
) -> str | None:
    """W2-03: публичное `MaterialOut.error_message` без `[Vision: ...]` и сырых исключений."""
    notice = format_indexing_notice(indexing_notice_code)
    if notice:
        return notice
    if (status or "").strip().lower() == "failed":
        return SAFE_PROCESSING_ERROR_MESSAGE
    return None


_VISION_STUB_RE = re.compile(
    r"^(?:описание\s+изображения\s*\(deepseek\s+vision\)|titlepage|add\s+your\s+files"
    r"|new[_\s]subject|untitled(?:\s*\(\d+\))?)$",
    re.IGNORECASE,
)


def sanitize_vision_summary(
    value: str | None,
    *,
    limit: int = 600,
    teacher_index: TeacherNameIndex | None = None,
) -> str | None:
    """W2-03 + F.2: полная очистка `vision_summary` (без заглушек, `[Vision: ...]`, ПДн, мата)."""
    raw = clean_glyph_artifacts(str(value or "").replace("\x00", "").strip())
    if not raw:
        return None
    m_wrapped = re.fullmatch(r"\[Vision:\s*(.*?)\s*\]", raw, flags=re.IGNORECASE | re.DOTALL)
    if m_wrapped:
        raw = m_wrapped.group(1)
    raw = _VISION_TAG_RE.sub(" ", raw)
    raw = re.sub(r"\[/?Vision:?", " ", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\[скрыто\]?", " ", raw, flags=re.IGNORECASE)
    raw = re.sub(r"[\[\]]", " ", raw)
    raw_stripped = re.sub(r"\s+", " ", raw).strip(" \t\r\n·•-–—,:;")
    if not raw_stripped or _VISION_STUB_RE.fullmatch(raw_stripped):
        return None
    t_idx = teacher_index if teacher_index is not None else get_teacher_name_index()
    cleaned = mask_passports(raw_stripped)
    cleaned = sanitize_text(
        cleaned,
        strict=True,
        body_mode=True,
        redact_student_names=True,
        context=SanitizeContext(body_mode=True, protected_teachers=t_idx),
    )
    cleaned = censor_mask(cleaned)
    cleaned = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r",\s*,+", ",", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n·•-–—,:;")
    if not cleaned or _VISION_STUB_RE.fullmatch(cleaned) or is_junk_text_content(cleaned)[0]:
        return None
    if residual_pii(
        cleaned,
        body_mode=True,
        context=SanitizeContext(body_mode=True, protected_teachers=t_idx),
    ):
        return None
    return cleaned[:limit]


def sanitize_list_description(value: str | None, *, limit: int = 240) -> str | None:
    """Превью описания для `MaterialListOut.description`: без ПДн/мата, <= 240 симв."""
    raw = str(value or "").replace("\x00", "").strip()
    if not raw:
        return None
    cleaned = sanitize_og_text(raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n·•-–—,:;")
    if not _is_meaningful_cleaned(cleaned):
        return None
    cap = max(32, int(limit))
    if len(cleaned) > cap:
        cut = cleaned[: cap - 1]
        if " " in cut[max(10, cap - 40) :]:
            cut = cut.rsplit(" ", 1)[0]
        cleaned = cut.rstrip(" .,;:-–—") + "…"
    return cleaned or None


_reviews_cache_logger = logging.getLogger(__name__)
_reviews_cache_redis = AsyncRedisProxy(use_cache=True)


def _extract_review_field(review: Any, name: str, default: Any = None) -> Any:
    if isinstance(review, dict):
        return review.get(name, default)
    return getattr(review, name, default)


def _serialize_dt(val: Any) -> Any:
    if val is None:
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return val


def _sanitize_reviews_batch(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Единократный прогон санитайзера по пачке отзывов (выполняется в worker-потоке)."""
    out: list[dict[str, Any]] = []
    for item in items:
        rating_val = item.get("rating")
        out.append(
            {
                "id": int(item["id"]),
                "source_url": sanitize_review_source_url(item.get("source_url")),
                "raw_text": sanitize_review_text(item.get("raw_text") or ""),
                "rating": str(rating_val) if rating_val is not None else None,
                "review_date": _serialize_dt(item.get("review_date")),
                "created_at": _serialize_dt(item.get("created_at")),
            }
        )
    return out


async def sanitize_teacher_reviews_cached(
    teacher_id: int,
    reviews: Sequence[Any],
    *,
    limit: int = 20,
    offset: int = 0,
    reviews_hash: str | None = None,
) -> list[dict[str, Any]]:
    """Кэшированная пакетная санитизация отзывов преподавателя в `redis-cache` (`STR-001`)."""
    if not reviews:
        return []
    raw_items: list[dict[str, Any]] = []
    hasher = hashlib.sha256()
    if reviews_hash:
        hasher.update(str(reviews_hash).encode("utf-8", "ignore"))
        hasher.update(b"|")
    for r in reviews:
        rid = int(_extract_review_field(r, "id"))
        src = str(_extract_review_field(r, "source_url") or "")
        txt = str(_extract_review_field(r, "raw_text") or "")
        rat = _extract_review_field(r, "rating")
        rdate = _serialize_dt(_extract_review_field(r, "review_date"))
        cdate = _serialize_dt(_extract_review_field(r, "created_at"))
        raw_items.append(
            {
                "id": rid,
                "source_url": src,
                "raw_text": txt,
                "rating": rat,
                "review_date": rdate,
                "created_at": cdate,
            }
        )
        hasher.update(f"{rid}:{src}:{rat}:{rdate}:{txt}\n".encode("utf-8", "ignore"))

    fingerprint = hasher.hexdigest()[:16]
    cache_key = f"teacher:reviews:v1:{int(teacher_id)}:{fingerprint}:{int(limit)}:{int(offset)}"
    try:
        cached_raw = await _reviews_cache_redis.get(cache_key)
        if cached_raw:
            parsed = json.loads(cached_raw)
            if isinstance(parsed, list):
                return parsed
    except Exception as exc:  # noqa: BLE001
        _reviews_cache_logger.debug("public_sanitize: cache get failed: %s", exc)

    sanitized = await asyncio.to_thread(_sanitize_reviews_batch, raw_items)
    ttl = max(10, int(getattr(settings, "teacher_card_cache_ttl_sec", 300) or 300))
    try:
        await _reviews_cache_redis.set(
            cache_key, json.dumps(sanitized, ensure_ascii=False), ex=ttl
        )
    except Exception as exc:  # noqa: BLE001
        _reviews_cache_logger.debug("public_sanitize: cache set failed: %s", exc)
    return sanitized


__all__ = [
    "INDEXING_NOTICE_MESSAGES",
    "SAFE_PROCESSING_ERROR_MESSAGE",
    "format_indexing_notice",
    "mask_passports",
    "resolve_public_material_error",
    "sanitize_list_description",
    "sanitize_official_url",
    "sanitize_og_text",
    "sanitize_public_error_message",
    "sanitize_review_source_url",
    "sanitize_review_text",
    "sanitize_teacher_list",
    "sanitize_teacher_reviews_cached",
    "sanitize_teacher_text",
    "sanitize_vision_summary",
]
