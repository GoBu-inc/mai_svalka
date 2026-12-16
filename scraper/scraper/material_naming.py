"""Лёгкий авто-нейминг материалов для `scraper` (Фаза 7D-1).

`backend` генерирует названия полноценно (`app/services/material_naming.py`,
3 ступени с бесплатным GigaChat). У `scraper` задача скромнее: не пропускать в
библиотеку безликие «Учебный материал» / `scan_04.pdf` — при ингесте сразу
подставляется информативное имя из метаданных (тип + предмет + формат).
Развёрнутое название и описание позже достроит `worker` через GigaChat.

Модуль без ML и без сети: проверяется `pytest tests` вместе с остальными.
"""
from __future__ import annotations

import re

from . import privacy

TEXT_WINDOW = 2000
TITLE_MAX = 110
DESCRIPTION_MAX = 280

#: Человеческие подписи типов (как в backend `TYPE_LABELS`).
TYPE_LABELS = {
    "lecture": "Лекции",
    "lab": "Лабораторная работа",
    "homework": "Домашнее задание",
    "coursework": "Курсовая работа",
    "exam": "Экзаменационные билеты",
    "test": "Контрольная работа",
    "report": "Отчёт",
    "other": "Учебные материалы",
}

_GENERIC_TITLE_RE = re.compile(
    r"^(?:"
    r"учебн\w*\s+материал\w*"
    r"|материал\w*"
    r"|без\s+названия"
    r"|untitled|document|documento|doc|file|new\s+document"
    r"|img|image|photo|picture|scan|dsc"
    r")\s*(?:[№#\-_. ]*\d{1,3})?$",
    re.IGNORECASE,
)
_TECH_NAME_RE = re.compile(
    r"^(?:"
    r"(?:scan|img|image|dsc|photo|picture|doc|document|file|lab|lr|pr|variant|v)"
    r"[\s_\-.]*(?:\d{1,3}|[а-яa-z])?"
    r"(?:[\s_\-.]+(?:v|ver|version|final|copy|копия|итог)?\d{0,3})?"
    r")\s*(?:\(\d{1,2}\))?$",
    re.IGNORECASE,
)

_NOISE_MARKERS = (
    "московский авиационный институт",
    "национальный исследовательский университет",
    "институт №",
    "факультет",
    "кафедра",
    "автоматически собрано",
    "открытый студенческий архив",
    "проверил",
    "выполнил",
    "студент",
    "оглавление",
    "содержание",
)
_CODE_MARKERS = ("$", ">", "{", "}", ";", "~/", "console", "@", "::", "()")

_TITLE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^лабораторн\w+\s+работа(?:\s*(?:№|номер)?\s*\d+)?(?:\s+по\s+курсу\s+.+)?",
        r"^лабораторн\w+\s+практикум.*",
        r"^конспект\s+лекций.*",
        r"^лекци\w+.*",
        r"^методическ\w+\s+указани\w+.*",
        r"^учебн\w+\s+пособие.*",
        r"^курсов\w+\s+работ\w*.*",
        r"^реферат.*",
        r"^отч[её]т.*",
        r"^контрольн\w+\s+работ\w*.*",
        r"^экзаменационн\w+\s+билет\w*.*",
        r"^практикум.*",
        r"^домашн\w+\s+задани\w+.*",
    )
)

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CONTACT_RE = re.compile(r"(?:https?://)?(?:t\.me|vk\.com|github\.com)/\S+", re.IGNORECASE)
#: Технические «дисциплины», которые не должны попадать в название.
_GENERIC_DISCIPLINES = {"другое", "общее", "прочее", "new subject", "new_subject", "none", "null"}

#: Форматы, которые не дописываются в название (M-3): «… (MD)» лишний —
#: формат видно в карточке файла. PDF/DOCX оставляем (они несут смысл).
_SILENT_FORMATS = {"MD", "TXT", "TEX", "IPYNB"}
#: Сырая Markdown-разметка в описаниях (`#`, `* :`, `>`, бэктики).
_MARKUP_RE = re.compile(r"[#*_`>]+")


def _strip_format_suffix(value: str) -> str:
    """Убирает хвостовой формат-суффикс: «Лекции · Тема (MD)» → «Лекции · Тема»."""
    text = re.sub(r"\s*\((?:MD|TXT|TEX|IPYNB)\)\s*$", "", str(value or ""), flags=re.IGNORECASE)
    return text.strip()


def _clean_description(value: str, limit: int = DESCRIPTION_MAX) -> str:
    """Описание без Markdown-мусора и висящих номеров, обрезка по предложению (M-3)."""
    text = _MARKUP_RE.sub(" ", str(value or ""))
    text = re.sub(r"\s*:\s*", ": ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+\d{1,2}$", "", text)
    if len(text) > limit:
        window = text[:limit]
        boundary = max(window.rfind("."), window.rfind("!"), window.rfind("?"))
        if boundary >= 40:
            text = window[: boundary + 1]
        elif " " in window:
            text = window[: window.rfind(" ")]
        else:
            text = window
    # Точку в конце НЕ срезаем: обрезка по границе предложения должна сохранять «.».
    return text.strip().strip(" ,;:—-")


