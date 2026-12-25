"""Репозиторий публичных счётчиков стенда (`GET /stats`)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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


async def get_public_stats(db: AsyncSession) -> dict:
    row = (await db.execute(text(_STATS_SQL))).mappings().one()
    return dict(row)
