"""Тип материала по названию (аудит 12.12.2026, P1-1/P1-2)."""
from __future__ import annotations

from scraper.ai.material_type_hint import infer_type_from_title


def test_referat_is_report_not_coursework() -> None:
    assert infer_type_from_title("Реферат по курсу Вычислительные системы") == "report"
    assert infer_type_from_title("РЕФЕРАТ") == "report"


def test_laboratory_titles_are_lab() -> None:
    assert infer_type_from_title("Лабораторные работы по физике, ч. 1") == "lab"
    assert infer_type_from_title("ЛР4 по базам данных") == "lab"
    assert infer_type_from_title("Лаб. работа №2") == "lab"


def test_guidelines_and_journals_are_not_lab() -> None:
    assert infer_type_from_title("Типовой лабораторный журнал кафедры физики") is None
    assert (
        infer_type_from_title("Требования к оформлению журнала для лабораторных работ")
        is None
    )
    assert infer_type_from_title("Методические указания к лабораторным работам") is None
    assert (
        infer_type_from_title(
            "Методическое пособие и программа для выполнения лабораторных работ"
        )
        is None
    )


def test_generic_titles_are_ignored() -> None:
    assert infer_type_from_title("Учебный материал") is None
    assert infer_type_from_title("Учебный материал 6") is None
    assert infer_type_from_title("") is None
    assert infer_type_from_title(None) is None


def test_other_types() -> None:
    assert infer_type_from_title("Курсовая работа по ООП") == "coursework"
    assert infer_type_from_title("Конспект лекций") == "lecture"
    assert infer_type_from_title("Билеты к экзамену") == "exam"
    assert infer_type_from_title("Контрольная работа") == "test"
    assert infer_type_from_title("Домашнее задание 3") == "homework"
