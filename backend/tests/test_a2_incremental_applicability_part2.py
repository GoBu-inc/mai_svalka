"""Тесты Трека A.2 (часть 2/3): живой E2E-жизненный цикл применимости."""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import applicability_service as app_svc  # noqa: E402
from app.services.applicability_core import (  # noqa: E402
    format_pg_vector,
    l2_normalize,
    parse_pg_vector,
)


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
            res_pending = app_svc.refresh_material_applicability_sync(conn, created_mid)
            assert res_pending.has_centroid is True
            assert res_pending.rows_written == 0
            assert res_pending.kinds_counts == {}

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

            r_list = cl.get(
                "/materials",
                params={"institute_id": target_inst, "q": marker, "scope_mode": "applicable"},
            )
            assert r_list.status_code == 200
            found_ids = [int(x["id"]) for x in r_list.json().get("items", [])]
            assert created_mid in found_ids, (
                f"Материал {created_mid} не виден в GET /materials?institute_id={target_inst}: {found_ids}"
            )

            with eng.begin() as conn:
                res_idem = app_svc.refresh_material_applicability_sync(conn, created_mid)
                assert res_idem.centroid_updated is False, res_idem
                assert res_idem.rows_written == 0, res_idem
                assert res_idem.rows_deleted == 0, res_idem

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


def main() -> int:
    checks = [
        ("live_e2e_synthetic_lifecycle", test_live_e2e_synthetic_lifecycle),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"A.2 part2 passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
