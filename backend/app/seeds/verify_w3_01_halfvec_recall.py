"""Гейт W3-01 (B-4.3): проверка `recall@20` нового индекса `ix_chunks_embedding_hv`
(`halfvec(1024)`, `hnsw.ef_search = 100`) против точного `float32` brute-force (`Seq Scan`).

Если старый индекс `ix_chunks_embedding` ещё существует, его `recall@20` относительно
точного `float32` brute-force также выводится для сравнения.

Использование:
    python -m app.seeds.verify_w3_01_halfvec_recall
"""
from __future__ import annotations

import json
import sys

from sqlalchemy import create_engine, text

from app.config import settings


def main() -> int:
    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    hv_recalls: list[float] = []
    f32_recalls: list[float] = []
    hv_plan_uses_index = True
    has_legacy_f32 = False
    sizes: dict[str, object] = {}

    with eng.connect() as conn:
        # Стратифицированная выборка 25 реальных векторов по всему корпусу approved-материалов.
        all_probes = conn.execute(
            text(
                """
                SELECT DISTINCT ON (dc.material_id) dc.id, dc.material_id, dc.embedding::text AS vec
                FROM document_chunks dc
                JOIN materials m ON m.id = dc.material_id
                WHERE m.moderation_status = 'approved'
                  AND dc.embedding IS NOT NULL
                ORDER BY dc.material_id, md5(dc.id::text)
                """
            )
        ).all()
        step = max(1, len(all_probes) // 25)
        probes = all_probes[::step][:25]

        has_legacy_f32 = bool(
            conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_indexes "
                    "WHERE schemaname = 'public' AND indexname = 'ix_chunks_embedding')"
                )
            ).scalar_one()
        )
        hv_row = conn.execute(
            text(
                "SELECT pg_size_pretty(pg_relation_size('ix_chunks_embedding_hv')) AS hv_size, "
                "       pg_relation_size('ix_chunks_embedding_hv') AS hv_bytes"
            )
        ).mappings().one()
        sizes = dict(hv_row)
        if has_legacy_f32:
            f32_row = conn.execute(
                text(
                    "SELECT pg_size_pretty(pg_relation_size('ix_chunks_embedding')) AS f32_size, "
                    "       pg_relation_size('ix_chunks_embedding') AS f32_bytes"
                )
            ).mappings().one()
            sizes.update(dict(f32_row))

    # Соединение `conn` закрыто ДО цикла — не держим idle-in-transaction.
    for idx, (_cid, _mid, vec_txt) in enumerate(probes):
        # 1. Эталон (ground truth): точный float32 brute-force (Seq Scan).
        with eng.begin() as qconn:
            qconn.execute(text("SET LOCAL enable_indexscan = off"))
            qconn.execute(text("SET LOCAL enable_bitmapscan = off"))
            exact_set = set(
                qconn.execute(
                    text(
                        "SELECT id FROM document_chunks "
                        "WHERE embedding IS NOT NULL "
                        "ORDER BY embedding <=> CAST(:v AS vector) "
                        "LIMIT 20"
                    ),
                    {"v": vec_txt},
                ).scalars().all()
            )

        # 2. Новый partial HNSW halfvec(1024).
        with eng.begin() as qconn:
            qconn.execute(text("SET LOCAL hnsw.ef_search = 100"))
            if idx == 0:
                plan = "\n".join(
                    qconn.execute(
                        text(
                            "EXPLAIN SELECT id FROM document_chunks "
                            "WHERE embedding IS NOT NULL "
                            "ORDER BY (embedding::halfvec(1024)) <=> CAST(:v AS halfvec(1024)) "
                            "LIMIT 20"
                        ),
                        {"v": vec_txt},
                    ).scalars().all()
                )
                if "ix_chunks_embedding_hv" not in plan:
                    hv_plan_uses_index = False
                    print("WARNING: plan did not choose ix_chunks_embedding_hv:\n" + plan, file=sys.stderr)
            hv_set = set(
                qconn.execute(
                    text(
                        "SELECT id FROM document_chunks "
                        "WHERE embedding IS NOT NULL "
                        "ORDER BY (embedding::halfvec(1024)) <=> CAST(:v AS halfvec(1024)) "
                        "LIMIT 20"
                    ),
                    {"v": vec_txt},
                ).scalars().all()
            )
        denom = max(1, len(exact_set))
        hv_recalls.append(len(exact_set & hv_set) / denom)

        # 3. Старый float32 HNSW (для справки, если ещё не удалён).
        if has_legacy_f32:
            with eng.begin() as qconn:
                qconn.execute(text("SET LOCAL hnsw.ef_search = 100"))
                f32_set = set(
                    qconn.execute(
                        text(
                            "SELECT id FROM document_chunks "
                            "WHERE embedding IS NOT NULL "
                            "ORDER BY embedding <=> CAST(:v AS vector) "
                            "LIMIT 20"
                        ),
                        {"v": vec_txt},
                    ).scalars().all()
                )
            f32_recalls.append(len(exact_set & f32_set) / denom)

    mean_r = sum(hv_recalls) / max(1, len(hv_recalls))
    min_r = min(hv_recalls) if hv_recalls else 0.0
    out: dict[str, object] = {
        "probes": len(hv_recalls),
        "ground_truth": "exact_float32_seqscan",
        "mean_recall_at_20": round(mean_r, 4),
        "min_recall_at_20": round(min_r, 4),
        "legacy_f32_hnsw_mean_recall_at_20": round(sum(f32_recalls) / len(f32_recalls), 4) if f32_recalls else None,
        "legacy_f32_hnsw_min_recall_at_20": round(min(f32_recalls), 4) if f32_recalls else None,
        "hv_plan_uses_index": hv_plan_uses_index,
        "ix_chunks_embedding_size": sizes.get("f32_size"),
        "ix_chunks_embedding_hv_size": sizes.get("hv_size"),
        "size_ratio_hv_to_f32": (
            round(int(sizes["hv_bytes"]) / max(1, int(sizes["f32_bytes"])), 3)
            if has_legacy_f32
            else None
        ),
        "gate_passed": (mean_r >= 0.98) and hv_plan_uses_index,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
