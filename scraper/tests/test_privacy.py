"""Тесты слоя конфиденциальности: ПДн студентов вычищаются, преподаватели остаются.

Офлайн, без сети и без ML (`scraper` намеренно лёгкий).
"""
import io

import pytest

from scraper.privacy import (
    MIN_USEFUL_TEXT_CHARS,
    REDACTED,
    docx_text,
    extract_institute_number,
    has_useful_text,
    institute_from_department,
    is_anonymous_source,
    neutral_description,
    pdf_text,
    residual_pii,
    sanitize_docx_bytes,
    sanitize_filename,
    sanitize_pdf_bytes,
    sanitize_text,
    sanitize_title,
)


def test_student_author_line_redacted_teacher_line_kept() -> None:
    text = (
        "Лабораторная работа №3\n"
        "Выполнил: Иванов И.И., гр. М8О-211Б-23\n"
        "Проверил: проф. Петров П.П.\n"
        "Группа: М8О-211Б-23\n"
        "Студенческий билет: 1234567\n"
        "Полезный текст работы.\n"
    )
    cleaned = sanitize_text(text)
    assert "Иванов" not in cleaned
    assert "М8О-211Б-23" not in cleaned
    assert "1234567" not in cleaned
    assert REDACTED in cleaned
    # Преподаватель сохраняется — это официальный автор проверки.
    assert "Проверил: проф. Петров П.П." in cleaned
    assert "Полезный текст работы." in cleaned


def test_name_on_next_line_after_label_is_redacted() -> None:
    cleaned = sanitize_text("Выполнил:\nИванов И.И.\nПроверил:\nПетров П.П.\n")
    assert "Иванов И.И." not in cleaned
    # Строка преподавателя не гасится.
    assert "Петров П.П." in cleaned


def test_contacts_and_personal_links_removed() -> None:
    text = (
        "Пишите: student123@example.com, тел. +7 (999) 123-45-67, "
        "tg @student123, https://vk.com/student123, "
        "https://github.com/student123/labs, https://t.me/mai_student "
    )
    cleaned = sanitize_text(text)
    for fragment in (
        "student123@example.com",
        "123-45-67",
        "@student123",
        "vk.com/student123",
        "github.com/student123",
        "t.me/mai_student",
    ):
        assert fragment not in cleaned, fragment


def test_owner_login_and_repo_name_removed_anywhere() -> None:
    text = (
        "Автор репозитория vitosotdihaet собрал mai-fundinf-labs.\n"
        "Ссылка: raw.githubusercontent.com/vitosotdihaet/mai-fundinf-labs/main/readme.md\n"
    )
    cleaned = sanitize_text(text, owner_login="vitosotdihaet", repo_name="mai-fundinf-labs")
    assert "vitosotdihaet" not in cleaned.lower()
    assert "mai-fundinf-labs" not in cleaned.lower()


def test_filename_and_title_have_no_pii() -> None:
    assert sanitize_filename("ЛР2_Сидоров_АВ_М3О-205Б-24.pdf") == "Лабораторная_работа_2.pdf"
    assert sanitize_filename("ЛР3_Иванов_ИИ_М8О-211Б-23.pdf") == "Лабораторная_работа_3.pdf"
    assert sanitize_filename("Лекция_01_ООП.pdf") == "Лекция_1.pdf"

    title = sanitize_title(
        "ЛР3 Иванов И.И. М8О-211Б-23 https://github.com/student123/labs"
    )
    assert "Иванов" not in title
    assert "github.com" not in title
    assert "М8О-211Б-23" not in title


def test_neutral_description_has_no_url() -> None:
    description = neutral_description()
    assert description == "Открытый студенческий архив МАИ"
    assert "http" not in description
    assert "github" not in description.lower()


def test_institute_number_from_group_code() -> None:
    assert extract_institute_number("М8О-211Б-23") == 8
    assert extract_institute_number("ЛР3_Сидоров_М3О-205Б-24.pdf") == 3
    assert extract_institute_number("нет шифра") is None
    assert extract_institute_number(None, "") is None


def test_institute_from_department_code() -> None:
    assert institute_from_department("Кафедра 402: схемотехника") == 4
    assert institute_from_department("каф. 610 (проектирование)") == 6
    assert institute_from_department("Кафедра № 902, сопромат") == 9
    assert institute_from_department("Кафедра 1101 — И11") == 11
    assert institute_from_department("без кода кафедры") is None



def test_useful_text_gate_skips_scans() -> None:
    assert has_useful_text("короткий текст") is False
    assert has_useful_text("а" * (MIN_USEFUL_TEXT_CHARS + 1)) is True


def test_is_anonymous_source_flag() -> None:
    source = {"config_json": {"anonymize_student_content": True}}
    assert is_anonymous_source(source) is True
    assert is_anonymous_source({"config_json": {}}) is False
    assert is_anonymous_source({}) is False


def test_pdf_metadata_is_wiped() -> None:
    """`pypdf` есть в образе `scraper`: метаданные PDF обнуляются."""
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Author": "Иванов И.И.", "/Creator": "Word", "/Title": "ЛР1"})
    buffer = io.BytesIO()
    writer.write(buffer)

    cleaned = sanitize_pdf_bytes(buffer.getvalue(), title="ЛР1 М8О-211Б-23")
    assert cleaned is not None
    reader = pypdf.PdfReader(io.BytesIO(cleaned))
    metadata = reader.metadata or {}
    assert not (metadata.get("/Author") or "")
    assert not (metadata.get("/Creator") or "")
    assert "Иванов" not in str(metadata.get("/Title") or "")
    assert pdf_text(cleaned) == ""