def _normalize(value: str | None) -> str:
    text = str(value or "").strip()
    text = re.sub(
        r"\.(?:pdf|docx?|pptx?|txt|md|zip|rar|7z|djvu|rtf|odt|xlsx?|csv"
        r"|png|jpe?g|gif|bmp|webp|tiff?)$",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(r"[_]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_generic_title(title: str | None) -> bool:
    """«Учебный материал 1», «Без названия», `scan_04.pdf`, `file (1)`, `004`."""
    if re.search(r"\[(?:Фото|Скан)\b", str(title or ""), re.IGNORECASE):
        return False
    text = _normalize(title)
    if not text or len(text) < 4:
        return True
    lowered = text.lower()
    if _GENERIC_TITLE_RE.match(lowered) or _TECH_NAME_RE.match(lowered):
        return True
    if re.fullmatch(r"[\d\s.,\-_№#()]+", text):
        return True
    return False


def _trim(value: str) -> str:
    text = re.sub(r"\s+", " ", value).strip(" .,:;-–—«»\"'")
    if len(text) <= TITLE_MAX:
        return text
    cut = text[:TITLE_MAX]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" .,:;-–—")


def _metadata_text(value: str, limit: int = 80) -> str:
    """Предмет из справочника: вырезаем только ссылки/контакты, не трогая слова."""
    text = _URL_RE.sub(" ", str(value or ""))
    text = _CONTACT_RE.sub(" ", text)
    text = _EMAIL_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–—")[:limit]
    if text.lower() in _GENERIC_DISCIPLINES:
        return ""
    return text


def _extension(filename: str | None) -> str:
    match = re.search(r"\.([A-Za-z0-9]{2,5})$", str(filename or "").strip())
    return match.group(1).upper() if match else ""


def _clean_lines(content_text: str | None, limit: int = TEXT_WINDOW) -> list[str]:
    """Строки первого окна текста без титульника, разметки и консольного мусора."""
    raw = str(content_text or "")[: limit * 2]
    result: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        text = re.sub(r"\s+", " ", line.strip().lstrip("#*>-•·")).strip()
        if not text or len(text) < 3:
            continue
        stripped = re.sub(
            r"^(?:учебн\w*\s+материал\w*|материал\w*)\s*(?:[№#\-_. ]*\d{1,3})?\s*[:.\-–—]?\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
        if stripped and len(stripped.split()) >= 2:
            text = stripped
        if is_generic_title(text):
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in _NOISE_MARKERS):
            continue
        if any(marker in text for marker in _CODE_MARKERS):
            continue
        words = [w for w in text.split() if re.search(r"[А-Яа-яЁёA-Za-z]{2,}", w)]
        if len(words) < 2:
            continue
        result.append(text)
        if sum(len(item) for item in result) >= limit:
            break
    return result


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
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"])
    subject = _metadata_text(discipline)
    if is_generic_title(subject):
        subject = ""
    extras: list[str] = []
    extension = _extension(filename)
    if extension and extension not in _SILENT_FORMATS:
        extras.append(extension)
    if course and 1 <= int(course) <= 6:
        extras.append(f"{course} курс")
    base = f"{label} · {subject}" if subject else label
    if str(material_type or "other").lower() == "other" and subject:
        # Безликий тип с известным предметом: название = сам предмет, без «Учебные материалы».
        base = subject
    return _trim(f"{base} ({', '.join(extras)})" if extras else base) or label


def fallback_description(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
) -> str:
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"]).lower()
    subject = _metadata_text(discipline)
    head = f"Материал по предмету «{subject}»" if subject and not is_generic_title(subject) else "Учебный материал"
    detail = f"Тип: {label}"
    if course and 1 <= int(course) <= 6:
        detail += f", {course} курс"
    extension = _extension(filename)
    if extension:
        detail += f", формат {extension}"
    return f"{head}. {detail}."[:DESCRIPTION_MAX]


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
    """Заголовок и описание для ингеста: безликое заменяется, пустое — заполняется.

    Возвращает `(title, description)`, готовые к отправке в backend.
    """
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
    # M-3: «Лекции · Тема (MD)» → «Лекции · Тема».
    resolved = _strip_format_suffix(resolved)
    # Пакет F1: OCR-мусор (`EdF 'rii2s*9'sa+egF ii`) и оборванные заголовки
    # (`... по математическому анализу за`) не должны проскакивать в approved:
    # лечим хвост или заменяем заголовком из текста / метаданных.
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
    "clean_material_fields",
    "fallback_description",
    "fallback_title",
    "is_generic_title",
    "title_from_text",
]

