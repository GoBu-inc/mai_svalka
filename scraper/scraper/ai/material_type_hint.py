"""Тип материала по названию — детерминированные правила (P1-1/P1-2).

Зачем: LLM-классификатор путал «Реферат …» с курсовой (`coursework`) и оставлял
«Лабораторные работы …» в `other`. Правило по названию применяется после ответа
модели и перекрывает её тип, если название однозначно.

Копия `backend/app/services/material_types.infer_type_from_title()`: `scraper`
не может импортировать `backend` (правило изоляции от ML — см.
`scraper/tests/test_no_ml_imports.py`), поэтому модуль продублирован осознанно.
Тесты: `scraper/tests/test_material_title_type.py`.
"""
from __future__ import annotations

import re

#: Название-шаблон: тип по нему определить нельзя.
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
    """Канонический `materials.type` по названию или `None` («не определить»)."""
    text = (title or "").strip().lower().replace("ё", "е")
    if not text:
        return None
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


__all__ = ["infer_type_from_title"]
