"""Этап `reembed-sample` и откат изменений W2-03 из JSONL-бэкапа."""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ...services.ai_cache import bump_ai_cache_epoch_sync
from .helpers import _load_checkpoint


def stage_reembed_sample(
    engine: Engine,
    *,
    apply: bool,
    checkpoint_path: Path,
    limit: int = 100,
) -> dict[str, Any]:
    """Контрольный пересчёт `--limit N` эмбеддингов локальным `USER-bge-m3`."""
    stats: dict[str, Any] = {"selected": 0, "reembedded": 0, "seconds": 0.0, "chunks_per_sec": 0.0}
    ckpt = _load_checkpoint(checkpoint_path)
    ids = [int(x) for x in (ckpt.get("changed_chunk_ids") or [])][: max(1, limit)]

    with engine.connect() as conn:
        if ids:
            rows = conn.execute(
                text(
                    """
                    SELECT dc.id, dc.content
                    FROM document_chunks dc
                    JOIN materials m ON m.id = dc.material_id
                    WHERE dc.id = ANY(:ids)
                      AND m.moderation_status = 'approved'
                    ORDER BY dc.id
                    """
                ),
                {"ids": ids},
            ).mappings().all()
        else:
            rows = conn.execute(
                text(
                    """
                    SELECT dc.id, dc.content
                    FROM document_chunks dc
                    JOIN materials m ON m.id = dc.material_id
                    WHERE m.moderation_status = 'approved'
                      AND dc.embedding IS NOT NULL
                    ORDER BY dc.id
                    LIMIT :lim
                    """
                ),
                {"lim": max(1, limit)},
            ).mappings().all()

    stats["selected"] = len(rows)
    if not apply or not rows:
        return stats

    from ...ml_embed import get_embeddings

    t0 = time.monotonic()
    batch_size = 32
    updated = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        texts = [str(r["content"] or "") for r in batch]
        vectors = get_embeddings(texts)
        with engine.begin() as conn:
            for row, vec in zip(batch, vectors):
                vec_str = "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"
                conn.execute(
                    text(
                        "UPDATE document_chunks SET embedding = CAST(:vec AS vector) WHERE id = :id"
                    ),
                    {"id": int(row["id"]), "vec": vec_str},
                )
                updated += 1
    elapsed = max(0.001, time.monotonic() - t0)
    stats["reembedded"] = updated
    stats["seconds"] = round(elapsed, 2)
    stats["chunks_per_sec"] = round(updated / elapsed, 2)
    return stats


def rollback_from_backup(engine: Engine, backup_path: Path) -> dict[str, int]:
    """Откатывает изменения из JSONL-бэкапа в обратном порядке."""
    counts: Counter[str] = Counter()
    if not backup_path.is_file():
        raise FileNotFoundError(f"Бэкап не найден: {backup_path}")
    lines = [ln for ln in backup_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    with engine.begin() as conn:
        for line in reversed(lines):
            rec = json.loads(line)
            table = rec["table"]
            row_id = int(rec["id"])
            fields = rec["fields"]
            if table not in ("materials", "teacher_reviews", "teachers"):
                continue
            sets = []
            params: dict[str, Any] = {"id": row_id}
            for col, val in fields.items():
                if not re.fullmatch(r"[a-z_]+", col):
                    continue
                if col in ("vision_meta", "subjects_json") and val is not None:
                    sets.append(f"{col} = CAST(:{col} AS jsonb)")
                    params[col] = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
                else:
                    sets.append(f"{col} = :{col}")
                    params[col] = val
            if not sets:
                continue
            conn.execute(text(f"UPDATE {table} SET {', '.join(sets)} WHERE id = :id"), params)
            counts[table] += 1
    bump_ai_cache_epoch_sync()
    return dict(counts)
