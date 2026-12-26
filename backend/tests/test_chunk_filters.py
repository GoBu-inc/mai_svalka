"""Тесты явных фильтров контекста `/search/ai` — без torch и без БД.

Запуск: docker compose exec backend python -m tests.test_chunk_filters

Проверяем то, что нельзя проверить HTTP-прогоном: порядок ступеней фолбэка,
дедупликацию уровней и наличие всех фильтров в SQL.
"""
import sys

from app.services.chunk_filters import (
    FALLBACK_GLOBAL,
    FALLBACK_NONE,
    FALLBACK_SUBJECT_ONLY,
    FALLBACK_TEACHER_ONLY,
    FALLBACK_WITHOUT_INSTITUTE,
    FALLBACK_WITHOUT_TYPE,
    SearchFilters,
    build_chunk_search_sql,
    build_search_filters,
    filter_levels,
)
from app.services.material_types import MATERIAL_TYPES, normalize_material_type, type_label


def check_material_types() -> bool:
    ok = True
    expected = {
        "lecture", "lab", "test", "exam", "report", "homework", "coursework", "other",
    }
    if set(MATERIAL_TYPES) != expected:
        print(f"FAIL: MATERIAL_TYPES = {sorted(MATERIAL_TYPES)}")
        ok = False
    cases = {
        "ДЗ": "homework",
        "домашка": "homework",
        "курсовая работа": "coursework",
        "Курсовик": "coursework",
        "лабораторная": "lab",
        "лекция": "lecture",
        "HomeWork": "homework",
    }
    for raw, want in cases.items():
        got = normalize_material_type(raw)
        if got != want:
            print(f"FAIL normalize_material_type('{raw}') -> {got}, ожидалось {want}")
            ok = False
    if normalize_material_type("нечто-неизвестное") is not None:
        print("FAIL: неизвестный тип должен давать None")
        ok = False
    if type_label("homework") != "ДЗ" or type_label("coursework") != "Курсовые":
        print(f"FAIL labels: {type_label('homework')!r}/{type_label('coursework')!r}")
        ok = False
    return ok


def check_filter_levels() -> bool:
    ok = True
    requested = build_search_filters(
        institute_id=3, subject_id=8, teacher_id=5, material_type="дз"
    )
    names = [level for _, level in filter_levels(requested)]
    expected = [
        FALLBACK_NONE,
        FALLBACK_WITHOUT_TYPE,
        FALLBACK_WITHOUT_INSTITUTE,
        FALLBACK_TEACHER_ONLY,
        FALLBACK_SUBJECT_ONLY,
        FALLBACK_GLOBAL,
    ]
    if names != expected:
        print(f"FAIL filter_levels: {names} != {expected}")
        ok = False

    # Дедупликация: если institute_id не передан, без institute == без type.
    only_teacher = [level for _, level in filter_levels(SearchFilters(teacher_id=5))]
    if only_teacher != [FALLBACK_NONE, FALLBACK_GLOBAL]:
        print(f"FAIL filter_levels(teacher only): {only_teacher}")
        ok = False

    only_subject = [level for _, level in filter_levels(SearchFilters(subject_id=8))]
    # full == subject_only (остальные поля пусты) → остаются только две ступени.
    if only_subject != [FALLBACK_NONE, FALLBACK_GLOBAL]:
        print(f"FAIL filter_levels(subject only): {only_subject}")
        ok = False

    none_levels = filter_levels(SearchFilters())
    if len(none_levels) != 1 or none_levels[0][1] != FALLBACK_NONE:
        print(f"FAIL filter_levels(empty): {none_levels}")
        ok = False
    return ok


def check_sql() -> bool:
    ok = True
    filters = SearchFilters(teacher_id=5, material_type="homework")
    sql, params = build_chunk_search_sql(filters)
    for fragment in (
        "scope AS MATERIALIZED",
        "JOIN materials",
        "m.id AS material_id",
        "CAST(:teacher_id AS integer)",
        "CAST(:material_type AS varchar)",
        "EXISTS (SELECT 1 FROM scope s WHERE s.id = c.material_id)",
        "FROM scope s",
        "JOIN document_chunks c ON c.material_id = s.id",
        "document_chunks",
    ):
        if fragment not in sql:
            print(f"FAIL: в SQL нет фрагмента {fragment!r}")
            ok = False
    if params != {
        "institute_id": None,
        "subject_id": None,
        "teacher_id": 5,
        "material_type": "homework",
    }:
        print(f"FAIL params: {params}")
        ok = False

    empty_sql, empty_params = build_chunk_search_sql(SearchFilters())
    if "scope AS" in empty_sql or empty_params:
        print("FAIL: без фильтров SQL должен быть без CTE scope")
        ok = False
    return ok


def check_no_ml_imports() -> bool:
    """Модуль фильтров не должен тянуть torch (иначе вторая копия модели в RAM)."""
    heavy = [name for name in ("torch", "sentence_transformers", "transformers") if name in sys.modules]
    if heavy:
        print(f"FAIL: фильтры импортировали {heavy}")
        return False
    return True


def main() -> int:
    results = {
        "material_types": check_material_types(),
        "filter_levels": check_filter_levels(),
        "sql": check_sql(),
        "no_ml_imports": check_no_ml_imports(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print("РЕЗУЛЬТАТ:", "OK" if ok else "FAIL")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
