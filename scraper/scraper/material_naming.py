"""Лёгкий авто-нейминг материалов для `scraper` (обёртка над `mai_common.naming_core`, W1-01a).

Модуль без ML и без сети; поведение маркеров `[Фото]`/`[Скан]` сохранено.
"""
from __future__ import annotations

import importlib.util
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
    SILENT_FORMATS as _SILENT_FORMATS,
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
    normalize_course,
    normalize_semester,
    is_generic_title,
    normalize_title_stem as _normalize,
    strip_format_suffix as _strip_format_suffix,
    trim_title as _trim,
)

from . import privacy


def title_from_text(content_text: str | None) -> str | None:
    """Заголовок из уже обезличенного текста (без LLM)."""
    lines = _clean_lines(content_text)
    for line in lines[:15]:
        for pattern in _TITLE_PATTERNS:
            match = pattern.match(line)
            if match:
                candidate = _trim(privacy.sanitize_title(match.group(0)).replace("[скрыто]", " "))
                if not is_generic_title(candidate) and len(candidate) >= 8:
                    return candidate
    for line in lines[:8]:
        words = line.split()
        if 3 <= len(words) <= 14 and line[:1].isupper():
            candidate = _trim(privacy.sanitize_title(line).replace("[скрыто]", " "))
            if not is_generic_title(candidate) and len(candidate) >= 12:
                return candidate
    return None


def fallback_title(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
) -> str:
    """`Лабораторная работа · Информатика (PDF)` — когда осмысленного названия нет."""
    return fallback_title_core(
        discipline=discipline,
        material_type=material_type,
        filename=filename,
        course=course,
        silent_formats=_SILENT_FORMATS,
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
    """Заголовок и описание для ингеста: безликое заменяется, пустое — заполняется."""
    resolved = str(title or "").strip()
    if is_generic_title(resolved) and content_text:
        from_text = title_from_text(content_text)
        if from_text:
            resolved = from_text
    if is_generic_title(resolved):
        resolved = fallback_title(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
    resolved = _strip_format_suffix(resolved)
    from .title_quality import (
        clean_broken_title,
        is_garbage_or_broken_title,
        is_garbage_title,
    )

    if is_garbage_title(resolved):
        replacement = title_from_text(content_text) if content_text else None
        if replacement and not is_garbage_or_broken_title(replacement):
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
            and len(cleaned_title) >= 8
        ):
            resolved = cleaned_title
        else:
            replacement = title_from_text(content_text) if content_text else None
            if replacement and not is_garbage_or_broken_title(replacement):
                resolved = replacement
    resolved_description = str(description or "").strip()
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
    "TYPE_LABELS",
    "TitleTags",
    "clean_material_fields",
    "extract_legacy_title_tags",
    "fallback_description",
    "fallback_title",
    "has_broken_punctuation",
    "is_generic_title",
    "title_from_text",
]
