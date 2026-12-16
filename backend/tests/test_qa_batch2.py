"""Тесты пачки 2 аудита 12.12.2026 — БЕЗ сети, torch и реальных LLM.

Запуск: `docker compose exec backend python -m tests.test_qa_batch2`
(или `pytest tests/test_qa_batch2.py -q`).

Проверяем:
* P2-5 — экранирование `%`, `_`, `\\` в `LIKE`/`ILIKE` (в коде и на уровне SQLAlchemy);
* P3-3 — `MaterialOut` принимает `None` в бывших обязательных полях;
* P1-6 — `GET /stats` и его схема `StatsOut`;
* P1-1/P1-2 — `infer_type_from_title` (реферат → report, лабы → lab, методички → None);
* P2-9 — лимит файлов, `title ≤ 200` и лимитер в `POST /materials`;
* P1-3 — дерево считает институт материала через COALESCE(subject → department).
"""
from __future__ import annotations

import pathlib
import sys

from sqlalchemy import Column, MetaData, String, Table, select
from sqlalchemy.dialects import postgresql

from app.schemas import MaterialOut, StatsOut
from app.services.like_utils import LIKE_ESCAPE, contains_pattern, escape_like
from app.services.material_types import MATERIAL_TYPE_LABELS, infer_type_from_title

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"


def test_like_escaping() -> None:
    assert escape_like("100%") == "100\\%"
    assert escape_like("a_b") == "a\\_b"
    assert escape_like("c\\d") == "c\\\\d"
    # Пользовательский ввод не должен превращаться в шаблон «всё подряд».
    assert contains_pattern("%") == "%\\%%"
    assert contains_pattern("") == "%%"
    assert LIKE_ESCAPE == "\\"


def test_ilike_uses_escape_clause() -> None:
    """`escape=` действительно попадает в SQL (`ESCAPE '\\'`), а не только в шаблон."""
    metadata = MetaData()
    table = Table("materials", metadata, Column("title", String))
    compiled = select(table.c.title).where(
        table.c.title.ilike(contains_pattern("50%"), escape=LIKE_ESCAPE)
    )
    sql = str(compiled.compile(dialect=postgresql.dialect()))
    assert "ESCAPE" in sql, sql
    # Спецсимволы экранируются в самом значении параметра, а не в тексте запроса.
    bound = [str(value) for value in compiled.compile().params.values()]
    assert any("\\%" in value for value in bound), bound


def test_material_out_accepts_nulls() -> None:
    """P3-3: NULL из БД больше не даёт 500 на `GET /materials/{id}`."""
    payload = MaterialOut(
        id=1,
        title="Материал",
        description=None,
        discipline=None,
        institute=None,
        teacher=None,
        type=None,
        tags=[],
        score=0,
        views=0,
        downloads=0,
        created_at="2026-12-12T00:00:00Z",
    )
    assert payload.discipline is None
    assert payload.institute is None
    assert payload.teacher is None
    assert payload.type is None


def test_stats_schema_and_route() -> None:
    assert set(StatsOut.model_fields) == {
        "materials",
        "teachers",
        "teachers_with_profile",
        "institutes",
        "articles",
    }
    source = (APP_DIR / "routers" / "stats.py").read_text(encoding="utf-8")
    assert '@router.get("/stats"' in source
    for field in ("teachers_with_profile", "knowledge_articles", "institutes"):
        assert field in source, f"stats.py: нет поля {field}"


def test_other_type_label_is_drugoye() -> None:
    """P1-1: `other` — «Другое», а не «Пособие»."""
    assert MATERIAL_TYPE_LABELS["other"] == "Другое"
    labels_ts = (
        pathlib.Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "lib"
        / "labels.ts"
    )
    if labels_ts.exists():
        source = labels_ts.read_text(encoding="utf-8")
        assert 'other: { label: "Другое"' in source
        assert "Пособие" not in source


def test_infer_type_from_title() -> None:
    assert infer_type_from_title("Реферат по курсу Вычислительные системы") == "report"
    assert infer_type_from_title("Реферат") == "report"
    assert infer_type_from_title("Лабораторные работы по физике, ч. 1. Механика") == "lab"
    assert infer_type_from_title("ЛР4 по базам данных") == "lab"
    assert infer_type_from_title("Курсовая работа по ООП") == "coursework"
    assert infer_type_from_title("Конспект лекций по физике") == "lecture"
    assert infer_type_from_title("Билеты к экзамену") == "exam"
    assert infer_type_from_title("Контрольная работа №2") == "test"
    assert infer_type_from_title("Домашнее задание 3") == "homework"
    # Методички/журналы/требования — это НЕ лабораторная.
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
    # Шаблонные названия — тип не выводим.
    assert infer_type_from_title("Учебный материал") is None
    assert infer_type_from_title("Учебный материал 6") is None
    assert infer_type_from_title("") is None
    assert infer_type_from_title(None) is None


def test_post_materials_limits() -> None:
    """P2-9 + P0-1: `POST /materials` закрыт админом, лимит файлов и `title ≤ 200`.

    Фаза 24 (Б1, аудит P0-1): раньше роут был публичным и создавал материал
    сразу `approved` в обход 5 слоёв UGC-защиты. Теперь он под `require_admin`,
    cookie-зависимости (`current_user`) и анонимного лимитера загрузок в нём нет.
    """
    source = (APP_DIR / "routers" / "materials.py").read_text(encoding="utf-8")
    assert "max_length=200" in source
    assert "settings.max_upload_files" in source
    create_pos = source.index("async def create_material(")
    decorator_block = source[max(0, create_pos - 400) : create_pos]
    assert "dependencies=[Depends(require_admin)]" in decorator_block
    body_block = source[create_pos : source.index("async def list_materials(")]
    assert "Depends(current_user)" not in body_block, "публичная загрузка должна быть закрыта"
    assert "upload_rate_limiter" not in body_block
    assert 'uploader_kind="admin"' in body_block
    assert "create_material_record(" in body_block


def test_tree_uses_effective_institute() -> None:
    """P1-3: институт материала = COALESCE(materials.institute_id, кафедра предмета)."""
    source = (APP_DIR / "routers" / "tree.py").read_text(encoding="utf-8")
    assert "COALESCE(m.institute_id, d.institute_id)" in source
    assert "subj_teach" in source, "tree.py: teachers_count должен считаться по предмету"
    # Плашка института и уровень 2 используют один и тот же CTE `eff`.
    assert source.count("WITH {_EFFECTIVE_MATERIAL_INSTITUTE}") == 2


def test_catalog_supports_no_subject_filter() -> None:
    """P1-3: карточка «Без предмета (N)» ведёт в каталог с `no_subject=true`."""
    source = (APP_DIR / "routers" / "materials.py").read_text(encoding="utf-8")
    assert "no_subject: bool" in source
    assert "Material.subject_id.is_(None)" in source


def main() -> int:
    checks = [
        ("like_escaping", test_like_escaping),
        ("ilike_escape_clause", test_ilike_uses_escape_clause),
        ("material_out_nulls", test_material_out_accepts_nulls),
        ("stats_schema_route", test_stats_schema_and_route),
        ("other_type_label", test_other_type_label_is_drugoye),
        ("infer_type_from_title", test_infer_type_from_title),
        ("post_materials_limits", test_post_materials_limits),
        ("tree_effective_institute", test_tree_uses_effective_institute),
        ("catalog_no_subject", test_catalog_supports_no_subject_filter),
    ]
    failed = 0
    for name, check in checks:
        try:
            check()
            print(f"OK   {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
    if "torch" in sys.modules:
        failed += 1
        print("FAIL: тест не должен тянуть torch")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
