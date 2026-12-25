"""Тесты Трека A.2: инкрементальный расчёт `centroid_embedding` и `material_applicability`.

Работают в двух режимах:
- CI без БД (`SKIP_LIVE_DB=1`): юнит-тесты центроида, L2-нормализации, 0 ML-импортов,
  барьеров W2-05 (`narrow_dept`/`unknown`/`id=24`/`NULL`, `pending`/`rejected`),
  diff-идемпотентности (`manual_admin`) и единого источника правды с backfill W2-05;
- живая БД + HTTP:
  1. E2E-сценарий на синтетическом материале (pending -> 2 чанка -> approve -> centroid +
     cross_institute_similar + видимость в GET /materials?institute_id=... -> идемпотентность ->
     PATCH на narrow_dept удаляет cross-строки -> возврат на core -> reject очищает всё -> уборка);
  2. Проверка точного паритета на 20 реальных `approved`-материалах разных `scope_kind`
     в read-only режиме против таблицы `material_applicability`.
"""
from __future__ import annotations

import math
import os
import sys
import uuid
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


# ---------------------------------------------------------------------------
# 1. Автономные юнит-тесты (без БД и ML, совместимы с CI)
# ---------------------------------------------------------------------------

def test_no_ml_or_numpy_imports() -> None:
    loaded = {name.split(".")[0] for name in sys.modules}
    bad = sorted(FORBIDDEN_ML_MODULES & loaded)
    assert not bad, f"В applicability_service попали запрещённые ML/numpy модули: {bad}"


def test_centroid_averaging_l2_and_empty_inputs() -> None:
    # 0 чанков / невалидные строки / нулевой вектор -> None.
    assert compute_centroid_vector([]) is None
    assert compute_centroid_vector([None, "", "bad", "[]", [0.0] * EMBEDDING_DIM]) is None
    assert compute_centroid_vector([[1.0, 2.0]]) is None  # неверная размерность != 1024
    assert parse_pg_vector([float("nan")] * EMBEDDING_DIM) is None
    assert parse_pg_vector([float("inf")] * EMBEDDING_DIM) is None
    assert l2_normalize([0.0] * 4) is None

    # Две ортогональные оси с разными масштабами (3.0 и 50.0):
    # каждый чанк сначала L2-нормируется -> (1, 0) и (0, 1) -> среднее (0.5, 0.5) -> L2 -> (1/sqrt(2), 1/sqrt(2)).
    v1 = format_pg_vector(_scaled_vec({0: 3.0}))
    v2 = _scaled_vec({1: 50.0})
    cent = compute_centroid_vector([v1, v2])
    assert cent is not None and len(cent) == EMBEDDING_DIM
    expected = 1.0 / math.sqrt(2.0)
    assert abs(cent[0] - expected) < 1e-6, cent[0]
    assert abs(cent[1] - expected) < 1e-6, cent[1]
    assert abs(sum(x * x for x in cent) - 1.0) < 1e-6

    # Идентичные вектора дают исходный единичный вектор с косинусом 1.0.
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

    # Барьер: narrow_dept / unknown / subject_id=24 / subject_id=None -> 0 cross_institute_similar и 0 general_mai!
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
        # Origin-строки сохраняются.
        assert any(r.match_kind == "same_program" and r.institute_id == 8 for r in rows)
        assert any(r.match_kind == "same_department" and r.department_id == 806 for r in rows)

    # Карантин: pending / rejected -> строго 0 строк.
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

    # Разрешённый university_core: уровни 1–4 без дубля origin_institute_id=8 в cross/general.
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
    # origin_institute_id=8 не дублируется в cross_institute_similar или general_mai.
    assert not any(
        r.scope_type == "institute"
        and r.institute_id == 8
        and r.match_kind in ("cross_institute_similar", "general_mai")
        for r in core_rows
    )
    # Непокрытые институты {1, 11} получают general_mai (0.50), покрытые {3, 13} — cross_institute_similar.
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

    # При переходе на барьерный предмет (allow_cross=False) даже manual_admin cross-строка удаляется,
    # тогда как барьерно-безопасная manual_admin same_program сохраняется.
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


# ---------------------------------------------------------------------------
# 2. Живые проверки БД и HTTP (пропускаются при SKIP_LIVE_DB=1 или без БД)
# ---------------------------------------------------------------------------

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


def _admin_headers() -> dict[str, str]:
    from app.config import settings

    token = str(settings.admin_api_token or "").strip()
    return {"X-Admin-Token": token} if token else {}


