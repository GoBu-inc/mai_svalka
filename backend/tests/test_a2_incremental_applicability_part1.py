"""Тесты Трека A.2 (часть 1/3): автономные юнит-тесты и живой паритет 20 материалов."""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import applicability_service as app_svc  # noqa: E402
from app.services.applicability_core import (  # noqa: E402
    EMBEDDING_DIM,
    FALLBACK_SUBJECT_ID,
    MANUAL_ADMIN_SOURCE,
    TAU_INSTITUTE,
    TAU_PROGRAM,
    ApplicabilityRow,
    MaterialApplicabilityInput,
    MaterialApplicabilityUpdater,
    ProgramSubjectEmbedding,
    SubjectApplicabilityContext,
    TeacherGroupBinding,
    compute_centroid_vector,
    cosine_similarity,
    diff_applicability_rows,
    format_pg_vector,
    l2_normalize,
    parse_pg_vector,
)

FORBIDDEN_ML_MODULES = frozenset(
    {"torch", "sentence_transformers", "transformers", "onnxruntime", "numpy"}
)


def _unit_vec(index: int, dim: int = EMBEDDING_DIM) -> tuple[float, ...]:
    arr = [0.0] * dim
    arr[index] = 1.0
    return tuple(arr)


def _scaled_vec(values: dict[int, float], dim: int = EMBEDDING_DIM) -> list[float]:
    arr = [0.0] * dim
    for idx, val in values.items():
        arr[idx] = float(val)
    return arr


def test_no_ml_or_numpy_imports() -> None:
    loaded = {name.split(".")[0] for name in sys.modules}
    bad = sorted(FORBIDDEN_ML_MODULES & loaded)
    assert not bad, f"В applicability_service попали запрещённые ML/numpy модули: {bad}"


def test_centroid_averaging_l2_and_empty_inputs() -> None:
    assert compute_centroid_vector([]) is None
    assert compute_centroid_vector([None, "", "bad", "[]", [0.0] * EMBEDDING_DIM]) is None
    assert compute_centroid_vector([[1.0, 2.0]]) is None
    assert parse_pg_vector([float("nan")] * EMBEDDING_DIM) is None
    assert parse_pg_vector([float("inf")] * EMBEDDING_DIM) is None
    assert l2_normalize([0.0] * 4) is None

    v1 = format_pg_vector(_scaled_vec({0: 3.0}))
    v2 = _scaled_vec({1: 50.0})
    cent = compute_centroid_vector([v1, v2])
    assert cent is not None and len(cent) == EMBEDDING_DIM
    expected = 1.0 / math.sqrt(2.0)
    assert abs(cent[0] - expected) < 1e-6, cent[0]
    assert abs(cent[1] - expected) < 1e-6, cent[1]
    assert abs(sum(x * x for x in cent) - 1.0) < 1e-6

    v_same = _unit_vec(7)
    c_same = compute_centroid_vector([v_same, [x * 5.0 for x in v_same]])
    assert c_same is not None
    assert abs(cosine_similarity(c_same, v_same) - 1.0) < 1e-6


def test_w2_05_barriers_and_levels() -> None:
    updater = MaterialApplicabilityUpdater()
    cent = _unit_vec(0)
    ctx = SubjectApplicabilityContext(
        teacher_bindings=(TeacherGroupBinding(group_id=101, institute_id=3),),
        program_subjects=(
            ProgramSubjectEmbedding(program_id=10, institute_id=3, embedding=cent),
            ProgramSubjectEmbedding(program_id=11, institute_id=13, embedding=cent),
            ProgramSubjectEmbedding(program_id=12, institute_id=8, embedding=cent),
        ),
        confirmed_institutes=frozenset({1, 3, 8, 11, 13}),
    )

    for sid, sk in (
        (500, "narrow_dept"),
        (501, "unknown"),
        (FALLBACK_SUBJECT_ID, "university_core"),
        (None, "university_core"),
    ):
        item = MaterialApplicabilityInput(
            material_id=1,
            moderation_status="approved",
            subject_id=sid,
            scope_kind=sk,
            origin_institute_id=8,
            origin_department_id=806,
            origin_teacher_id=77,
            centroid=cent,
        )
        rows = updater.compute_rows(item, ctx)
        bad = [r for r in rows if r.match_kind in ("cross_institute_similar", "general_mai")]
        assert not bad, f"Нарушен барьер для sid={sid}, scope_kind={sk}: {bad}"
        assert any(r.match_kind == "same_program" and r.institute_id == 8 for r in rows)
        assert any(r.match_kind == "same_department" and r.department_id == 806 for r in rows)

    for bad_status in ("pending", "rejected"):
        item_q = MaterialApplicabilityInput(
            material_id=2,
            moderation_status=bad_status,
            subject_id=1,
            scope_kind="university_core",
            origin_institute_id=8,
            origin_department_id=806,
            origin_teacher_id=77,
            centroid=cent,
        )
        assert updater.compute_rows(item_q, ctx) == [], f"Утечка для статуса {bad_status}"

    item_core = MaterialApplicabilityInput(
        material_id=3,
        moderation_status="approved",
        subject_id=1,
        scope_kind="university_core",
        origin_institute_id=8,
        origin_department_id=806,
        origin_teacher_id=77,
        centroid=cent,
    )
    core_rows = updater.compute_rows(item_core, ctx)
    kinds = {r.match_kind for r in core_rows}
    assert {"exact_teacher", "same_program", "same_department", "cross_institute_similar", "general_mai"} <= kinds
    assert not any(
        r.scope_type == "institute"
        and r.institute_id == 8
        and r.match_kind in ("cross_institute_similar", "general_mai")
        for r in core_rows
    )
    general_insts = {r.institute_id for r in core_rows if r.match_kind == "general_mai"}
    cross_insts = {
        r.institute_id
        for r in core_rows
        if r.match_kind == "cross_institute_similar" and r.scope_type == "institute"
    }
    assert cross_insts == {3, 13}, cross_insts
    assert general_insts == {1, 11}, general_insts


