"""Тесты парсера структуры расписания МАИ (Фаза 7A) — без сети и БД."""
from __future__ import annotations

from scraper.adapters.mai_schedule_structure import (
    _load_week_checkpoint,
    _save_week_checkpoint,
    academic_year_start,
    is_junk_subject,
    parse_group_code,
    parse_schedule_page,
    pick_probe_weeks,
    squash,
    tidy_full_name,
    weeks_from_page,
)

FIXTURE = """
<html><body><ul class="step">
<li class="step-item">
  <div class="step-content-wrapper">
    <span class="step-title ms-3">Пн,&nbsp;14&nbsp;декабря</span>
    <div class="mb-4">
      <div class="d-flex align-items-center justify-content-between">
        <p class="mb-2 fw-semi-bold text-dark">
          Теория вероятностей и математическая
          <span class="text-nowrap">статистика<span class="badge bg-soft-secondary"
            data-bs-toggle="tooltip" title="Лекция" > ЛК </span></span>
        </p>
      </div>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">14:45 &ndash; 16:15</li>
        <li class="list-inline-item"><a class="text-body" href="/education/studies/schedule/ppc.php?guid=578c17a4-1d99-11e0-9baf-1c6f65450efa">Наумов Андрей Викторович</a></li>
        <li class="list-inline-item"><i class="fad fa-map-marker-alt me-2"></i>ГУК Б-460</li>
      </ul>
    </div>
    <div class="mb-4">
      <div class="d-flex align-items-center justify-content-between">
        <p class="mb-2 fw-semi-bold text-dark">
          Физическая <span class="text-nowrap">культура<span class="badge bg-soft-secondary"
            data-bs-toggle="tooltip" title="Практическое занятие" > ПЗ </span></span>
        </p>
      </div>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">13:00 &ndash; 14:30</li>
        <li class="list-inline-item"><i class="fad fa-map-marker-alt me-2"></i>--каф. 919</li>
      </ul>
    </div>
    <div class="mb-4">
      <div class="d-flex align-items-center justify-content-between">
        <p class="mb-2 fw-semi-bold text-dark">
          Занятие в группах индивидуальных траекторий. Смотреть расписание в личном кабинете.
        </p>
      </div>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">16:30 &ndash; 18:00</li>
      </ul>
    </div>
    <div class="mb-4">
      <div class="d-flex align-items-center justify-content-between">
        <p class="mb-2 fw-semi-bold text-dark">
          Военная подготовка<span class="badge bg-soft-secondary" > Иное </span>
        </p>
      </div>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">09:00 &ndash; 10:30</li>
      </ul>
    </div>
  </div>
</li>
</ul></body></html>
"""


def test_group_code_standard() -> None:
    """Классический шифр: институт, курс, номер, ступень, форма, год, track_key."""
    year = academic_year_start() % 100
    parsed = parse_group_code(f"М8О-101БВ-{year:02d}")
    assert parsed is not None
    assert parsed.institute_number == 8
    assert parsed.course == 1
    assert parsed.group_no == "01"
    assert parsed.level == "БВ"
    assert parsed.raw_suffix == "БВ"
    assert parsed.form == "О"
    assert parsed.enrollment_year == 2000 + year
    assert parsed.track_key == "8-01-БВ"
    assert parsed.anomaly is None


def test_group_code_course_mismatch_is_anomaly() -> None:
    """М6О-409БВ-25: курс из шифра не совпадает с годом — фиксируем, не падаем."""
    year = (academic_year_start() - 1) % 100
    parsed = parse_group_code(f"М6О-409БВ-{year:02d}")
    assert parsed is not None
    assert parsed.course == 4
    assert parsed.anomaly is not None and "курс 4" in parsed.anomaly


def test_group_code_special_prefixes() -> None:
    """МИО/МИВ → И10 (нет институтной цифры), Т11О → И11, МУО/МЛВ → И1."""
    mi = parse_group_code("МИО-101БВк-26", fallback_institute=10)
    assert mi is not None and mi.institute_number == 10
    assert mi.level == "БВ" and mi.raw_suffix == "БВк"
    assert mi.track_key == "10-01-БВ"

    t11 = parse_group_code("Т11О-101БВ-26")
    assert t11 is not None and t11.institute_number == 11

    mu = parse_group_code("МУО-101БВ-26", fallback_institute=1)
    assert mu is not None and mu.institute_number == 1

    ml = parse_group_code("МЛВ-601Ск-21", fallback_institute=1)
    assert ml is not None and ml.institute_number == 1 and ml.level == "С" and ml.form == "В"


