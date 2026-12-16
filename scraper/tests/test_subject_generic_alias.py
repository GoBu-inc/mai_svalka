"""Пакет F1: автопривязка предметов и мусорные заголовки (офлайн-тесты).

Живые баги `/library`, найденные на стенде:
* топик «Учебные материалы» (алиас `материалы` у предмета «Материаловедение»)
  ставил «Материаловедение» + «Институт №9» всем материалам темы — матану,
  программированию и OCR-мусору;
* OCR-мусор `EdF 'rii2s*9'sa+egF ii` и оборванные заголовки попадали в `approved`.
"""
from scraper.classify_index import SubjectIndex
from scraper.title_quality import (
    clean_broken_title,
    is_broken_title,
    is_garbage_or_broken_title,
    is_garbage_title,
)

SUBJECTS = [
    {
        "id": 21,
        "canonical_name": "Материаловедение",
        "aliases": ["материаловедение", "материалы"],
    },
    {
        "id": 68,
        "canonical_name": "Математический анализ",
        "aliases": ["матан", "матанализ"],
    },
    {"id": 6, "canonical_name": "Информатика", "aliases": ["информатика"]},
    {"id": 24, "canonical_name": "Другое", "aliases": ["прочее"]},
]


def test_generic_alias_does_not_match_materials_science() -> None:
    index = SubjectIndex(SUBJECTS)
    # Топик «Учебные материалы» больше не повод поставить «Материаловедение».
    for text in (
        "Учебные материалы",
        "Список вопросов к экзамену по математическому анализу за",
        "Лабораторная работа по программированию на Python",
        "EdF 'rii2s*9'sa+egF ii",
        "Минимальный список вопросов (на уровне формулировок)",
        "Материалы к экзамену",
        "Полезные файлы",
    ):
        subject_id, name, _status = index.match(text, min_len=4)
        assert subject_id != 21 and name != "Материаловедение", (text, subject_id, name)
    # Настоящий предмет по-прежнему находится: каноническое имя и алиас «матан».
    assert index.match("Конспект по материаловедению")[0] == 21
    assert index.match("Материаловедение лекции")[0] == 21
    assert index.match("шпоры матан")[0] == 68
    assert index.match("Учебные материалы по матанализу")[0] != 21
    assert index.match("Отчёт по информатике")[0] == 6


def test_garbage_title_detected() -> None:
    assert is_garbage_title("EdF 'rii2s*9'sa+egF ii")
    assert is_garbage_title("'rii2s*9'sa+egF")
    assert is_garbage_title("!!!")
    assert is_garbage_or_broken_title("EdF 'rii2s*9'sa+egF ii")


def test_broken_titles_detected_and_cleaned() -> None:
    broken = (
        "Список вопросов к экзамену по математическому анализу за",
        "Минимальный список вопросов по (на уровне формулировок)",
        "Московский государственный университет им. М.В",
        "Практикум по",
        "Лекции для",
        "Пособие на",
    )
    for title in broken:
        assert is_broken_title(title), title
        assert is_garbage_or_broken_title(title), title
    assert (
        clean_broken_title("Список вопросов к экзамену по математическому анализу за")
        == "Список вопросов к экзамену по математическому анализу"
    )
    assert (
        clean_broken_title("Минимальный список вопросов по (на уровне формулировок)")
        == "Минимальный список вопросов (на уровне формулировок)"
    )
    assert (
        clean_broken_title("Московский государственный университет им. М.В")
        == "Московский государственный университет"
    )
    assert clean_broken_title("EdF 'rii2s*9'sa+egF ii") == ""


def test_normal_titles_are_not_flagged() -> None:
    for title in (
        "Список вопросов к экзамену по математическому анализу",
        "Минимальный список вопросов (на уровне формулировок)",
        "Конспект лекций по физике",
        "Лабораторная работа №5 (Python)",
        "Курсовая работа: расчёт турбины",
        "Билеты по теории вероятностей",
        "C++ Lab 3",
        "Методические указания к ЛР по ОС",
    ):
        assert not is_garbage_or_broken_title(title), title
        assert clean_broken_title(title) == title, title


def test_clean_material_fields_blocks_garbage_and_broken_titles() -> None:
    """Пакет F1: новый сбор не пропускает OCR-мусор и обрывки в approved."""
    from scraper import material_naming

    garbage_title, _ = material_naming.clean_material_fields(
        title="EdF 'rii2s*9'sa+egF ii",
        description="",
        discipline="Физика",
        material_type="lab",
        filename="lab1.pdf",
        content_text=None,
    )
    assert not is_garbage_or_broken_title(garbage_title), garbage_title
    broken_title, _ = material_naming.clean_material_fields(
        title="Список вопросов к экзамену по математическому анализу за",
        description="",
        discipline="Математический анализ",
        material_type="exam",
        filename="exam.pdf",
        content_text=None,
    )
    assert broken_title == "Список вопросов к экзамену по математическому анализу"
