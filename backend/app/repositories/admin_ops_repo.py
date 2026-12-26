"""Репозиторий операционной админки (`/admin/overview`, `/admin/outbox/*`, Трек B.5)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import OutboxEvent, TakedownHash
from ..services.outbox import STATUS_CLAIMED, STATUS_DEAD, STATUS_DONE, STATUS_PENDING

OUTBOX_STATUSES: tuple[str, ...] = (
    STATUS_PENDING,
    STATUS_CLAIMED,
    STATUS_DONE,
    STATUS_DEAD,
)


async def get_outbox_counts_by_status(db: AsyncSession) -> dict[str, int]:
    """Возвращает счётчики `outbox_events` по всем 4 реальным статусам таблицы."""
    counts = {st: 0 for st in OUTBOX_STATUSES}
    rows = (
        await db.execute(
            select(OutboxEvent.status, func.count()).group_by(OutboxEvent.status)
        )
    ).all()
    for status_name, cnt in rows:
        key = str(status_name)
        if key in counts:
            counts[key] = int(cnt or 0)
    return counts


async def get_overview_counts(db: AsyncSession) -> dict[str, int]:
    """Короткий агрегат счётчиков для шапки и бейджей админки `/admin`."""
    pending_moderation = int(
        (
            await db.execute(
                text(
                    "SELECT count(*) FROM materials "
                    "WHERE moderation_status = 'pending'"
                )
            )
        ).scalar_one()
        or 0
    )
    open_reports = int(
        (
            await db.execute(
                text(
                    "SELECT count(*) FROM user_reports "
                    "WHERE status IN ('open', 'auto_quarantined')"
                )
            )
        ).scalar_one()
        or 0
    )
    outbox_counts = await get_outbox_counts_by_status(db)
    takedown_total = int(
        (
            await db.execute(select(func.count()).select_from(TakedownHash))
        ).scalar_one()
        or 0
    )
    return {
        "pending_moderation": pending_moderation,
        "open_reports": open_reports,
        "outbox_pending": outbox_counts[STATUS_PENDING],
        "outbox_claimed": outbox_counts[STATUS_CLAIMED],
        "outbox_dead": outbox_counts[STATUS_DEAD],
        "takedown_hashes_total": takedown_total,
    }


async def list_outbox_events(
    db: AsyncSession,
    *,
    status: str | None,
    limit: int,
    offset: int,
) -> tuple[dict[str, int], list[OutboxEvent], int]:
    """Список событий `outbox_events` с пагинацией и счётчиками по статусам."""
    counts = await get_outbox_counts_by_status(db)
    stmt = select(OutboxEvent)
    if status is not None:
        stmt = stmt.where(OutboxEvent.status == status)
        total = int(counts.get(status, 0))
    else:
        total = sum(counts.values())

    stmt = (
        stmt.order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return counts, rows, total


async def retry_outbox_event(
    db: AsyncSession,
    event_id: int,
) -> tuple[str, OutboxEvent | None]:
    """Возвращает событие `outbox_events` в `pending` с обнулением попыток и ошибки.

    Возможные статусы результата: `ok`, `not_found`, `already_done`, `dedup_conflict`.
    """
    event = (
        await db.execute(
            select(OutboxEvent)
            .where(OutboxEvent.id == event_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if event is None:
        return "not_found", None
    if event.status == STATUS_DONE:
        return "already_done", event

    if event.dedup_key:
        conflict_id = (
            await db.execute(
                select(OutboxEvent.id)
                .where(
                    OutboxEvent.dedup_key == event.dedup_key,
                    OutboxEvent.status.in_((STATUS_PENDING, STATUS_CLAIMED)),
                    OutboxEvent.id != event.id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if conflict_id is not None:
            return "dedup_conflict", event

    now_utc = datetime.now(timezone.utc)
    event.status = STATUS_PENDING
    event.attempts = 0
    event.last_error = None
    event.available_at = now_utc
    event.claimed_at = None
    event.locked_by = None
    event.updated_at = now_utc
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return "dedup_conflict", event
    await db.refresh(event)
    return "ok", event


async def retry_all_dead_events(
    db: AsyncSession,
    *,
    limit: int,
) -> tuple[list[int], int]:
    """Пакетно переводит до `limit` `dead`-событий в `pending` с защитой от дублей `dedup_key`."""
    dead_rows = list(
        (
            await db.execute(
                select(OutboxEvent)
                .where(OutboxEvent.status == STATUS_DEAD)
                .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    if not dead_rows:
        return [], 0

    candidate_keys = {row.dedup_key for row in dead_rows if row.dedup_key}
    occupied_keys: set[str] = set()
    if candidate_keys:
        existing = (
            await db.execute(
                select(OutboxEvent.dedup_key).where(
                    OutboxEvent.dedup_key.in_(candidate_keys),
                    OutboxEvent.status.in_((STATUS_PENDING, STATUS_CLAIMED)),
                )
            )
        ).scalars().all()
        occupied_keys = {str(k) for k in existing if k}

    now_utc = datetime.now(timezone.utc)
    retried_ids: list[int] = []
    skipped_conflict = 0

    for row in dead_rows:
        dk = row.dedup_key
        if dk and dk in occupied_keys:
            skipped_conflict += 1
            continue
        try:
            async with db.begin_nested():
                row.status = STATUS_PENDING
                row.attempts = 0
                row.last_error = None
                row.available_at = now_utc
                row.claimed_at = None
                row.locked_by = None
                row.updated_at = now_utc
                await db.flush()
            if dk:
                occupied_keys.add(dk)
            retried_ids.append(int(row.id))
        except IntegrityError:
            skipped_conflict += 1

    if retried_ids:
        await db.commit()
    else:
        await db.rollback()
    return retried_ids, skipped_conflict


__all__ = [
    "OUTBOX_STATUSES",
    "get_outbox_counts_by_status",
    "get_overview_counts",
    "list_outbox_events",
    "retry_all_dead_events",
    "retry_outbox_event",
]
