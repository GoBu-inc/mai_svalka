"""Тесты слоя конфиденциальности backend — без torch, БД и сети.

Запуск: `docker compose exec backend python -m tests.test_privacy`

Проверяем:
* строки авторства студента затираются, строки преподавателя сохраняются;
* email/телефоны/Telegram/VK/GitHub и шифры групп вычищаются;
* служебный тег `anonymous-source` не попадает в публичные ответы API;
* `contains_pii` действительно видит ПДн (по нему строится диагностика).
"""
import sys

from app.services import privacy
from app.services.privacy import (
    ANONYMOUS_TAG,
    REDACTED,
    contains_pii,
    is_anonymous_material,
    neutral_anonymous_filename,
    public_tags,
    residual_pii,
    sanitize_filename,
    sanitize_text,
    sanitize_title,
)


def check_student_lines_redacted() -> bool:
    text = (
        "Лабораторная работа №3\n"
        "Выполнил: Иванов И.И., гр. М8О-211Б-23\n"
        "Проверил: проф. Петров П.П.\n"
        "Группа: М8О-211Б-23\n"
        "Студенческий билет: 1234567\n"
        "Полезный текст работы.\n"
    )
    cleaned = sanitize_text(text)
    return (
        "Иванов" not in cleaned
        and "М8О-211Б-23" not in cleaned
        and "1234567" not in cleaned
        and REDACTED in cleaned
        and "Проверил: проф. Петров П.П." in cleaned
        and "Полезный текст работы." in cleaned
    )


def check_contacts_removed() -> bool:
    text = (
        "Пиши: student123@example.com, тел. +7 (999) 123-45-67, @student123, "
        "https://vk.com/student123, https://github.com/student123/labs"
    )
    cleaned = sanitize_text(text)
    fragments = (
        "student123@example.com",
        "123-45-67",
        "@student123",
        "vk.com/student123",
        "github.com/student123",
    )
    return all(fragment not in cleaned for fragment in fragments)


def check_owner_login_removed() -> bool:
    cleaned = sanitize_text(
        "Автор vitosotdihaet, репозиторий mai-fundinf-labs",
        owner_login="vitosotdihaet",
        repo_name="mai-fundinf-labs",
    )
    return "vitosotdihaet" not in cleaned.lower() and "mai-fundinf-labs" not in cleaned.lower()


def check_public_tags_hides_internal() -> bool:
    tags = ["scraper", ANONYMOUS_TAG, "auto-collected"]
    return public_tags(tags) == ["scraper", "auto-collected"]


def check_anonymous_flag() -> bool:
    return (
        is_anonymous_material(["scraper", ANONYMOUS_TAG]) is True
        and is_anonymous_material(["scraper"]) is False
        and is_anonymous_material(None) is False
    )


def check_contains_pii() -> bool:
    return (
        contains_pii("почта student123@example.com") is True
        and contains_pii("группа М8О-211Б-23") is True
        and contains_pii("Обычный текст конспекта без данных") is False
    )


def check_empty_input() -> bool:
    return sanitize_text("") == "" and sanitize_text(None) == ""


def check_audit_traps_2026_12_11() -> bool:
    """Реальные утечки из аудита: комментарий-префикс, метка без двоеточия, группа без года."""
    traps = "\n".join(
        (
            "2 * Студент гр. М8О-307Б Клименко В. М.",
            "Выполнила студентка группы М8О-307Б Довженко",
            "Студент группы М8О-307 МАИ Довженко",
            "Группа: М8О-407Б",
        )
    )
    cleaned = sanitize_text(traps)
    leaked = ("Клименко", "Довженко", "М8О-307Б", "М8О-307", "М8О-407Б")
    return all(fragment not in cleaned for fragment in leaked) and REDACTED in cleaned


def check_study_text_not_redacted() -> bool:
    """Обычный текст лекции не должен превращаться в «[скрыто]»."""
    text = "Студенты выполняют работу по вариантам 1-3.\nСтудент 1 курса изучает физику."
    return sanitize_text(text) == text


def check_teacher_lines_survive() -> bool:
    text = "Проверил: доц. Петров П.П.\nПреподаватель: Сидоров С.С."
    return sanitize_text(text) == text


def check_title_and_filename_without_surname() -> bool:
    return (
        sanitize_title("ЛР4 6 Довженко") == "Лабораторная работа 4"
        and sanitize_title("ЛР7 Довженко") == "Лабораторная работа 7"
        and sanitize_filename("ЛР4_6_Довженко.md") == "Лабораторная_работа_4.md"
        and "Довженко" not in sanitize_filename("ЛР7_Довженко.md")
        and sanitize_title("Учебный материал 3") == "Учебный материал 3"
    )


def check_residual_pii_categories() -> bool:
    hits = residual_pii("Студентка гр. М8О-307Б, почта student@example.com")
    return (
        "group" in hits
        and "email" in hits
        and residual_pii("Обычный текст конспекта без данных") == []
    )


def check_neutral_filename() -> bool:
    return (
        neutral_anonymous_filename(117, "MD") == "material_117.md"
        and neutral_anonymous_filename(5) == "material_5.bin"
    )


def check_latin_surname_and_group_code_in_title() -> bool:
    """Фаза 23 (P1-5): латинские фамилии и шифр группы в `title` вычищаются."""
    lr5 = sanitize_title("LR5 Esmedlyaev")
    lr6 = sanitize_title("LR 6 Esmedlyev")
    kp = sanitize_title("KP Lyabina 409B")
    lab5 = sanitize_title("lab5 lyabina")
    lab1 = sanitize_title("Lab1 report")
    kp_report = sanitize_title("KP report")
    python_title = sanitize_title("Python для инженеров")
    return (
        lr5 == "Лабораторная работа 5"
        and lr6 == "Лабораторная работа 6"
        and kp == "Курсовой проект"
        and "409B" not in kp
        and "Lyabina" not in kp
        and lab5 == "Лабораторная работа 5"
        and lab1 == "Лабораторная работа 1"
        and kp_report == "Курсовой проект"
        and "Esmedlyaev" not in sanitize_title("Отчет LR7 Esmedlyaev")
        and python_title == "Python для инженеров"
    )


def main() -> int:
    results = {
        "student_lines": check_student_lines_redacted(),
        "contacts": check_contacts_removed(),
        "owner_login": check_owner_login_removed(),
        "public_tags": check_public_tags_hides_internal(),
        "anonymous_flag": check_anonymous_flag(),
        "contains_pii": check_contains_pii(),
        "empty": check_empty_input(),
        # Аудит 11.12.2026 (P0-1/P0-3): реальные ловушки из живых материалов.
        "audit_traps": check_audit_traps_2026_12_11(),
        "study_text_kept": check_study_text_not_redacted(),
        "teacher_lines_kept": check_teacher_lines_survive(),
        "title_filename": check_title_and_filename_without_surname(),
        "residual_pii": check_residual_pii_categories(),
        "neutral_filename": check_neutral_filename(),
        # Фаза 23 (P1-5): латинские фамилии/шифр группы в заголовке.
        "latin_surname_title": check_latin_surname_and_group_code_in_title(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    if "torch" in sys.modules:
        print("FAIL: тест не должен тянуть torch")
        results["no_torch"] = False
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
