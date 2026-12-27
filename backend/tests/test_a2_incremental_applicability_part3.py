"""Тесты Трека A.2 (часть 3/3): живой worker_index, многофайловость, Vision и конкурентность."""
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
from app.services.applicability_core import EMBEDDING_DIM, parse_pg_vector  # noqa: E402


def _unit_vec(index: int, dim: int = EMBEDDING_DIM) -> tuple[float, ...]:
    arr = [0.0] * dim
    arr[index] = 1.0
    return tuple(arr)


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
        ("live_worker_index_and_quarantine", test_live_worker_index_and_quarantine),
        ("live_multifile_vision_origin_missing_and_concurrency", test_live_multifile_vision_origin_missing_and_concurrency),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"A.2 part3 passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
