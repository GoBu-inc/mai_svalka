"""Тесты 3-ступенчатого авто-нейминга материалов — без torch, БД и сети.

Запуск: `docker compose exec backend python -m tests.test_material_naming`
(или `python -m pytest tests/test_material_naming.py -q`).

Проверяем:
* generic-детектор ловит «Учебный материал 1», `scan_04.pdf`, `file (1)`;
* ступень 1 достаёт заголовок из уже обезличенного текста;
* ступень 3 собирает `Лабораторная работа · Информатика (PDF)` для сканов;
* сгенерированные GigaChat `title`/`description` проходят двойной `privacy.py`
  (ФИО, шифр группы, email, телефон не попадают в поля);
* при недоступности LLM остаётся информативный фолбэк, а не «Учебный материал».
"""
from __future__ import annotations

from app.services import material_naming as mn

GENERIC_SAMPLES = [
    "Учебный материал",
    "Учебный материал 1",
    "Учебный материал 24",
    "Без названия",
    "scan_04.pdf",
    "img_12",
    "doc-3",
    "lab1_v2.pdf",
    "file (1)",
    "004",
    "",
    None,
]
MEANINGFUL_SAMPLES = [
    "Лабораторные работы по физике, ч. 1. Механика",
    "Дифференциальные уравнения",
    "Конспект лекций: линейные ДУ",
    "Отчёт по лабораторной работе 10",
]


def check_generic_detector() -> bool:
    generic_ok = all(mn.is_generic_title(value) for value in GENERIC_SAMPLES)
    meaningful_ok = not any(mn.is_generic_title(value) for value in MEANINGFUL_SAMPLES)
    return generic_ok and meaningful_ok


def check_stage1_title_from_text() -> bool:
    text = (
        "# Учебный материал 1\n"
        "Московский авиационный институт (национальный исследовательский университет)\n"
        "Отчет по лабораторной работе № 10 по курсу Архитектура компьютера и сетей\n"
        "Цель работы: изучить кэш-память и конвейер процессора.\n"
    )
    title = mn.title_from_text(text)
    return bool(title) and title.lower().startswith("отчет по лабораторной работе")


def check_stage1_description() -> bool:
    text = (
        "Введение. Настоящий конспект описывает линейные дифференциальные уравнения "
        "второго порядка, методы вариации постоянных и примеры решения задач. "
        "Отдельный раздел посвящён уравнениям с постоянными коэффициентами и "
        "построению фундаментальной системы решений."
    )
    description = mn.description_from_text(text, title=None)
    return bool(description) and "дифференциальные уравнения" in description.lower()


def check_fallback_for_scan() -> bool:
    title = mn.fallback_title(
        discipline="Информатика", material_type="lab", filename="scan_04.pdf", course=2
    )
    description = mn.fallback_description(
        discipline="Информатика", material_type="lab", filename="scan_04.pdf", course=2
    )
    return (
        title == "Лабораторная работа · Информатика (PDF, 2 курс)"
        and not mn.is_generic_title(title)
        and "Информатика" in description
        and "PDF" in description
    )


def check_llm_output_is_sanitized() -> bool:
    def fake_llm(_messages: list[dict[str, str]]) -> str:
        return (
            '{"title": "Конспект лекций Иванов И.И. группы М8О-107Б-23",'
            ' "description": "Пишите на student123@example.com, тел. +7 (999) 123-45-67. '
            'Разобраны линейные ДУ и примеры."}'
        )

    names = mn.suggest_names(
        content_text=(
            "Конспект лекций посвящён линейным дифференциальным уравнениям второго порядка, "
            "методам вариации постоянных и типовым примерам решения задач."
        ),
        discipline="Дифференциальные уравнения",
        material_type="lecture",
        filename="lekcii.pdf",
        llm_call=fake_llm,
    )
    title = names.title or ""
    description = names.description or ""
    return (
        "Иванов" not in title
        and "М8О" not in title
        and "student123" not in description
        and "999" not in description
        and "Иванов" not in description
        and not mn.is_generic_title(title)
        and bool(description)
    )


