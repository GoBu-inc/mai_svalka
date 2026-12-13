"""Тесты парсера `ppc.php` (Фаза 7D-2) — без сети и БД."""
from __future__ import annotations

from scraper.adapters.mai_ppc import PpcInfo, parse_ppc_page

FIXTURE_WITH_DEGREE = """
<html><body><article>
<h1 class="mb-5">Ахмедьянова Елена Наильевна</h1>
<table class="data-table">
  <tr><th rowspan="1">Должность</th><td>доцент</td><td>Кафедра 909 </td></tr>
  <tr><th>Ученая степень</th><td colspan="2">Кандидат технических наук</td></tr>
</table>
<table class="data-table"><tr><th colspan="2">Публикации</th></tr>
  <tr class="pubs1"><td>1</td><td><a href="">Статья</a></td></tr>
</table>
</article></body></html>
"""

FIXTURE_MULTI_POSITION = """
<html><body><article>
<h1>Ведьманов Илья Сергеевич</h1>
<table class="data-table">
  <tr><th rowspan="3">Должность</th><td>старший преподаватель</td><td>кафедра 304</td></tr>
  <tr><td>ведущий инженер</td><td>кафедра 304</td></tr>
  <tr><td>инженер 2 категории</td><td>НИО-304</td></tr>
</table>
</article></body></html>
"""

FIXTURE_CENTER_WITHOUT_DEPARTMENT = """
<html><body><article>
<h1>Иванов Иван Иванович</h1>
<table class="data-table">
  <tr><th>Должность</th><td>преподаватель</td><td>Образовательный центр Института № 8</td></tr>
</table>
</article></body></html>
"""


def test_ppc_degree_and_department() -> None:
    info = parse_ppc_page(FIXTURE_WITH_DEGREE)
    assert isinstance(info, PpcInfo)
    assert info.full_name == "Ахмедьянова Елена Наильевна"
    assert info.department_code == "909"
    assert info.academic_degree == "Кандидат технических наук"
    assert info.positions == ["доцент"]
    assert info.parsed


def test_ppc_multiple_positions() -> None:
    info = parse_ppc_page(FIXTURE_MULTI_POSITION)
    assert info.department_code == "304"
    assert info.academic_degree is None
    assert info.positions == [
        "старший преподаватель",
        "ведущий инженер",
        "инженер 2 категории (НИО-304)",
    ]


def test_ppc_center_without_department() -> None:
    info = parse_ppc_page(FIXTURE_CENTER_WITHOUT_DEPARTMENT)
    assert info.department_code is None
    assert info.center_without_department is True


def test_ppc_empty_page_not_parsed() -> None:
    info = parse_ppc_page("<html><body><div>нет данных</div></body></html>")
    assert info.parsed is False


def main() -> None:
    test_ppc_degree_and_department()
    test_ppc_multiple_positions()
    test_ppc_center_without_department()
    test_ppc_empty_page_not_parsed()
    print("ИТОГ: OK (4 проверки ppc.php)")


if __name__ == "__main__":
    main()
