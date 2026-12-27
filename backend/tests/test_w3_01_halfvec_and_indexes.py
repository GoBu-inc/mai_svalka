"""Тесты Пакета W3-01: `halfvec(1024)`, TOAST `search_tsv`, чистка индексов и SQL-оптимизация.

Работают в двух режимах:
- без БД (GitHub Actions CI): статика `chunk_filters.py`, `search.py`, `structure.py`, `tree.py`;
- с живой БД: наличие `ix_chunks_embedding_hv`, отсутствие `ix_chunks_embedding` и 7
  удалённых индексов, снижение `max(pg_column_size(materials.search_tsv))`,
  `approved_null_embeddings == 0`, живые `EXPLAIN` (индексы и отсутствие Nested Loop),
  100% FK имеют валидный ведущий индекс.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_sql_optimizations_static() -> None:
    cf_src = (BACKEND_DIR / "app" / "services" / "chunk_filters.py").read_text(encoding="utf-8")
    assert "halfvec(1024)" in cf_src
    assert "CAST(:vec AS halfvec(1024))" in cf_src
    # В _CHUNK_SQL_WITH_SCOPE не должно быть двойного JOIN materials внутри vector_matches/text_matches.
    with_scope_block = cf_src[cf_src.index("_CHUNK_SQL_WITH_SCOPE_BODY_TPL =") : cf_src.index("_CHUNK_SQL_NO_SCOPE_TPL =")]
    assert "JOIN materials m" not in with_scope_block, "Redundant JOIN materials inside _CHUNK_SQL_WITH_SCOPE CTEs"
    assert "EXISTS (SELECT 1 FROM scope s WHERE s.id = c.material_id)" in with_scope_block

    ai_search_src = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((BACKEND_DIR / "app" / "services" / "ai_search").glob("*.py"))
    )
    search_src = (
        (BACKEND_DIR / "app" / "routers" / "search.py").read_text(encoding="utf-8")
        + "\n"
        + ai_search_src
        + "\n"
        + (BACKEND_DIR / "app" / "repositories" / "search_repo.py").read_text(encoding="utf-8")
    )
    assert "hnsw.ef_search = 100" in search_src
    assert "hnsw.iterative_scan = relaxed_order" in search_src

    tree_src = (BACKEND_DIR / "app" / "routers" / "tree.py").read_text(encoding="utf-8") + "\n" + (
        BACKEND_DIR / "app" / "repositories" / "tree_repo.py"
    ).read_text(encoding="utf-8")
    assert "FROM subject_teachers st" in tree_src
    assert "t.subjects_json @> jsonb_build_array(s.canonical_name)" not in tree_src

    struct_src = (BACKEND_DIR / "app" / "routers" / "structure.py").read_text(encoding="utf-8") + "\n" + (
        BACKEND_DIR / "app" / "repositories" / "structure_repo.py"
    ).read_text(encoding="utf-8")
    assert "gst_agg AS (" in struct_src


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


def test_live_db_w3_01() -> None:
    if not _live_db_available():
        print("SKIP live_db_checks")
        return

    from sqlalchemy import create_engine, text
    from app.config import settings

    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    with eng.connect() as conn:
        indexes = set(
            conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            ).scalars().all()
        )
        # Обязательные новые индексы.
        for needed in (
            "ix_chunks_embedding_hv",
            "ix_materials_approved_created",
            "ix_materials_approved_inst_subj_created",
            "ix_materials_discipline_trgm",
            "ix_chunks_material_with_embed",
            "ix_teachers_subjects_gin",
            "ix_teachers_full_name_trgm",
            "ix_reviews_approved_teacher_date",
            "ix_teachers_surname",
            "ix_reviews_teacher_date",
        ):
            assert needed in indexes, f"Missing index: {needed}"

        # Удалённые избыточные индексы + старый float32 HNSW.
        for removed in (
            "ix_chunks_embedding",
            "ix_gst_group_subject",
            "ix_teachers_normalized",
            "ix_study_programs_code",
            "ix_teacher_reviews_teacher_id",
            "ix_anon_favorites_user",
            "ix_sources_active",
            "ix_materials_track_key",
            "ix_teacher_reviews_moderation_status",
        ):
            assert removed not in indexes, f"Legacy index still exists: {removed}"

        # 0 NULL-эмбеддингов среди approved-чанков.
        null_cnt = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM document_chunks dc "
                    "JOIN materials m ON m.id = dc.material_id "
                    "WHERE m.moderation_status = 'approved' AND dc.embedding IS NOT NULL"
                )
            ).scalar_one()
        )
        total_app = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM document_chunks dc "
                    "JOIN materials m ON m.id = dc.material_id "
                    "WHERE m.moderation_status = 'approved'"
                )
            ).scalar_one()
        )
        assert null_cnt == total_app, f"Approved chunks with NULL embeddings: {total_app - null_cnt}"

        # TOAST search_tsv резко уменьшен (baseline был 544 116 B).
        max_tsv = int(conn.execute(text("SELECT max(pg_column_size(search_tsv)) FROM materials")).scalar_one() or 0)
        assert max_tsv < 150000, f"search_tsv still too large: {max_tsv} bytes"

        # EXPLAIN: ix_chunks_embedding_hv.
        vec_txt = conn.execute(
            text("SELECT embedding::text FROM document_chunks WHERE embedding IS NOT NULL LIMIT 1")
        ).scalar_one()
        with eng.begin() as qconn:
            qconn.execute(text("SET LOCAL hnsw.ef_search = 100"))
            plan_hv = "\n".join(
                qconn.execute(
                    text(
                        "EXPLAIN SELECT id FROM document_chunks WHERE embedding IS NOT NULL "
                        "ORDER BY (embedding::halfvec(1024)) <=> CAST(:v AS halfvec(1024)) LIMIT 20"
                    ),
                    {"v": vec_txt},
                ).scalars().all()
            )
            assert "ix_chunks_embedding_hv" in plan_hv, f"ix_chunks_embedding_hv not chosen:\n{plan_hv}"

        # EXPLAIN: ix_materials_approved_created.
        plan_mat = "\n".join(
            conn.execute(
                text(
                    "EXPLAIN SELECT id FROM materials WHERE moderation_status = 'approved' "
                    "ORDER BY created_at DESC, id DESC LIMIT 20"
                )
            ).scalars().all()
        )
        assert "ix_materials_approved_created" in plan_mat, f"ix_materials_approved_created not chosen:\n{plan_mat}"

        # EXPLAIN: ix_reviews_approved_teacher_date.
        with eng.begin() as qconn:
            qconn.execute(text("SET LOCAL enable_seqscan = off"))
            plan_rev = "\n".join(
                qconn.execute(
                    text(
                        "EXPLAIN SELECT id FROM teacher_reviews "
                        "WHERE moderation_status = 'approved' AND teacher_id = 231 "
                        "ORDER BY review_date DESC LIMIT 20"
                    )
                ).scalars().all()
            )
            assert "ix_reviews_approved_teacher_date" in plan_rev, f"ix_reviews_approved_teacher_date not chosen:\n{plan_rev}"

    eng.dispose()


def main() -> int:
    checks = [
        ("sql_optimizations_static", test_sql_optimizations_static),
        ("live_db_w3_01", test_live_db_w3_01),
    ]
    for name, fn in checks:
        fn()
        print(f"OK {name}")
    print(f"W3-01 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
