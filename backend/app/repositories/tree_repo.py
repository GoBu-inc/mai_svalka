"""Репозиторий дерева знаний (`/tree/*`)."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models_knowledge import Department, Institute, Subject, Teacher
from ..services.material_scope import get_scoped_materials_cte

REVIEWS_IN_CARD = 20

_SUBJECT_SORT_ORDER: dict[str, str] = {
    "name": "s.canonical_name ASC, s.id ASC",
    "materials": "COALESCE(mat.cnt, 0) DESC, s.canonical_name ASC, s.id ASC",
}

_TEACHER_MATERIALS_SORT_ORDER: dict[str, str] = {
    "created_at": "created_at DESC, id DESC",
    "score": "score DESC, downloads DESC, created_at DESC, id DESC",
    "downloads": "downloads DESC, score DESC, created_at DESC, id DESC",
}


def _institutes_sql() -> str:
    cte = get_scoped_materials_cte()
    return f"""
WITH {cte},
dep AS (
    SELECT institute_id, count(*) AS cnt
    FROM departments
    WHERE institute_id IS NOT NULL
    GROUP BY institute_id
),
subj AS (
    SELECT d.institute_id, count(DISTINCT s.id) AS cnt
    FROM subjects s
    JOIN departments d ON d.id = s.department_id
    WHERE d.institute_id IS NOT NULL
    GROUP BY d.institute_id
),
teach AS (
    SELECT d.institute_id, count(*) AS cnt
    FROM teachers t
    JOIN departments d ON d.id = t.department_id
    WHERE d.institute_id IS NOT NULL
    GROUP BY d.institute_id
),
mat AS (
    SELECT institute_id,
           count(DISTINCT material_id) FILTER (WHERE is_origin)     AS origin_cnt,
           count(DISTINCT material_id) FILTER (WHERE NOT is_origin) AS shared_cnt
    FROM scoped_materials
    WHERE institute_id IS NOT NULL
    GROUP BY institute_id
)
SELECT i.id, i.number, i.name, i.short_name,
       COALESCE(dep.cnt, 0) AS departments_count,
       COALESCE(subj.cnt, 0) AS subjects_count,
       COALESCE(teach.cnt, 0) AS teachers_count,
       COALESCE(mat.origin_cnt, 0) AS origin_materials_count,
       COALESCE(mat.shared_cnt, 0) AS shared_materials_count,
       COALESCE(mat.origin_cnt, 0) + COALESCE(mat.shared_cnt, 0) AS materials_count
FROM institutes i
LEFT JOIN dep ON dep.institute_id = i.id
LEFT JOIN subj ON subj.institute_id = i.id
LEFT JOIN teach ON teach.institute_id = i.id
LEFT JOIN mat ON mat.institute_id = i.id
ORDER BY i.number
"""


def _institute_subjects_sql(sort: str = "name") -> str:
    cte = get_scoped_materials_cte()
    order_by = _SUBJECT_SORT_ORDER.get(sort, _SUBJECT_SORT_ORDER["name"])
    return f"""
WITH {cte},
inst_subjects AS (
    SELECT s.id
    FROM subjects s
    JOIN departments d ON d.id = s.department_id
    WHERE d.institute_id = :institute_id
    UNION
    SELECT e.subject_id
    FROM scoped_materials e
    WHERE e.institute_id = :institute_id AND e.subject_id IS NOT NULL
),
mat AS (
    SELECT subject_id, count(DISTINCT material_id) AS cnt
    FROM scoped_materials
    WHERE subject_id IS NOT NULL AND institute_id = :institute_id
    GROUP BY subject_id
),
dept_teach AS (
    SELECT d.id AS department_id, count(t.id) AS cnt
    FROM departments d
    JOIN teachers t ON t.department_id = d.id
    GROUP BY d.id
),
mat_teach AS (
    SELECT e.subject_id, e.teacher_id
    FROM scoped_materials e
    WHERE e.subject_id IS NOT NULL AND e.teacher_id IS NOT NULL
    GROUP BY e.subject_id, e.teacher_id
),
subj_teach AS (
    SELECT u.subject_id, count(DISTINCT u.teacher_id) AS cnt
    FROM (
        SELECT st.subject_id, st.teacher_id
        FROM subject_teachers st
        JOIN inst_subjects i ON i.id = st.subject_id
        UNION
        SELECT s.id AS subject_id, t.id AS teacher_id
        FROM subjects s
        JOIN inst_subjects i ON i.id = s.id
        JOIN teachers t ON t.department_id = s.department_id
        WHERE s.department_id IS NOT NULL
        UNION
        SELECT mt.subject_id, mt.teacher_id
        FROM mat_teach mt
        JOIN inst_subjects i ON i.id = mt.subject_id
    ) u
    GROUP BY u.subject_id
)
SELECT s.id, s.canonical_name, s.aliases, s.department_id,
       d.code AS department_code,
       COALESCE(st.cnt, 0) AS teachers_count,
       COALESCE(dept_teach.cnt, 0) AS department_teachers_count,
       COALESCE(mat.cnt, 0) AS materials_count
