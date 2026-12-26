"""Агрегация статусов для периодических Telegram-алертов администратору (W5-04, F.1)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import llm_budget
from ..config import settings
from ..http_clients import use_async_http_client

logger = logging.getLogger(__name__)


async def get_outbox_counts(db: AsyncSession) -> dict[str, int]:
    """Короткий агрегат `outbox_events` по статусам `pending`/`dead`."""
    counts = {"pending": 0, "dead": 0}
    try:
        rows = (
            await db.execute(
                text(
                    "SELECT status, count(*) FROM outbox_events "
                    "WHERE status IN ('pending', 'dead') GROUP BY status"
                )
            )
        ).all()
        for status_val, cnt in rows:
            counts[str(status_val)] = int(cnt or 0)
    except Exception as exc:  # noqa: BLE001 — диагностический эндпоинт
        logger.warning("alerts_service: ошибка чтения outbox_events: %s", type(exc).__name__)
    return counts


async def fetch_scraper_health_snapshot() -> dict[str, Any]:
    try:
        async with use_async_http_client(
            "scraper_health",
            client_cls=httpx.AsyncClient,
            timeout=2.5,
        ) as (client, is_pooled):
            kwargs = {"timeout": 2.5} if is_pooled else {}
            resp = await client.get(settings.scraper_health_url, **kwargs)
        data = resp.json() if resp.content else {}
        ok = (resp.status_code == 200) and bool(data.get("ok", True))
        return {"ok": ok, "details": data, "error": None if ok else f"HTTP {resp.status_code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "details": None, "error": f"{type(exc).__name__}"}


async def collect_alerts_status(db: AsyncSession) -> dict[str, Any]:
    ob = await get_outbox_counts(db)
    # CORE-104: закрываем read-only транзакцию сразу после SQL, до I/O и HTTP.
    if db.in_transaction() and not (db.new or db.dirty or db.deleted):
        await db.rollback()

    blocked_reason = ""
    try:
        blocked_reason = await asyncio.to_thread(
            llm_budget.budget_block_reason, settings, kind="text"
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("alerts_service: ошибка проверки llm_budget: %s", type(exc).__name__)

    scraper = await fetch_scraper_health_snapshot()
    details = scraper.get("details") or {}
    return {
        "outbox_pending": int(ob.get("pending", 0)),
        "outbox_dead": int(ob.get("dead", 0)),
        "llm_budget_blocked": bool(blocked_reason),
        "llm_budget_reason": blocked_reason or None,
        "scraper_ok": bool(scraper.get("ok")),
        "scraper_error": scraper.get("error"),
        "pipeline_lock_age_sec": details.get("pipeline_lock_age_sec"),
        "telegram_lock_age_sec": details.get("telegram_lock_age_sec"),
    }


__all__ = [
    "collect_alerts_status",
    "fetch_scraper_health_snapshot",
    "get_outbox_counts",
]
