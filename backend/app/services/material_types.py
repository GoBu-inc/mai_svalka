"""Справочник типов учебных материалов (значения `materials.type`).

Единый источник правды для backend: валидация параметров API, ярлыки вкладок
дерева знаний и нормализация «человеческих» названий (бот, LLM, пользователь).

Типы `homework` («ДЗ») и `coursework` («Курсовая») добавлены Фазой 2; старые
`lecture|lab|test|exam|report|other` сохранены без изменений.
"""
from __future__ import annotations

import re

# Порядок словаря = порядок вкладок в карточке преподавателя.
MATERIAL_TYPE_LABELS: dict[str, str] = {
    "lecture": "Лекции",
    "lab": "Лабы",
    "test": "Тесты",
    "exam": "Экзамены",
    "report": "Отчёты",
    "homework": "ДЗ",
    "coursework": "Курсовые",
    "other": "Другое",
}

MATERIAL_TYPES: tuple[str, ...] = tuple(MATERIAL_TYPE_LABELS)
DEFAULT_MATERIAL_TYPE = "other"

# Русские/английские синонимы → каноническое значение `materials.type`.
TYPE_ALIASES: dict[str, str] = {
    "лекция": "lecture",
    "лекции": "lecture",
    "конспект": "lecture",
    "lectures": "lecture",
    "лаба": "lab",
    "лабы": "lab",
    "лабораторная": "lab",
    "лабораторные": "lab",
    "laboratory": "lab",
    "тест": "test",
    "тесты": "test",
    "контрольная": "test",
    "кр": "test",
    "типовик": "test",
    "типовой расчет": "test",
    "типовой расчёт": "test",
    "экзамен": "exam",
    "экзамены": "exam",
    "билеты": "exam",
    "отчет": "report",
    "отчёт": "report",
    "отчёты": "report",
    "реферат": "report",
    "дз": "homework",
    "домашка": "homework",
    "домашнее задание": "homework",
    "домашняя работа": "homework",
    "домашние задания": "homework",
    "homework": "homework",
    "курсовая": "coursework",
    "курсовые": "coursework",
    "курсовик": "coursework",
    "курсовая работа": "coursework",
    "курсовой проект": "coursework",
    "coursework": "coursework",
    "другое": "other",
    "прочее": "other",
    "other": "other",
}


def normalize_material_type(value: str | None) -> str | None:
    """Приводит значение к каноническому типу.

    Возвращает `None`, если значение пустое или неизвестно (чтобы вызывающая
    сторона могла вернуть 400/проигнорировать параметр, а не молча подменить его).
    """
    if value is None:
        return None
    text = str(value).strip().lower().replace("ё", "е")
    if not text:
        return None
    if text in MATERIAL_TYPE_LABELS:
        return text
    return TYPE_ALIASES.get(text)


def is_valid_material_type(value: str) -> bool:
    return normalize_material_type(value) is not None


def type_label(value: str | None) -> str:
    """Русский ярлык вкладки; неизвестный тип не теряется, а показывается как есть."""
    if not value:
        return MATERIAL_TYPE_LABELS[DEFAULT_MATERIAL_TYPE]
    canonical = normalize_material_type(value)
    if canonical:
        return MATERIAL_TYPE_LABELS[canonical]
    return str(value).strip().capitalize()


# --- Тип по названию (детерминированные правила) -----------------------------
#
# Зачем: LLM-классификатор `scraper` регулярно путал «Реферат …» с курсовой
# (`coursework`) и оставлял «Лабораторные работы …» в `other`. Правило по
# названию применяется после классификации и при разовой чистке уже залитых
# материалов (`python -m app.seeds.fix_material_types`).

#: Название-шаблон, по которому тип определить нельзя (scraper подставляет его,
#: когда не смог придумать человеческий заголовок) — правило не применяем.
_GENERIC_TITLE_RE = re.compile(r"^(учебный|методический)\s+материал\b")

#: «Лабораторн…» есть, но это НЕ лабораторная, а методичка/требования/журнал.
_LAB_EXCLUDE_MARKERS: tuple[str, ...] = (
    "журнал",
    "требовани",
    "правила оформления",
    "методические указания",
    "методическое указание",
    "методическое пособие",
    "методического пособия",
    "инструкция",
    "гост ",
    "рабочая программа",
    "программа курса",
)

_REFERAT_RE = re.compile(r"\bреферат")
_LAB_RE = re.compile(r"лабораторн|\bлр\s*[-–—№]?\s*\d|\bлаб[аыу]?\s*\.?\s*раб")
_TEST_RE = re.compile(r"\bтест(ы|ов|а|у)?\b")
_HOMEWORK_RE = re.compile(r"\bдз\b")


def infer_type_from_title(title: str | None) -> str | None:
    """Тип материала по названию; `None` — «по названию не определить».

    Возвращает каноническое значение `materials.type` или `None`, чтобы
    вызывающая сторона оставила текущее значение из БД как есть.
    """
    text = (title or "").strip().lower().replace("ё", "е")
    if not text:
        return None
    # «Учебный материал», «Учебный материал 6» — тип не выводим.
    if _GENERIC_TITLE_RE.match(text) or text == "учебный материал":
        return None

    # Порядок важен: «Реферат по курсу …» не должен стать курсовой.
    if _REFERAT_RE.search(text):
        return "report"
    if _LAB_RE.search(text) and not any(marker in text for marker in _LAB_EXCLUDE_MARKERS):
        return "lab"
    if "курсов" in text:
        return "coursework"
    if "лекц" in text or "конспект" in text:
        return "lecture"
    if "билет" in text or "экзамен" in text:
        return "exam"
    if "контрольн" in text or _TEST_RE.search(text) or "типовой расч" in text:
        return "test"
    if "домашн" in text or _HOMEWORK_RE.search(text):
        return "homework"
    return None
