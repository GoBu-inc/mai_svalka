"""API дерева знаний: Институт → Предмет → Преподаватель → Категории материалов."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import tree_repo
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
    institute_id: int,
    q: str | None = Query(default=None),
    sort: Literal["name", "materials"] = Query(default="name"),
    db: AsyncSession = Depends(get_db),
):
    if not await tree_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")

    raw = q.strip().lower() if q and q.strip() else None
    pattern = f"%{escape_like(raw)}%" if raw else None
    rows = await tree_repo.list_institute_subjects(
        db, institute_id=institute_id, pattern=pattern, sort=sort
    )

    result: list[SubjectNodeOut] = []
    for row in rows:
        data = dict(row)
        data["aliases"] = sanitize_teacher_list(data.get("aliases"))
        data["teaching_style"] = sanitize_teacher_text(data.get("teaching_style"))
        result.append(SubjectNodeOut(**data))
    return result


@router.get("/subjects/{subject_id}/teachers", response_model=list[TeacherNodeOut])
async def list_subject_teachers(
    subject_id: int,
    response: Response,
    institute_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=500),
    page: int = Query(default=1, ge=1),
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
    teacher_id: int,
    subject_id: int | None = Query(default=None, ge=1),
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

    tabs = _build_tabs(tab_rows)
    subjects: list[str] = [
        str(name).strip() for name in (teacher.subjects_json or []) if str(name).strip()
    ]
    subjects.extend(dept_subjects)
    subjects.extend(mat_subjects)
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


@router.get("/teachers/{teacher_id}/materials", response_model=TeacherMaterialsOut)
async def list_teacher_materials(
    teacher_id: int,
    subject_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(default=None, alias="type"),
    sort: Literal["created_at", "score", "downloads"] = Query(default="created_at"),
    page: int = Query(default=1, ge=1),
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
