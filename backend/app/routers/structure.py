"""API реальной структуры МАИ: Институт → Курс → Группа → Предмет → Преподаватели.

Фаза 7A. Данные — из `study_groups` + `group_subject_teachers` (агрегаты расписания),
счётчики материалов — из `materials` с тем же правилом «эффективного института»,
что и в `/tree/*`: `COALESCE(materials.institute_id, departments.institute_id предмета)`.

Старые эндпоинты `/tree/*` не меняются — этот роутер только добавляет новое дерево.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models_knowledge import Institute
from ..schemas_structure import (
    GroupListOut,
    GroupOut,
    GroupSubjectDetailOut,
    GroupSubjectOut,
    GroupSubjectsOut,
    InstituteStructureOut,
    MaterialBriefOut,
    SubjectShortOut,
    SubjectTeacherOut,
    TeacherBriefOut,
)
from ..services.like_utils import contains_pattern

from ..services.material_scope import get_scoped_materials_cte

router = APIRouter(prefix="/structure", tags=["structure"])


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


@router.get("/institutes", response_model=list[InstituteStructureOut])
async def list_institutes(db: AsyncSession = Depends(get_db)):
    """Институты (И1–И12, И14) со счётчиками групп/курсов/предметов/преподавателей/материалов."""
    rows = (await db.execute(text(_institutes_sql()))).mappings().all()
    return [
        InstituteStructureOut(
            **{**dict(row), "courses": [int(c) for c in (row["courses"] or [])]}
        )
        for row in rows
    ]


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
LIMIT :lim
"""


