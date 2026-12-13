"""Тесты лёгкого авто-нейминга в `scraper` (Фаза 7D-1), без сети и БД."""
from __future__ import annotations

from scraper import material_naming as mn


def test_generic_titles_are_detected() -> None:
    for value in (
        "Учебный материал",
        "Учебный материал 1",
        "Без названия",
        "scan_04.pdf",
        "img_12.png",
        "doc-3",
        "lab1_v2.pdf",
        "file (1)",
        "004",
        "",
    ):
        assert mn.is_generic_title(value), value


def test_meaningful_titles_are_kept() -> None:
    for value in (
        "Лабораторные работы по физике, ч. 1. Механика",
        "Дифференциальные уравнения",
        "Конспект лекций: линейные ДУ",
    ):
        assert not mn.is_generic_title(value), value


def test_fallback_title_from_metadata() -> None:
    title = mn.fallback_title(
        discipline="Информатика", material_type="lab", filename="scan_04.pdf", course=2
    )
    assert title == "Лабораторная работа · Информатика (PDF, 2 курс)"
    assert not mn.is_generic_title(title)


def test_fallback_description_from_metadata() -> None:
    description = mn.fallback_description(
        discipline="Информатика", material_type="lab", filename="scan_04.pdf"
    )
    assert "Информатика" in description
    assert "PDF" in description


def test_clean_material_fields_replaces_generic_title() -> None:
    title, description = mn.clean_material_fields(
        title="Учебный материал 3",
        description="",
        discipline="Дискретная математика",
        material_type="coursework",
        filename="scan_04.pdf",
    )
    assert title == "Курсовая работа · Дискретная математика (PDF)"
    assert "Дискретная математика" in description


def test_clean_material_fields_uses_text_title() -> None:
    title, _description = mn.clean_material_fields(
        title="Учебный материал",
        description="Автоматически собрано: https://example.org",
        discipline="Физика",
        material_type="lab",
        filename="scan_04.pdf",
        content_text=(
            "Отчет по лабораторной работе № 10 по курсу Архитектура компьютера\n"
            "Цель работы: изучить кэш-память процессора и конвейер.\n"
        ),
    )
    assert title.lower().startswith("отчет по лабораторной работе")


def test_clean_material_fields_keeps_good_title() -> None:
    title, description = mn.clean_material_fields(
        title="Лекции по теории вероятностей",
        description="Разобраны примеры и задачи.",
        discipline="Теория вероятностей",
        material_type="lecture",
        filename="lectures.pdf",
    )
    assert title == "Лекции по теории вероятностей"
    assert description == "Разобраны примеры и задачи."