def check_llm_unavailable_fallback() -> bool:
    def broken_llm(_messages: list[dict[str, str]]) -> str:
        raise RuntimeError("GigaChat недоступен")

    names = mn.suggest_names(
        content_text="",
        discipline="Дискретная математика",
        material_type="coursework",
        filename="scan_04.pdf",
        material_id=211,
        llm_call=broken_llm,
    )
    return (
        names.source == "fallback"
        and not mn.is_generic_title(names.title)
        and "Дискретная математика" in (names.title or "")
        and bool(names.description)
    )


def check_needs_naming() -> bool:
    return (
        mn.needs_naming("Учебный материал 1", "Открытый студенческий архив МАИ")
        and mn.needs_naming("Лекции по физике", "Автоматически собрано: https://mai.ru")
        and not mn.needs_naming("Лекции по физике", "Разобраны темы и примеры задач.")
    )


def check_noise_titles() -> bool:
    return (
        mn.is_noise_title("доцент 806 кафедры")
        and mn.is_noise_title("Only natural numbers are allowed!")
        and not mn.is_noise_title("Лекции по физике")
        and not mn.is_noise_title("Дифференциальные уравнения")
    )


def check_noisy_ocr_title() -> bool:
    """Фаза 20: OCR-мусор не становится заголовком — DeepSeek или фолбэк с предметом."""
    garbage = "«ПЕ ми 3 tere т)»"
    noisy_text = " ".join(["ПЕ ми 3 tere т)"] * 30)
    called = {"llm": 0}

    def fake_llm(_messages: list[dict[str, str]]) -> str:
        called["llm"] += 1
        return (
            '{"title": "Конспект лекций по физике",'
            ' "description": "Разобраны законы Ньютона и задачи по кинематике."}'
        )

    fallback_names = mn.suggest_names(
        content_text=noisy_text,
        discipline="Физика",
        material_type="lab",
        filename="scan_1.pdf",
        material_id=999,
        use_llm=False,
    )
    # Длинная строка без шаблонного заголовка (>14 слов): локальный text-нейминг
    # не даёт title — вызывается DeepSeek (здесь подменён фейком).
    llm_text = (
        "В данном конспекте подробно разобраны законы Ньютона и примеры решения задач по кинематике для второго курса. "
        "Отдельный раздел содержит разбор формул равноускоренного движения и типовых контрольных вопросов курса."
    )
    llm_names = mn.suggest_names(
        content_text=llm_text,
        discipline="Физика",
        material_type="lecture",
        filename="lectures.pdf",
        llm_call=fake_llm,
    )
    return (
        mn.is_noisy_title(garbage)
        and not mn.is_noisy_title("Лекции по физике")
        and not mn.is_noisy_title("[Фото, 3 стр.]")
        and mn.title_from_text(noisy_text) is None
        and mn.needs_naming(garbage, "Разобраны примеры задач.")
        and not mn.is_noisy_title(fallback_names.title)
        and "Физика" in (fallback_names.title or "")
        and called["llm"] == 1
        and llm_names.source == "llm"
        and llm_names.title == "Конспект лекций по физике"
    )


def main() -> int:
    results = {
        "generic_detector": check_generic_detector(),
        "stage1_title": check_stage1_title_from_text(),
        "stage1_description": check_stage1_description(),
        "fallback_scan": check_fallback_for_scan(),
        "llm_sanitized": check_llm_output_is_sanitized(),
        "llm_fallback": check_llm_unavailable_fallback(),
        "needs_naming": check_needs_naming(),
        "noise_titles": check_noise_titles(),
        "noisy_ocr_title": check_noisy_ocr_title(),
    }
    for name, ok in results.items():
        print(f"{'OK  ' if ok else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
