"""Репозиторий отложенных повторных загрузок медиа Telegram (`tg_media_retries`)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db import session
from ..models import tg_media_retries
from .base import _now

MAX_MEDIA_RETRY_ATTEMPTS = 3
BASE_RETRY_MINUTES = 5


def compute_next_retry_at(attempts: int, *, now: datetime | None = None) -> datetime:
    """Экспоненциальный интервал: `now + 5m * 2^attempts` (5м, 10м, 20м)."""
    current = now or datetime.now(timezone.utc)
    exp = max(0, min(10, int(attempts)))
    return current + timedelta(minutes=BASE_RETRY_MINUTES * (2**exp))


def enqueue_media_retry(
    source_id: int | None,
    chat_id: int,
    message_id: int,
    *,
    error: str = "",
    max_attempts: int = MAX_MEDIA_RETRY_ATTEMPTS,
) -> dict[str, Any]:
    """Регистрирует сбой загрузки медиа `(chat_id, message_id)` в `tg_media_retries`.

    При первичном сбое: `attempts=0`, `next_retry_at = now() + 5m`, `status='pending'`.
    При повторном сбое: `attempts += 1`, при `attempts >= max_attempts` → `status='dead'`.
    """
    now = _now()
    first_next = compute_next_retry_at(0, now=now)
    clean_error = (str(error or "").strip()[:300]) or None
    cap = max(1, int(max_attempts))

    with session() as db:
        existing = (
            db.execute(
                select(
                    tg_media_retries.c.id,
                    tg_media_retries.c.attempts,
                    tg_media_retries.c.status,
                )
                .where(
                    tg_media_retries.c.chat_id == int(chat_id),
                    tg_media_retries.c.message_id == int(message_id),
                )
                .limit(1)
            )
            .mappings()
            .first()
        )
        if existing is None:
            stmt = (
                pg_insert(tg_media_retries)
                .values(
                    source_id=int(source_id) if source_id else None,
                    chat_id=int(chat_id),
                    message_id=int(message_id),
                    attempts=0,
                    next_retry_at=first_next,
                    last_error=clean_error,
                    status="pending",
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["chat_id", "message_id"])
                .returning(tg_media_retries.c.id)
            )
            row = db.execute(stmt).first()
            if row is not None:
                return {
                    "id": int(row[0]),
                    "attempts": 0,
                    "status": "pending",
                    "next_retry_at": first_next,
                }
            existing = (
                db.execute(
                    select(
                        tg_media_retries.c.id,
                        tg_media_retries.c.attempts,
                        tg_media_retries.c.status,
                    )
                    .where(
                        tg_media_retries.c.chat_id == int(chat_id),
                        tg_media_retries.c.message_id == int(message_id),
                    )
                    .limit(1)
                )
                .mappings()
                .first()
            )
        assert existing is not None
        next_attempts = int(existing["attempts"] or 0) + 1
        next_status = "dead" if next_attempts >= cap else "pending"
        next_at = compute_next_retry_at(next_attempts, now=now)
        db.execute(
            tg_media_retries.update()
            .where(tg_media_retries.c.id == int(existing["id"]))
            .values(
                source_id=int(source_id) if source_id else None,
                attempts=next_attempts,
                next_retry_at=next_at,
                last_error=clean_error,
                status=next_status,
                updated_at=now,
            )
        )
        return {
            "id": int(existing["id"]),
            "attempts": next_attempts,
            "status": next_status,
            "next_retry_at": next_at,
        }


def due_media_retries(limit: int = 20) -> list[dict[str, Any]]:
    """Выбирает отложенные загрузки медиа (`status='pending' AND next_retry_at <= now()`)."""
    stmt = text(
        """
        SELECT id, source_id, chat_id, message_id, attempts, next_retry_at, last_error, status
        FROM tg_media_retries
        WHERE status = 'pending' AND next_retry_at <= now()
        ORDER BY next_retry_at ASC, id ASC
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": max(1, int(limit))}).mappings().all()
    return [dict(row) for row in rows]


def mark_media_retry_done(retry_id: int) -> None:
    """Помечает отложенную загрузку медиа успешно завершённой (`status='done'`)."""
    with session() as db:
        db.execute(
            tg_media_retries.update()
            .where(tg_media_retries.c.id == int(retry_id))
            .values(status="done", last_error=None, updated_at=_now())
        )


def mark_media_retry_failed(
    retry_id: int,
    *,
    error: str = "",
    max_attempts: int = MAX_MEDIA_RETRY_ATTEMPTS,
) -> str:
    """Фиксирует неудачную попытку ретрая: `attempts += 1`, >max → `dead`."""
    now = _now()
    cap = max(1, int(max_attempts))
    clean_error = (str(error or "").strip()[:300]) or None
    with session() as db:
        row = (
            db.execute(
                select(tg_media_retries.c.attempts)
                .where(tg_media_retries.c.id == int(retry_id))
                .limit(1)
            )
            .first()
        )
        if row is None:
            return "dead"
        next_attempts = int(row[0] or 0) + 1
        next_status = "dead" if next_attempts >= cap else "pending"
        next_at = compute_next_retry_at(next_attempts, now=now)
        db.execute(
            tg_media_retries.update()
            .where(tg_media_retries.c.id == int(retry_id))
            .values(
                attempts=next_attempts,
                next_retry_at=next_at,
                last_error=clean_error,
                status=next_status,
                updated_at=now,
            )
        )
    return next_status


__all__ = [
    "BASE_RETRY_MINUTES",
    "MAX_MEDIA_RETRY_ATTEMPTS",
    "compute_next_retry_at",
    "due_media_retries",
    "enqueue_media_retry",
    "mark_media_retry_done",
    "mark_media_retry_failed",
]
