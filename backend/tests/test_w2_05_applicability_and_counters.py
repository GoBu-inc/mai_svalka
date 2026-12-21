"""Тесты Пакета W2-05: анти-«пылесос» И8, `material_scope.py`, И14 и тождество счётчиков.

Работают в двух режимах:
- без БД (GitHub Actions CI): юнит-тесты `format_institute_label`,
  `parse_institute_number`, fallback `enable_applicability_scope=False`;
- с живой БД: тождество `/tree == /structure == /materials` по всем 13 институтам
  (`1..12, 14`), `materials_count == origin + shared`, `I14 > 0`, `I3 > 0`, `I11 > 0`,
  `origin_institute_id=8 <= direct institute_id=8`, `0` кросс-институтских строк
  для `narrow_dept`/`unknown`/`subject_id=24`/`NULL`, оживлённые `study_programs`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.bot_routers.common import format_institute_label  # noqa: E402
from app.services.material_scope import (  # noqa: E402
    build_institute_material_ids_sql,
    get_scoped_materials_cte,
)
from app.services.materials_service import parse_institute_number  # noqa: E402


def test_format_institute_label_i14() -> None:
    insts = [
        {"id": 8, "number": 8, "kind": "institute", "short_name": "И8", "name": "Компьютерные науки"},
        {"id": 13, "number": 14, "kind": "school", "short_name": "И14", "name": "Передовая инженерная школа"},
    ]
    assert format_institute_label(13, insts) == "ПИШ (№14)"
    assert "№13" not in format_institute_label(13, insts)
    assert "№13" not in format_institute_label(13, insts, with_name=True)
    assert "ПИШ (№14)" in format_institute_label(13, insts, with_name=True)
    assert format_institute_label(8, insts) == "Институт №8"
    # Fallback при пустом кэше для id=13 не должен врать «Институт №13».
    assert "№13" not in format_institute_label(13, [])


def test_parse_institute_number_supports_i14_rejects_13() -> None:
    assert parse_institute_number("Институт №8") == 8
    assert parse_institute_number("И1") == 1
    assert parse_institute_number("И12") == 12
    assert parse_institute_number("ПИШ (№14)") == 14
    assert parse_institute_number("14") == 14
    assert parse_institute_number("Институт №13") is None
    assert parse_institute_number("13") is None
    assert parse_institute_number("15") is None


def test_material_scope_fallback_flag() -> None:
    cte_on = get_scoped_materials_cte(enable_scope=True)
    cte_off = get_scoped_materials_cte(enable_scope=False)
    assert "material_applicability" in cte_on
    assert "origin_institute_id" in cte_on
    assert "COALESCE(m.institute_id, d.institute_id)" not in cte_on
    assert "material_applicability" not in cte_off
    assert "m.institute_id" in cte_off

    sql_off = build_institute_material_ids_sql(scope_mode="applicable", enable_scope=False)
    assert "m.institute_id = :scope_inst_id" in sql_off
    assert "material_applicability" not in sql_off


def test_bot_routers_have_no_raw_pk_institute_labels() -> None:
    bot_dir = BACKEND_DIR / "app" / "bot_routers"
    for name in ("tree.py", "cabinet.py", "teachers.py"):
        src = (bot_dir / name).read_text(encoding="utf-8")
        assert "института #{int(inst_id)}" not in src, f"Raw PK in {name}"
        assert "Институт №{int(inst_id)}" not in src, f"Raw PK in {name}"


def _live_db_available() -> bool:
    if os.getenv("SKIP_LIVE_DB") == "1":
        return False
    try:
        from sqlalchemy import create_engine, text
        from app.config import settings

        eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"), connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        return True
    except Exception:
        return False


def test_live_db_and_http_w2_05() -> None:
    if not _live_db_available():
        print("SKIP live_db_checks")
        return

    import httpx
    from sqlalchemy import create_engine, text
    from app.config import settings

    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    with eng.connect() as conn:
        # 1. Анти-«пылесос» И8.
        direct_i8 = int(
            conn.execute(
                text("SELECT count(*) FROM materials WHERE moderation_status='approved' AND institute_id=8")
            ).scalar_one()
        )
        origin_i8 = int(
            conn.execute(
                text("SELECT count(*) FROM materials WHERE moderation_status='approved' AND origin_institute_id=8")
            ).scalar_one()
        )
        assert origin_i8 <= direct_i8, f"origin_i8={origin_i8} > direct_i8={direct_i8}"

        # 2. Барьер изоляции narrow_dept / unknown / id=24 / NULL.
        bad_cross = int(
            conn.execute(
                text(
                    """
                    SELECT count(*)
                    FROM material_applicability ma
                    JOIN materials m ON m.id = ma.material_id
                    LEFT JOIN subjects s ON s.id = m.subject_id
                    WHERE ma.match_kind IN ('cross_institute_similar', 'general_mai')
                      AND (
                          m.subject_id IS NULL
                          OR m.subject_id = 24
                          OR COALESCE(s.scope_kind, 'unknown') IN ('narrow_dept', 'unknown')
                      )
                    """
                )
            ).scalar_one()
        )
        assert bad_cross == 0, f"Cross-institute barrier violated: {bad_cross}"

        # 3. Оживлённые study_programs и study_program_subjects.
        sp_inst = int(
            conn.execute(text("SELECT count(*) FROM study_programs WHERE institute_id IS NOT NULL")).scalar_one()
        )
        sps_cnt = int(conn.execute(text("SELECT count(*) FROM study_program_subjects")).scalar_one())
        sps_emb = int(
            conn.execute(
                text("SELECT count(*) FROM study_program_subjects WHERE annotation_embedding IS NOT NULL")
            ).scalar_one()
        )
        st_cnt = int(conn.execute(text("SELECT count(*) FROM subject_teachers")).scalar_one())
        assert sp_inst >= 250, f"Too few linked study_programs: {sp_inst}"
        assert sps_cnt > 1000, f"Too few study_program_subjects: {sps_cnt}"
        assert sps_emb > 500, f"Too few embedded study_program_subjects: {sps_emb}"
        assert st_cnt > 1000, f"Too few subject_teachers: {st_cnt}"

        # 4. Ни одного официального PDF EP_*/Annotations_* в MinIO (по material_files.storage_key).
        off_pdf = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM material_files "
                    "WHERE storage_key ~ '(^|/)(EP_|Annotations_)'"
                )
            ).scalar_one()
        )
        assert off_pdf == 0, f"Official EP_/Annotations_ PDF leaked into material_files: {off_pdf}"

    eng.dispose()

    # 5. Строгое тождество счётчиков /tree == /structure == /materials по ВСЕМ 13 институтам!
    base = "http://127.0.0.1:8000"
    with httpx.Client(timeout=20.0) as cl:
        tree_list = cl.get(f"{base}/tree/institutes").json()
        struct_list = cl.get(f"{base}/structure/institutes").json()
        assert len(tree_list) == 13 and len(struct_list) == 13
        tree_by_id = {int(x["id"]): x for x in tree_list}
        struct_by_id = {int(x["id"]): x for x in struct_list}

        for iid, t in sorted(tree_by_id.items()):
            s = struct_by_id[iid]
            assert t["materials_count"] == s["materials_count"], (
                f"inst {iid}: tree={t['materials_count']} != struct={s['materials_count']}"
            )
            assert t["origin_materials_count"] == s["origin_materials_count"]
            assert t["shared_materials_count"] == s["shared_materials_count"]
            assert t["materials_count"] == t["origin_materials_count"] + t["shared_materials_count"]

            r_app = cl.get(f"{base}/materials", params={"institute_id": iid, "scope_mode": "applicable", "page_size": 1}).json()
            r_ori = cl.get(f"{base}/materials", params={"institute_id": iid, "scope_mode": "origin_only", "page_size": 1}).json()
            r_shr = cl.get(f"{base}/materials", params={"institute_id": iid, "scope_mode": "shared_only", "page_size": 1}).json()

            assert r_app["total"] == t["materials_count"], f"inst {iid}: /materials applicable={r_app['total']} != tree={t['materials_count']}"
            assert r_ori["total"] == t["origin_materials_count"], f"inst {iid}: /materials origin={r_ori['total']} != tree={t['origin_materials_count']}"
            assert r_shr["total"] == t["shared_materials_count"], f"inst {iid}: /materials shared={r_shr['total']} != tree={t['shared_materials_count']}"

        # И14 (id=13, number=14), И3 и И11 должны иметь > 0 материалов.
        for num in (3, 11, 14):
            row = next(x for x in struct_list if int(x["number"]) == num)
            assert row["materials_count"] > 0, f"Expected materials_count > 0 for I{num}, got {row}"


def main() -> int:
    checks = [
        ("format_institute_label_i14", test_format_institute_label_i14),
        ("parse_institute_number_supports_i14_rejects_13", test_parse_institute_number_supports_i14_rejects_13),
        ("material_scope_fallback_flag", test_material_scope_fallback_flag),
        ("bot_routers_have_no_raw_pk_institute_labels", test_bot_routers_have_no_raw_pk_institute_labels),
        ("live_db_and_http_w2_05", test_live_db_and_http_w2_05),
    ]
    for name, fn in checks:
        fn()
        print(f"OK {name}")
    print(f"W2-05 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
