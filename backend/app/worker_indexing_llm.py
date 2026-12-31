"""Одновызовный LLM-синтез метаданных и нейминга с кэшированием в `redis-cache` (M3 / §3.2)."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Callable

from .config import settings
from .redis_client import get_sync_cache_redis
from .services import extractors, material_naming
from .services.privacy import (
    REDACTED,
    SanitizeContext,
    clean_placeholder,
    sanitize_text,
    sanitize_title,
)
from .services.title_quality import (
    has_broken_punctuation,
    is_garbage_or_broken_title,
    normalize_homoglyphs_and_nfkc,
)

logger = logging.getLogger(__name__)

LLM_META_CACHE_PREFIX = "llm_meta:v1:"
LLM_META_CACHE_TTL_SECONDS = 7 * 86400
_HEAD_CHARS = 3000
_REDACTED_LITERAL_RE = re.compile(r"\[\s*скрыто\s*\]", re.IGNORECASE)


def build_llm_meta_cache_key(kind: str, extracted_text: str | None) -> str:
    """Ключ кэша: `llm_meta:v1:{sha256(kind + ':' + normalized_head_3000)}`."""
    norm_kind = str(kind or "other").strip().lower() or "other"
    norm_head = normalize_homoglyphs_and_nfkc(str(extracted_text or "")[:_HEAD_CHARS])
    norm_head = re.sub(r"\s+", " ", norm_head).strip()
    digest = hashlib.sha256(f"{norm_kind}:{norm_head}".encode("utf-8")).hexdigest()
    return f"{LLM_META_CACHE_PREFIX}{digest}"


def _read_llm_meta_cache(cache_key: str) -> dict[str, Any] | None:
    cache_url = str(getattr(settings, "effective_redis_cache_url", "") or "").strip()
    if not cache_url.startswith(("redis://", "rediss://")):
        return None
    try:
        raw = get_sync_cache_redis(cache_url).get(cache_key)
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) and parsed else None
    except Exception as exc:  # noqa: BLE001 — деградация без кэша безопасна
        logger.debug("llm_meta cache read error (%s): %s", cache_key[:24], exc)
        return None


def _write_llm_meta_cache(cache_key: str, data: dict[str, Any]) -> None:
    if not data:
        return
    cache_url = str(getattr(settings, "effective_redis_cache_url", "") or "").strip()
    if not cache_url.startswith(("redis://", "rediss://")):
        return
    try:
        get_sync_cache_redis(cache_url).set(
            cache_key,
            json.dumps(data, ensure_ascii=False),
            ex=LLM_META_CACHE_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 — сбой записи в кэш не ломает воркер
        logger.debug("llm_meta cache write error (%s): %s", cache_key[:24], exc)


def synthesize_metadata_with_cache(
    *,
    extracted_text: str,
    kind: str,
    skip_metadata_llm: bool,
    vision_meta: dict | None,
    provider: str,
    context_hint: str = "",
    extract_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Единый вызов LLM (текст или код) с кэшем `llm_meta:v1:*` (TTL 7d).

    Возвращает `(ai_meta, used_llm_or_cache)`.
    При исчерпании квоты или сбое возвращает `({}, False)`, не кешируя пустой ответ.
    """
    if skip_metadata_llm or vision_meta:
        return {}, False
    if not str(extracted_text or "").strip():
        return {}, False

    cache_key = build_llm_meta_cache_key(kind, extracted_text)
    cached = _read_llm_meta_cache(cache_key)
    if cached is not None:
        logger.info("llm_meta_cache: HIT kind=%s key=%s", str(kind or "other"), cache_key[:24])
        return dict(cached), True
    logger.info("llm_meta_cache: MISS kind=%s key=%s", str(kind or "other"), cache_key[:24])

    if extract_fn is None:
        from .rag_prompts import extract_metadata_sync

        extract_fn = extract_metadata_sync

    is_code = str(kind or "").strip().lower() == extractors.KIND_CODE
    try:
        ai_meta = extract_fn(
            extracted_text,
            provider=provider,
            is_code=is_code,
            context_hint=context_hint,
        )
    except TypeError:
        ai_meta = extract_fn(extracted_text, provider=provider)

    if not isinstance(ai_meta, dict) or not ai_meta:
        return {}, False

    _write_llm_meta_cache(cache_key, ai_meta)
    return dict(ai_meta), True


def clean_llm_title(
    raw_title: str | None,
    *,
    student_source: bool,
    teacher_index: Any,
) -> str:
    """Санитизирует и валидирует заголовок от LLM по `title_quality` и `material_naming`."""
    value = normalize_homoglyphs_and_nfkc(clean_placeholder(str(raw_title or "")))
    if not value:
        return ""
    value = material_naming.extract_legacy_title_tags(value).clean_title
    if not value:
        return ""
    if student_source:
        value = sanitize_title(value)
    else:
        value = sanitize_text(
            value,
            body_mode=True,
            context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
        )
    if _REDACTED_LITERAL_RE.search(value) or REDACTED.lower() in value.lower():
        value = _REDACTED_LITERAL_RE.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip(" .,:;-–—")[:200]
    if (
        not value
        or len(value) < 8
        or _REDACTED_LITERAL_RE.search(value)
        or material_naming.is_generic_title(value)
        or material_naming.is_noise_title(value)
        or material_naming.is_noisy_title(value)
        or is_garbage_or_broken_title(value)
        or has_broken_punctuation(value)
    ):
        return ""
    return value


def clean_llm_description(
    raw_desc: str | None,
    *,
    student_source: bool,
    teacher_index: Any,
) -> str:
    """Санитизирует и валидирует описание от LLM (`body_mode=True`)."""
    value = normalize_homoglyphs_and_nfkc(clean_placeholder(str(raw_desc or "")))
    if not value:
        return ""
    value = sanitize_text(
        value,
        strict=bool(student_source),
        body_mode=True,
        context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
    )
    value = re.sub(r"\s+", " ", value).strip()[:280]
    if not value or material_naming.is_garbage_description(value):
        return ""
    return value


__all__ = [
    "LLM_META_CACHE_PREFIX",
    "LLM_META_CACHE_TTL_SECONDS",
    "build_llm_meta_cache_key",
    "clean_llm_description",
    "clean_llm_title",
    "synthesize_metadata_with_cache",
]
