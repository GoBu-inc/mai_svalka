"""Операционные админ-ручки: сводка `/admin/overview` и Outbox DLQ `/admin/outbox/*` (Трек B.5)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_admin
from ..schemas import NonNegInt32, PositiveInt32
from ..schemas_api import (
    AdminOverviewOut,
    OutboxEventOut,
    OutboxListOut,
    OutboxRetryAllIn,
    OutboxRetryAllOut,
)
from ..services import admin_ops_service

router = APIRouter(
    prefix="/admin",
    tags=["admin-ops"],
    dependencies=[Depends(require_admin)],
)


@router.get(
    "/overview",
    response_model=AdminOverviewOut,
    summary="Сводка счётчиков админки и текущих квот DeepSeek (проверка токена)",
)
async def admin_overview(db: AsyncSession = Depends(get_db)):
    return await admin_ops_service.get_admin_overview(db)


@router.get(
    "/outbox",
    response_model=OutboxListOut,
    summary="Список событий Transactional Outbox (DLQ / активные / завершённые)",
)
async def list_outbox_events(
    outbox_status: str = Query(
        default="dead",
        alias="status",
        max_length=32,
        description="all|pending|claimed|processing|done|dead",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await admin_ops_service.list_outbox(
            db, status=outbox_status, limit=limit, offset=offset
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/outbox/retry-all-dead",
    response_model=OutboxRetryAllOut,
    summary="Пакетный возврат dead-событий Outbox в статус pending",
)
async def retry_all_dead_outbox(
    payload: OutboxRetryAllIn | None = None,
    db: AsyncSession = Depends(get_db),
):
    limit = payload.limit if payload is not None else 100
    return await admin_ops_service.retry_all_dead_outbox(db, limit=limit)


@router.post(
    "/outbox/{event_id}/retry",
    response_model=OutboxEventOut,
    summary="Повторная постановка события Outbox в статус pending",
)
async def retry_outbox_event(
    event_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await admin_ops_service.retry_outbox(db, event_id)
    except admin_ops_service.OutboxNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except admin_ops_service.OutboxConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


__all__ = ["router"]
