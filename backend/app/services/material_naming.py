"""3-ступенчатый авто-нейминг учебных материалов (Фаза 7D-1, W1-01a).

Общие pure-stdlib константы и функции вынесены в `mai_common.naming_core`;
поведение маркеров `[Фото]`/`[Скан]` сохранено без изменений.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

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
    MIN_USEFUL_CHARS,
    NOISE_MARKERS as _NOISE_MARKERS,
    PHOTO_SCAN_MARKER_RE,
    SILENT_FORMATS,
    TECH_NAME_RE as _TECH_NAME_RE,
    TEXT_WINDOW,
    TITLE_MAX,
    TITLE_PATTERNS as _TITLE_PATTERNS,
    TYPE_LABELS,
    TitleTags,
    clean_metadata_text as _metadata_text,
    clean_text_lines,
    cut_at_sentence as _cut_at_sentence,
    extract_legacy_title_tags,
    fallback_description,
    fallback_title_core,
    file_extension as _extension,
    has_broken_punctuation,
    is_chat_phrase_title,
    normalize_course,
    normalize_semester,
    is_garbage_description,
    is_generic_title,
    is_noise_title,
    is_service_description as _is_service_description,
    normalize_title_stem as _normalize_title,
    parse_llm_json,
    strip_markdown as _strip_markdown,
    trim_title as _trim_title,
)
from mai_common.title_quality import (  # noqa: E402
    clean_glyph_artifacts,
    is_garbage_or_broken_title,
    normalize_homoglyphs_and_nfkc,
)

from . import privacy
from .vision import is_noisy_ocr

#: Фаза 19: нейминг — через DeepSeek (фон, под дневным стоп-краном).
LLM_PROVIDERS = ("deepseek",)

_SYSTEM_PROMPT = (
    "Ты — библиотекарь учебных материалов Московского авиационного института. "
    "По фрагменту ОБЕЗЛИЧЕННОГО текста файла придумай название и краткое описание. "
    "Требования:\n"
    "1. Только русский язык, без англицизмов и воды.\n"
    "2. Никаких ФИО (студентов и преподавателей), номеров и шифров групп, email, "
    "телефонов, ссылок, названий вуза — их в ответе быть не должно.\n"
    "3. Не выдумывай факты: только то, что реально видно в тексте.\n"
    "4. title — 4–10 слов, до 110 символов, отражает реальную тему файла "
    "(например: «Конспект лекций: линейные ДУ и уравнения с постоянными коэффициентами»).\n"
    "5. description — 1–2 коротких предложения о содержании: темы, формулы, "
    "примеры, наличие билетов или задач, до 280 символов.\n"
    'Ответ — строго JSON-объект: {"title": "...", "description": "..."}'
)


@dataclass(slots=True)
class MaterialNames:
    """Результат нейминга: что подставить и откуда взялось (`source`)."""

    title: str | None
    description: str | None
    source: str  # text | llm | fallback | none


def is_service_description(value: str | None) -> bool:
    """Публичная обёртка: служебное описание (`Автоматически собрано: URL`)."""
    return _is_service_description(value)


def is_noisy_title(value: str | None) -> bool:
    """Заголовок — OCR-кракозябры («ПЕ ми 3 tere т)»), а не тема материала."""
    clean = extract_legacy_title_tags(value).clean_title
    if not clean:
        return False
    return is_noisy_ocr(clean)


def needs_naming(title: str | None, description: str | None) -> bool:
    """Нужно ли догенерировать поля: generic/шумный/битый title, пустое/служебное описание."""
    norm_title = normalize_homoglyphs_and_nfkc(title)
    return (
        is_generic_title(norm_title)
        or is_noise_title(norm_title)
        or is_noisy_title(norm_title)
        or is_garbage_or_broken_title(norm_title)
        or has_broken_punctuation(norm_title)
        or _is_service_description(description)
        or is_garbage_description(description)
    )


def _clean_lines(content_text: str | None, limit: int = TEXT_WINDOW) -> list[str]:
    return clean_text_lines(content_text, limit=limit, line_reject_fn=is_noisy_title)


def build_masked_raw_title(title: str | None, *, max_len: int = 500) -> str | None:
    """Формирует `raw_title` после цензуры/маскирования и очистки заглушек (B3.7)."""
    from .censorship import censor_mask

    cleaned = privacy.clean_placeholder(str(title or ""))
    if not cleaned:
        return None
    masked = censor_mask(cleaned)
    masked = re.sub(r"\s+", " ", masked).strip()
    return masked[:max_len] if masked else None


def _finalize_title(value: str) -> str:
    """Титул/LLM-ответ → публичный заголовок: `privacy.py`, без `[скрыто]` и артефактов, ≤110."""
    text = clean_glyph_artifacts(str(value or ""))
    text = privacy.sanitize_title(text)
    text = text.replace(privacy.REDACTED, " ")
    return _trim_title(re.sub(r"\s+", " ", text))


def title_from_text(content_text: str | None) -> str | None:
    """Ступень 1: осмысленный заголовок из очищенного текста (без LLM)."""
    lines = _clean_lines(content_text)
    if not lines:
        return None

    for line in lines[:15]:
        for pattern in _TITLE_PATTERNS:
            match = pattern.match(line)
            if match:
                candidate = _finalize_title(match.group(0))
                if (
                    not is_generic_title(candidate)
                    and not is_noise_title(candidate)
                    and not is_noisy_title(candidate)
                    and len(candidate) >= 8
                ):
                    return candidate

    for line in lines[:8]:
        if re.search(r"\d{4,}", line) or re.search(r"(?:рис|табл|формул|стр)\b", line, re.I):
            continue
        words = line.split()
        if 3 <= len(words) <= 14 and line[:1].isupper():
            candidate = _finalize_title(line)
            if (
                not is_generic_title(candidate)
                and not is_noise_title(candidate)
                and not is_noisy_title(candidate)
                and len(candidate) >= 12
            ):
                return candidate
    return None


def sanitize_description(text: str | None) -> str:
    """Описание через `privacy.py` + зачистка разметки/обрезка по предложению."""
    value = privacy.sanitize_text(str(text or ""), body_mode=True)
    value = _strip_markdown(value)
    value = re.sub(r"\s+\d{1,2}$", "", value)
    value = re.sub(r"\s+", " ", value).strip(" .,:;-–—")
    if not value or privacy.residual_pii(value, body_mode=True):
        return ""
    value = _cut_at_sentence(value, DESCRIPTION_MAX)
    return value.rstrip(" ,.;:—-")


def description_from_text(content_text: str | None, title: str | None = None) -> str | None:
    """1–2 содержательных предложения из начала текста (если текста достаточно)."""
    raw = re.sub(r"\s+", " ", str(content_text or "")[:TEXT_WINDOW]).strip()
    if len(raw) < MIN_USEFUL_CHARS:
        return None
    normalized_title = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    picked: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", raw):
        value = sentence.strip(" #*->•·").strip()
        if not 30 <= len(value) <= 220:
            continue
        lowered = value.lower()
        if any(
            marker in lowered
            for marker in (
                "учебный материал",
                "московский авиационный",
                "автоматически собрано",
                "оглавление",
                "[скрыто]",
            )
        ):
            continue
        if normalized_title and lowered.startswith(normalized_title[:40]):
            continue
        if is_noisy_title(value):
            continue
        cleaned = sanitize_description(value)
        if not cleaned or privacy.REDACTED in cleaned:
            continue
        picked.append(cleaned)
        if len(" ".join(picked)) >= 140:
            break
    if not picked:
        return None
    return sanitize_description(" ".join(picked))[:DESCRIPTION_MAX].rstrip(" ,.;:—-") or None


def fallback_title(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    material_id: int | None = None,
    has_text: bool = False,
) -> str:
    """Ступень 3: информативное название из метаданных."""
    return fallback_title_core(
        discipline=discipline,
        material_type=material_type,
        filename=filename,
        course=course,
        material_id=material_id,
        has_text=has_text,
        silent_formats=SILENT_FORMATS,
        subject_replaces_other=True,
    )


def _default_llm_call(messages: list[dict[str, str]]) -> str:
    """DeepSeek-вызов (фон): импорт ленивый, чтобы модуль оставался лёгким."""
    from ..llm_client import chat_sync

    return chat_sync(messages, temperature=0.2, json_mode=True, providers=list(LLM_PROVIDERS))


def _llm_names(
    *,
    window: str,
    discipline: str,
    material_type: str,
    llm_call: Callable[[list[dict[str, str]]], str],
) -> tuple[str, str]:
    """Ступень 2: JSON `{title, description}` от LLM. Ошибки → ("", "")."""
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"])
    user_prompt = (
        f"Предмет: {discipline or 'не указан'}\n"
        f"Тип материала: {label}\n"
        f"Фрагмент текста:\n{window}\n\n"
        "Верни JSON с полями title и description."
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    try:
        raw = llm_call(messages)
    except Exception:  # noqa: BLE001
        return "", ""
    data = parse_llm_json(raw)
    if not data:
        return "", ""
    title = _finalize_title(str(data.get("title") or ""))
    description = sanitize_description(str(data.get("description") or ""))
    if (
        is_generic_title(title)
        or len(title) < 8
        or is_noise_title(title)
        or is_noisy_title(title)
    ):
        title = ""
    if description and (
        privacy.REDACTED in description
        or len(description) < 25
        or is_garbage_description(description)
    ):
        description = ""
    return title, description


def suggest_names(
    *,
    content_text: str | None,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    material_id: int | None = None,
    use_llm: bool = True,
    llm_call: Callable[[list[dict[str, str]]], str] | None = None,
    min_useful_chars: int = MIN_USEFUL_CHARS,
) -> MaterialNames:
    """Полный 3-ступенчатый нейминг. Возвращает непустые title и description."""
    lines = _clean_lines(content_text)
    useful_chars = sum(len(item) for item in lines)
    title = title_from_text(content_text)
    if title and (is_generic_title(title) or is_noisy_title(title)):
        title = None
    description = (
        description_from_text(content_text, title) if useful_chars >= min_useful_chars else None
    )
    source = "text" if title else "none"

    if use_llm and useful_chars >= min_useful_chars and (not title or not description):
        window = "\n".join(lines)[:TEXT_WINDOW]
        llm_title, llm_description = _llm_names(
            window=window,
            discipline=discipline,
            material_type=material_type,
            llm_call=llm_call or _default_llm_call,
        )
        if llm_title:
            title = llm_title
            source = "llm"
        if llm_description:
            description = llm_description
            if source == "none":
                source = "llm"

    if not title or is_generic_title(title) or is_noisy_title(title):
        title = fallback_title(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
            material_id=material_id,
            has_text=bool(str(content_text or "").strip()),
        )
        source = "fallback"

    if not description:
        description = fallback_description(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
        if source == "none":
            source = "fallback"

    return MaterialNames(title=title, description=description, source=source)


__all__ = [
    "DESCRIPTION_MAX",
    "MIN_USEFUL_CHARS",
    "MaterialNames",
    "SILENT_FORMATS",
    "TEXT_WINDOW",
    "TITLE_MAX",
    "TYPE_LABELS",
    "TitleTags",
    "build_masked_raw_title",
    "description_from_text",
    "extract_legacy_title_tags",
    "fallback_description",
    "fallback_title",
    "has_broken_punctuation",
    "is_chat_phrase_title",
    "is_garbage_description",
    "is_generic_title",
    "is_noise_title",
    "is_noisy_title",
    "is_service_description",
    "needs_naming",
    "parse_llm_json",
    "sanitize_description",
    "suggest_names",
    "title_from_text",
]
