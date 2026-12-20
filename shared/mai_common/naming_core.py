"""Общие pure-stdlib функции и константы нейминга учебных материалов (W1-01a).

Используется в `backend/app/services/material_naming.py` и
`scraper/scraper/material_naming.py` без изменения поведения `[Фото]`/`[Скан]`.
Только stdlib (`re`, `json`).
"""
from __future__ import annotations

import json
import re
from typing import Callable

TEXT_WINDOW = 2000
MIN_USEFUL_CHARS = 150
TITLE_MAX = 110
DESCRIPTION_MAX = 280

#: Человеческие подписи типов (единый справочник для backend и scraper).
TYPE_LABELS: dict[str, str] = {
    "lecture": "Лекции",
    "lab": "Лабораторная работа",
    "homework": "Домашнее задание",
    "coursework": "Курсовая работа",
    "exam": "Экзаменационные билеты",
    "test": "Контрольная работа",
    "report": "Отчёт",
    "other": "Учебные материалы",
}

#: Маркеры фото/сканов (`[Фото, 3 стр.]`, `[Скан, 22 стр.]`).
PHOTO_SCAN_MARKER_RE = re.compile(r"\[(?:Фото|Скан)\b", re.IGNORECASE)

#: Названия, которые считаются безликими.
GENERIC_TITLE_RE = re.compile(
    r"^(?:"
    r"учебн\w*\s+материал\w*"
    r"|материал\w*"
    r"|без\s+названия"
    r"|untitled|document|documento|doc|file|new\s+document"
    r"|img|image|photo|picture|scan|dsc"
    r")\s*(?:[№#\-_. ]*\d{1,3})?$",
    re.IGNORECASE,
)

#: Технические имена файлов: `scan_04`, `img_12`, `lab1_v2`, `file (1)`, `doc-3`.
TECH_NAME_RE = re.compile(
    r"^(?:"
    r"(?:scan|img|image|dsc|photo|picture|doc|document|file|lab|lr|pr|variant|v)"
    r"[\s_\-.]*(?:\d{1,3}|[а-яa-z])?"
    r"(?:[\s_\-.]+(?:v|ver|version|final|copy|копия|итог)?\d{0,3})?"
    r")\s*(?:\(\d{1,2}\))?$",
    re.IGNORECASE,
)

#: Строки титульника/служебного шума — из них заголовок не берём.
NOISE_MARKERS: tuple[str, ...] = (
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
    "министерство",
    "федеральное государственное",
)

#: Символы кода/консоли: такие строки заголовком быть не могут.
CODE_MARKERS: tuple[str, ...] = (
    "$", ">", "{", "}", ";", "~/", "console", "@", "::", "()", "gcc", "makefile",
)

#: Явные шаблоны заголовков методичек/лабораторных/билетов.
TITLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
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
        r"^типов\w+\s+расч[её]т.*",
        r"^задачи?\s+и\s+упражнени\w+.*",
        r"^вопросы\s+к\s+(?:экзамену|зач[её]ту).*",
    )
)

#: Технические «дисциплины», которые не должны попадать в название.
GENERIC_DISCIPLINES: frozenset[str] = frozenset(
    {"другое", "общее", "прочее", "new subject", "new_subject", "none", "null"}
)

#: Форматы, которые не дописываются суффиксом в название.
SILENT_FORMATS: frozenset[str] = frozenset({"MD", "TXT", "TEX", "IPYNB"})

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_CONTACT_RE = re.compile(r"(?:https?://)?(?:t\.me|vk\.com|github\.com)/\S+", re.IGNORECASE)
_POSITION_START_RE = re.compile(
    r"^(?:доцент|профессор|ассистент|заведующий|студент(?:ка)?|преподаватель"
    r"|кафедра|кафедры|факультет|институт|университет)\b",
    re.IGNORECASE,
)


_INT_RE = re.compile(r"[+-]?\d+")


