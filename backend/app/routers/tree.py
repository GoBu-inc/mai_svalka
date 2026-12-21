"""API дерева знаний: Институт → Предмет → Преподаватель → Категории материалов.

Все счётчики считаются SQL-агрегатами (`GROUP BY`/CTE) — один запрос на эндпоинт,
никаких запросов в цикле (N+1). В карточке преподавателя вкладки строятся одним
`GROUP BY type`, поэтому пустые категории физически не попадают в ответ.

Применимость и счётчики институтов (W2-05, Проект C.1/C.3) вычисляются через
единый сервис `app.services.material_scope` (`origin_materials_count` +
`shared_materials_count`, без `COALESCE(materials.institute_id, departments.institute_id)`),
а преподаватели предметов берутся из материализованной проекции `subject_teachers`.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models_knowledge import Department, Institute, Subject, Teacher
from ..schemas_knowledge import (
    InstituteNodeOut,
    MaterialTabOut,
    SubjectNodeOut,
    TeacherCardOut,
    TeacherMaterialOut,
    TeacherMaterialsOut,
    TeacherNodeOut,
    TeacherReviewOut,
)
from ..services.censorship import censor_mask
from ..services.like_utils import escape_like
from ..services.material_types import MATERIAL_TYPE_LABELS, normalize_material_type, type_label
from ..services.privacy import mask_contacts
from ..services.public_sanitize import (
    sanitize_official_url,
    sanitize_review_source_url,
    sanitize_review_text,
    sanitize_teacher_list,
    sanitize_teacher_text,
)

router = APIRouter(prefix="/tree", tags=["tree"])

from ..services.material_scope import get_scoped_materials_cte

REVIEWS_IN_CARD = 20
_TAB_ORDER = {name: index for index, name in enumerate(MATERIAL_TYPE_LABELS)}


# --- 1. Институты ------------------------------------------------------------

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


@router.get("/institutes", response_model=list[InstituteNodeOut])
async def list_institute_nodes(db: AsyncSession = Depends(get_db)):
    """Все институты (1..12, 14) со счётчиками кафедр/предметов/преподавателей/материалов."""
    rows = (await db.execute(text(_institutes_sql()))).mappings().all()
    return [InstituteNodeOut(**dict(row)) for row in rows]


# --- 2. Предметы института ---------------------------------------------------

_SUBJECT_SORT_ORDER: dict[str, str] = {
    "name": "s.canonical_name ASC, s.id ASC",
    "materials": "COALESCE(mat.cnt, 0) DESC, s.canonical_name ASC, s.id ASC",
}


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


@router.get("/institutes/{institute_id}/subjects", response_model=list[SubjectNodeOut])
async def list_institute_subjects(
    institute_id: int,
    q: str | None = Query(default=None, description="фильтр по названию/алиасам"),
    sort: Literal["name", "materials"] = Query(
        default="name", description="Сортировка: name|materials"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Предметы института (через кафедры института ИЛИ материалы с этим институтом).

    `teachers_count` — реальное число преподавателей предмета (кафедра +
    `subjects_json` + материалы), `department_teachers_count` оставлен для
    обратной совместимости.
    """
    exists = (
        await db.execute(select(Institute.id).where(Institute.id == institute_id))
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(404, "Institute not found")

    raw = q.strip().lower() if q and q.strip() else None
    pattern = f"%{escape_like(raw)}%" if raw else None
    rows = (
        await db.execute(
            text(_institute_subjects_sql(sort=sort)),
            {"institute_id": institute_id, "pattern": pattern},
        )
    ).mappings().all()

    result: list[SubjectNodeOut] = []
    for row in rows:
        data = dict(row)
        data["aliases"] = sanitize_teacher_list(data.get("aliases"))
        data["teaching_style"] = sanitize_teacher_text(data.get("teaching_style"))
        result.append(SubjectNodeOut(**data))
    return result


# --- 3. Преподаватели предмета ----------------------------------------------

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


@router.get("/subjects/{subject_id}/teachers", response_model=list[TeacherNodeOut])
async def list_subject_teachers(
    subject_id: int,
    response: Response,
    institute_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=500),
    page: int = Query(default=1, ge=1),
    page_size: int | None = Query(
        default=None, ge=1, le=500, description="размер страницы (по умолчанию = limit)"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Преподаватели предмета: по материалам, по `subjects_json` и по кафедре предмета.

    Формат ответа — прежний список (обратная совместимость), пагинация через
    `page`/`page_size`, общее количество — в заголовке `X-Total-Count`
    (он же проброшен в CORS `expose_headers`). `total` ограничен сверху `limit`.
    """
    from app.services.subject_alias_cache import resolve_subject_redirect

    subject_id = await resolve_subject_redirect(db, subject_id) or subject_id
    subject = (
        await db.execute(select(Subject).where(Subject.id == subject_id))
    ).scalar_one_or_none()
    if subject is None:
        raise HTTPException(404, "Subject not found")
    if institute_id is not None:
        institute = (
            await db.execute(select(Institute.id).where(Institute.id == institute_id))
        ).scalar_one_or_none()
        if institute is None:
            raise HTTPException(404, "Institute not found")

    rows = (
        await db.execute(
            text(_SUBJECT_TEACHERS_SQL),
            {
                "subject_id": subject_id,
                "subject_name": subject.canonical_name,
                "institute_id": institute_id,
                "lim": limit,
            },
        )
    ).mappings().all()

    result: list[TeacherNodeOut] = []
    for row in rows:
        data = dict(row)
        data["aliases"] = sanitize_teacher_list(data.get("aliases"))
        data["teaching_style"] = sanitize_teacher_text(data.get("teaching_style"))
        if data.get("strictness_score") is not None:
            data["strictness_score"] = float(data["strictness_score"])
        result.append(TeacherNodeOut(**data))

    total = len(result)
    size = page_size or limit
    start = (page - 1) * size
    response.headers["X-Total-Count"] = str(total)
    return result[start : start + size]


# --- 4. Карточка преподавателя ----------------------------------------------

_REVIEWS_SQL = """
SELECT id, source_url, raw_text, rating, review_date, created_at
FROM teacher_reviews
WHERE teacher_id = :teacher_id
  AND moderation_status = 'approved'
ORDER BY review_date DESC NULLS LAST, id DESC
LIMIT :lim
"""

# Один `GROUP BY type` → в `tabs` попадают только непустые категории.
_TEACHER_TABS_SQL = """
SELECT type, count(*) AS cnt
FROM materials
WHERE teacher_id = :teacher_id
  AND moderation_status = 'approved'
  AND (CAST(:subject_id AS integer) IS NULL OR subject_id = CAST(:subject_id AS integer))
GROUP BY type
"""


async def _ensure_subject_exists(db: AsyncSession, subject_id: int) -> None:
    exists = (
        await db.execute(select(Subject.id).where(Subject.id == subject_id))
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(404, "Subject not found")


async def _teacher_tabs(
    db: AsyncSession, teacher_id: int, subject_id: int | None
) -> list[MaterialTabOut]:
    rows = (
        await db.execute(
            text(_TEACHER_TABS_SQL),
            {"teacher_id": teacher_id, "subject_id": subject_id},
        )
    ).mappings().all()
    tabs = [
        MaterialTabOut(type=row["type"], label=type_label(row["type"]), count=int(row["cnt"]))
        for row in rows
        if int(row["cnt"]) > 0
    ]
    tabs.sort(key=lambda tab: (_TAB_ORDER.get(tab.type, 99), tab.type))
    return tabs


@router.get("/teachers/{teacher_id}/card", response_model=TeacherCardOut)
async def get_teacher_card(
    teacher_id: int,
    subject_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
):
    """Полное досье + динамический список только непустых вкладок материалов."""
    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        await _ensure_subject_exists(db, subject_id)

    row = (
        await db.execute(
            select(Teacher, Department, Institute)
            .outerjoin(Department, Teacher.department_id == Department.id)
            .outerjoin(Institute, Department.institute_id == Institute.id)
            .where(Teacher.id == teacher_id)
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Teacher not found")
    teacher, department, institute = row

    review_rows = (
        await db.execute(
            text(_REVIEWS_SQL), {"teacher_id": teacher_id, "lim": REVIEWS_IN_CARD}
        )
    ).mappings().all()
    tabs = await _teacher_tabs(db, teacher_id, subject_id)

    # Предметы для чипсов: subjects_json (ИИ-досье) + кафедра преподавателя +
    # дисциплины его материалов. В `teacher_reviews` колонки `subject` нет.
    subjects: list[str] = [
        str(name).strip() for name in (teacher.subjects_json or []) if str(name).strip()
    ]
    if teacher.department_id is not None:
        subjects.extend(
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
    subjects.extend(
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
    subjects = sanitize_teacher_list(subjects)[:8]

    return TeacherCardOut(
        id=teacher.id,
        full_name=teacher.full_name,
        surname=teacher.surname,
        aliases=sanitize_teacher_list(teacher.aliases),
        department_id=teacher.department_id,
        department_code=department.code if department else None,
        department_name=department.name if department else None,
        subjects=subjects,
        institute_id=institute.id if institute else None,
        institute_number=institute.number if institute else None,
        academic_degree=teacher.academic_degree,
        official_url=sanitize_official_url(teacher.official_url),
        teaching_style=sanitize_teacher_text(teacher.teaching_style),
        strictness_score=(
            float(teacher.strictness_score) if teacher.strictness_score is not None else None
        ),
        requirements_summary=sanitize_teacher_text(teacher.requirements_summary),
        exam_tips=sanitize_teacher_text(teacher.exam_tips),
        reviews_count=teacher.reviews_count or 0,
        reviews=[
            TeacherReviewOut(
                id=r["id"],
                source_url=sanitize_review_source_url(r["source_url"]),
                # Пакет C / W1-01b: контакты, мат, паспорта, студбилеты и шифры групп маскируются.
                raw_text=sanitize_review_text(censor_mask(mask_contacts(r["raw_text"] or ""))),
                rating=r["rating"],
                review_date=r["review_date"],
                created_at=r["created_at"],
            )
            for r in review_rows
        ],
        tabs=tabs,
        materials_total=sum(tab.count for tab in tabs),
        subject_id=subject_id,
        profile_updated_at=teacher.profile_updated_at,
    )


# --- 5. Материалы вкладки преподавателя -------------------------------------

_TEACHER_MATERIALS_SORT_ORDER: dict[str, str] = {
    "created_at": "created_at DESC, id DESC",
    "score": "score DESC, downloads DESC, created_at DESC, id DESC",
    "downloads": "downloads DESC, score DESC, created_at DESC, id DESC",
}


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


@router.get("/teachers/{teacher_id}/materials", response_model=TeacherMaterialsOut)
async def list_teacher_materials(
    teacher_id: int,
    subject_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(default=None, alias="type", description="тип материала"),
    sort: Literal["created_at", "score", "downloads"] = Query(
        default="created_at", description="Сортировка: created_at|score|downloads"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Пагинированный список материалов вкладки (`count(*) OVER()` без второго запроса)."""
    teacher_exists = (
        await db.execute(select(Teacher.id).where(Teacher.id == teacher_id))
    ).scalar_one_or_none()
    if teacher_exists is None:
        raise HTTPException(404, "Teacher not found")
    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        await _ensure_subject_exists(db, subject_id)

    normalized_type = None
    if material_type:
        normalized_type = normalize_material_type(material_type)
        if normalized_type is None:
            raise HTTPException(400, f"Unknown material type: {material_type}")

    rows = (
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
    ).mappings().all()

    items = [
        TeacherMaterialOut(
            id=row["id"],
            title=row["title"],
            type=row["type"],
            type_label=type_label(row["type"]),
            discipline=row["discipline"] or "",
            course=row["course"],
            semester=row["semester"],
            score=row["score"] or 0,
            downloads=row["downloads"] or 0,
            created_at=row["created_at"],
        )
        for row in rows
    ]
    total = int(rows[0]["total"]) if rows else 0
    tabs = await _teacher_tabs(db, teacher_id, subject_id)

    return TeacherMaterialsOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        tabs=tabs,
    )
