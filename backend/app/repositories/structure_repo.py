"""Репозиторий реальной структуры МАИ (`/structure/*`)."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models_knowledge import Institute
from ..services.material_scope import get_scoped_materials_cte


def _institutes_sql() -> str:
    cte = get_scoped_materials_cte()
    return f"""
WITH {cte},
grp AS (
    SELECT institute_id,
           count(*) AS cnt,
           array_agg(DISTINCT course ORDER BY course) AS courses
    FROM study_groups
    WHERE is_active
    GROUP BY institute_id
),
gst_agg AS (
    SELECT g.institute_id,
           count(DISTINCT gst.subject_id) AS subjects_count,
           count(DISTINCT gst.teacher_id) AS teachers_count
    FROM group_subject_teachers gst
    JOIN study_groups g ON g.id = gst.group_id
    GROUP BY g.institute_id
),
mat AS (
    SELECT institute_id,
           count(DISTINCT material_id) FILTER (WHERE is_origin)     AS origin_cnt,
           count(DISTINCT material_id) FILTER (WHERE NOT is_origin) AS shared_cnt
    FROM scoped_materials
    WHERE institute_id IS NOT NULL
    GROUP BY institute_id
)
SELECT i.id, i.number, i.name, i.short_name, i.kind, i.is_active_schedule,
       COALESCE(grp.cnt, 0) AS groups_count,
       COALESCE(grp.courses, ARRAY[]::integer[]) AS courses,
       COALESCE(gst_agg.subjects_count, 0) AS subjects_count,
       COALESCE(gst_agg.teachers_count, 0) AS teachers_count,
       COALESCE(mat.origin_cnt, 0) AS origin_materials_count,
       COALESCE(mat.shared_cnt, 0) AS shared_materials_count,
       COALESCE(mat.origin_cnt, 0) + COALESCE(mat.shared_cnt, 0) AS materials_count
FROM institutes i
LEFT JOIN grp ON grp.institute_id = i.id
LEFT JOIN gst_agg ON gst_agg.institute_id = i.id
LEFT JOIN mat ON mat.institute_id = i.id
ORDER BY i.number
"""


_GROUPS_SQL = """
SELECT g.id, g.code, g.institute_id, i.number AS institute_number,
       g.course, g.group_no, g.level, g.form, g.enrollment_year, g.track_key,
       count(*) OVER() AS total
FROM study_groups g
LEFT JOIN institutes i ON i.id = g.institute_id
WHERE (CAST(:institute_id AS integer) IS NULL OR g.institute_id = CAST(:institute_id AS integer))
  AND (CAST(:course AS integer) IS NULL OR g.course = CAST(:course AS integer))
  AND (CAST(:level AS varchar) IS NULL OR g.level = CAST(:level AS varchar))
  AND (CAST(:pattern AS varchar) IS NULL
       OR g.code ILIKE CAST(:pattern AS varchar) ESCAPE '\\')
ORDER BY g.code
LIMIT :lim OFFSET :off
"""

_GROUPS_COUNT_SQL = """
SELECT count(*)
FROM study_groups g
WHERE (CAST(:institute_id AS integer) IS NULL OR g.institute_id = CAST(:institute_id AS integer))
  AND (CAST(:course AS integer) IS NULL OR g.course = CAST(:course AS integer))
  AND (CAST(:level AS varchar) IS NULL OR g.level = CAST(:level AS varchar))
  AND (CAST(:pattern AS varchar) IS NULL
       OR g.code ILIKE CAST(:pattern AS varchar) ESCAPE '\\')
"""

_GROUP_BY_ID_SQL = """
SELECT g.id, g.code, g.institute_id, i.number AS institute_number,
       g.course, g.group_no, g.level, g.form, g.enrollment_year, g.track_key
FROM study_groups g
LEFT JOIN institutes i ON i.id = g.institute_id
WHERE g.id = :gid
"""

_LINKS_SQL = """
SELECT gst.subject_id, gst.teacher_id, gst.lesson_types,
       t.full_name, d.code AS department_code, t.reviews_count,
       (t.profile_updated_at IS NOT NULL) AS has_profile
