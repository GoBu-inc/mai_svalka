"""Возобновляемый CLI-бэкфилл W3-01: дозаполнение NULL-эмбеддингов `document_chunks`
на локальной модели `USER-bge-m3` (**0** токенов DeepSeek).

Правила безопасности:
- Сессия БД закрывается ДО вызова PyTorch (`ml_embed.get_embeddings`).
- Запись — короткими транзакциями (`statement_timeout=60000`) батчами по `fetch_size`.
- Атомарный чекпоинт (tmp + `os.replace`) и `gc.collect()` на каждом батче.
- После завершения опционально пересчитывает `materials.centroid_embedding`
  для затронутых материалов без повторного прогона PyTorch.

Использование:
    python -m app.seeds.backfill_w3_01_null_embeddings --dry-run
    python -m app.seeds.backfill_w3_01_null_embeddings --apply --limit 100
    python -m app.seeds.backfill_w3_01_null_embeddings --apply
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import create_engine, text

from app.config import settings

_DEFAULT_CHECKPOINT = Path("/app/.state/w3_01_embed_checkpoint.json")


def _sync_engine():
    return create_engine(
        settings.database_url.replace("+asyncpg", "+psycopg2"),
        pool_pre_ping=True,
        future=True,
    )


def _save_checkpoint(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _l2_norm(vec: np.ndarray) -> np.ndarray | None:
    n = float(np.linalg.norm(vec))
    if not math.isfinite(n) or n <= 1e-12:
        return None
    return (vec / n).astype(np.float32)


def _vec_literal(vec: np.ndarray) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec.tolist()) + "]"


def _parse_pg_vec(raw: Any) -> np.ndarray | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s.startswith("[") or not s.endswith("]"):
        return None
    return np.fromstring(s[1:-1], sep=",", dtype=np.float32)


def _recompute_centroids(engine, material_ids: set[int]) -> int:
    if not material_ids:
        return 0
    mids = sorted(int(m) for m in material_ids)
    updates: list[dict[str, Any]] = []
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT material_id, embedding::text FROM document_chunks "
                "WHERE material_id = ANY(:mids) AND embedding IS NOT NULL"
            ),
            {"mids": mids},
        ).all()
    acc: dict[int, np.ndarray] = {}
    cnt: Counter[int] = Counter()
    for mid, raw_v in rows:
        v = _parse_pg_vec(raw_v)
        if v is None or v.shape[0] != 1024:
            continue
        nv = _l2_norm(v)
        if nv is None:
            continue
        imid = int(mid)
        if imid in acc:
            acc[imid] += nv
        else:
            acc[imid] = nv.copy()
        cnt[imid] += 1
    for imid, vec_sum in acc.items():
        avg_v = _l2_norm(vec_sum / max(1, cnt[imid]))
        if avg_v is not None:
            updates.append({"id": imid, "emb": _vec_literal(avg_v)})
    if updates:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60000'"))
            conn.execute(
                text(
                    "UPDATE materials SET centroid_embedding = CAST(:emb AS halfvec(1024)) "
                    "WHERE id = :id"
                ),
                updates,
            )
    return len(updates)


def main() -> int:
    parser = argparse.ArgumentParser(description="W3-01: бэкфилл NULL-эмбеддингов document_chunks")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--fetch-size", type=int, default=256)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--min-id", type=int, default=None)
    parser.add_argument("--max-id", type=int, default=None)
    parser.add_argument("--no-centroids", action="store_true")
    parser.add_argument("--include-pending", action="store_true")
    parser.add_argument("--checkpoint", type=str, default=str(_DEFAULT_CHECKPOINT))
    args = parser.parse_args()

    statuses = ("approved", "pending") if args.include_pending else ("approved",)
    id_filter_sql = ""
    id_filter_params: dict[str, Any] = {}
    if args.min_id is not None:
        id_filter_sql += " AND dc.id >= :min_id"
        id_filter_params["min_id"] = int(args.min_id)
    if args.max_id is not None:
        id_filter_sql += " AND dc.id <= :max_id"
        id_filter_params["max_id"] = int(args.max_id)
    engine = _sync_engine()
    cp_path = Path(args.checkpoint)

    with engine.connect() as conn:
        total_null = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM document_chunks dc "
                    "JOIN materials m ON m.id = dc.material_id "
                    f"WHERE m.moderation_status = ANY(:sts) AND dc.embedding IS NULL{id_filter_sql}"
                ),
                {"sts": list(statuses), **id_filter_params},
            ).scalar_one()
        )
        mats_null = [
            int(x)
            for x in conn.execute(
                text(
                    "SELECT DISTINCT dc.material_id FROM document_chunks dc "
                    "JOIN materials m ON m.id = dc.material_id "
                    f"WHERE m.moderation_status = ANY(:sts) AND dc.embedding IS NULL{id_filter_sql} "
                    "ORDER BY dc.material_id"
                ),
                {"sts": list(statuses), **id_filter_params},
            ).scalars().all()
        ]

    if not args.apply:
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "statuses": list(statuses),
                    "total_null": total_null,
                    "materials_count": len(mats_null),
                    "material_ids": mats_null,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if total_null == 0:
        print(json.dumps({"mode": "apply", "total_null": 0, "done": 0}, ensure_ascii=False))
        return 0

    from app.ml_embed import get_embeddings

    target = min(total_null, args.limit) if args.limit and args.limit > 0 else total_null
    done = 0
    touched_materials: set[int] = set()
    started = time.monotonic()

    print(
        f"[w3_01_embed] start total_null={total_null} target={target} "
        f"fetch_size={args.fetch_size} batch_size={args.batch_size}",
        flush=True,
    )

    while done < target:
        remaining = target - done
        take = min(args.fetch_size, remaining)
        # 1. Короткий SELECT (сессия закрывается ДО PyTorch!).
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT dc.id, dc.material_id, dc.content "
                    "FROM document_chunks dc "
                    "JOIN materials m ON m.id = dc.material_id "
                    f"WHERE m.moderation_status = ANY(:sts) AND dc.embedding IS NULL{id_filter_sql} "
                    "ORDER BY dc.id "
                    "LIMIT :lim"
                ),
                {"sts": list(statuses), "lim": take, **id_filter_params},
            ).all()
        if not rows:
            break

        ids = [int(r[0]) for r in rows]
        mids = [int(r[1]) for r in rows]
        texts = [str(r[2] or "") for r in rows]

        # 2. Инференс вне транзакции БД.
        vectors = get_embeddings(texts, batch_size=args.batch_size)
        upd_payload = []
        for cid, mid, vec in zip(ids, mids, vectors):
            arr = np.asarray(vec, dtype=np.float32)
            upd_payload.append({"id": cid, "vec": _vec_literal(arr)})
            touched_materials.add(mid)
        del vectors, texts

        # 3. Короткая транзакция UPDATE.
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60000'"))
            conn.execute(
                text(
                    "UPDATE document_chunks SET embedding = CAST(:vec AS vector) "
                    "WHERE id = :id"
                ),
                upd_payload,
            )
        del upd_payload

        done += len(ids)
        elapsed = max(0.1, time.monotonic() - started)
        rate = done / elapsed
        eta_sec = (target - done) / rate if rate > 0 else 0.0
        _save_checkpoint(
            cp_path,
            {
                "done": done,
                "target": target,
                "total_null_initial": total_null,
                "rate_chunks_per_sec": round(rate, 2),
                "last_chunk_id": ids[-1],
                "touched_materials": sorted(touched_materials),
                "updated_at": time.time(),
            },
        )
        print(
            f"[w3_01_embed] {done}/{target} ({100.0*done/target:.1f}%) "
            f"rate={rate:.2f} chunks/s ETA={eta_sec/60:.1f} min",
            flush=True,
        )
        gc.collect()

    centroids_updated = 0
    if done > 0 and args.limit == 0 and not args.no_centroids:
        centroids_updated = _recompute_centroids(engine, touched_materials)

    elapsed = max(0.1, time.monotonic() - started)
    print(
        json.dumps(
            {
                "mode": "apply",
                "done": done,
                "total_null_initial": total_null,
                "elapsed_sec": round(elapsed, 2),
                "rate_chunks_per_sec": round(done / elapsed, 2),
                "touched_materials": len(touched_materials),
                "centroids_updated": centroids_updated,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
