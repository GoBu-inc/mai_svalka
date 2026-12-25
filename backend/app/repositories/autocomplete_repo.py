"""Репозиторий автодополнения справочников (`GET /autocomplete`)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..services.like_utils import LIKE_ESCAPE


async def search_institutes(
    db: AsyncSession, *, pattern: str, exact: str, limit: int
) -> list[dict]:
    sql = (
        "SELECT id, number, name, short_name FROM institutes "
        "WHERE (:pattern = '%%' OR name ILIKE :pattern ESCAPE :esc "
        "OR coalesce(short_name,'') ILIKE :pattern ESCAPE :esc "
        "OR number::text = :exact) "
        "ORDER BY number LIMIT :lim"
    )
    rows = (
        await db.execute(
            text(sql),
            {"pattern": pattern, "esc": LIKE_ESCAPE, "exact": exact, "lim": limit},
        )
    ).mappings().all()
    return [dict(row) for row in rows]


async def search_subjects_all(db: AsyncSession, *, limit: int) -> list[dict]:
    sql = (
        "SELECT s.id, s.canonical_name, d.code AS department_code "
        "FROM subjects s LEFT JOIN departments d ON d.id = s.department_id "
        "ORDER BY s.canonical_name LIMIT :lim"
    )
    rows = (await db.execute(text(sql), {"lim": limit})).mappings().all()
    return [dict(row) for row in rows]


async def search_subjects_fuzzy(
    db: AsyncSession, *, q_norm: str, pattern: str, limit: int
) -> list[dict]:
    await db.execute(text("SELECT set_config('pg_trgm.similarity_threshold', '0.45', true)"))
    sql = (
        "WITH matched AS ("
        "  SELECT DISTINCT ON (s.id) s.id, s.canonical_name, d.code AS department_code, "
        "         sa.alias, sa.priority, "
        "         CASE WHEN sa.alias_norm = :q_norm THEN 2 "
        "              WHEN sa.alias_norm LIKE :prefix THEN 1 "
        "              ELSE 0 END AS match_rank, "
        "         similarity(sa.alias_norm, :q_norm) AS sim "
        "  FROM subject_aliases sa "
        "  JOIN subjects s ON s.id = sa.subject_id "
        "  LEFT JOIN departments d ON d.id = s.department_id "
        "  WHERE sa.alias_norm LIKE :prefix OR sa.alias_norm % :q_norm "
        "     OR s.canonical_name ILIKE :pattern ESCAPE :esc "
        "  ORDER BY s.id, match_rank DESC, sa.priority DESC, sim DESC"
        ") "
        "SELECT id, canonical_name, department_code, alias "
        "FROM matched "
        "ORDER BY match_rank DESC, priority DESC, sim DESC, canonical_name "
        "LIMIT :lim"
    )
    rows = (
        await db.execute(
            text(sql),
            {
                "q_norm": q_norm,
                "prefix": f"{q_norm}%",
                "pattern": pattern,
                "esc": LIKE_ESCAPE,
                "lim": limit,
            },
        )
    ).mappings().all()
    return [dict(row) for row in rows]


async def search_teachers(db: AsyncSession, *, pattern: str, limit: int) -> list[dict]:
    sql = (
        "SELECT t.id, t.full_name, d.code AS department_code "
        "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
        "WHERE (:pattern = '%%' OR t.full_name ILIKE :pattern ESCAPE :esc) "
        "ORDER BY t.full_name LIMIT :lim"
    )
    rows = (
        await db.execute(text(sql), {"pattern": pattern, "esc": LIKE_ESCAPE, "lim": limit})
    ).mappings().all()
    return [dict(row) for row in rows]


async def search_groups(db: AsyncSession, *, pattern: str, limit: int) -> list[dict]:
    sql = (
        "SELECT g.id, g.code, g.course, g.institute_id FROM study_groups g "
        "WHERE (:pattern = '%%' OR g.code ILIKE :pattern ESCAPE :esc) "
        "ORDER BY g.code LIMIT :lim"
    )
    rows = (
        await db.execute(text(sql), {"pattern": pattern, "esc": LIKE_ESCAPE, "lim": limit})
    ).mappings().all()
    return [dict(row) for row in rows]