FROM subjects s
JOIN inst_subjects t ON t.id = s.id
LEFT JOIN departments d ON d.id = s.department_id
LEFT JOIN dept_teach ON dept_teach.department_id = s.department_id
LEFT JOIN subj_teach st ON st.subject_id = s.id
LEFT JOIN mat ON mat.subject_id = s.id
WHERE CAST(:pattern AS varchar) IS NULL
   OR lower(s.canonical_name) LIKE CAST(:pattern AS varchar) ESCAPE '\\'
   OR lower(CAST(s.aliases AS text)) LIKE CAST(:pattern AS varchar) ESCAPE '\\'
ORDER BY {order_by}
"""


_SUBJECT_TEACHERS_SQL = """
WITH mat AS (
    SELECT teacher_id, count(*) AS cnt
    FROM materials
    WHERE subject_id = :subject_id
      AND teacher_id IS NOT NULL
      AND moderation_status = 'approved'
      AND (CAST(:institute_id AS integer) IS NULL
           OR institute_id = CAST(:institute_id AS integer))
    GROUP BY teacher_id
),
json_match AS (
    SELECT t.id
    FROM teachers t
    WHERE t.subjects_json @> jsonb_build_array(CAST(:subject_name AS text))
),
same_dept AS (
    SELECT t.id
    FROM teachers t
    JOIN subjects s ON s.id = :subject_id
    WHERE s.department_id IS NOT NULL AND t.department_id = s.department_id
),
candidates AS (
    SELECT teacher_id AS id FROM mat
    UNION SELECT id FROM json_match
    UNION SELECT id FROM same_dept
)
SELECT t.id, t.full_name, t.surname, t.aliases, t.department_id,
       d.code AS department_code, i.number AS institute_number,
       t.teaching_style, t.strictness_score, t.reviews_count,
       COALESCE(mat.cnt, 0) AS materials_count,
       (t.profile_updated_at IS NOT NULL) AS has_profile
FROM teachers t
JOIN candidates c ON c.id = t.id
LEFT JOIN departments d ON d.id = t.department_id
LEFT JOIN institutes i ON i.id = d.institute_id
LEFT JOIN mat ON mat.teacher_id = t.id
ORDER BY COALESCE(mat.cnt, 0) DESC, t.full_name
LIMIT :lim
"""

_REVIEWS_SQL = """
SELECT id, source_url, raw_text, rating, review_date, created_at
FROM teacher_reviews
WHERE teacher_id = :teacher_id
  AND moderation_status = 'approved'
ORDER BY review_date DESC NULLS LAST, id DESC
LIMIT :lim
"""

_TEACHER_TABS_SQL = """
SELECT type, count(*) AS cnt
FROM materials
WHERE teacher_id = :teacher_id
  AND moderation_status = 'approved'
  AND (CAST(:subject_id AS integer) IS NULL OR subject_id = CAST(:subject_id AS integer))
GROUP BY type
"""


def _teacher_materials_sql(sort: str = "created_at") -> str:
    order_by = _TEACHER_MATERIALS_SORT_ORDER.get(
        sort, _TEACHER_MATERIALS_SORT_ORDER["created_at"]
    )
    return f"""
SELECT id, title, type, discipline, course, semester, score, downloads, created_at,
       count(*) OVER() AS total
FROM materials
WHERE teacher_id = :teacher_id
  AND moderation_status = 'approved'
  AND (CAST(:subject_id AS integer) IS NULL OR subject_id = CAST(:subject_id AS integer))
  AND (CAST(:material_type AS varchar) IS NULL OR type = CAST(:material_type AS varchar))
