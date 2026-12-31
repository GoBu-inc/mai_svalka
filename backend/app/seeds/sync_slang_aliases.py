"""Идемпотентная синхронизация `MAI_SLANG_SEED` в `subject_aliases` (M3 / BUG-P3-02).

Запуск:
    python -m app.seeds.sync_slang_aliases --apply
"""
from __future__ import annotations

import argparse
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from mai_common.subject_slang import MAI_SLANG_SEED

from ..config import settings
from ..services.subject_normalizer import normalize_alias_key


def sync_slang_aliases_sync(conn: Connection) -> dict[str, int]:
    """Идемпотентно добавляет недостающие алиасы `MAI_SLANG_SEED` в `subject_aliases`."""
    rows = conn.execute(
        text("SELECT id, canonical_name FROM subjects WHERE id <> 24 ORDER BY id")
    ).all()
    redirects = {
        int(r[0]): int(r[1])
        for r in conn.execute(
            text("SELECT old_subject_id, canonical_subject_id FROM subject_redirects")
        ).all()
    }
    by_norm: dict[str, int] = {}
    for sid, cname in rows:
        key = normalize_alias_key(cname)
        if not key:
            continue
        cur = int(sid)
        seen: set[int] = set()
        while cur in redirects and cur not in seen:
            seen.add(cur)
            cur = redirects[cur]
        if cur != 24:
            by_norm.setdefault(key, cur)

    to_insert: list[dict[str, object]] = []
    seen_norms: set[str] = set()
    targets_matched = 0
    targets_missing = 0
    for target_name, entries in MAI_SLANG_SEED:
        target_key = normalize_alias_key(target_name)
        sid = by_norm.get(target_key)
        if sid is None:
            targets_missing += 1
            continue
        targets_matched += 1
        for alias, alias_type, priority in entries:
            alias_norm = normalize_alias_key(alias)[:255]
            if not alias_norm or alias_norm in seen_norms:
                continue
            seen_norms.add(alias_norm)
            to_insert.append(
                {
                    "sid": sid,
                    "alias": str(alias)[:255],
                    "alias_norm": alias_norm,
                    "alias_type": str(alias_type)[:20],
                    "priority": max(0, min(1000, int(priority))),
                }
            )

    inserted = 0
    if to_insert:
        res = conn.execute(
            text(
                """
                INSERT INTO subject_aliases (
                    subject_id, alias, alias_norm, alias_type, priority, created_by
                )
                VALUES (:sid, :alias, :alias_norm, :alias_type, :priority, 'seed_m3')
                ON CONFLICT (alias_norm) DO NOTHING
                """
            ),
            to_insert,
        )
        inserted = int(getattr(res, "rowcount", 0) or 0)

    return {
        "targets_matched": targets_matched,
        "targets_missing": targets_missing,
        "candidates": len(to_insert),
        "inserted": inserted,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Синхронизация MAI_SLANG_SEED в subject_aliases")
    parser.add_argument("--apply", action="store_true", help="выполнить INSERT ON CONFLICT DO NOTHING")
    args = parser.parse_args(argv)
    if not args.apply:
        print("DRY-RUN: добавьте --apply для записи в БД")
        return 0
    sync_url = settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    engine = create_engine(sync_url, future=True)
    with engine.begin() as conn:
        stats = sync_slang_aliases_sync(conn)
    print(f"sync_slang_aliases: {stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