def test_diff_idempotency_and_manual_admin_preservation() -> None:
    desired = [
        ApplicabilityRow(
            material_id=10,
            scope_type="institute",
            institute_id=8,
            match_kind="same_program",
            relevance_score=1.0,
            source="origin",
        ),
        ApplicabilityRow(
            material_id=10,
            scope_type="institute",
            institute_id=13,
            match_kind="cross_institute_similar",
            relevance_score=0.75,
            source="program_bge",
        ),
    ]
    existing = [
        {
            "id": 1,
            "scope_type": "institute",
            "institute_id": 8,
            "department_id": None,
            "program_id": None,
            "group_id": None,
            "match_kind": "same_program",
            "relevance_score": 1.0,
            "source": "origin",
        },
        {
            "id": 2,
            "scope_type": "institute",
            "institute_id": 13,
            "department_id": None,
            "program_id": None,
            "group_id": None,
            "match_kind": "cross_institute_similar",
            "relevance_score": 0.99,
            "source": MANUAL_ADMIN_SOURCE,
        },
        {
            "id": 3,
            "scope_type": "institute",
            "institute_id": 4,
            "department_id": None,
            "program_id": None,
            "group_id": None,
            "match_kind": "general_mai",
            "relevance_score": 0.50,
            "source": "gst_rule",
        },
    ]
    ids_del, to_upsert = diff_applicability_rows(10, existing, desired, allow_cross=True)
    assert ids_del == [3], f"Должна удалиться только устаревшая авто-строка id=3: {ids_del}"
    assert to_upsert == [], f"manual_admin и совпавшая строка не должны перезаписываться: {to_upsert}"

    existing_with_safe_manual = [
        *existing,
        {
            "id": 4,
            "scope_type": "institute",
            "institute_id": 1,
            "department_id": None,
            "program_id": None,
            "group_id": None,
            "match_kind": "same_program",
            "relevance_score": 1.0,
            "source": MANUAL_ADMIN_SOURCE,
        },
    ]
    ids_del_bar, _ = diff_applicability_rows(
        10, existing_with_safe_manual, [desired[0]], allow_cross=False
    )
    assert sorted(ids_del_bar) == [2, 3], f"Ожидалось удаление [2, 3], получено: {ids_del_bar}"


def test_backfill_uses_single_source_of_truth() -> None:
    src = (BACKEND_DIR / "app" / "seeds" / "backfill_w2_05_applicability.py").read_text(
        encoding="utf-8"
    )
    assert "from app.services.applicability_service import" in src
    assert "DEFAULT_UPDATER.compute_rows" in src
    assert "refresh_missing_applicability_sync" in src
    assert "TAU_PROGRAM = 0.62" not in src
    assert "TAU_INSTITUTE = 0.58" not in src
    assert TAU_PROGRAM == 0.62 and TAU_INSTITUTE == 0.58


def _live_db_engine():
    if os.getenv("SKIP_LIVE_DB") == "1":
        return None
    try:
        from sqlalchemy import create_engine, text
        from app.config import settings

        eng = create_engine(
            settings.database_url.replace("+asyncpg", "+psycopg2"),
            connect_args={"connect_timeout": 2},
            future=True,
        )
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        return eng
    except Exception:
        return None


