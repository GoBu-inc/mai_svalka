"""Лёгкий авто-нейминг материалов для `scraper` (обёртка над `mai_common.naming_core`, W1-01a, F.2).

Модуль без ML и без сети; синхронизирован с `backend/app/services/material_naming.py`.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.naming_core import (  # noqa: E402, F401
    CODE_MARKERS as _CODE_MARKERS,
    DESCRIPTION_MAX,
    GENERIC_DISCIPLINES as _GENERIC_DISCIPLINES,
    GENERIC_TITLE_RE as _GENERIC_TITLE_RE,
    NOISE_MARKERS as _NOISE_MARKERS,
    SILENT_FORMATS,
    TECH_NAME_RE as _TECH_NAME_RE,
    TEXT_WINDOW,
    TITLE_MAX,
    TITLE_PATTERNS as _TITLE_PATTERNS,
    TYPE_LABELS,
    TitleTags,
    clean_description_text as _clean_description,
    clean_metadata_text as _metadata_text,
    clean_text_lines as _clean_lines,
    extract_legacy_title_tags,
    fallback_description,
    fallback_title_core,
    file_extension as _extension,
    has_broken_punctuation,
    is_chat_phrase_title,
    is_generic_title,
    is_noise_title,
    normalize_course,
    normalize_semester,
    normalize_title_stem as _normalize,
    strip_format_suffix as _strip_format_suffix,
    trim_title as _trim,
)
from mai_common.title_quality import (  # noqa: E402
    clean_broken_title,
    clean_glyph_artifacts,
    is_garbage_or_broken_title,
    is_garbage_title,
    normalize_homoglyphs_and_nfkc,
)

from . import privacy

_SILENT_FORMATS = SILENT_FORMATS
_VALID_OCR_WORD_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z'’\-]{2,}|[А-Яа-яЁё][А-Яа-яЁё'’\-]{2,})$"
)
_OCR_TOKEN_TRIM = "«»\"'()[]{}.,;:!?—–-…"


def is_noisy_ocr(text: str | None) -> bool:
    """Лёгкая проверка OCR-мусора (паритет по логике с `backend.services.vision.is_noisy_ocr`)."""
    cleaned = re.sub(r"---\s*Страница\s*\d+\s*---", " ", str(text or ""), flags=re.IGNORECASE)
    tokens = [tok.strip(_OCR_TOKEN_TRIM) for tok in cleaned.split()]
    tokens = [tok for tok in tokens if tok]
    if len(tokens) < 4:
        return False
    valid = [tok for tok in tokens if _VALID_OCR_WORD_RE.match(tok)]
    singles = [tok for tok in tokens if len(tok) == 1 and tok.isalpha()]
    valid_ratio = len(valid) / len(tokens)
    single_ratio = len(singles) / len(tokens)
    if valid_ratio < 0.35:
        return True
    if single_ratio >= 0.4 and valid_ratio < 0.75:
        return True
    compact = re.sub(r"\s+", "", cleaned)
    if len(compact) >= 20:
        alnum = sum(1 for ch in compact if ch.isalnum())
        if alnum / len(compact) < 0.5:
            return True
    return False


def is_noisy_title(value: str | None) -> bool:
    """Заголовок — OCR-кракозябры («ПЕ ми 3 tere т)»), а не тема материала."""
    clean = extract_legacy_title_tags(value).clean_title
    if not clean:
        return False
    return is_noisy_ocr(clean)


def title_from_text(content_text: str | None) -> str | None:
    """Заголовок из уже обезличенного текста (без LLM)."""
    lines = _clean_lines(content_text, line_reject_fn=is_noisy_title)
    for line in lines[:15]:
        for pattern in _TITLE_PATTERNS:
            match = pattern.match(line)
            if match:
                raw = clean_glyph_artifacts(match.group(0))
                candidate = _trim(privacy.sanitize_title(raw).replace("[скрыто]", " "))
                if (
                    not is_generic_title(candidate)
                    and not is_noise_title(candidate)
                    and not is_noisy_title(candidate)
                    and len(candidate) >= 8
                ):
                    return candidate
    for line in lines[:8]:
        words = line.split()
        if 3 <= len(words) <= 14 and line[:1].isupper():
            raw = clean_glyph_artifacts(line)
            candidate = _trim(privacy.sanitize_title(raw).replace("[скрыто]", " "))
            if (
                not is_generic_title(candidate)
                and not is_noise_title(candidate)
                and not is_noisy_title(candidate)
                and len(candidate) >= 12
            ):
                return candidate
    return None


def fallback_title(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
) -> str:
    """`Лабораторная работа · Информатика (PDF)` — единая политика с `backend`."""
    return fallback_title_core(
        discipline=discipline,
        material_type=material_type,
        filename=filename,
        course=course,
        silent_formats=SILENT_FORMATS,
        subject_replaces_other=True,
    )


def clean_material_fields(
    *,
    title: str | None,
    description: str | None,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    content_text: str | None = None,
) -> tuple[str, str]:
    """Заголовок и описание для ингеста: безликое/шумное/битое заменяется, пустое — заполняется."""
    resolved = normalize_homoglyphs_and_nfkc(clean_glyph_artifacts(str(title or "").strip()))
    has_text = bool(str(content_text or "").strip())
    if (is_generic_title(resolved) or is_noise_title(resolved) or is_noisy_title(resolved)) and content_text:
        from_text = title_from_text(content_text)
        if from_text:
            resolved = from_text
    if is_generic_title(resolved) or is_noise_title(resolved) or is_noisy_title(resolved):
        resolved = fallback_title(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
    resolved = _strip_format_suffix(resolved)

    if is_garbage_title(resolved) or is_noise_title(resolved) or is_noisy_title(resolved):
        replacement = title_from_text(content_text) if has_text else None
        if replacement and not is_garbage_or_broken_title(replacement) and not is_noise_title(replacement):
            resolved = replacement
        else:
            resolved = fallback_title(
                discipline=discipline,
                material_type=material_type,
                filename=filename,
                course=course,
            )
    elif is_garbage_or_broken_title(resolved):
        cleaned_title = clean_broken_title(resolved)
        if (
            cleaned_title
            and not is_garbage_or_broken_title(cleaned_title)
            and not is_noise_title(cleaned_title)
            and len(cleaned_title) >= 8
        ):
            resolved = cleaned_title
        else:
            replacement = title_from_text(content_text) if content_text else None
            if replacement and not is_garbage_or_broken_title(replacement) and not is_noise_title(replacement):
                resolved = replacement
            else:
                resolved = fallback_title(
                    discipline=discipline,
                    material_type=material_type,
                    filename=filename,
                    course=course,
                )

    resolved_description = clean_glyph_artifacts(str(description or "").strip())
    if not resolved_description:
        resolved_description = fallback_description(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
    resolved_description = _clean_description(resolved_description)
    return resolved[:300], resolved_description[:2000]


__all__ = [
    "DESCRIPTION_MAX",
    "SILENT_FORMATS",
    "TYPE_LABELS",
    "TitleTags",
    "clean_material_fields",
    "extract_legacy_title_tags",
    "fallback_description",
    "fallback_title",
    "has_broken_punctuation",
    "is_chat_phrase_title",
    "is_generic_title",
    "is_noise_title",
    "is_noisy_ocr",
    "is_noisy_title",
    "title_from_text",
]
