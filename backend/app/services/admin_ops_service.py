"""Сервисный слой операционной админки (`/admin/overview`, `/admin/outbox/*`, Трек B.5)."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .. import llm_budget
from ..config import settings
from ..models import OutboxEvent
from ..repositories import admin_ops_repo
from ..schemas_api import (
    AdminLlmBudgetOut,
    AdminOverviewOut,
    OutboxEventOut,
    OutboxListOut,
    OutboxRetryAllOut,
)
from ..services.outbox import STATUS_CLAIMED, STATUS_DEAD, STATUS_DONE, STATUS_PENDING
from ..worker_relay import notify_outbox

logger = logging.getLogger(__name__)

_OUTBOX_STATUS_ALIASES: dict[str, str | None] = {
    "all": None,
    STATUS_PENDING: STATUS_PENDING,
    STATUS_CLAIMED: STATUS_CLAIMED,
    "processing": STATUS_CLAIMED,
    STATUS_DONE: STATUS_DONE,
    STATUS_DEAD: STATUS_DEAD,
}


class OutboxNotFoundError(LookupError):
    """Событие outbox не найдено."""


class OutboxConflictError(ValueError):
    """Событие outbox нельзя перевести в `pending` (уже `done` или конфликт `dedup_key`)."""


def normalize_outbox_status_filter(raw_status: str | None) -> str | None:
    """Нормализует query-фильтр статуса (`processing` маппится на реальный статус `claimed`)."""
    cleaned = str(raw_status or STATUS_DEAD).strip().lower()
    if cleaned not in _OUTBOX_STATUS_ALIASES:
        raise ValueError(
            "Неизвестный статус outbox: допустимы all, pending, claimed, processing, done, dead"
        )
    return _OUTBOX_STATUS_ALIASES[cleaned]


def _normalize_payload(raw_payload: Any) -> dict[str, Any]:
    if isinstance(raw_payload, dict):
        return raw_payload
    if isinstance(raw_payload, str):
        try:
            parsed = json.loads(raw_payload)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {"raw": raw_payload}
    return {}


def serialize_outbox_event(event: OutboxEvent) -> OutboxEventOut:
    return OutboxEventOut(
        id=int(event.id),
        event_type=str(event.event_type),
        status=str(event.status),
        attempts=int(event.attempts or 0),
        max_attempts=int(settings.outbox_max_attempts),
        dedup_key=event.dedup_key,
        last_error=event.last_error,
        payload=_normalize_payload(event.payload),
        available_at=event.available_at,
        claimed_at=event.claimed_at,
        locked_by=event.locked_by,
        created_at=event.created_at,
        updated_at=event.updated_at,
    )


def _read_llm_budget_sync() -> AdminLlmBudgetOut:
    """Безопасное чтение текущих суточных счётчиков `llm_budget:{YYYY-MM-DD}:*` (0 вызовов LLM)."""
    day = llm_budget.msk_day()
    snap: dict[str, Any] = {"date": day}
    try:
        snap = llm_budget.snapshot(settings)
    except Exception as exc:  # noqa: BLE001 — диагностический read-only блок
        logger.warning("admin_ops: ошибка чтения llm_budget: %s", type(exc).__name__)

    prompt_tokens = int(snap.get("prompt_tokens") or 0)
    cache_hit_tokens = int(snap.get("prompt_cache_hit_tokens") or 0)
    live_prompt = int(snap.get("live_prompt_tokens") or 0)
    live_cache_hit = int(snap.get("live_prompt_cache_hit_tokens") or 0)
    total_prompt = prompt_tokens + live_prompt
    total_cache_hit = cache_hit_tokens + live_cache_hit
    cache_hit_rate = round(total_cache_hit / total_prompt, 4) if total_prompt > 0 else 0.0

    block_reason = ""
    try:
        text_block = llm_budget.budget_block_reason(settings, kind="text", snap=snap)
        vision_block = llm_budget.budget_block_reason(settings, kind="vision", snap=snap)
        reasons = [r for r in dict.fromkeys((text_block, vision_block)) if r]
        block_reason = "; ".join(reasons)
    except Exception:  # noqa: BLE001
        block_reason = ""

    return AdminLlmBudgetOut(
        date=str(snap.get("date") or day),
        text_calls=int(snap.get("text_calls") or 0),
        vision_calls=int(snap.get("vision_calls") or 0),
        yuan=round(float(snap.get("yuan") or 0.0), 6),
        prompt_tokens=prompt_tokens,
        completion_tokens=int(snap.get("completion_tokens") or 0),
        prompt_cache_hit_tokens=cache_hit_tokens,
        live_calls=int(snap.get("live_calls") or 0),
        live_prompt_tokens=live_prompt,
        live_prompt_cache_hit_tokens=live_cache_hit,
        live_completion_tokens=int(snap.get("live_completion_tokens") or 0),
        live_yuan=round(float(snap.get("live_yuan") or 0.0), 6),
        max_text_calls_per_day=int(settings.llm_max_calls_per_day),
        max_vision_calls_per_day=int(settings.vision_max_calls_per_day),
        max_daily_yuan=float(settings.llm_max_daily_yuan),
        cache_hit_rate=cache_hit_rate,
        blocked=bool(block_reason),
        block_reason=block_reason or None,
    )


async def get_admin_overview(db: AsyncSession) -> AdminOverviewOut:
    """Сводка счётчиков БД + чтение Redis-ключей `llm_budget` вне транзакции БД."""
    counts = await admin_ops_repo.get_overview_counts(db)
    await db.rollback()
    budget_out = await asyncio.to_thread(_read_llm_budget_sync)
    return AdminOverviewOut(
        pending_moderation=counts["pending_moderation"],
        open_reports=counts["open_reports"],
        outbox_pending=counts["outbox_pending"],
        outbox_claimed=counts["outbox_claimed"],
        outbox_dead=counts["outbox_dead"],
        takedown_hashes_total=counts["takedown_hashes_total"],
        llm_budget=budget_out,
    )


async def list_outbox(
    db: AsyncSession,
    *,
    status: str = STATUS_DEAD,
    limit: int = 50,
    offset: int = 0,
) -> OutboxListOut:
    normalized = normalize_outbox_status_filter(status)
    counts, rows, total = await admin_ops_repo.list_outbox_events(
        db, status=normalized, limit=limit, offset=offset
    )
    return OutboxListOut(
        counts_by_status=counts,
        items=[serialize_outbox_event(row) for row in rows],
        total=total,
    )


async def retry_outbox(db: AsyncSession, event_id: int) -> OutboxEventOut:
    outcome, event = await admin_ops_repo.retry_outbox_event(db, event_id)
    if outcome == "not_found" or event is None:
        raise OutboxNotFoundError("Событие outbox не найдено")
    if outcome == "already_done":
        raise OutboxConflictError("Событие уже завершено (status=done) и не требует повтора")
    if outcome == "dedup_conflict":
        raise OutboxConflictError(
            "В очереди уже есть активное событие с тем же dedup_key"
        )
    notify_outbox()
    return serialize_outbox_event(event)


async def retry_all_dead_outbox(db: AsyncSession, *, limit: int = 100) -> OutboxRetryAllOut:
    retried_ids, skipped_conflict = await admin_ops_repo.retry_all_dead_events(
        db, limit=limit
    )
    if retried_ids:
        notify_outbox()
    return OutboxRetryAllOut(
        retried=len(retried_ids),
        skipped_conflict=skipped_conflict,
        event_ids=retried_ids,
    )


__all__ = [
    "OutboxConflictError",
    "OutboxNotFoundError",
    "get_admin_overview",
    "list_outbox",
    "normalize_outbox_status_filter",
    "retry_all_dead_outbox",
    "retry_outbox",
    "serialize_outbox_event",
]