FROM group_subject_teachers gst
LEFT JOIN teachers t ON t.id = gst.teacher_id
LEFT JOIN departments d ON d.id = t.department_id
WHERE gst.group_id = :gid
"""

_MATERIAL_COUNTS_SQL = f"""
WITH {get_scoped_materials_cte(institute_param="CAST(:inst AS integer)")}
SELECT subject_id, count(DISTINCT material_id) AS cnt
FROM scoped_materials
WHERE subject_id IS NOT NULL
GROUP BY subject_id
"""

_TEACHER_SELECT = """
SELECT t.id, t.full_name, d.code AS department_code, t.reviews_count,
       (t.profile_updated_at IS NOT NULL) AS has_profile,
       t.strictness_score, t.teaching_style, t.official_url,
       d.name AS department_name, i.number AS institute_number
"""

_GROUP_TEACHERS_SQL = (
    _TEACHER_SELECT.replace(
        "d.name AS department_name, i.number AS institute_number",
        "d.name AS department_name, i.number AS institute_number, gst.lesson_types",
    )
    + """
FROM group_subject_teachers gst
JOIN teachers t ON t.id = gst.teacher_id
LEFT JOIN departments d ON d.id = t.department_id
LEFT JOIN institutes i ON i.id = d.institute_id
WHERE gst.group_id = :gid AND gst.subject_id = :sid
ORDER BY t.full_name
"""
)

_INSTITUTE_TEACHERS_SQL = (
    _TEACHER_SELECT
    + """
FROM teachers t
JOIN (
    SELECT gst.teacher_id AS id
    FROM group_subject_teachers gst
    JOIN study_groups g ON g.id = gst.group_id
    WHERE gst.subject_id = :sid
      AND g.institute_id = CAST(:inst AS integer)
      AND gst.teacher_id IS NOT NULL
    UNION
    SELECT t2.id
    FROM teachers t2
    JOIN subjects s2 ON s2.id = :sid AND t2.department_id = s2.department_id
    JOIN departments d2 ON d2.id = t2.department_id
    WHERE d2.institute_id = CAST(:inst AS integer)
) cand ON cand.id = t.id
LEFT JOIN departments d ON d.id = t.department_id
LEFT JOIN institutes i ON i.id = d.institute_id
WHERE NOT (t.id = ANY(CAST(:exclude AS integer[])))
ORDER BY t.reviews_count DESC, t.full_name
LIMIT 30
"""
)

_SUBJECT_MATERIALS_CTE = """
WITH data AS (
    SELECT m.id, m.title, m.description, m.type, m.course, m.semester, m.score, m.created_at, m.teacher_id,
           CASE
             WHEN m.teacher_id = ANY(CAST(:tids AS integer[])) THEN 0
             WHEN m.origin_institute_id = CAST(:inst AS integer)
                  AND m.course = CAST(:course AS integer) THEN 1
             WHEN m.origin_institute_id = CAST(:inst AS integer) THEN 2
             WHEN EXISTS (
                 SELECT 1 FROM material_applicability ma
                 WHERE ma.material_id = m.id
                   AND ma.scope_type = 'institute'
                   AND ma.institute_id = CAST(:inst AS integer)
                   AND ma.match_kind IN ('exact_teacher', 'same_department', 'same_program', 'cross_institute_similar')
             ) THEN 2
             ELSE 3
           END AS priority
    FROM materials m
    WHERE m.subject_id = :sid AND m.status = 'ready'
      AND m.moderation_status = 'approved'
)
"""

_GROUP_SUBJECT_MATERIALS_SQL = (
    _SUBJECT_MATERIALS_CTE
    + """,
