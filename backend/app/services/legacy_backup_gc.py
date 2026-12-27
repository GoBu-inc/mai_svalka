"""14-дневный сборщик мусора `material_files.legacy_storage_key` через Transactional Outbox (Трек B.2).

Инварианты:
* Никакого прямого удаления в MinIO внутри транзакции БД: постановка `delete_minio_object`
  в `outbox_events` выполняется строго в одной транзакции с `legacy_storage_key = NULL`.
* Fail-safe критерий возраста: только `sanitized_at IS NOT NULL AND sanitized_at <= cutoff`
  и `sanitization_status IN ('clean', 'skipped_official')`. `created_at` НЕ используется.
* Защита живых/разделяемых ключей (`shared_active_key`): пустые, `preview/*`, совпадающие
  с `storage_key` (своим или чужим), `raw_storage_key` или непросроченным/не-clean
  `legacy_storage_key` другой строки очищаются в БД БЕЗ постановки в `outbox_events`.
* Ноль импортов `torch`/`onnxruntime`/`sentence_transformers`/`pymupdf` и ноль вызовов DeepSeek.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..repositories import legacy_backup_gc_repo as repo
from ..worker_relay import drain_outbox_sync_best_effort
from . import outbox
from .material_delivery import drain_outbox_after_tx

logger = logging.getLogger(__name__)

MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 365
MIN_BATCH_SIZE = 1
MAX_BATCH_SIZE = 2000
TX_CHUNK_SIZE = 50
SAMPLE_LIMIT = 20
OUTBOX_REASON = "legacy_backup_gc"

GcAction = Literal["enqueue_delete", "shared_active_key"]

_SYNC_ENGINE: Engine | None = None


@dataclass(frozen=True, slots=True)
class LegacyBackupGcCandidate:
    """Кандидат `material_files` на очистку просроченного `legacy_storage_key`."""

    file_id: int
    material_id: int
    storage_key: str
    legacy_storage_key: str
    sanitization_status: str
    sanitized_at: datetime | None
    action: GcAction

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "material_id": self.material_id,
            "storage_key": self.storage_key,
            "legacy_storage_key": self.legacy_storage_key,
            "sanitization_status": self.sanitization_status,
            "sanitized_at": self.sanitized_at.isoformat() if self.sanitized_at else None,
            "action": self.action,
        }


@dataclass(frozen=True, slots=True)
class LegacyBackupGcSummary:
    """Итог выполнения 14-дневного сборщика мусора (`dry_run` или `apply`)."""

    dry_run: bool
    min_age_days: int
    limit: int
    cutoff_iso: str
    total_with_legacy: int
    eligible_count: int
    would_enqueue_delete: int
    enqueued_deletes: int
    cleared_rows: int
    shared_active_skipped: int
    shared_active_cleared: int
    null_timestamp_skipped: int
    fresh_skipped: int
    non_clean_skipped: int
    sample_ids: tuple[int, ...] = ()
    shared_active_sample_ids: tuple[int, ...] = ()
    skipped_disabled: bool = False
    disabled_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "min_age_days": self.min_age_days,
            "limit": self.limit,
            "cutoff_iso": self.cutoff_iso,
            "total_with_legacy": self.total_with_legacy,
            "eligible_count": self.eligible_count,
            "would_enqueue_delete": self.would_enqueue_delete,
            "enqueued_deletes": self.enqueued_deletes,
            "cleared_rows": self.cleared_rows,
            "shared_active_skipped": self.shared_active_skipped,
            "shared_active_cleared": self.shared_active_cleared,
            "null_timestamp_skipped": self.null_timestamp_skipped,
            "fresh_skipped": self.fresh_skipped,
            "non_clean_skipped": self.non_clean_skipped,
            "sample_ids": list(self.sample_ids),
            "shared_active_sample_ids": list(self.shared_active_sample_ids),
            "skipped_disabled": self.skipped_disabled,
            "disabled_reason": self.disabled_reason,
        }


def sync_db_url() -> str:
    """Возвращает psycopg2 URL (предпочитает `DATABASE_DIRECT_URL`, если задан)."""
    raw = str(getattr(settings, "database_direct_url", "") or settings.database_url or "")
    return (
        raw.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def get_sync_engine(engine: Engine | None = None) -> Engine:
    """Возвращает синхронный SQLAlchemy Engine для CLI и sync-тестов."""
    global _SYNC_ENGINE
    if engine is not None:
        return engine
    if _SYNC_ENGINE is None:
        _SYNC_ENGINE = create_engine(
            sync_db_url(),
            future=True,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={"options": "-c statement_timeout=30000"},
        )
    return _SYNC_ENGINE


def validate_gc_params(min_age_days: int | None, limit: int | None) -> tuple[int, int]:
    """Валидирует и нормализует `min_age_days` (`1..365`) и `limit` (`1..2000`)."""
    raw_days = settings.legacy_backup_retention_days if min_age_days is None else min_age_days
    raw_limit = settings.legacy_backup_gc_batch_size if limit is None else limit
    if isinstance(raw_days, bool) or isinstance(raw_limit, bool):
        raise ValueError("min_age_days и limit должны быть целыми числами")
    days = int(raw_days)
    lim = int(raw_limit)
    if not (MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS):
        raise ValueError(
            f"min_age_days должен быть в диапазоне {MIN_RETENTION_DAYS}..{MAX_RETENTION_DAYS}, получено: {days}"
        )
    if not (MIN_BATCH_SIZE <= lim <= MAX_BATCH_SIZE):
        raise ValueError(
            f"limit должен быть в диапазоне {MIN_BATCH_SIZE}..{MAX_BATCH_SIZE}, получено: {lim}"
        )
    return days, lim


def is_local_protected_key(storage_key: str, legacy_key: str) -> bool:
    """Локальная проверка защиты ключа без доп. SQL: пустой, равен `storage_key` или `preview/*`."""
    lkey = str(legacy_key or "")
    if not lkey.strip():
        return True
    if lkey == str(storage_key or ""):
        return True
    if lkey.startswith("preview/"):
        return True
    return False


def _resolve_cutoff(min_age_days: int, now: datetime | None) -> datetime:
    ref = now if now is not None else datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return ref.astimezone(timezone.utc) - timedelta(days=min_age_days)


def _summarize_dry_run(
    *,
    min_age_days: int,
    limit: int,
    cutoff: datetime,
    stats: dict[str, int],
    rows: list[dict[str, Any]],
) -> LegacyBackupGcSummary:
    delete_keys: set[str] = set()
    shared_skipped = 0
    sample_ids: list[int] = []
    shared_sample_ids: list[int] = []
    for r in rows:
        fid = int(r["file_id"])
        skey = str(r.get("storage_key") or "")
        lkey = str(r.get("legacy_storage_key") or "")
        protected = bool(r.get("is_shared_or_protected")) or is_local_protected_key(skey, lkey)
        if protected:
            shared_skipped += 1
            if len(shared_sample_ids) < SAMPLE_LIMIT:
                shared_sample_ids.append(fid)
        else:
            delete_keys.add(lkey)
            if len(sample_ids) < SAMPLE_LIMIT:
                sample_ids.append(fid)
    return LegacyBackupGcSummary(
        dry_run=True,
        min_age_days=min_age_days,
        limit=limit,
        cutoff_iso=cutoff.isoformat(),
        total_with_legacy=int(stats["total_with_legacy"]),
        eligible_count=len(rows),
        would_enqueue_delete=len(delete_keys),
        enqueued_deletes=0,
        cleared_rows=0,
        shared_active_skipped=shared_skipped,
        shared_active_cleared=0,
        null_timestamp_skipped=int(stats["null_timestamp_count"]),
        fresh_skipped=int(stats["fresh_count"]),
        non_clean_skipped=int(stats["non_clean_status_count"]),
        sample_ids=tuple(sample_ids),
        shared_active_sample_ids=tuple(shared_sample_ids),
    )


def _log_summary(summary: LegacyBackupGcSummary) -> None:
    logger.info(
        "legacy_backup_gc: dry_run=%s min_age_days=%d limit=%d total=%d eligible=%d "
        "would_del=%d enqueued=%d cleared=%d shared_skip=%d shared_cleared=%d "
        "null_ts=%d fresh=%d non_clean=%d",
        summary.dry_run,
        summary.min_age_days,
        summary.limit,
        summary.total_with_legacy,
        summary.eligible_count,
        summary.would_enqueue_delete,
        summary.enqueued_deletes,
        summary.cleared_rows,
        summary.shared_active_skipped,
        summary.shared_active_cleared,
        summary.null_timestamp_skipped,
        summary.fresh_skipped,
        summary.non_clean_skipped,
    )


def _drain_limit(enqueued_deletes: int) -> int:
    return max(20, min(int(enqueued_deletes) + 5, 500))


def _partition_batch(
    rows: list[dict[str, Any]],
) -> tuple[list[int], list[str]]:
    locked_ids = [int(r["file_id"]) for r in rows]
    non_local_keys = [
        str(r.get("legacy_storage_key") or "")
        for r in rows
        if not is_local_protected_key(
            str(r.get("storage_key") or ""), str(r.get("legacy_storage_key") or "")
        )
    ]
    return locked_ids, non_local_keys


def _disabled_summary(
    *, min_age_days: int, limit: int, cutoff: datetime, dry_run: bool
) -> LegacyBackupGcSummary:
    return LegacyBackupGcSummary(
        dry_run=dry_run,
        min_age_days=min_age_days,
        limit=limit,
        cutoff_iso=cutoff.isoformat(),
        total_with_legacy=0,
        eligible_count=0,
        would_enqueue_delete=0,
        enqueued_deletes=0,
        cleared_rows=0,
        shared_active_skipped=0,
        shared_active_cleared=0,
        null_timestamp_skipped=0,
        fresh_skipped=0,
        non_clean_skipped=0,
        skipped_disabled=True,
        disabled_reason="disabled_during_migration",
    )


def cleanup_expired_legacy_backups_sync(
    engine: Engine | None = None,
    *,
    min_age_days: int | None = None,
    limit: int | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
    chunk_size: int = TX_CHUNK_SIZE,
    drain_outbox: bool = True,
) -> LegacyBackupGcSummary:
    """Синхронный запуск GC просроченных `legacy_storage_key` (для CLI и тестов)."""
    days, lim = validate_gc_params(min_age_days, limit)
    cutoff = _resolve_cutoff(days, now)
    if not dry_run and not bool(getattr(settings, "legacy_backup_gc_enabled", False)):
        logger.warning("legacy_backup_gc: disabled by LEGACY_BACKUP_GC_ENABLED=false")
        return _disabled_summary(min_age_days=days, limit=lim, cutoff=cutoff, dry_run=dry_run)
    step_cap = max(1, min(int(chunk_size or TX_CHUNK_SIZE), lim))
    db_engine = get_sync_engine(engine)

    with db_engine.connect() as conn:
        stats = repo.fetch_legacy_stats_sync(conn, cutoff=cutoff)
        if dry_run:
            rows = repo.find_eligible_dry_run_sync(conn, cutoff=cutoff, limit=lim)
            summary = _summarize_dry_run(
                min_age_days=days, limit=lim, cutoff=cutoff, stats=stats, rows=rows
            )
            _log_summary(summary)
            return summary

    remaining = lim
    eligible_count = cleared_rows = shared_skipped = shared_cleared = 0
    enqueued_keys: set[str] = set()
    sample_ids: list[int] = []
    shared_sample_ids: list[int] = []

    while remaining > 0:
        step = min(remaining, step_cap)
        with db_engine.begin() as conn:
            rows = repo.lock_expired_batch_sync(conn, cutoff=cutoff, limit=step)
            if not rows:
                break
            locked_ids, non_local_keys = _partition_batch(rows)
            protected_db = repo.find_protected_keys_sync(
                conn, keys=non_local_keys, locked_ids=locked_ids, cutoff=cutoff
            )
            for r in rows:
                fid = int(r["file_id"])
                mid = int(r["material_id"])
                skey = str(r.get("storage_key") or "")
                lkey = str(r.get("legacy_storage_key") or "")
                eligible_count += 1
                is_protected = is_local_protected_key(skey, lkey) or (lkey in protected_db)
                if is_protected:
                    cleared = repo.clear_legacy_key_sync(conn, file_id=fid, legacy_key=lkey)
                    if cleared:
                        shared_skipped += 1
                        shared_cleared += 1
                        cleared_rows += 1
                        if len(shared_sample_ids) < SAMPLE_LIMIT:
                            shared_sample_ids.append(fid)
                    continue
                cleared = repo.clear_legacy_key_sync(conn, file_id=fid, legacy_key=lkey)
                if not cleared:
                    continue
                outbox.stage_delete_minio_object_sync(
                    conn, storage_key=lkey, material_id=mid, reason=OUTBOX_REASON
                )
                cleared_rows += 1
                enqueued_keys.add(lkey)
                if len(sample_ids) < SAMPLE_LIMIT:
                    sample_ids.append(fid)
        remaining -= len(rows)
        if len(rows) < step:
            break

    enqueued_deletes = len(enqueued_keys)
    if enqueued_deletes > 0 and drain_outbox:
        drain_outbox_sync_best_effort(limit=_drain_limit(enqueued_deletes), engine=db_engine)

    summary = LegacyBackupGcSummary(
        dry_run=False,
        min_age_days=days,
        limit=lim,
        cutoff_iso=cutoff.isoformat(),
        total_with_legacy=int(stats["total_with_legacy"]),
        eligible_count=eligible_count,
        would_enqueue_delete=enqueued_deletes,
        enqueued_deletes=enqueued_deletes,
        cleared_rows=cleared_rows,
        shared_active_skipped=shared_skipped,
        shared_active_cleared=shared_cleared,
        null_timestamp_skipped=int(stats["null_timestamp_count"]),
        fresh_skipped=int(stats["fresh_count"]),
        non_clean_skipped=int(stats["non_clean_status_count"]),
        sample_ids=tuple(sample_ids),
        shared_active_sample_ids=tuple(shared_sample_ids),
    )
    _log_summary(summary)
    return summary


async def cleanup_expired_legacy_backups_async(
    db: AsyncSession,
    *,
    min_age_days: int | None = None,
    limit: int | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
    chunk_size: int = TX_CHUNK_SIZE,
    drain_outbox: bool = True,
) -> LegacyBackupGcSummary:
    """Асинхронный запуск GC просроченных `legacy_storage_key` (для internal API)."""
    days, lim = validate_gc_params(min_age_days, limit)
    cutoff = _resolve_cutoff(days, now)
    if not dry_run and not bool(getattr(settings, "legacy_backup_gc_enabled", False)):
        logger.warning("legacy_backup_gc: disabled by LEGACY_BACKUP_GC_ENABLED=false")
        return _disabled_summary(min_age_days=days, limit=lim, cutoff=cutoff, dry_run=dry_run)
    step_cap = max(1, min(int(chunk_size or TX_CHUNK_SIZE), lim))

    stats = await repo.fetch_legacy_stats_async(db, cutoff=cutoff)
    if dry_run:
        rows = await repo.find_eligible_dry_run_async(db, cutoff=cutoff, limit=lim)
        summary = _summarize_dry_run(
            min_age_days=days, limit=lim, cutoff=cutoff, stats=stats, rows=rows
        )
        _log_summary(summary)
        return summary

    remaining = lim
    eligible_count = cleared_rows = shared_skipped = shared_cleared = 0
    enqueued_keys: set[str] = set()
    sample_ids: list[int] = []
    shared_sample_ids: list[int] = []

    while remaining > 0:
        step = min(remaining, step_cap)
        rows = await repo.lock_expired_batch_async(db, cutoff=cutoff, limit=step)
        if not rows:
            await db.commit()
            break
        locked_ids, non_local_keys = _partition_batch(rows)
        protected_db = await repo.find_protected_keys_async(
            db, keys=non_local_keys, locked_ids=locked_ids, cutoff=cutoff
        )
        for r in rows:
            fid = int(r["file_id"])
            mid = int(r["material_id"])
            skey = str(r.get("storage_key") or "")
            lkey = str(r.get("legacy_storage_key") or "")
            eligible_count += 1
            is_protected = is_local_protected_key(skey, lkey) or (lkey in protected_db)
            if is_protected:
                cleared = await repo.clear_legacy_key_async(db, file_id=fid, legacy_key=lkey)
                if cleared:
                    shared_skipped += 1
                    shared_cleared += 1
                    cleared_rows += 1
                    if len(shared_sample_ids) < SAMPLE_LIMIT:
                        shared_sample_ids.append(fid)
                continue
            cleared = await repo.clear_legacy_key_async(db, file_id=fid, legacy_key=lkey)
            if not cleared:
                continue
            await outbox.stage_delete_minio_object(
                db, storage_key=lkey, material_id=mid, reason=OUTBOX_REASON
            )
            cleared_rows += 1
            enqueued_keys.add(lkey)
            if len(sample_ids) < SAMPLE_LIMIT:
                sample_ids.append(fid)
        await db.commit()
        remaining -= len(rows)
        if len(rows) < step:
            break

    enqueued_deletes = len(enqueued_keys)
    if enqueued_deletes > 0 and drain_outbox:
        await drain_outbox_after_tx(limit=_drain_limit(enqueued_deletes))

    summary = LegacyBackupGcSummary(
        dry_run=False,
        min_age_days=days,
        limit=lim,
        cutoff_iso=cutoff.isoformat(),
        total_with_legacy=int(stats["total_with_legacy"]),
        eligible_count=eligible_count,
        would_enqueue_delete=enqueued_deletes,
        enqueued_deletes=enqueued_deletes,
        cleared_rows=cleared_rows,
        shared_active_skipped=shared_skipped,
        shared_active_cleared=shared_cleared,
        null_timestamp_skipped=int(stats["null_timestamp_count"]),
        fresh_skipped=int(stats["fresh_count"]),
        non_clean_skipped=int(stats["non_clean_status_count"]),
        sample_ids=tuple(sample_ids),
        shared_active_sample_ids=tuple(shared_sample_ids),
    )
    _log_summary(summary)
    return summary


__all__ = [
    "GcAction",
    "LegacyBackupGcCandidate",
    "LegacyBackupGcSummary",
    "MAX_BATCH_SIZE",
    "MAX_RETENTION_DAYS",
    "MIN_BATCH_SIZE",
    "MIN_RETENTION_DAYS",
    "OUTBOX_REASON",
    "SAMPLE_LIMIT",
    "TX_CHUNK_SIZE",
    "cleanup_expired_legacy_backups_async",
    "cleanup_expired_legacy_backups_sync",
    "get_sync_engine",
    "is_local_protected_key",
    "sync_db_url",
    "validate_gc_params",
]
