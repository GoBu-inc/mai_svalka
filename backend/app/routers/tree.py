"""API дерева знаний: Институт -> Предмет -> Преподаватель -> Категории материалов."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import tree_repo
from ..schemas import NonNegInt32, PageInt32, PositiveInt32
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
from ..services.like_utils import escape_like
from ..services.material_delivery import release_readonly_session
from ..services.material_types import MATERIAL_TYPE_LABELS, normalize_material_type, type_label
from ..services.public_sanitize import (
    sanitize_official_url,
    sanitize_teacher_list,
    sanitize_teacher_reviews_cached,
    sanitize_teacher_text,
)

router = APIRouter(prefix="/tree", tags=["tree"])

_TAB_ORDER = {name: index for index, name in enumerate(MATERIAL_TYPE_LABELS)}


def _build_tabs(tab_rows: list[dict]) -> list[MaterialTabOut]:
    tabs = [
        MaterialTabOut(type=row["type"], label=type_label(row["type"]), count=int(row["cnt"]))
        for row in tab_rows
        if int(row["cnt"]) > 0
    ]
    tabs.sort(key=lambda tab: (_TAB_ORDER.get(tab.type, 99), tab.type))
    return tabs


@router.get("/institutes", response_model=list[InstituteNodeOut])
async def list_institute_nodes(db: AsyncSession = Depends(get_db)):
    rows = await tree_repo.list_institute_nodes(db)
    return [InstituteNodeOut(**row) for row in rows]


@router.get("/institutes/{institute_id}/subjects", response_model=list[SubjectNodeOut])
async def list_institute_subjects(
    institute_id: PositiveInt32,
    q: str | None = Query(default=None, max_length=200),
    sort: Literal["name", "materials"] = Query(default="name"),
    limit: int = Query(default=500, ge=1, le=2000),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    if not await tree_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")

    raw = q.strip().lower() if q and q.strip() else None
    pattern = f"%{escape_like(raw)}%" if raw else None
    rows = await tree_repo.list_institute_subjects(
        db, institute_id=institute_id, pattern=pattern, sort=sort
    )
    await release_readonly_session(db)

    result: list[SubjectNodeOut] = []
    for row in rows[offset : offset + limit]:
        data = dict(row)
        data["aliases"] = sanitize_teacher_list(data.get("aliases"))
        result.append(SubjectNodeOut(**data))
    return result


@router.get("/subjects/{subject_id}/teachers", response_model=list[TeacherNodeOut])
async def list_subject_teachers(
    subject_id: PositiveInt32,
    response: Response,
    institute_id: PositiveInt32 | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    page: PageInt32 = 1,
    page_size: int | None = Query(default=None, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    from app.services.subject_alias_cache import resolve_subject_redirect

    subject_id = await resolve_subject_redirect(db, subject_id) or subject_id
    subject = await tree_repo.get_subject(db, subject_id)
    if subject is None:
        raise HTTPException(404, "Subject not found")
    if institute_id is not None and not await tree_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")

    rows = await tree_repo.list_subject_teachers(
        db,
        subject_id=subject_id,
        subject_name=subject.canonical_name,
        institute_id=institute_id,
        limit=limit,
    )
    await release_readonly_session(db)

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


@router.get("/teachers/{teacher_id}/card", response_model=TeacherCardOut)
async def get_teacher_card(
    teacher_id: PositiveInt32,
    subject_id: PositiveInt32 | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        if not await tree_repo.subject_exists(db, subject_id):
            raise HTTPException(404, "Subject not found")

    bundle = await tree_repo.get_teacher_card_bundle(db, teacher_id, subject_id)
    if bundle is None:
        raise HTTPException(404, "Teacher not found")
    teacher, department, institute, review_rows, tab_rows, dept_subjects, mat_subjects = bundle

    # STR-001: извлекаем поля и закрываем AsyncSession ДО CPU/Redis-санитизации.
    t_id = int(teacher.id)
    t_full_name = teacher.full_name
    t_surname = teacher.surname
    t_aliases_raw = teacher.aliases
    t_dep_id = teacher.department_id
    dep_code = department.code if department else None
    dep_name = department.name if department else None
    inst_id = institute.id if institute else None
    inst_num = institute.number if institute else None
    t_degree = teacher.academic_degree
    t_official_url = teacher.official_url
    t_teaching_style = teacher.teaching_style
    t_strictness = float(teacher.strictness_score) if teacher.strictness_score is not None else None
    t_req_summary = teacher.requirements_summary
    t_exam_tips = teacher.exam_tips
    t_reviews_count = teacher.reviews_count or 0
    t_profile_updated = teacher.profile_updated_at
    t_reviews_hash = getattr(teacher, "reviews_hash", None)
    raw_subjects: list[str] = [
        str(name).strip() for name in (teacher.subjects_json or []) if str(name).strip()
    ]
    raw_subjects.extend(dept_subjects)
    raw_subjects.extend(mat_subjects)
    await release_readonly_session(db)

    tabs = _build_tabs(tab_rows)
    subjects = sanitize_teacher_list(raw_subjects)[:8]
    sanitized_reviews = await sanitize_teacher_reviews_cached(
        t_id,
        review_rows,
        limit=len(review_rows) or 20,
        offset=0,
        reviews_hash=t_reviews_hash,
    )

    return TeacherCardOut(
        id=t_id,
        full_name=t_full_name,
        surname=t_surname,
        aliases=sanitize_teacher_list(t_aliases_raw),
        department_id=t_dep_id,
        department_code=dep_code,
        department_name=dep_name,
        subjects=subjects,
        institute_id=inst_id,
        institute_number=inst_num,
        academic_degree=t_degree,
        official_url=sanitize_official_url(t_official_url),
        teaching_style=sanitize_teacher_text(t_teaching_style),
        strictness_score=t_strictness,
        requirements_summary=sanitize_teacher_text(t_req_summary),
        exam_tips=sanitize_teacher_text(t_exam_tips),
        reviews_count=t_reviews_count,
        reviews=[TeacherReviewOut(**item) for item in sanitized_reviews],
        tabs=tabs,
        materials_total=sum(tab.count for tab in tabs),
        subject_id=subject_id,
        profile_updated_at=t_profile_updated,
    )


@router.get("/teachers/{teacher_id}/materials", response_model=TeacherMaterialsOut)
async def list_teacher_materials(
    teacher_id: PositiveInt32,
    subject_id: PositiveInt32 | None = Query(default=None),
    material_type: str | None = Query(default=None, alias="type", max_length=32),
    sort: Literal["created_at", "score", "downloads"] = Query(default="created_at"),
    page: PageInt32 = 1,
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    if not await tree_repo.teacher_exists(db, teacher_id):
        raise HTTPException(404, "Teacher not found")
    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        if not await tree_repo.subject_exists(db, subject_id):
            raise HTTPException(404, "Subject not found")

    normalized_type = None
    if material_type:
        normalized_type = normalize_material_type(material_type)
        if normalized_type is None:
            raise HTTPException(400, f"Unknown material type: {material_type}")

    rows = await tree_repo.list_teacher_materials(
        db,
        teacher_id=teacher_id,
        subject_id=subject_id,
        normalized_type=normalized_type,
        sort=sort,
        page=page,
        page_size=page_size,
    )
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
    tabs = _build_tabs(await tree_repo.list_teacher_tabs(db, teacher_id, subject_id))

    return TeacherMaterialsOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        tabs=tabs,
    )