def _normalize_int_in_range(value: object, low: int, high: int) -> int | None:
    """Преобразует int/str в целое в диапазоне [low, high]; всё прочее → None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        num = value
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped or not _INT_RE.fullmatch(stripped):
            return None
        num = int(stripped)
    else:
        return None
    return num if low <= num <= high else None


def normalize_course(value: object) -> int | None:
    """Валидация номера курса МАИ (1..6); годы/шифры/мусор → None."""
    return _normalize_int_in_range(value, 1, 6)


def normalize_semester(value: object) -> int | None:
    """Валидация номера семестра (1..12); всё вне диапазона → None."""
    return _normalize_int_in_range(value, 1, 12)


def normalize_title_stem(value: str | None) -> str:
    """Убирает расширение, подчёркивания и лишние пробелы из названия/имени файла."""
    text = str(value or "").strip()
    text = re.sub(
        r"\.(?:pdf|docx?|pptx?|txt|md|zip|rar|7z|djvu|rtf|odt|xlsx?|csv"
        r"|png|jpe?g|gif|bmp|webp|tiff?)$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[_]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_generic_title(title: str | None) -> bool:
    """Безликое/техническое название: «Учебный материал 1», `scan_04.pdf`, `file (1)`."""
    if PHOTO_SCAN_MARKER_RE.search(str(title or "")):
        return False
    text = normalize_title_stem(title)
    if not text or len(text) < 4:
        return True
    lowered = text.lower()
    if GENERIC_TITLE_RE.match(lowered) or TECH_NAME_RE.match(lowered):
        return True
    if re.fullmatch(r"[\d\s.,\-_№#()]+", text):
        return True
    if re.fullmatch(r"(?:файл|file|lab|scan|img)[\s_\-]*\(?\d+\)?(?:[\s_\-]+v\d+)?", lowered):
        return True
    return False


def is_service_description(value: str | None) -> bool:
    """Служебное описание (`Автоматически собрано: URL`)."""
    low = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    if not low:
        return True
    if low.startswith(("автоматически собрано", "открытый студенческий архив")):
        return True
    return bool(re.fullmatch(r"(?:https?://|www\.)\S+", low))


def is_noise_title(value: str | None) -> bool:
    """«доцент 806 кафедры», «Only natural numbers are allowed!» — не тема материала."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return True
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", text)
    if letters:
        latin = sum(1 for char in letters if char.isascii())
        if latin / len(letters) > 0.6 and len(text) > 12:
            return True
    if _POSITION_START_RE.match(text):
        return True
    if len(text.split()) <= 4 and re.search(r"\bкафедр\w*\b", text, re.IGNORECASE):
        return True
    return False


def is_garbage_description(value: str | None) -> bool:
    """Описание-OCR-мусор: КАПС-полотно или слово, повторённое 3+ раза."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) < 40:
        return False
    letters = [char for char in text if char.isalpha()]
    if letters:
        upper = sum(1 for char in letters if char.isupper())
        if upper / len(letters) > 0.65:
            return True
    counts: dict[str, int] = {}
    for word in re.findall(r"[А-Яа-яЁёA-Za-z]{4,}", text.lower()):
        counts[word] = counts.get(word, 0) + 1
    return bool(counts) and max(counts.values()) >= 3


def trim_title(value: str, limit: int = TITLE_MAX) -> str:
    """Обрезает название до `limit` символов по границе слова."""
    text = re.sub(r"\s+", " ", value).strip(" .,:;-–—«»\"'")
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" .,:;-–—")


def clean_metadata_text(value: str, limit: int = 80) -> str:
    """Метаданные из справочника (предмет) — убираем только ссылки и контакты."""
    text = _URL_RE.sub(" ", str(value or ""))
    text = _CONTACT_RE.sub(" ", text)
    text = _EMAIL_RE.sub(" ", text)
    text = _PHONE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–—")[:limit]
    if text.lower() in GENERIC_DISCIPLINES:
        return ""
    return text


def file_extension(filename: str | None) -> str:
    """Расширение файла в верхнем регистре (`PDF`, `MD`) или пустая строка."""
    match = re.search(r"\.([A-Za-z0-9]{2,5})$", str(filename or "").strip())
    return match.group(1).upper() if match else ""


def strip_format_suffix(value: str) -> str:
    """Убирает хвостовой формат-суффикс: «Лекции · Тема (MD)» → «Лекции · Тема»."""
    text = re.sub(r"\s*\((?:MD|TXT|TEX|IPYNB)\)\s*$", "", str(value or ""), flags=re.IGNORECASE)
    return text.strip()


def strip_markdown(value: str) -> str:
    """Убирает сырую Markdown-разметку из описания (`#`, `* :`, `>`, бэктики)."""
    text = str(value or "")
    text = re.sub(r"^\s*[#>]+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_`]+", " ", text)
    text = re.sub(r"\s*:\s*", ": ", text)
    return re.sub(r"\s+", " ", text).strip()


def cut_at_sentence(value: str, limit: int = DESCRIPTION_MAX) -> str:
    """Обрезает строго по границе предложения (или слова), а не на середине."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    boundary = max(window.rfind("."), window.rfind("!"), window.rfind("?"))
    if boundary >= 40:
        return window[: boundary + 1].strip()
    if " " in window:
        window = window[: window.rfind(" ")]
    return window.rstrip(" ,;:—-")