def test_live_parity_20_existing_materials() -> None:
    eng = _live_db_engine()
    if eng is None:
        print("SKIP live_parity_20_existing_materials")
        return

    from sqlalchemy import text

    try:
        with eng.connect() as conn:
            # Берём разнообразную выборку из 20 существующих approved-материалов разных scope_kind,
            # для которых W2-05 уже построил centroid_embedding (и применимость для не-барьерных).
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


def test_live_e2e_synthetic_lifecycle() -> None:
    eng = _live_db_engine()
    if eng is None:
        print("SKIP live_e2e_synthetic_lifecycle")
        return

    import httpx
    from sqlalchemy import text

    marker = f"A2-SYNTH-{uuid.uuid4().hex[:10]}"
    base_url = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
    headers = _admin_headers()
    created_mid: int | None = None
    created_report_id: int | None = None
    added_st_pairs: list[tuple[int, int]] = []

    try:
        with eng.connect() as conn:
            # Находим university_core предмет, у которого есть аннотация в целевом институте (И14=13, И3=3 или И11=11)
            # и отличный от него origin-институт (например И8=8).
            core_row = conn.execute(
                text(
                    """
                    SELECT sps.subject_id, sp.institute_id AS target_inst,
                           sps.annotation_embedding::text AS emb_txt
                    FROM study_program_subjects sps
                    JOIN study_programs sp ON sp.id = sps.program_id
                    JOIN subjects s ON s.id = sps.subject_id
                    WHERE s.scope_kind = 'university_core'
                      AND s.id <> 24
                      AND sp.institute_id IN (13, 3, 11)
                      AND sps.annotation_embedding IS NOT NULL
                    ORDER BY CASE sp.institute_id WHEN 13 THEN 0 WHEN 3 THEN 1 ELSE 2 END,
                             sps.subject_id ASC
                    LIMIT 1
                    """
                )
            ).mappings().first()
            assert core_row is not None, "Не найден university_core предмет с embedding в И14/И3/И11"
            core_sid = int(core_row["subject_id"])
            target_inst = int(core_row["target_inst"])
            target_emb_txt = str(core_row["emb_txt"])
            origin_inst = 8 if target_inst != 8 else 1

            narrow_sid = int(
                conn.execute(
                    text("SELECT id FROM subjects WHERE scope_kind = 'narrow_dept' ORDER BY id LIMIT 1")
                ).scalar_one()
            )
            # Подбираем преподавателя, у которого ещё нет пар (core_sid, tid) и (narrow_sid, tid).
            t_row = conn.execute(
                text(
                    """
                    SELECT t.id, t.department_id
                    FROM teachers t
                    WHERE NOT EXISTS (
                        SELECT 1 FROM subject_teachers st
                        WHERE st.subject_id IN (:sid, :nsid) AND st.teacher_id = t.id
                    )
                    ORDER BY t.id LIMIT 1
                    """
                ),
                {"sid": core_sid, "nsid": narrow_sid},
            ).first()
            teacher_id = int(t_row[0]) if t_row else None

        # 1. Создаём pending-материал -> 0 строк в material_applicability.
        with eng.begin() as conn:
            created_mid = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, tags,
                            score, views, downloads,
                            institute_id, subject_id, teacher_id,
                            origin_institute_id, origin_teacher_id,
                            status, moderation_status, type, uploader_kind,
                            chunk_count, created_at, updated_at
                        )
                        VALUES (
                            :title, 'Синтетический тест A.2', '', '', '', '{}',
                            0, 0, 0,
                            :oi, :sid, :tid,
                            :oi, :tid,
                            'ready', 'pending', 'lecture', 'test',
                            0, now(), now()
                        )
                        RETURNING id
                        """
                    ),
                    {"title": marker, "oi": origin_inst, "sid": core_sid, "tid": teacher_id},
                ).scalar_one()
            )
            cnt_pending = int(
                conn.execute(
                    text("SELECT count(*) FROM material_applicability WHERE material_id = :mid"),
                    {"mid": created_mid},
                ).scalar_one()
            )
            assert cnt_pending == 0, f"pending-материал не должен иметь applicability: {cnt_pending}"

            # 2. Добавляем 2 чанка с валидными 1024-dim векторами, близкими к target_emb_txt.
            base_vec = parse_pg_vector(target_emb_txt)
            assert base_vec is not None
            v1 = l2_normalize([x * 2.0 for x in base_vec])
            v2 = l2_normalize([x + (1e-4 if i == 0 else 0.0) for i, x in enumerate(base_vec)])
            assert v1 is not None and v2 is not None
            for idx, vec in enumerate((v1, v2)):
                conn.execute(
                    text(
                        """
                        INSERT INTO document_chunks (
                            material_id, chunk_index, content, embedding, search_tsv
                        )
                        VALUES (
                            :mid, :idx, :content, CAST(:vec AS vector(1024)),
                            to_tsvector('russian', :content)
                        )
                        """
                    ),
                    {
                        "mid": created_mid,
                        "idx": idx,
                        "content": f"{marker} учебный фрагмент номер {idx + 1}",
                        "vec": format_pg_vector(vec),
                    },
                )
            conn.execute(
                text("UPDATE materials SET chunk_count = 2 WHERE id = :mid"),
                {"mid": created_mid},
            )
            # Пока материал pending, refresh считает centroid, но оставляет 0 строк applicability.
            res_pending = app_svc.refresh_material_applicability_sync(conn, created_mid)
            assert res_pending.has_centroid is True
            assert res_pending.rows_written == 0
            assert res_pending.kinds_counts == {}

        # 3. Approve через живой API `POST /moderation/{mid}/approve`.
        with httpx.Client(base_url=base_url, timeout=20.0) as cl:
            resp_app = cl.post(
                f"/moderation/{created_mid}/approve",
                data={"note": "A.2 E2E approve"},
                headers=headers,
            )
            assert resp_app.status_code == 200, f"approve failed: {resp_app.status_code} {resp_app.text}"

            with eng.connect() as conn:
                has_cent = bool(
                    conn.execute(
                        text("SELECT centroid_embedding IS NOT NULL FROM materials WHERE id = :mid"),
                        {"mid": created_mid},
                    ).scalar_one()
                )
                assert has_cent is True, "После approve centroid_embedding должен быть NOT NULL"
                app_rows = conn.execute(
                    text(
                        "SELECT scope_type, institute_id, match_kind FROM material_applicability "
                        "WHERE material_id = :mid"
                    ),
                    {"mid": created_mid},
                ).mappings().all()
                assert any(
                    r["scope_type"] == "institute"
                    and int(r["institute_id"]) == target_inst
                    and r["match_kind"] == "cross_institute_similar"
                    for r in app_rows
                ), f"Ожидался cross_institute_similar для target_inst={target_inst}, получено: {app_rows}"
                if teacher_id is not None:
                    st_exists = bool(
                        conn.execute(
                            text(
                                "SELECT 1 FROM subject_teachers WHERE subject_id = :sid AND teacher_id = :tid"
                            ),
                            {"sid": core_sid, "tid": teacher_id},
                        ).scalar_one_or_none()
                    )
                    assert st_exists is True, "subject_teachers должен синхронизироваться при approve"
                    added_st_pairs.append((core_sid, teacher_id))

            # Видимость в `GET /materials?institute_id={target_inst}` (вкл. И14 ПИШ / И3 / И11)!
            r_list = cl.get(
                "/materials",
                params={"institute_id": target_inst, "q": marker, "scope_mode": "applicable"},
            )
            assert r_list.status_code == 200
            found_ids = [int(x["id"]) for x in r_list.json().get("items", [])]
            assert created_mid in found_ids, (
                f"Материал {created_mid} не виден в GET /materials?institute_id={target_inst}: {found_ids}"
            )

            # 4. Повторный вызов refresh_material_applicability_sync строго идемпотентен!
            with eng.begin() as conn:
                res_idem = app_svc.refresh_material_applicability_sync(conn, created_mid)
                assert res_idem.centroid_updated is False, res_idem
                assert res_idem.rows_written == 0, res_idem
                assert res_idem.rows_deleted == 0, res_idem

            # 5. Валидация origin_* (422 вместо 500) + manual_admin барьер + смена предмета на narrow_dept!
            r_bad_fk = cl.patch(
                f"/materials/{created_mid}",
                json={"origin_institute_id": 999999},
                headers=headers,
            )
            assert r_bad_fk.status_code == 422, f"Ожидался 422 на несуществующий FK: {r_bad_fk.status_code}"
            r_bad_gc = cl.patch(
                f"/materials/{created_mid}",
                json={"origin_group_code": "A" * 100},
                headers=headers,
            )
            assert r_bad_gc.status_code == 422, f"Ожидался 422 на длинный group_code: {r_bad_gc.status_code}"

            # Добавляем manual_admin cross-строку и проверяем, что переход на narrow_dept удаляет её (0 нарушений барьера).
            with eng.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO material_applicability (
                            material_id, scope_type, institute_id, match_kind,
                            relevance_score, source, computed_at
                        )
                        VALUES (:mid, 'institute', :ti, 'cross_institute_similar', 0.99, 'manual_admin', now())
                        ON CONFLICT (material_id, scope_type, institute_id, department_id, program_id, group_id, match_kind)
                        DO UPDATE SET source = 'manual_admin', relevance_score = 0.99
                        """
                    ),
                    {"mid": created_mid, "ti": target_inst},
                )
            r_patch = cl.patch(
                f"/materials/{created_mid}",
                json={"subject_id": narrow_sid},
                headers=headers,
            )
            assert r_patch.status_code == 200, f"PATCH narrow_dept failed: {r_patch.status_code} {r_patch.text}"
            if teacher_id is not None:
                added_st_pairs.append((narrow_sid, teacher_id))
            with eng.connect() as conn:
                cross_after_narrow = int(
                    conn.execute(
                        text(
                            "SELECT count(*) FROM material_applicability "
                            "WHERE material_id = :mid "
                            "AND match_kind IN ('cross_institute_similar', 'general_mai')"
                        ),
                        {"mid": created_mid},
                    ).scalar_one()
                )
                assert cross_after_narrow == 0, (
                    f"После смены на narrow_dept остались кросс-строки: {cross_after_narrow}"
                )
            # Сброс subject_id=None и очистка teacher_id при institute_id=None не оставляют залипший origin_institute_id.
            r_null_subj = cl.patch(
                f"/materials/{created_mid}",
                json={"subject_id": None, "institute_id": None, "teacher_id": None},
                headers=headers,
            )
            assert r_null_subj.status_code == 200
            with eng.connect() as conn:
                m_null = conn.execute(
                    text(
                        "SELECT subject_id, origin_institute_id, origin_department_id, origin_teacher_id "
                        "FROM materials WHERE id = :mid"
                    ),
                    {"mid": created_mid},
                ).mappings().first()
                assert m_null["subject_id"] is None and m_null["origin_institute_id"] is None, dict(m_null)
            r_restore_inst = cl.patch(
                f"/materials/{created_mid}",
                json={"institute_id": origin_inst, "teacher_id": teacher_id},
                headers=headers,
            )
            assert r_restore_inst.status_code == 200
            r_shared_after = cl.get(
                "/materials",
                params={"institute_id": target_inst, "q": marker, "scope_mode": "shared_only"},
            )
            assert r_shared_after.status_code == 200
            assert created_mid not in [int(x["id"]) for x in r_shared_after.json().get("items", [])]

            # Возвращаем university_core -> проверяем quarantine/restore через PATCH /reports/{id},
            # затем reject очищает ВСЁ!
            r_patch_back = cl.patch(
                f"/materials/{created_mid}",
                json={"subject_id": core_sid},
                headers=headers,
            )
            assert r_patch_back.status_code == 200
            with eng.begin() as conn:
                created_report_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO user_reports (kind, material_id, category, description, "
                            "reporter_key, status, created_at, updated_at) VALUES "
                            "('material_report', :mid, 'trash', 'A.2 quarantine test', 'rk:a2test', "
                            "'open', now(), now()) RETURNING id"
                        ),
                        {"mid": created_mid},
                    ).scalar_one()
                )
            r_q = cl.patch(
                f"/reports/{created_report_id}",
                json={"status": "resolved", "resolution_note": "A.2 quarantine", "quarantine_material": True},
                headers=headers,
            )
            assert r_q.status_code == 200, f"report quarantine failed: {r_q.status_code} {r_q.text}"
            with eng.connect() as conn:
                q_cnt = int(
                    conn.execute(
                        text("SELECT count(*) FROM material_applicability WHERE material_id = :mid"),
                        {"mid": created_mid},
                    ).scalar_one()
                )
                assert q_cnt == 0, f"После карантина по жалобе остались строки applicability: {q_cnt}"
            r_rst = cl.patch(
                f"/reports/{created_report_id}",
                json={"status": "resolved", "resolution_note": "A.2 restore", "restore_material": True},
                headers=headers,
            )
            assert r_rst.status_code == 200, f"report restore failed: {r_rst.status_code} {r_rst.text}"
            with eng.connect() as conn:
                rst_cnt = int(
                    conn.execute(
                        text(
                            "SELECT count(*) FROM material_applicability "
                            "WHERE material_id = :mid AND match_kind = 'cross_institute_similar'"
                        ),
                        {"mid": created_mid},
                    ).scalar_one()
                )
                assert rst_cnt > 0, "После restore по жалобе applicability должна восстановиться"

            r_rej = cl.post(
                f"/moderation/{created_mid}/reject",
                data={"reason": "A.2 E2E reject cleanup"},
                headers=headers,
            )
            assert r_rej.status_code == 200, f"reject failed: {r_rej.status_code} {r_rej.text}"
            with eng.connect() as conn:
                after_rej_cnt = int(
                    conn.execute(
                        text("SELECT count(*) FROM material_applicability WHERE material_id = :mid"),
                        {"mid": created_mid},
                    ).scalar_one()
                )
                after_rej_cent = conn.execute(
                    text("SELECT centroid_embedding IS NOT NULL FROM materials WHERE id = :mid"),
                    {"mid": created_mid},
                ).scalar_one()
                assert after_rej_cnt == 0, f"После reject остались строки applicability: {after_rej_cnt}"
                assert after_rej_cent is False, "После reject centroid_embedding должен быть NULL"
            print(f"  e2e_lifecycle OK (core_sid={core_sid}, target_inst={target_inst}, narrow_sid={narrow_sid})")
    finally:
        with eng.begin() as conn:
            if created_report_id is not None:
                conn.execute(
                    text("DELETE FROM user_reports WHERE id = :rid"),
                    {"rid": created_report_id},
                )
            if created_mid is not None:
                conn.execute(
                    text("DELETE FROM material_applicability WHERE material_id = :mid"),
                    {"mid": created_mid},
                )
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :mid"),
                    {"mid": created_mid},
                )
                conn.execute(
                    text("DELETE FROM materials WHERE id = :mid"),
                    {"mid": created_mid},
                )
            for st_sid, st_tid in added_st_pairs:
                conn.execute(
                    text(
                        "DELETE FROM subject_teachers WHERE subject_id = :sid AND teacher_id = :tid"
                    ),
                    {"sid": st_sid, "tid": st_tid},
                )
        eng.dispose()