@router.get("/groups", response_model=GroupListOut)
async def list_groups(
    response: Response,
    q: str | None = Query(default=None, description="подстрока шифра: 211, М8О, 101БВ"),
    institute_id: int | None = Query(default=None, ge=1),
    course: int | None = Query(default=None, ge=1, le=6),
    level: str | None = Query(default=None, description="Б | БВ | С | СВ | М | А"),
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Поиск групп по институту/курсу/ступени и подстроке шифра (автокомплит)."""
    if institute_id is not None:
        exists = (
            await db.execute(select(Institute.id).where(Institute.id == institute_id))
        ).scalar_one_or_none()
        if exists is None:
            raise HTTPException(404, "Institute not found")

    raw = q.strip() if q and q.strip() else None
    pattern = contains_pattern(raw) if raw else None
    level_value = level.strip().upper() if level and level.strip() else None

    rows = (
        await db.execute(
            text(_GROUPS_SQL),
            {
                "institute_id": institute_id,
                "course": course,
                "level": level_value,
                "pattern": pattern,
                "lim": limit,
            },
        )
    ).mappings().all()

    items = [GroupOut(**{k: v for k, v in dict(row).items() if k != "total"}) for row in rows]
    total = int(rows[0]["total"]) if rows else 0
    response.headers["X-Total-Count"] = str(total)
    return GroupListOut(items=items, total=total)


async def _load_group(db: AsyncSession, group_id: int) -> GroupOut:
    """Группа по PK или 404 (общий помощник для вложенных экранов)."""
    row = (
        await db.execute(
            text(
                """
                SELECT g.id, g.code, g.institute_id, i.number AS institute_number,
                       g.course, g.group_no, g.level, g.form, g.enrollment_year, g.track_key
                FROM study_groups g
                LEFT JOIN institutes i ON i.id = g.institute_id
                WHERE g.id = :gid
                """
            ),
            {"gid": group_id},
        )
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "Group not found")
    return GroupOut(**dict(row))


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
WITH {get_scoped_materials_cte()}
SELECT subject_id, count(DISTINCT material_id) AS cnt
FROM scoped_materials
WHERE subject_id IS NOT NULL
  AND institute_id = CAST(:inst AS integer)
GROUP BY subject_id
"""


def _merge_lesson_types(target: set[str], values: list[str] | None) -> None:
    for value in values or []:
        text_value = str(value).strip()
        if text_value:
            target.add(text_value)


@router.get("/groups/{group_id}/subjects", response_model=GroupSubjectsOut)
async def list_group_subjects(group_id: int, db: AsyncSession = Depends(get_db)):
    """Предметы конкретной группы: типы занятий, преподаватели, материалы института."""
    group = await _load_group(db, group_id)

    rows = (
        await db.execute(text(_LINKS_SQL), {"gid": group_id})
    ).mappings().all()

    subjects: dict[int, dict] = {}
    for row in rows:
        item = subjects.setdefault(
            row["subject_id"],
            {"lesson_types": set(), "teachers": [], "teacher_ids": set()},
        )
        _merge_lesson_types(item["lesson_types"], row["lesson_types"])
        teacher_id = row["teacher_id"]
        if teacher_id is not None and teacher_id not in item["teacher_ids"]:
            item["teacher_ids"].add(teacher_id)
            item["teachers"].append(
                TeacherBriefOut(
                    id=int(teacher_id),
                    full_name=row["full_name"] or "—",
                    department_code=row["department_code"],
                    lesson_types=[str(x) for x in (row["lesson_types"] or [])],
                    reviews_count=int(row["reviews_count"] or 0),
                    has_profile=bool(row["has_profile"]),
                )
            )

    names: dict[int, tuple[str, int]] = {}
    if group.institute_id is not None:
        name_rows = (
            await db.execute(
                text(
                    "SELECT s.id, s.canonical_name FROM subjects s "
                    "WHERE s.id = ANY(CAST(:ids AS integer[]))"
                ),
                {"ids": list(subjects)},
            )
        ).all()
        names = {int(r[0]): (r[1], 0) for r in name_rows}
        for row in (
            await db.execute(
                text(_MATERIAL_COUNTS_SQL), {"inst": group.institute_id}
            )
        ).mappings().all():
            if int(row["subject_id"]) in names:
                name, _ = names[int(row["subject_id"])]
                names[int(row["subject_id"])] = (name, int(row["cnt"]))

    result: list[GroupSubjectOut] = []
    for subject_id, item in subjects.items():
        canonical_name, materials_count = names.get(subject_id, ("—", 0))
        result.append(
            GroupSubjectOut(
                subject_id=subject_id,
                canonical_name=canonical_name,
                lesson_types=sorted(item["lesson_types"]),
                teachers_count=len(item["teacher_ids"]),
                materials_count=materials_count,
                teachers=sorted(item["teachers"], key=lambda t: t.full_name),
            )
        )
    result.sort(key=lambda s: s.canonical_name)
    return GroupSubjectsOut(
        group=group,
        subjects=result,
        teachers_total=len({t.id for s in result for t in s.teachers}),
    )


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

_RELEVANT_MATERIALS_SQL = (
    _SUBJECT_MATERIALS_CTE
    + """
SELECT id, title, description, type, course, semester, score, created_at, teacher_id
FROM data WHERE priority <= 2
ORDER BY priority, score DESC, created_at DESC, id DESC
LIMIT 20
"""
)
_OTHER_MATERIALS_SQL = (
    _SUBJECT_MATERIALS_CTE
    + """
SELECT id, title, description, type, course, semester, score, created_at, teacher_id
FROM data WHERE priority >= 3
ORDER BY score DESC, created_at DESC, id DESC
LIMIT 10
"""
)
_OTHER_MATERIALS_COUNT_SQL = (
    _SUBJECT_MATERIALS_CTE + "SELECT count(*) AS cnt FROM data WHERE priority >= 3"
)


def _clean_aliases(canonical_name: str | None, aliases: list | None) -> list[str]:
    """Алиасы без повтора канонического названия (регистр/пробелы/ё не важны).

    Раньше «Дифференциальные уравнения» дублировали сами себя в подписи уровня 4.
    """
    def _norm(value: str) -> str:
        return " ".join(str(value).replace("ё", "е").replace("Ё", "Е").lower().split())

    canonical = _norm(canonical_name or "")
    result: list[str] = []
    seen: set[str] = set()
    for alias in aliases or []:
        text = str(alias).strip()
        key = _norm(text)
        if not text or key == canonical or key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _teacher_out(row, lesson_types: list[str] | None = None) -> SubjectTeacherOut:
    return SubjectTeacherOut(
        id=int(row["id"]),
        full_name=row["full_name"],
        department_code=row["department_code"],
        lesson_types=[str(x) for x in (lesson_types or [])],
        reviews_count=int(row["reviews_count"] or 0),
        has_profile=bool(row["has_profile"]),
        strictness_score=float(row["strictness_score"]) if row["strictness_score"] is not None else None,
        teaching_style=row["teaching_style"],
        official_url=row["official_url"],
        department_name=row["department_name"],
        institute_number=row["institute_number"],
    )


def _material_out(row) -> MaterialBriefOut:
    return MaterialBriefOut(
        id=int(row["id"]),
        title=row["title"],
        description=row["description"],
        type=row["type"],
        course=row["course"],
        semester=row["semester"],
        score=int(row["score"] or 0),
        created_at=row["created_at"],
        teacher_id=row["teacher_id"],
    )


@router.get("/groups/{group_id}/subjects/{subject_id}", response_model=GroupSubjectDetailOut)
async def get_group_subject(
    group_id: int, subject_id: int, db: AsyncSession = Depends(get_db)
):
    """Экран предмета в контексте группы: преподаватели, спойлеры, материалы.

    `relevant_materials` отсортированы по приоритету: преподаватель группы →
    тот же институт + курс → тот же институт. Материалы других институтов
    отдаются отдельно (`other_materials`), чтобы UI честно писал
    «программа может отличаться».
    """
    from app.services.subject_alias_cache import resolve_subject_redirect

    group = await _load_group(db, group_id)
    subject_id = await resolve_subject_redirect(db, subject_id) or subject_id

    subject_row = (
        await db.execute(
            text("SELECT id, canonical_name, aliases FROM subjects WHERE id = :sid"),
            {"sid": subject_id},
        )
    ).mappings().first()
    if subject_row is None:
        raise HTTPException(404, "Subject not found")

    taught = (
        await db.execute(
            text(
                "SELECT 1 FROM group_subject_teachers "
                "WHERE group_id = :gid AND subject_id = :sid LIMIT 1"
            ),
            {"gid": group_id, "sid": subject_id},
        )
    ).first()
    if taught is None:
        raise HTTPException(404, "Subject is not taught in this group")

    group_rows = (
        await db.execute(
            text(_GROUP_TEACHERS_SQL), {"gid": group_id, "sid": subject_id}
        )
    ).mappings().all()
    group_teachers = [_teacher_out(row, row["lesson_types"]) for row in group_rows]
    exclude_ids = [teacher.id for teacher in group_teachers]

    inst_rows = (
        await db.execute(
            text(_INSTITUTE_TEACHERS_SQL),
            {
                "sid": subject_id,
                "inst": group.institute_id,
                "exclude": exclude_ids,
            },
        )
    ).mappings().all()

    params = {
        "sid": subject_id,
        "tids": exclude_ids,
        "inst": group.institute_id,
        "course": group.course,
    }
    relevant_rows = (await db.execute(text(_RELEVANT_MATERIALS_SQL), params)).mappings().all()
    other_rows = (await db.execute(text(_OTHER_MATERIALS_SQL), params)).mappings().all()
    other_count = int(
        (await db.execute(text(_OTHER_MATERIALS_COUNT_SQL), params)).scalar_one() or 0
    )

    return GroupSubjectDetailOut(
        group=group,
        subject=SubjectShortOut(
            id=int(subject_row["id"]),
            canonical_name=subject_row["canonical_name"],
            aliases=_clean_aliases(subject_row["canonical_name"], subject_row["aliases"]),
        ),
        group_teachers=group_teachers,
        institute_teachers=[_teacher_out(row) for row in inst_rows],
        relevant_materials=[_material_out(row) for row in relevant_rows],
        other_materials_count=other_count,
        other_materials=[_material_out(row) for row in other_rows],
    )