def test_docx_text_and_metadata_wipe() -> None:
    """DOCX читается стандартной библиотекой, `docProps/core.xml` обнуляется."""
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Выполнил: Иванов И.И.</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Полиморфизм и наследование в ООП.</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
        'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:creator>Иванов И.И.</dc:creator></cp:coreProperties>"
    )
    raw = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("docProps/core.xml", core_xml)
    data = raw.getvalue()

    assert "Полиморфизм" in docx_text(data)

    cleaned = sanitize_docx_bytes(data)
    assert cleaned is not None
    with zipfile.ZipFile(io.BytesIO(cleaned)) as archive:
        core = archive.read("docProps/core.xml").decode("utf-8")
    assert "Иванов" not in core


# --- Ловушки живого аудита 11.12.2026 (P0-1 / P0-3) ------------------------------

def test_audit_traps_are_redacted() -> None:
    traps = (
        "2 * Студент гр. М8О-307Б Клименко В. М.\n"
        "Выполнила студентка группы М8О-307Б Довженко\n"
        "Студент группы М8О-307 МАИ Довженко\n"
        "Группа: М8О-407Б"
    )
    cleaned = sanitize_text(traps)
    for fragment in ("Клименко", "Довженко", "М8О-307Б", "М8О-307", "М8О-407Б"):
        assert fragment not in cleaned, fragment


def test_group_code_without_year_removed_anywhere() -> None:
    cleaned = sanitize_text("Отчёт по М8О-307Б и T3O-205 отправлен.")
    assert "М8О-307Б" not in cleaned
    assert "T3O-205" not in cleaned


def test_study_text_is_not_redacted() -> None:
    text = "Студенты выполняют работу по вариантам 1-3.\nСтудент 1 курса изучает физику."
    assert sanitize_text(text) == text


def test_teacher_lines_with_initials_kept() -> None:
    text = "Проверил: доц. Петров П.П.\nПреподаватель: Сидоров С.С."
    assert sanitize_text(text) == text


def test_title_and_filename_drop_lone_surname() -> None:
    assert sanitize_title("ЛР4 6 Довженко") == "Лабораторная работа 4"
    assert sanitize_filename("ЛР4_6_Довженко.md") == "Лабораторная_работа_4.md"
    assert "Довженко" not in sanitize_title("ЛР7 Довженко")
    assert sanitize_title("Учебный материал 3") == "Учебный материал 3"


def test_residual_pii_detects_and_clears() -> None:
    cleaned = sanitize_text("Клименко В. М. написал конспект.")
    assert "Клименко" not in cleaned
    assert residual_pii(cleaned) == []
    assert residual_pii("группа М8О-307Б") != []


# --- Фаза 23 (P1-5): латинские фамилии и шифр группы в заголовке ----------------

def test_latin_surnames_and_group_code_removed_from_title() -> None:
    assert sanitize_title("LR5 Esmedlyaev") == "Лабораторная работа 5"
    assert sanitize_title("LR 6 Esmedlyev") == "Лабораторная работа 6"
    assert sanitize_title("lab8 Отчет") == "Лабораторная работа 8 Отчет"
    assert sanitize_title("KP Lyabina 409B") == "Курсовой проект"
    assert sanitize_title("lab5 lyabina") == "Лабораторная работа 5"
    assert sanitize_title("Lab1 report") == "Лабораторная работа 1"
    assert sanitize_title("KP report") == "Курсовой проект"
    assert "Esmedlyaev" not in sanitize_title("Отчет LR7 Esmedlyaev")
    # «номер + латинская фамилия» → канонический заголовок.
    assert sanitize_title("12 Sorokin Proto") == "Лабораторная работа 12"
    assert sanitize_title("sorokin proto 3") == "proto 3"
    # Технологии и обычные английские названия не считаются фамилиями.
    assert sanitize_title("Python для инженеров") == "Python для инженеров"
    assert (
        sanitize_title("Educational system in Finland [Фото]")
        == "Educational system in Finland [Фото]"
    )


def test_run_anonymous_pii_cleans_title_and_teacher(monkeypatch) -> None:
    from scraper import maintenance, repository

    updates: list[dict] = []
    monkeypatch.setattr(
        repository,
        "anonymous_materials",
        lambda limit=0: [
            {
                "id": 410,
                "title": "LR5 Esmedlyaev",
                "description": "",
                "teacher": "",
                "teacher_id": None,
            },
            {
                "id": 222,
                "title": "Объектно ориентированное программирование",
                "description": "",
                "teacher": "ЛЯМБДА",
                "teacher_id": None,
            },
            {
                "id": 500,
                "title": "Лекция 1",
                "description": "",
                "teacher": "Иванов И.И.",
                "teacher_id": 7,
            },
        ],
    )
    monkeypatch.setattr(
        repository,
        "update_material_public_fields",
        lambda material_id, **kwargs: updates.append({"id": material_id, **kwargs}) or True,
    )
    stats = maintenance.run_anonymous_pii(dry_run=False)
    assert stats["scanned"] == 3
    assert stats["titles_fixed"] == 1
    assert stats["teachers_cleared"] == 1
    assert stats["errors"] == 0
    assert updates == [
        {"id": 410, "title": "Лабораторная работа 5", "description": None, "teacher": None},
        {"id": 222, "title": None, "description": None, "teacher": ""},
    ]

    # Идемпотентность: повторный dry-run не находит изменений.
    monkeypatch.setattr(
        repository,
        "anonymous_materials",
        lambda limit=0: [
            {
                "id": 410,
                "title": "Лабораторная работа 5",
                "description": "",
                "teacher": "",
                "teacher_id": None,
            }
        ],
    )
    again = maintenance.run_anonymous_pii(dry_run=True)
    assert again["titles_fixed"] == 0 and again["teachers_cleared"] == 0