ranked AS (
    SELECT id, title, description, type, course, semester, score, created_at, teacher_id, priority,
           CASE
             WHEN priority <= 2 THEN ROW_NUMBER() OVER (
                 PARTITION BY (priority <= 2) ORDER BY priority, score DESC, created_at DESC, id DESC
             )
             ELSE ROW_NUMBER() OVER (
                 PARTITION BY (priority <= 2) ORDER BY score DESC, created_at DESC, id DESC
             )
           END AS rn,
           count(*) FILTER (WHERE priority >= 3) OVER () AS other_total
    FROM data
)
SELECT id, title, description, type, course, semester, score, created_at, teacher_id, priority, other_total
FROM ranked
WHERE (priority <= 2 AND rn <= 20) OR (priority >= 3 AND rn <= 10)
ORDER BY priority, score DESC, created_at DESC, id DESC
"""
)


async def list_institutes(db: AsyncSession) -> list[dict]:
    return [dict(r) for r in (await db.execute(text(_institutes_sql()))).mappings().all()]


async def institute_exists(db: AsyncSession, institute_id: int) -> bool:
    found = (
        await db.execute(select(Institute.id).where(Institute.id == institute_id))
    ).scalar_one_or_none()
    return found is not None


async def list_groups(
    db: AsyncSession,
    *,
    institute_id: int | None,
    course: int | None,
    level: str | None,
    pattern: str | None,
    limit: int,
    offset: int = 0,
) -> list[dict]:
    rows = (
        await db.execute(
            text(_GROUPS_SQL),
            {
                "institute_id": institute_id,
                "course": course,
                "level": level,
                "pattern": pattern,
                "lim": limit,
                "off": max(0, int(offset)),
            },
        )
    ).mappings().all()
    return [dict(r) for r in rows]


async def count_groups(
    db: AsyncSession,
    *,
    institute_id: int | None,
    course: int | None,
    level: str | None,
    pattern: str | None,
) -> int:
    return int(
        (
            await db.execute(
                text(_GROUPS_COUNT_SQL),
                {
                    "institute_id": institute_id,
                    "course": course,
                    "level": level,
                    "pattern": pattern,
                },
            )
        ).scalar_one()
        or 0
    )


async def get_group_row(db: AsyncSession, group_id: int) -> dict | None:
    row = (await db.execute(text(_GROUP_BY_ID_SQL), {"gid": group_id})).mappings().first()
    return dict(row) if row is not None else None


async def list_group_links(db: AsyncSession, group_id: int) -> list[dict]:
    return [dict(r) for r in (await db.execute(text(_LINKS_SQL), {"gid": group_id})).mappings().all()]


async def list_subject_names(db: AsyncSession, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT s.id, s.canonical_name FROM subjects s "
                "WHERE s.id = ANY(CAST(:ids AS integer[]))"
            ),
            {"ids": ids},
        )
    ).all()
    return {int(r[0]): r[1] for r in rows}


async def list_subject_material_counts(db: AsyncSession, institute_id: int) -> dict[int, int]:
    rows = (
        await db.execute(text(_MATERIAL_COUNTS_SQL), {"inst": institute_id})
    ).mappings().all()
    return {int(r["subject_id"]): int(r["cnt"]) for r in rows}


async def get_subject_row(db: AsyncSession, subject_id: int) -> dict | None:
    row = (
        await db.execute(
            text("SELECT id, canonical_name, aliases FROM subjects WHERE id = :sid"),
            {"sid": subject_id},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def is_subject_taught_in_group(
    db: AsyncSession, group_id: int, subject_id: int
) -> bool:
    found = (
        await db.execute(
            text(
                "SELECT 1 FROM group_subject_teachers "
                "WHERE group_id = :gid AND subject_id = :sid LIMIT 1"
            ),
            {"gid": group_id, "sid": subject_id},
        )
    ).first()
    return found is not None


async def list_group_subject_teachers(
    db: AsyncSession, group_id: int, subject_id: int
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(text(_GROUP_TEACHERS_SQL), {"gid": group_id, "sid": subject_id})
        )
        .mappings()
        .all()
    ]


async def list_institute_subject_teachers(
    db: AsyncSession,
    *,
    subject_id: int,
    institute_id: int | None,
    exclude_ids: list[int],
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(
                text(_INSTITUTE_TEACHERS_SQL),
                {"sid": subject_id, "inst": institute_id, "exclude": exclude_ids},
            )
        )
        .mappings()
        .all()
    ]


async def list_group_subject_materials(
    db: AsyncSession,
    *,
    subject_id: int,
    teacher_ids: list[int],
    institute_id: int | None,
    course: int,
) -> tuple[list[dict], list[dict], int]:
    params = {
        "sid": subject_id,
        "tids": teacher_ids,
        "inst": institute_id,
        "course": course,
    }
    rows = (
        await db.execute(text(_GROUP_SUBJECT_MATERIALS_SQL), params)
    ).mappings().all()
    relevant: list[dict] = []
    other: list[dict] = []
    other_count = 0
    for r in rows:
        item = dict(r)
        prio = int(item.pop("priority", 0))
        ot = int(item.pop("other_total", 0) or 0)
        if ot > other_count:
            other_count = ot
        if prio <= 2:
            relevant.append(item)
        else:
            other.append(item)
    return relevant, other, other_count
