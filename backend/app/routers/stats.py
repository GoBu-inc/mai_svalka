"""Публичная сводка стенда: `GET /stats`."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import stats_repo
from ..schemas import StatsOut

router = APIRouter(tags=["stats"])


@router.get("/stats", response_model=StatsOut, summary="Счётчики стенда для UI")
async def get_stats(db: AsyncSession = Depends(get_db)) -> StatsOut:
    return StatsOut(**(await stats_repo.get_public_stats(db)))
