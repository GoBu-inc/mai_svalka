"""Публичная сводка стенда: `GET /stats` (P1-6 аудита 12.12.2026).

Зачем: на главной и в дереве были захардкожены числа («1495 преподавателей»,
«286+ досье»). Теперь UI берёт цифры только отсюда — один SQL-запрос, без кэша,
поэтому значения совпадают с PostgreSQL 1-в-1.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..schemas import StatsOut

router = APIRouter(tags=["stats"])

_STATS_SQL = """
SELECT (SELECT count(*) FROM materials WHERE moderation_status = 'approved')
           AS materials,
       (SELECT count(*) FROM teachers) AS teachers,
       (SELECT count(*) FROM teachers WHERE profile_updated_at IS NOT NULL)
           AS teachers_with_profile,
       -- L-1: только институты с активным расписанием (без неактивного И12),
       -- чтобы главная и /tree показывали одно и то же число (12).
       (SELECT count(*) FROM institutes WHERE coalesce(is_active_schedule, true))
           AS institutes,
       (SELECT count(*) FROM knowledge_articles) AS articles
"""


@router.get("/stats", response_model=StatsOut, summary="Счётчики стенда для UI")
async def get_stats(db: AsyncSession = Depends(get_db)) -> StatsOut:
    row = (await db.execute(text(_STATS_SQL))).mappings().one()
    return StatsOut(**dict(row))