def clean_description_text(value: str, limit: int = DESCRIPTION_MAX) -> str:
    """Описание без Markdown-мусора и висящих номеров, обрезка по предложению."""
    text = re.sub(r"[#*_`>]+", " ", str(value or ""))
    text = re.sub(r"\s*:\s*", ": ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+\d{1,2}$", "", text)
    text = cut_at_sentence(text, limit)
    return text.strip().strip(" ,;:—-")


def clean_text_lines(
    content_text: str | None,
    *,
    limit: int = TEXT_WINDOW,
    line_reject_fn: Callable[[str], bool] | None = None,
) -> list[str]:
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
        if any(marker in lowered for marker in NOISE_MARKERS):
            continue
        if any(marker in text for marker in CODE_MARKERS):
            continue
        if line_reject_fn is not None and line_reject_fn(text):
            continue
        words = [
            word for word in re.split(r"\s+", text) if re.search(r"[А-Яа-яЁёA-Za-z]{2,}", word)
        ]
        if len(words) < 2:
            continue
        result.append(text)
        if sum(len(item) for item in result) >= limit:
            break
    return result


def fallback_title_core(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
    material_id: int | None = None,
    silent_formats: frozenset[str] = frozenset({"MD"}),
    subject_replaces_other: bool = False,
) -> str:
    """Информативное название из метаданных (`Лабораторная работа · Информатика (PDF)`)."""
    type_key = str(material_type or "other").lower()
    label = TYPE_LABELS.get(type_key, TYPE_LABELS["other"])
    subject = clean_metadata_text(discipline, 80)
    if is_generic_title(subject):
        subject = ""

    extras: list[str] = []
    extension = file_extension(filename)
    if extension and extension not in silent_formats:
        extras.append(extension)
    if course and 1 <= int(course) <= 6:
        extras.append(f"{course} курс")
    if material_id and not subject:
        extras.append(f"№{material_id}")

    base = f"{label} · {subject}" if subject else label
    if subject_replaces_other and type_key == "other" and subject:
        base = subject
    title = f"{base} ({', '.join(extras)})" if extras else base
    return trim_title(title) or label


def fallback_description(
    *,
    discipline: str = "",
    material_type: str = "other",
    filename: str = "",
    course: int | None = None,
) -> str:
    """Короткое честное описание из метаданных."""
    label = TYPE_LABELS.get(str(material_type or "other").lower(), TYPE_LABELS["other"]).lower()
    subject = clean_metadata_text(discipline, 80)
    if subject and not is_generic_title(subject):
        head = f"Материал по предмету «{subject}»"
    else:
        head = "Учебный материал"
    detail = f"Тип: {label}"
    if course and 1 <= int(course) <= 6:
        detail += f", {course} курс"
    extension = file_extension(filename)
    if extension:
        detail += f", формат {extension}"
    return f"{head}. {detail}."[:DESCRIPTION_MAX]


def parse_llm_json(raw: str | None) -> dict | None:
    """Достаёт JSON-объект из ответа модели (в т.ч. в ```json-обёртке)."""
    text = str(raw or "").replace("```json", "```").replace("```", "").strip()
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "CODE_MARKERS",
    "DESCRIPTION_MAX",
    "GENERIC_DISCIPLINES",
    "GENERIC_TITLE_RE",
    "MIN_USEFUL_CHARS",
    "NOISE_MARKERS",
    "PHOTO_SCAN_MARKER_RE",
    "SILENT_FORMATS",
    "TECH_NAME_RE",
    "TEXT_WINDOW",
    "TITLE_MAX",
    "TITLE_PATTERNS",
    "TYPE_LABELS",
    "clean_description_text",
    "clean_metadata_text",
    "clean_text_lines",
    "cut_at_sentence",
    "fallback_description",
    "fallback_title_core",
    "file_extension",
    "is_garbage_description",
    "is_generic_title",
    "is_noise_title",
    "is_service_description",
    "normalize_course",
    "normalize_semester",
    "normalize_title_stem",
    "parse_llm_json",
    "strip_format_suffix",
    "strip_markdown",
    "trim_title",
]