def test_live_worker_index_and_quarantine() -> None:
    """Живая проверка worker._index_text -> centroid + applicability и _quarantine_pii -> clear."""
    eng = _live_db_engine()
    if eng is None:
        print("SKIP live_worker_index_and_quarantine")
        return
    try:
        import celery  # noqa: F401
    except ImportError:
        eng.dispose()
        print("SKIP live_worker_index_and_quarantine (no celery)")
        return

    from sqlalchemy import text
    from app import worker

    marker = f"A2-WRK-{uuid.uuid4().hex[:10]}"
    created_mid: int | None = None
    orig_embed = worker.get_embeddings
    orig_split = worker.extractors.split_text
    orig_bump = worker.bump_ai_cache_epoch_sync
    try:
        with eng.connect() as conn:
            core_row = conn.execute(
                text(
                    """
                    SELECT sps.subject_id, sp.institute_id AS target_inst,
                           sps.annotation_embedding::text AS emb_txt
                    FROM study_program_subjects sps
                    JOIN study_programs sp ON sp.id = sps.program_id
                    JOIN subjects s ON s.id = sps.subject_id
                    WHERE s.scope_kind = 'university_core'
                      AND s.id <> 24
                      AND sp.institute_id IN (13, 3, 11)
                      AND sps.annotation_embedding IS NOT NULL
                    ORDER BY CASE sp.institute_id WHEN 13 THEN 0 WHEN 3 THEN 1 ELSE 2 END,
                             sps.subject_id ASC
                    LIMIT 1
                    """
                )
            ).mappings().first()
            assert core_row is not None
            core_sid = int(core_row["subject_id"])
            target_inst = int(core_row["target_inst"])
            base_vec = parse_pg_vector(str(core_row["emb_txt"]))
            assert base_vec is not None
            origin_inst = 8 if target_inst != 8 else 1

        with eng.begin() as conn:
            created_mid = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, tags,
                            score, views, downloads,
                            institute_id, subject_id, origin_institute_id,
                            status, moderation_status, type, uploader_kind,
                            chunk_count, created_at, updated_at
                        )
                        VALUES (
                            :title, 'Тест worker A.2', 'Математический анализ', '', '', '{}',
                            0, 0, 0,
                            :oi, :sid, :oi,
                            'processing', 'approved', 'lecture', 'scraper',
                            0, now(), now()
                        )
                        RETURNING id
                        """
                    ),
                    {"title": marker, "oi": origin_inst, "sid": core_sid},
                ).scalar_one()
            )

        vec_list = list(base_vec)
        worker.get_embeddings = lambda batch: [vec_list for _ in batch]
        worker.extractors.split_text = lambda _t: [
            f"{marker} фрагмент один с достаточным учебным текстом.",
            f"{marker} фрагмент два с достаточным учебным текстом.",
        ]
        worker.bump_ai_cache_epoch_sync = lambda: 1

        worker._index_text(
            created_mid,
            f"tests/{marker}.txt",
            f"{marker} учебный конспект по курсу.",
            skip_metadata_llm=True,
            skip_naming_llm=True,
        )

        with eng.connect() as conn:
            has_cent = bool(
                conn.execute(
                    text("SELECT centroid_embedding IS NOT NULL FROM materials WHERE id = :mid"),
                    {"mid": created_mid},
                ).scalar_one()
            )
            assert has_cent is True, "worker._index_text должен автоматически посчитать centroid_embedding"
            cross_hit = int(
                conn.execute(
                    text(
                        "SELECT count(*) FROM material_applicability "
                        "WHERE material_id = :mid AND scope_type = 'institute' "
                        "AND institute_id = :ti AND match_kind = 'cross_institute_similar'"
                    ),
                    {"mid": created_mid, "ti": target_inst},
                ).scalar_one()
            )
            assert cross_hit == 1, f"worker._index_text не создал cross_institute_similar для inst={target_inst}"

        # Карантин ПДн воркером -> очистка material_applicability и centroid_embedding.
        quarantined = worker._quarantine_pii(
            created_mid,
            "W0-01: тестовый карантин ПДн A.2",
            {"moderation_status": "approved", "uploader_kind": "scraper"},
        )
        assert quarantined is True
        with eng.connect() as conn:
            rem_app = int(
                conn.execute(
                    text("SELECT count(*) FROM material_applicability WHERE material_id = :mid"),
                    {"mid": created_mid},
                ).scalar_one()
            )
            rem_cent = bool(
                conn.execute(
                    text("SELECT centroid_embedding IS NOT NULL FROM materials WHERE id = :mid"),
                    {"mid": created_mid},
                ).scalar_one()
            )
            assert rem_app == 0, f"_quarantine_pii не очистил material_applicability: {rem_app}"
            assert rem_cent is False, "_quarantine_pii не очистил centroid_embedding"
        print(f"  worker_index_and_quarantine OK (mid={created_mid}, target_inst={target_inst})")
    finally:
        worker.get_embeddings = orig_embed
        worker.extractors.split_text = orig_split
        worker.bump_ai_cache_epoch_sync = orig_bump
        if created_mid is not None:
            with eng.begin() as conn:
                conn.execute(
                    text("DELETE FROM material_applicability WHERE material_id = :mid"),
                    {"mid": created_mid},
                )
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :mid"),
                    {"mid": created_mid},
                )
                conn.execute(
                    text("DELETE FROM materials WHERE id = :mid"),
                    {"mid": created_mid},
                )
        eng.dispose()


def test_live_multifile_vision_origin_missing_and_concurrency() -> None:
    """Многофайловый центроид, Vision teacher -> origin_dept/inst, dry-run==apply и 0 deadlock."""
    eng = _live_db_engine()
    if eng is None:
        print("SKIP live_multifile_vision_origin_missing_and_concurrency")
        return
    try:
        import celery  # noqa: F401
    except ImportError:
        eng.dispose()
        print("SKIP live_multifile_vision_origin_missing_and_concurrency (no celery)")
        return

    import threading
    import httpx
    from sqlalchemy import text
    from app import worker

    marker = f"A2-MF-{uuid.uuid4().hex[:8]}"
    base_url = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
    headers = _admin_headers()
    created_mid: int | None = None
    added_st_pair: tuple[int, int] | None = None
    orig_embed = worker.get_embeddings
    orig_split = worker.extractors.split_text
    orig_bump = worker.bump_ai_cache_epoch_sync
    orig_resolve_t = worker._resolve_vision_teacher

    try:
        with eng.connect() as conn:
            core_row = conn.execute(
                text(
                    """
                    SELECT sps.subject_id, sp.institute_id AS target_inst,
                           sps.annotation_embedding::text AS emb_txt
                    FROM study_program_subjects sps
                    JOIN study_programs sp ON sp.id = sps.program_id
                    JOIN subjects s ON s.id = sps.subject_id
                    WHERE s.scope_kind = 'university_core'
                      AND s.id <> 24
                      AND sp.institute_id IN (13, 3, 11)
                      AND sps.annotation_embedding IS NOT NULL
                    ORDER BY CASE sp.institute_id WHEN 13 THEN 0 WHEN 3 THEN 1 ELSE 2 END, sps.subject_id
                    LIMIT 1
                    """
                )
            ).mappings().first()
            assert core_row is not None
            core_sid = int(core_row["subject_id"])
            t_row = conn.execute(
                text(
                    """
                    SELECT t.id, t.full_name, t.department_id, d.institute_id
                    FROM teachers t
                    JOIN departments d ON d.id = t.department_id
                    WHERE d.institute_id IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM subject_teachers st
                          WHERE st.subject_id = :sid AND st.teacher_id = t.id
                      )
                    ORDER BY t.id LIMIT 1
                    """
                ),
                {"sid": core_sid},
            ).mappings().first()
            assert t_row is not None
            tid = int(t_row["id"])
            t_name = str(t_row["full_name"])
            t_dept = int(t_row["department_id"])
            t_inst = int(t_row["institute_id"])

        with eng.begin() as conn:
            created_mid = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, tags,
                            score, views, downloads, institute_id, subject_id,
                            origin_institute_id, origin_department_id, origin_teacher_id,
                            status, moderation_status, type, uploader_kind,
                            chunk_count, created_at, updated_at
                        )
                        VALUES (
                            :t, 'Многофайловый тест A.2', 'Матанализ', '', '', '{}',
                            0, 0, 0, NULL, :sid,
                            NULL, NULL, NULL,
                            'processing', 'approved', 'lecture', 'scraper',
                            0, now(), now()
                        ) RETURNING id
                        """
                    ),
                    {"t": marker, "sid": core_sid},
                ).scalar_one()
            )
            f1 = int(
                conn.execute(
                    text(
                        "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type) "
                        "VALUES (:mid, 'p1.txt', :k, 10, 'text/plain') RETURNING id"
                    ),
                    {"mid": created_mid, "k": f"tests/{marker}_1.txt"},
                ).scalar_one()
            )
            f2 = int(
                conn.execute(
                    text(
                        "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type) "
                        "VALUES (:mid, 'p2.txt', :k, 10, 'text/plain') RETURNING id"
                    ),
                    {"mid": created_mid, "k": f"tests/{marker}_2.txt"},
                ).scalar_one()
            )

        v1 = list(_unit_vec(0))
        v2 = list(_unit_vec(1))
        worker.extractors.split_text = lambda text_in: [f"{marker} {text_in} достаточный учебный текст."]
        worker.bump_ai_cache_epoch_sync = lambda: 1
        worker._resolve_vision_teacher = lambda hint, anonymous=False: (t_name, tid)

        # Файл 1 (вектор e_0) + Vision teacher -> должен выставить origin_department_id и origin_institute_id!
        worker.get_embeddings = lambda batch: [v1 for _ in batch]
        worker._index_text(
            created_mid, f"tests/{marker}_1.txt", "файл один",
            skip_metadata_llm=True, skip_naming_llm=True,
            file_id=f1, file_count=2,
            vision_meta={
                "is_educational": True, "is_prohibited": False, "confidence": 0.95,
                "title": marker, "summary": "Конспект ч.1", "teacher_hint": t_name,
                "subject_id": core_sid, "subject_name": "Матанализ", "db_type": "lecture",
            },
        )
        added_st_pair = (core_sid, tid)

        # Файл 2 (вектор e_1) -> центроид обязан быть средним по ОБОИМ файлам: (1/sqrt(2), 1/sqrt(2))!
        worker.get_embeddings = lambda batch: [v2 for _ in batch]
        worker._index_text(
            created_mid, f"tests/{marker}_2.txt", "файл два",
            skip_metadata_llm=True, skip_naming_llm=True,
            file_id=f2, file_count=2,
        )

        with eng.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT origin_teacher_id, origin_department_id, origin_institute_id, "
                    "centroid_embedding::text AS cent_txt FROM materials WHERE id = :mid"
                ),
                {"mid": created_mid},
            ).mappings().first()
            assert int(row["origin_teacher_id"]) == tid, dict(row)
            assert int(row["origin_department_id"]) == t_dept, dict(row)
            assert int(row["origin_institute_id"]) == t_inst, dict(row)
            cent = parse_pg_vector(row["cent_txt"])
            assert cent is not None
            exp = 1.0 / math.sqrt(2.0)
            assert abs(cent[0] - exp) < 2e-3 and abs(cent[1] - exp) < 2e-3, (cent[0], cent[1])

        # Проверка точного 1:1 совпадения dry-run и apply в refresh_missing_applicability_sync.
        with eng.begin() as conn:
            conn.execute(
                text("UPDATE materials SET centroid_embedding = NULL WHERE id = :mid"),
                {"mid": created_mid},
            )
            conn.execute(
                text(
                    "DELETE FROM material_applicability WHERE material_id = :mid "
                    "AND match_kind IN ('cross_institute_similar', 'general_mai')"
                ),
                {"mid": created_mid},
            )
        dry = app_svc.refresh_missing_applicability_sync(eng, apply=False, limit=100)
        app_res = app_svc.refresh_missing_applicability_sync(eng, apply=True, limit=100)
        assert dry.candidates_found == app_res.candidates_found >= 1
        assert dry.centroids_updated == app_res.centroids_updated
        assert dry.rows_written == app_res.rows_written
        assert dry.rows_deleted == app_res.rows_deleted

        # Конкурентность: параллельные refresh_material_applicability_sync + PATCH /materials/{mid} (0 deadlocks!).
        conc_errors: list[str] = []

        def _worker_refresh() -> None:
            try:
                for _ in range(5):
                    with eng.begin() as c:
                        app_svc.refresh_material_applicability_sync(c, created_mid)
            except Exception as exc:  # noqa: BLE001
                conc_errors.append(f"worker: {type(exc).__name__}: {exc}")

        def _api_patch() -> None:
            try:
                with httpx.Client(base_url=base_url, timeout=15.0) as cl:
                    for idx in range(5):
                        r = cl.patch(
                            f"/materials/{created_mid}",
                            json={"origin_group_code": f"М8О-10{idx}Б"},
                            headers=headers,
                        )
                        if r.status_code != 200:
                            conc_errors.append(f"patch: HTTP {r.status_code} {r.text[:120]}")
            except Exception as exc:  # noqa: BLE001
                conc_errors.append(f"patch_exc: {type(exc).__name__}: {exc}")

        th1 = threading.Thread(target=_worker_refresh)
        th2 = threading.Thread(target=_api_patch)
        th1.start()
        th2.start()
        th1.join(timeout=30)
        th2.join(timeout=30)
        assert not conc_errors, f"Ошибки/deadlock при параллельном обновлении: {conc_errors}"
        print(f"  multifile_vision_missing_concurrency OK (mid={created_mid}, dept={t_dept}, inst={t_inst})")
    finally:
        worker.get_embeddings = orig_embed
        worker.extractors.split_text = orig_split
        worker.bump_ai_cache_epoch_sync = orig_bump
        worker._resolve_vision_teacher = orig_resolve_t
        with eng.begin() as conn:
            if created_mid is not None:
                conn.execute(text("DELETE FROM material_applicability WHERE material_id = :mid"), {"mid": created_mid})
                conn.execute(text("DELETE FROM document_chunks WHERE material_id = :mid"), {"mid": created_mid})
                conn.execute(text("DELETE FROM material_files WHERE material_id = :mid"), {"mid": created_mid})
                conn.execute(text("DELETE FROM materials WHERE id = :mid"), {"mid": created_mid})
            if added_st_pair is not None:
                conn.execute(
                    text("DELETE FROM subject_teachers WHERE subject_id = :sid AND teacher_id = :tid"),
                    {"sid": added_st_pair[0], "tid": added_st_pair[1]},
                )
        eng.dispose()


def main() -> int:
    checks = [
        ("no_ml_or_numpy_imports", test_no_ml_or_numpy_imports),
        ("centroid_averaging_l2_and_empty_inputs", test_centroid_averaging_l2_and_empty_inputs),
        ("w2_05_barriers_and_levels", test_w2_05_barriers_and_levels),
        ("diff_idempotency_and_manual_admin_preservation", test_diff_idempotency_and_manual_admin_preservation),
        ("backfill_uses_single_source_of_truth", test_backfill_uses_single_source_of_truth),
        ("live_parity_20_existing_materials", test_live_parity_20_existing_materials),
        ("live_e2e_synthetic_lifecycle", test_live_e2e_synthetic_lifecycle),
        ("live_worker_index_and_quarantine", test_live_worker_index_and_quarantine),
        ("live_multifile_vision_origin_missing_and_concurrency", test_live_multifile_vision_origin_missing_and_concurrency),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"A.2 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
