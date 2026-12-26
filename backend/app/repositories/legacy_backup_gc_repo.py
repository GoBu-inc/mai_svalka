"""Репозиторий SQL-операций для 14-дневного GC `material_files.legacy_storage_key` (Трек B.2).

Модуль не импортирует MinIO, Redis, Celery, PyTorch или PyMuPDF — только SQLAlchemy `text`.
Удаление объектов выполняется исключительно через `outbox_events` в сервисе `legacy_backup_gc`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

CLEAN_STATUSES: tuple[str, ...] = ("clean", "skipped_official")

SQL_LEGACY_STATS = text(
    """
    SELECT
        count(*) AS total_with_legacy,
        count(*) FILTER (WHERE sanitized_at IS NULL) AS null_timestamp_count,
        count(*) FILTER (WHERE sanitized_at IS NOT NULL AND sanitized_at > :cutoff) AS fresh_count,
        count(*) FILTER (
            WHERE sanitized_at IS NOT NULL
              AND sanitized_at <= :cutoff
              AND sanitization_status NOT IN ('clean', 'skipped_official')
        ) AS non_clean_status_count
    FROM material_files
    WHERE legacy_storage_key IS NOT NULL
    """
)

SQL_FIND_ELIGIBLE_DRY_RUN = text(
    """
    SELECT
        mf.id AS file_id,
        mf.material_id,
        mf.storage_key,
        mf.legacy_storage_key,
        mf.sanitization_status,
        mf.sanitized_at,
        (
            btrim(mf.legacy_storage_key) = ''
            OR mf.legacy_storage_key = mf.storage_key
            OR mf.legacy_storage_key LIKE 'preview/%'
            OR EXISTS (
                SELECT 1 FROM material_files mf2
                WHERE mf2.storage_key = mf.legacy_storage_key
            )
            OR EXISTS (
                SELECT 1 FROM material_files mf2
                WHERE mf2.raw_storage_key = mf.legacy_storage_key
            )
            OR EXISTS (
                SELECT 1 FROM material_files mf2
                WHERE mf2.id <> mf.id
                  AND mf2.legacy_storage_key = mf.legacy_storage_key
                  AND (
                      mf2.sanitized_at IS NULL
                      OR mf2.sanitized_at > :cutoff
                      OR mf2.sanitization_status NOT IN ('clean', 'skipped_official')
                  )
            )
        ) AS is_shared_or_protected
    FROM material_files mf
    WHERE mf.legacy_storage_key IS NOT NULL
      AND mf.sanitized_at IS NOT NULL
      AND mf.sanitized_at <= :cutoff
      AND mf.sanitization_status IN ('clean', 'skipped_official')
    ORDER BY mf.sanitized_at ASC, mf.id ASC
    LIMIT :lim
    """
)

SQL_LOCK_EXPIRED_BATCH = text(
    """
    SELECT
        mf.id AS file_id,
        mf.material_id,
        mf.storage_key,
        mf.legacy_storage_key,
        mf.sanitization_status,
        mf.sanitized_at
    FROM material_files mf
    WHERE mf.legacy_storage_key IS NOT NULL
      AND mf.sanitized_at IS NOT NULL
      AND mf.sanitized_at <= :cutoff
      AND mf.sanitization_status IN ('clean', 'skipped_official')
    ORDER BY mf.sanitized_at ASC, mf.id ASC
    LIMIT :lim
    FOR UPDATE OF mf SKIP LOCKED
    """
)

SQL_FIND_PROTECTED_KEYS = text(
    """
    SELECT DISTINCT k
    FROM unnest(CAST(:keys AS text[])) AS k
    WHERE EXISTS (
        SELECT 1 FROM material_files mf2
        WHERE mf2.storage_key = k
    )
    OR EXISTS (
        SELECT 1 FROM material_files mf2
        WHERE mf2.raw_storage_key = k
    )
    OR EXISTS (
        SELECT 1 FROM material_files mf2
        WHERE mf2.legacy_storage_key = k
          AND NOT (mf2.id = ANY(CAST(:locked_ids AS integer[])))
          AND (
              mf2.sanitized_at IS NULL
              OR mf2.sanitized_at > :cutoff
              OR mf2.sanitization_status NOT IN ('clean', 'skipped_official')
          )
    )
    """
)

SQL_CLEAR_LEGACY_KEY = text(
    """
    UPDATE material_files
    SET legacy_storage_key = NULL
    WHERE id = :fid AND legacy_storage_key = :lkey
    """
)


def _normalize_stats_row(row: Any) -> dict[str, int]:
    if row is None:
        return {
            "total_with_legacy": 0,
            "null_timestamp_count": 0,
            "fresh_count": 0,
            "non_clean_status_count": 0,
        }
    return {
        "total_with_legacy": int(row["total_with_legacy"] or 0),
        "null_timestamp_count": int(row["null_timestamp_count"] or 0),
        "fresh_count": int(row["fresh_count"] or 0),
        "non_clean_status_count": int(row["non_clean_status_count"] or 0),
    }


# ---------------------------------------------------------------------------
# Sync API (CLI / tests)
# ---------------------------------------------------------------------------

def fetch_legacy_stats_sync(conn: Connection, *, cutoff: datetime) -> dict[str, int]:
    """Сводная статистика строк `material_files` с непустым `legacy_storage_key`."""
    row = conn.execute(SQL_LEGACY_STATS, {"cutoff": cutoff}).mappings().first()
    return _normalize_stats_row(row)


def find_eligible_dry_run_sync(
    conn: Connection, *, cutoff: datetime, limit: int
) -> list[dict[str, Any]]:
    """Read-only выборка просроченных кандидатов с флагом `is_shared_or_protected`."""
    rows = conn.execute(
        SQL_FIND_ELIGIBLE_DRY_RUN, {"cutoff": cutoff, "lim": int(limit)}
    ).mappings().all()
    return [dict(r) for r in rows]


def lock_expired_batch_sync(
    conn: Connection, *, cutoff: datetime, limit: int
) -> list[dict[str, Any]]:
    """Блокирует подбатч просроченных строк через `FOR UPDATE OF mf SKIP LOCKED`."""
    rows = conn.execute(
        SQL_LOCK_EXPIRED_BATCH, {"cutoff": cutoff, "lim": int(limit)}
    ).mappings().all()
    return [dict(r) for r in rows]


def find_protected_keys_sync(
    conn: Connection,
    *,
    keys: Sequence[str],
    locked_ids: Sequence[int],
    cutoff: datetime,
) -> set[str]:
    """Возвращает ключи из `keys`, на которые всё ещё ссылаются активные/свежие строки."""
    clean_keys = list(dict.fromkeys(str(k) for k in keys if k))
    if not clean_keys:
        return set()
    rows = conn.execute(
        SQL_FIND_PROTECTED_KEYS,
        {
            "keys": clean_keys,
            "locked_ids": [int(i) for i in locked_ids],
            "cutoff": cutoff,
        },
    ).all()
    return {str(r[0]) for r in rows if r and r[0] is not None}


def clear_legacy_key_sync(conn: Connection, *, file_id: int, legacy_key: str) -> bool:
    """Атомарно обнуляет `legacy_storage_key` конкретной строки при точном совпадении."""
    res = conn.execute(
        SQL_CLEAR_LEGACY_KEY, {"fid": int(file_id), "lkey": str(legacy_key)}
    )
    return int(getattr(res, "rowcount", 0) or 0) > 0


# ---------------------------------------------------------------------------
# Async API (FastAPI internal endpoint)
# ---------------------------------------------------------------------------

async def fetch_legacy_stats_async(db: AsyncSession, *, cutoff: datetime) -> dict[str, int]:
    """Async-статистика строк `material_files` с `legacy_storage_key IS NOT NULL`."""
    row = (await db.execute(SQL_LEGACY_STATS, {"cutoff": cutoff})).mappings().first()
    return _normalize_stats_row(row)


async def find_eligible_dry_run_async(
    db: AsyncSession, *, cutoff: datetime, limit: int
) -> list[dict[str, Any]]:
    """Async read-only выборка просроченных кандидатов с флагом `is_shared_or_protected`."""
    rows = (
        await db.execute(
            SQL_FIND_ELIGIBLE_DRY_RUN, {"cutoff": cutoff, "lim": int(limit)}
        )
    ).mappings().all()
    return [dict(r) for r in rows]


async def lock_expired_batch_async(
    db: AsyncSession, *, cutoff: datetime, limit: int
) -> list[dict[str, Any]]:
    """Async-блокировка подбатча просроченных строк через `FOR UPDATE OF mf SKIP LOCKED`."""
    rows = (
        await db.execute(
            SQL_LOCK_EXPIRED_BATCH, {"cutoff": cutoff, "lim": int(limit)}
        )
    ).mappings().all()
    return [dict(r) for r in rows]


async def find_protected_keys_async(
    db: AsyncSession,
    *,
    keys: Sequence[str],
    locked_ids: Sequence[int],
    cutoff: datetime,
) -> set[str]:
    """Async-проверка ключей, занятых в `storage_key`, `raw_storage_key` или свежих `legacy_storage_key`."""
    clean_keys = list(dict.fromkeys(str(k) for k in keys if k))
    if not clean_keys:
        return set()
    rows = (
        await db.execute(
            SQL_FIND_PROTECTED_KEYS,
            {
                "keys": clean_keys,
                "locked_ids": [int(i) for i in locked_ids],
                "cutoff": cutoff,
            },
        )
    ).all()
    return {str(r[0]) for r in rows if r and r[0] is not None}


async def clear_legacy_key_async(
    db: AsyncSession, *, file_id: int, legacy_key: str
) -> bool:
    """Async-обнуление `legacy_storage_key` конкретной строки при точном совпадении."""
    res = await db.execute(
        SQL_CLEAR_LEGACY_KEY, {"fid": int(file_id), "lkey": str(legacy_key)}
    )
    return int(getattr(res, "rowcount", 0) or 0) > 0


__all__ = [
    "CLEAN_STATUSES",
    "SQL_CLEAR_LEGACY_KEY",
    "SQL_FIND_ELIGIBLE_DRY_RUN",
    "SQL_FIND_PROTECTED_KEYS",
    "SQL_LEGACY_STATS",
    "SQL_LOCK_EXPIRED_BATCH",
    "clear_legacy_key_async",
    "clear_legacy_key_sync",
    "fetch_legacy_stats_async",
    "fetch_legacy_stats_sync",
    "find_eligible_dry_run_async",
    "find_eligible_dry_run_sync",
    "find_protected_keys_async",
    "find_protected_keys_sync",
    "lock_expired_batch_async",
    "lock_expired_batch_sync",
]
