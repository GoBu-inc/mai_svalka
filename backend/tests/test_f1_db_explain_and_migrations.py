"""Тесты Фазы F.1: EXPLAIN HNSW/сортировок, паритет ORM и живой PG после M1, сиды (STR-003..006, M1, CORE-006, CORE-218..225).

Автономный сьют (работает через `python -m tests.test_f1_db_explain_and_migrations` и `pytest`).
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

from sqlalchemy import CheckConstraint, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import models, models_knowledge, models_ops, models_sources, models_subjects  # noqa: E402, F401
from app.db import Base, SessionLocal  # noqa: E402
from app.seeds import backfill_material_links, backfill_w2_05_applicability  # noqa: E402
from app.services.chunk_filters import SearchFilters, build_chunk_search_sql  # noqa: E402


def test_seeds_fixes_unit() -> None:
    # CORE-218: _normalize_group_code меняет '0' -> 'О' только в префиксе (М80- -> М8О-), не в цифрах группы/года.
    norm_fn = backfill_w2_05_applicability._normalize_group_code
    assert norm_fn("м80-101б-24") == "М8О-101Б-24"
    assert norm_fn("М8О-302Б-22") == "М8О-302Б-22"

    # CORE-222: границы чисел в INSTITUTE_BY_NUMBER_SQL (чтобы №101 не матчил 1 или 10).
    pat = re.search(r"from '([^']+)'", backfill_material_links.INSTITUTE_BY_NUMBER_SQL)
    assert pat is not None and r"(?<!\d)" in pat.group(1) and r"(?!\d)" in pat.group(1)


def test_orm_metadata_models_constraints() -> None:
    # Проверяем наличие всех таблиц, CheckConstraint и отсутствие удалённых индексов в Base.metadata.
    all_tables = set(Base.metadata.tables.keys())
    for required in (
        "materials",
        "votes",
        "anon_favorites",
        "outbox_events",
        "takedown_hashes",
        "knowledge_articles",
        "unmapped_subject_candidates",
        "tg_media_retries",
    ):
        assert required in all_tables, f"Отсутствует таблица {required} в Base.metadata"

    all_index_names = {idx.name for tbl in Base.metadata.tables.values() for idx in tbl.indexes}
    for dropped in ("ix_sps_embed_hnsw", "ix_articles_tsv", "ix_mat_app_prog_score", "ix_queue_status", "ix_materials_discipline"):
        assert dropped not in all_index_names, f"Удалённый индекс {dropped} всё ещё в ORM"
    for added in ("ix_materials_approved_score_id", "ix_materials_approved_downloads_id", "ix_mat_app_material_program"):
        assert added in all_index_names, f"Новый индекс {added} отсутствует в ORM"

    votes_cks = {c.name for c in Base.metadata.tables["votes"].constraints if isinstance(c, CheckConstraint)}
    fav_cks = {c.name for c in Base.metadata.tables["anon_favorites"].constraints if isinstance(c, CheckConstraint)}
    assert "ck_votes_value_sign" in votes_cks
    assert "ck_anon_favorites_entity_type" in fav_cks


def test_live_m1_schema_parity_and_explain() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_m1_schema_parity_and_explain: SKIP_LIVE_DB=1")
        return

    async def _run() -> None:
        async with SessionLocal() as db:
            # 1) Проверка M1: 5 удалённых отсутствуют, 3 новых на месте, оба CHECK активны и validated.
            idx_rows = (await db.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            ))).scalars().all()
            live_indexes = set(idx_rows)
            for dropped in ("ix_sps_embed_hnsw", "ix_articles_tsv", "ix_mat_app_prog_score", "ix_queue_status", "ix_materials_discipline"):
                assert dropped not in live_indexes, f"Индекс {dropped} не удалён миграцией M1"
            for added in ("ix_materials_approved_score_id", "ix_materials_approved_downloads_id", "ix_mat_app_material_program"):
                assert added in live_indexes, f"Индекс {added} не создан миграцией M1"

            ck_rows = (await db.execute(text(
                "SELECT conname, convalidated FROM pg_constraint "
                "WHERE conname IN ('ck_votes_value_sign', 'ck_anon_favorites_entity_type')"
            ))).all()
            ck_map = {name: bool(val) for name, val in ck_rows}
            assert ck_map == {"ck_votes_value_sign": True, "ck_anon_favorites_entity_type": True}, ck_map

            # Паритет таблиц ORM и PG (без alembic_version).
            pg_tables = set((await db.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ))).scalars().all()) - {"alembic_version"}
            orm_tables = set(Base.metadata.tables.keys())
            assert orm_tables == pg_tables, f"Diff ORM vs PG: only_orm={orm_tables - pg_tables}, only_pg={pg_tables - orm_tables}"

            # 2) ANALYZE статистика document_chunks и teacher_reviews обновлена.
            stat_rows = (await db.execute(text(
                "SELECT relname, n_live_tup, last_analyze FROM pg_stat_user_tables "
                "WHERE relname IN ('document_chunks', 'teacher_reviews')"
            ))).mappings().all()
            for row in stat_rows:
                assert row["last_analyze"] is not None, f"last_analyze=NULL для {row['relname']}"
                assert int(row["n_live_tup"] or 0) > 100, f"n_live_tup занижен для {row['relname']}: {row['n_live_tup']}"

            # 3) EXPLAIN (ANALYZE): chunk_filters (inst=8) использует ix_chunks_embedding_hv.
            vec_str = (await db.execute(text(
                "SELECT c.embedding::text FROM document_chunks c "
                "JOIN materials m ON m.id = c.material_id "
                "WHERE m.moderation_status = 'approved' AND m.origin_institute_id = 8 AND c.embedding IS NOT NULL LIMIT 1"
            ))).scalar_one()

            narrow_row = (await db.execute(text(
                "SELECT origin_institute_id, subject_id, type FROM materials "
                "WHERE moderation_status = 'approved' AND origin_institute_id IS NOT NULL AND subject_id IS NOT NULL LIMIT 1"
            ))).first()
            scopes: list[tuple[str, SearchFilters]] = [
                ("inst=8", SearchFilters(institute_id=8)),
                ("no_scope", SearchFilters()),
            ]
            if narrow_row:
                scopes.append(("narrow", SearchFilters(institute_id=int(narrow_row[0]), subject_id=int(narrow_row[1]), material_type=str(narrow_row[2]))))

            for label, flt in scopes:
                sql_txt, params = build_chunk_search_sql(flt, candidate_limit=24)
                await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
                await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
                await db.execute(text("SET LOCAL hnsw.max_scan_tuples = 20000"))
                plan = "\n".join(
                    r[0]
                    for r in (
                        await db.execute(
                            text("EXPLAIN (ANALYZE, BUFFERS) " + sql_txt),
                            {**params, "vec": vec_str, "fts_q": "математический анализ"},
                        )
                    ).all()
                )
                await db.rollback()
                if label == "narrow":
                    assert "Seq Scan on document_chunks" not in plan, f"narrow: не ожидался Seq Scan:\n{plan}"
                    assert (
                        "ix_chunks_embedding_hv" in plan or "ix_chunks_material_with_embed" in plan
                    ), f"narrow: нет индексного скана document_chunks:\n{plan}"
                else:
                    assert "ix_chunks_embedding_hv" in plan, f"{label}: нет ix_chunks_embedding_hv в плане:\n{plan}"

            # 4) EXPLAIN (ANALYZE): global sort=score и sort=downloads используют новые индексы (без Seq Scan).
            for idx_name, order_by in (
                ("ix_materials_approved_score_id", "ORDER BY score DESC, id DESC LIMIT 20"),
                ("ix_materials_approved_downloads_id", "ORDER BY downloads DESC, id DESC LIMIT 20"),
            ):
                q = f"EXPLAIN (ANALYZE, BUFFERS) SELECT id, title FROM materials WHERE moderation_status = 'approved' {order_by}"
                plan = "\n".join(r[0] for r in (await db.execute(text(q))).all())
                await db.rollback()
                assert idx_name in plan and "Seq Scan on materials" not in plan, f"Ожидался {idx_name}:\n{plan}"

    asyncio.run(_run())


CHECKS = [
    ("seeds_fixes_unit", test_seeds_fixes_unit),
    ("orm_metadata_models_constraints", test_orm_metadata_models_constraints),
    ("live_m1_schema_parity_and_explain", test_live_m1_schema_parity_and_explain),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
