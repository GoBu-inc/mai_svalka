"""Тесты заготовки парсера сессии (Фаза 7D-2) — без сети и БД."""
from __future__ import annotations

from scraper.adapters.mai_schedule_session import (
    parse_session_page,
    session_not_ready,
)

FIXTURE_SESSION = """
<html><body><article>
<h1 class="mb-5">Расписание сессии группы М8О-202БВ-25</h1>
<ul class="step">
<li class="step-item">
  <div class="step-content-wrapper">
    <span class="step-title ms-3">Пн,&nbsp;12&nbsp;января</span>
    <div class="mb-4">
      <div class="d-flex align-items-center justify-content-between">
        <p class="mb-2 fw-semi-bold text-dark">
          Дифференциальные уравнения<span class="badge bg-soft-secondary"
            data-bs-toggle="tooltip" title="Экзамен" > Экзамен </span>
        </p>
      </div>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">09:00 &ndash; 10:30</li>
        <li class="list-inline-item"><a class="text-body" href="/education/studies/schedule/ppc.php?guid=578c17a4-1d99-11e0-9baf-1c6f65450efa">Наумов Андрей Викторович</a></li>
        <li class="list-inline-item"><i class="fad fa-map-marker-alt me-2"></i>ГУК Б-460</li>
      </ul>
    </div>
    <div class="mb-4">
      <p class="mb-2 fw-semi-bold text-dark">
        Теория вероятностей<span class="badge bg-soft-secondary" title="Зачёт"> Зачёт </span>
      </p>
      <ul class="list-inline list-separator text-body small">
        <li class="list-inline-item">11:00 &ndash; 12:30</li>
      </ul>
    </div>
  </div>
</li>
</ul>
</article></body></html>
"""

FIXTURE_TABLE = """
<html><body><article>
<table>
  <tr><th>Дата</th><th>Дисциплина</th><th>Контроль</th><th>Преподаватель</th></tr>
  <tr>
    <td>14.01.2027</td>
    <td>Физика</td>
    <td>Экзамен</td>
    <td><a href="ppc.php?guid=40e7d4a2-e3ad-11e6-878c-3cd92bf20bfe">Ведьманов Илья Сергеевич</a></td>
  </tr>
</table>
</article></body></html>
"""

FIXTURE_NOT_READY = """
<html><body><article>
<h1>Расписание сессии группы М8О-202БВ-25</h1>
<p>Для этой группы расписание сессии ещё&nbsp;не&nbsp;готово</p>
</article></body></html>
"""


def test_session_not_ready() -> None:
    assert session_not_ready(FIXTURE_NOT_READY) is True
    assert session_not_ready(FIXTURE_SESSION) is False
    assert parse_session_page(FIXTURE_NOT_READY) == []


def test_session_blocks() -> None:
    exams = parse_session_page(FIXTURE_SESSION)
    assert len(exams) == 2
    exam = exams[0]
    assert exam.subject == "Дифференциальные уравнения"
    assert exam.control_type == "Экзамен"
    assert exam.teacher_name == "Наумов Андрей Викторович"
    assert exam.teacher_guid == "578c17a4-1d99-11e0-9baf-1c6f65450efa"
    assert exam.date == "Пн, 12 января"
    assert exam.time == "09:00 - 10:30"
    assert exam.room == "ГУК Б-460"
    assert exams[1].control_type == "Зачёт"
    assert exams[1].teacher_name is None


def test_session_table_fallback() -> None:
    exams = parse_session_page(FIXTURE_TABLE)
    assert len(exams) == 1
    exam = exams[0]
    assert exam.subject == "Физика"
    assert exam.control_type == "Экзамен"
    assert exam.teacher_name == "Ведьманов Илья Сергеевич"
    assert exam.teacher_guid == "40e7d4a2-e3ad-11e6-878c-3cd92bf20bfe"
    assert exam.date == "14.01.2027"


def main() -> None:
    test_session_not_ready()
    test_session_blocks()
    test_session_table_fallback()
    print("ИТОГ: OK (3 проверки сессии)")


if __name__ == "__main__":
    main()
