"""Еженедельная и семестровая синхронизация 4 столпов МАИ (И1..И14, расписание, кафедры)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from .db import session
from .logging_setup import get_logger
from .scheduler_state import _record_scheduler_state, parse_iso_datetime
from .settings import Settings
from .sync_queue import _get_redis_client

logger = get_logger("scheduler.pillars")

PILLARS_SYNC_INTERVAL_DAYS = 7
PILLARS_STATE_KEY = "pillars_last_sync_at"
PILLARS_REDIS_LAST_KEY = "scraper:pillars_last_sync_at"
PILLARS_REDIS_LOCK_KEY = "scraper:pillars_sync:lock"
PILLARS_LOCK_TTL_SECONDS = 3600


def _s():
    from . import scheduler as _mod

    return _mod


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def is_semester_boundary(now: datetime) -> bool:
    """True около границ семестров (1–3 сентября и 1–3 февраля)."""
    cur = _to_utc(now)
    return cur.month in (2, 9) and 1 <= cur.day <= 3


def pillars_sync_due(now: datetime, last_run_at: datetime | None) -> bool:
    """Раз в 7 дней или при переходе границы семестра (1 сентября / 1 февраля)."""
    if last_run_at is None:
        return True
    cur, last_utc = _to_utc(now), _to_utc(last_run_at)
    if (cur - last_utc) >= timedelta(days=PILLARS_SYNC_INTERVAL_DAYS):
        return True
    if is_semester_boundary(cur):
        boundary = datetime(cur.year, cur.month, 1, 0, 0, tzinfo=timezone.utc)
        if last_utc < boundary and (cur - last_utc) >= timedelta(hours=12):
            return True
    return False


def _read_last_sync_at(settings: Settings) -> datetime | None:
    file_dt: datetime | None = None
    try:
        file_dt = parse_iso_datetime(_s().read_state(settings.scheduler_state).get(PILLARS_STATE_KEY))
    except Exception:  # noqa: BLE001
        file_dt = None
    redis_dt: datetime | None = None
    redis_url = str(getattr(settings, "redis_url", "") or "").strip()
    if redis_url:
        try:
            raw = _get_redis_client(redis_url, timeout=2.0).get(PILLARS_REDIS_LAST_KEY)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="ignore")
            redis_dt = parse_iso_datetime(raw)
        except Exception:  # noqa: BLE001
            redis_dt = None
    if file_dt and redis_dt:
        return max(_to_utc(file_dt), _to_utc(redis_dt))
    return file_dt or redis_dt


def _save_last_sync_at(settings: Settings, stamp: str, summary: dict[str, Any]) -> None:
    _record_scheduler_state(
        settings,
        PILLARS_STATE_KEY,
        {
            "last_pillars_sync_status": "error" if summary.get("errors") else "ok",
            "last_pillars_sync_summary": {
                k: summary.get(k) for k in ("institutes_added", "groups_synced", "staff_updated", "errors") if k in summary
            },
        },
    )
    redis_url = str(getattr(settings, "redis_url", "") or "").strip()
    if redis_url:
        try:
            _get_redis_client(redis_url, timeout=2.0).set(PILLARS_REDIS_LAST_KEY, stamp, ex=14 * 86400)
        except Exception:  # noqa: BLE001
            logger.debug("pillars_sync: не удалось сохранить timestamp в Redis")


def _apply_structure_discovery(report: dict[str, Any]) -> int:
    """Добавляет отсутствующие институты из `mai_structure_discovery` (кроме фейкового 13)."""
    items = [
        item for item in (report.get("institutes") or [])
        if isinstance(item, dict) and item.get("institute_number") not in (None, 13)
    ]
    if not items:
        return 0
    added = 0
    with session() as db:
        existing = {int(r[0]) for r in db.execute(text("SELECT number FROM institutes")).all()}
        for item in items:
            num = int(item["institute_number"])
            if num in existing or not (1 <= num <= 30):
                continue
            res = db.execute(
                text(
                    "INSERT INTO institutes (number, name, short_name, is_active_schedule, kind, created_at) "
                    "VALUES (:num, :name, :short, :active, :kind, now()) ON CONFLICT (number) DO NOTHING RETURNING number"
                ),
                {
                    "num": num, "name": str(item.get("title") or f"Институт №{num}")[:200],
                    "short": f"И{num}", "active": num != 12, "kind": "school" if num == 14 else "institute",
                },
            ).first()
            if res is not None:
                added += 1
                existing.add(num)
    return added


def run_pillars_sync(
    settings: Settings, *, dry_run: bool = False, deadline: float | None = None
) -> dict[str, Any]:
    """Запускает `mai_structure_discovery` (apply), `sync-schedule-structure`, `sync-mai-staff`."""
    summary: dict[str, Any] = {
        "institutes_added": 0, "groups_synced": 0, "staff_updated": 0, "errors": 0,
    }
    try:
        from .adapters.mai_structure_discovery import discover_mai_structure
        disc = discover_mai_structure(settings)
        summary["institutes_count"] = int(disc.get("institutes_count") or 0)
        if not dry_run:
            summary["institutes_added"] = _apply_structure_discovery(disc)
    except Exception as exc:  # noqa: BLE001
        summary["errors"] += 1
        logger.exception("pillars_sync: mai_structure_discovery упал: %s", exc)
    if deadline is None or time.monotonic() < deadline:
        try:
            from .adapters.mai_schedule_structure import sync_schedule_structure
            sched = sync_schedule_structure(settings, skip_synced=True, dry_run=dry_run) or {}
            summary["groups_synced"] = int(sched.get("groups_synced") or 0)
            summary["errors"] += int(sched.get("errors") or 0)
        except Exception as exc:  # noqa: BLE001
            summary["errors"] += 1
            logger.exception("pillars_sync: sync_schedule_structure упал: %s", exc)
    if deadline is None or time.monotonic() < deadline:
        try:
            from .adapters.mai_sveden import sync_mai_staff
            staff = sync_mai_staff(settings, dry_run=dry_run) or {}
            summary["staff_updated"] = int(staff.get("updated") or 0)
            summary["errors"] += int(staff.get("errors") or 0)
        except Exception as exc:  # noqa: BLE001
            summary["errors"] += 1
            logger.exception("pillars_sync: sync_mai_staff упал: %s", exc)
    return summary


def maybe_run_pillars_sync(
    settings: Settings, *, now: datetime | None = None, deadline: float | None = None
) -> dict[str, Any] | None:
    """Еженедельная (или на границе семестра) синхронизация столпов под Redis/file throttle."""
    if not bool(getattr(settings, "pillars_sync_enabled", True)):
        return None
    current = now or datetime.now().astimezone()
    if not pillars_sync_due(current, _read_last_sync_at(settings)):
        return None
    redis_client = None
    redis_url = str(getattr(settings, "redis_url", "") or "").strip()
    if redis_url:
        try:
            redis_client = _get_redis_client(redis_url, timeout=2.0)
            if not redis_client.set(PILLARS_REDIS_LOCK_KEY, "1", nx=True, ex=PILLARS_LOCK_TTL_SECONDS):
                return None
        except Exception:  # noqa: BLE001
            redis_client = None
    summary: dict[str, Any] = {"errors": 0}
    try:
        if not pillars_sync_due(current, _read_last_sync_at(settings)):
            return None
        logger.info("PILLARS SYNC: запуск плановой синхронизации столпов МАИ")
        summary = run_pillars_sync(settings, deadline=deadline)
        return summary
    finally:
        _save_last_sync_at(settings, datetime.now(timezone.utc).isoformat(), summary)
        if redis_client is not None:
            try:
                redis_client.delete(PILLARS_REDIS_LOCK_KEY)
            except Exception:  # noqa: BLE001
                pass