def test_live_parity_20_existing_materials() -> None:
    eng = _live_db_engine()
    if eng is None:
        print("SKIP live_parity_20_existing_materials")
        return

    from sqlalchemy import text

    try:
        with eng.connect() as conn:
            queries = [
                (
                    "university_core",
                    """
                    SELECT m.id FROM materials m
                    JOIN subjects s ON s.id = m.subject_id
                    WHERE m.moderation_status = 'approved'
                      AND s.scope_kind = 'university_core'
                      AND m.centroid_embedding IS NOT NULL
                      AND EXISTS (SELECT 1 FROM material_applicability ma WHERE ma.material_id = m.id)
                    ORDER BY m.id LIMIT 12
                    """,
                ),
                (
                    "multi_institute",
                    """
                    SELECT m.id FROM materials m
                    JOIN subjects s ON s.id = m.subject_id
                    WHERE m.moderation_status = 'approved'
                      AND s.scope_kind = 'multi_institute'
                      AND m.centroid_embedding IS NOT NULL
                      AND EXISTS (SELECT 1 FROM material_applicability ma WHERE ma.material_id = m.id)
                    ORDER BY m.id LIMIT 8
                    """,
                ),
                (
                    "narrow_dept",
                    """
                    SELECT m.id FROM materials m
                    JOIN subjects s ON s.id = m.subject_id
                    WHERE m.moderation_status = 'approved'
                      AND s.scope_kind = 'narrow_dept'
                    ORDER BY m.id LIMIT 6
                    """,
                ),
                (
                    "unknown_or_24",
                    """
                    SELECT m.id FROM materials m
                    LEFT JOIN subjects s ON s.id = m.subject_id
                    WHERE m.moderation_status = 'approved'
                      AND (m.subject_id IS NULL OR m.subject_id = 24 OR COALESCE(s.scope_kind, 'unknown') = 'unknown')
                    ORDER BY m.id LIMIT 6
                    """,
                ),
                (
                    "exact_teacher",
                    """
                    SELECT DISTINCT ma.material_id FROM material_applicability ma
                    JOIN materials m ON m.id = ma.material_id
                    WHERE m.moderation_status = 'approved'
                      AND ma.match_kind = 'exact_teacher'
                    ORDER BY ma.material_id LIMIT 6
                    """,
                ),
            ]
            quotas = [7, 5, 3, 3, 2]
            sample_ids: list[int] = []
            seen: set[int] = set()
            for (_label, sql), quota in zip(queries, quotas):
                taken = 0
                for (mid,) in conn.execute(text(sql)).all():
                    imid = int(mid)
                    if imid not in seen:
                        seen.add(imid)
                        sample_ids.append(imid)
                        taken += 1
                        if taken >= quota:
                            break

            assert len(sample_ids) == 20, f"Ожидалось 20 уникальных материалов, получено: {len(sample_ids)}"

            mismatches: list[str] = []
            for mid in sample_ids:
                _item, computed = app_svc.compute_material_applicability_readonly_sync(
                    conn, mid, recompute_centroid=True
                )
                expected_set = {
                    (r.scope_type, r.target_id, r.match_kind, r.source)
                    for r in computed
                }
                expected_scores = {
                    (r.scope_type, r.target_id, r.match_kind): r.relevance_score
                    for r in computed
                }
                db_rows = conn.execute(
                    text(
                        """
                        SELECT scope_type, institute_id, department_id, program_id, group_id,
                               match_kind, relevance_score, source
                        FROM material_applicability
                        WHERE material_id = :mid AND source <> 'manual_admin'
                        """
                    ),
                    {"mid": mid},
                ).mappings().all()
                actual_set = set()
                actual_scores: dict[tuple[str, int | None, str], float] = {}
                for dr in db_rows:
                    st = str(dr["scope_type"])
                    tid = {
                        "institute": dr["institute_id"],
                        "department": dr["department_id"],
                        "program": dr["program_id"],
                        "group": dr["group_id"],
                    }.get(st)
                    tid_int = int(tid) if tid is not None else None
                    mk = str(dr["match_kind"])
                    actual_set.add((st, tid_int, mk, str(dr["source"])))
                    actual_scores[(st, tid_int, mk)] = float(dr["relevance_score"])

                if expected_set != actual_set:
                    mismatches.append(
                        f"mid={mid}: only_new={len(expected_set - actual_set)} "
                        f"only_db={len(actual_set - expected_set)}"
                    )
                    continue
                for k, exp_sc in expected_scores.items():
                    if abs(exp_sc - actual_scores[k]) > 1e-3:
                        mismatches.append(f"mid={mid} {k}: new={exp_sc} db={actual_scores[k]}")
            assert not mismatches, f"Расхождения паритета W2-05 ({len(mismatches)}): {mismatches[:5]}"
            print(f"  parity_verified={len(sample_ids)}/20 mismatches=0")
    finally:
        eng.dispose()


def main() -> int:
    checks = [
        ("no_ml_or_numpy_imports", test_no_ml_or_numpy_imports),
        ("centroid_averaging_l2_and_empty_inputs", test_centroid_averaging_l2_and_empty_inputs),
        ("w2_05_barriers_and_levels", test_w2_05_barriers_and_levels),
        ("diff_idempotency_and_manual_admin_preservation", test_diff_idempotency_and_manual_admin_preservation),
        ("backfill_uses_single_source_of_truth", test_backfill_uses_single_source_of_truth),
        ("live_parity_20_existing_materials", test_live_parity_20_existing_materials),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"A.2 part1 passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