def test_group_code_branch_is_skipped() -> None:
    """`КНАГУ 1О-116СВк-26` — филиал, в основной список не попадает."""
    assert parse_group_code("КНАГУ 1О-116СВк-26", fallback_institute=None) is None


def test_tidy_full_name() -> None:
    assert tidy_full_name("РОМАНЕНКОВ АЛЕКСАНДР МИХАЙЛОВИЧ") == "Романенков Александр Михайлович"
    assert tidy_full_name("ИРБИТСКИЙ ИЛЬЯ СЕРГЕЕВИЧ") == "Ирбитский Илья Сергеевич"
    assert tidy_full_name("Петрова-ВОДКИНА АННА") == "Петрова-Водкина Анна"
    assert tidy_full_name("  Наумов   Андрей  Викторович ") == "Наумов Андрей Викторович"
    assert tidy_full_name(None) is None
    assert tidy_full_name("   ") is None


def test_squash_and_junk() -> None:
    assert squash("  Физическая\xa0 культура \n") == "Физическая культура"
    assert is_junk_subject(
        "Занятие в группах индивидуальных траекторий. Смотреть расписание в личном кабинете."
    )
    assert not is_junk_subject("Физическая культура")


def test_parse_schedule_page() -> None:
    """Предмет из двух узлов, тип из бейджа, ФИО с пробелом, аудитория, время."""
    pairs = parse_schedule_page(FIXTURE)
    # Заглушка ИОТ отброшена, остальные три пары на месте.
    assert len(pairs) == 3

    lecture = pairs[0]
    assert lecture.subject == "Теория вероятностей и математическая статистика"
    assert lecture.lesson_type == "ЛК"
    assert lecture.teacher_name == "Наумов Андрей Викторович"
    assert lecture.teacher_guid == "578c17a4-1d99-11e0-9baf-1c6f65450efa"
    assert lecture.room == "ГУК Б-460"
    assert lecture.time == "14:45 - 16:15"
    assert lecture.day == "Пн, 14 декабря"

    sport = pairs[1]
    assert sport.subject == "Физическая культура"
    assert sport.lesson_type == "ПЗ"
    assert sport.teacher_name is None
    assert sport.room == "--каф. 919"

    military = pairs[2]
    assert military.subject == "Военная подготовка"
    # Бейдж без title → остаётся короткий код «Иное».
    assert military.lesson_type == "Иное"


def test_weeks_and_probe() -> None:
    html = "<a href='?group=X&week=1'>1</a><a href='?group=X&week=12'>12</a>"
    assert weeks_from_page(html) == [1, 12]
    assert weeks_from_page("<p>нет навигации</p>") == []
    assert pick_probe_weeks([]) == (6, 12)
    assert pick_probe_weeks(list(range(1, 19))) == (6, 12)
    assert pick_probe_weeks([5]) == (5, 5)


def test_week_checkpoint_roundtrip(tmp_path) -> None:
    """Чекпоинт докачки недель: JSON «code:week», атомарная запись без .tmp."""
    path = tmp_path / "weeks.json"
    assert _load_week_checkpoint(path) == set()
    done = {"М8О-101БВ-25:7", "М8О-102БВ-25:7"}
    _save_week_checkpoint(path, done)
    assert _load_week_checkpoint(path) == done
    path.write_text("не json", encoding="utf-8")
    assert _load_week_checkpoint(path) == set()


def main() -> None:
    test_group_code_standard()
    test_group_code_course_mismatch_is_anomaly()
    test_group_code_special_prefixes()
    test_group_code_branch_is_skipped()
    test_tidy_full_name()
    test_squash_and_junk()
    test_parse_schedule_page()
    test_weeks_and_probe()
    print("ИТОГ: OK (8 проверок парсера)")


if __name__ == "__main__":
    main()