ORDER BY {order_by}
LIMIT :limit OFFSET :offset
"""


async def list_institute_nodes(db: AsyncSession) -> list[dict]:
    return [dict(r) for r in (await db.execute(text(_institutes_sql()))).mappings().all()]


async def institute_exists(db: AsyncSession, institute_id: int) -> bool:
    return (
        await db.execute(select(Institute.id).where(Institute.id == institute_id))
    ).scalar_one_or_none() is not None


async def subject_exists(db: AsyncSession, subject_id: int) -> bool:
    return (
        await db.execute(select(Subject.id).where(Subject.id == subject_id))
    ).scalar_one_or_none() is not None


async def teacher_exists(db: AsyncSession, teacher_id: int) -> bool:
    return (
        await db.execute(select(Teacher.id).where(Teacher.id == teacher_id))
    ).scalar_one_or_none() is not None


async def get_subject(db: AsyncSession, subject_id: int) -> Subject | None:
    return (
        await db.execute(select(Subject).where(Subject.id == subject_id))
    ).scalar_one_or_none()


async def list_institute_subjects(
    db: AsyncSession, *, institute_id: int, pattern: str | None, sort: str
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(
                text(_institute_subjects_sql(sort=sort)),
                {"institute_id": institute_id, "pattern": pattern},
            )
        )
        .mappings()
        .all()
    ]


async def list_subject_teachers(
    db: AsyncSession,
    *,
    subject_id: int,
    subject_name: str,
    institute_id: int | None,
    limit: int,
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(
                text(_SUBJECT_TEACHERS_SQL),
                {
                    "subject_id": subject_id,
                    "subject_name": subject_name,
                    "institute_id": institute_id,
                    "lim": limit,
                },
            )
        )
        .mappings()
        .all()
    ]


async def list_teacher_tabs(
    db: AsyncSession, teacher_id: int, subject_id: int | None
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(
                text(_TEACHER_TABS_SQL),
                {"teacher_id": teacher_id, "subject_id": subject_id},
            )
        )
        .mappings()
        .all()
    ]


async def get_teacher_card_bundle(
    db: AsyncSession, teacher_id: int, subject_id: int | None
):
    row = (
        await db.execute(
            select(Teacher, Department, Institute)
            .outerjoin(Department, Teacher.department_id == Department.id)
            .outerjoin(Institute, Department.institute_id == Institute.id)
            .where(Teacher.id == teacher_id)
        )
    ).first()
    if row is None:
        return None
    teacher, department, institute = row

    review_rows = [
        dict(r)
        for r in (
            await db.execute(
                text(_REVIEWS_SQL), {"teacher_id": teacher_id, "lim": REVIEWS_IN_CARD}
            )
        )
        .mappings()
        .all()
    ]
    tab_rows = await list_teacher_tabs(db, teacher_id, subject_id)

    dept_subjects: list[str] = []
    if teacher.department_id is not None:
        dept_subjects = list(
            (
                await db.execute(
                    text(
                        "SELECT DISTINCT canonical_name FROM subjects "
                        "WHERE department_id = :dep ORDER BY canonical_name LIMIT 8"
                    ),
                    {"dep": teacher.department_id},
                )
            )
            .scalars()
            .all()
        )
    mat_subjects = list(
        (
            await db.execute(
                text(
                    "SELECT DISTINCT discipline FROM materials "
                    "WHERE teacher_id = :tid AND discipline IS NOT NULL "
                    "AND moderation_status = 'approved' "
                    "ORDER BY discipline LIMIT 8"
                ),
                {"tid": teacher_id},
            )
        )
        .scalars()
        .all()
    )
    return teacher, department, institute, review_rows, tab_rows, dept_subjects, mat_subjects


async def list_teacher_materials(
    db: AsyncSession,
    *,
    teacher_id: int,
    subject_id: int | None,
    normalized_type: str | None,
    sort: str,
    page: int,
    page_size: int,
) -> list[dict]:
    return [
        dict(r)
        for r in (
            await db.execute(
                text(_teacher_materials_sql(sort=sort)),
                {
                    "teacher_id": teacher_id,
                    "subject_id": subject_id,
                    "material_type": normalized_type,
                    "limit": page_size,
                    "offset": (page - 1) * page_size,
                },
            )
        )
        .mappings()
        .all()
    ]
