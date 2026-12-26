"""API реальной структуры МАИ: Институт → Курс → Группа → Предмет → Преподаватели."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import structure_repo
from ..schemas import NonNegInt32, PositiveInt32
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

router = APIRouter(prefix="/structure", tags=["structure"])


def _merge_lesson_types(target: set[str], values: list[str] | None) -> None:
    for value in values or []:
        text_value = str(value).strip()
        if text_value:
            target.add(text_value)


def _clean_aliases(canonical_name: str | None, aliases: list | None) -> list[str]:
    def _norm(value: str) -> str:
        return " ".join(str(value).replace("ё", "е").replace("Ё", "Е").lower().split())

    canonical = _norm(canonical_name or "")
    result: list[str] = []
    seen: set[str] = set()
    for alias in aliases or []:
        text_value = str(alias).strip()
        key = _norm(text_value)
        if not text_value or key == canonical or key in seen:
            continue
        seen.add(key)
        result.append(text_value)
    return result


def _teacher_out(row: dict, lesson_types: list[str] | None = None) -> SubjectTeacherOut:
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


def _material_out(row: dict) -> MaterialBriefOut:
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


async def _load_group(db: AsyncSession, group_id: int) -> GroupOut:
    row = await structure_repo.get_group_row(db, group_id)
    if row is None:
        raise HTTPException(404, "Group not found")
    return GroupOut(**row)


@router.get("/institutes", response_model=list[InstituteStructureOut])
async def list_institutes(db: AsyncSession = Depends(get_db)):
    rows = await structure_repo.list_institutes(db)
    return [
        InstituteStructureOut(**{**row, "courses": [int(c) for c in (row["courses"] or [])]})
        for row in rows
    ]


@router.get("/groups", response_model=GroupListOut)
async def list_groups(
    response: Response,
    q: str | None = Query(
        default=None, max_length=120, description="подстрока шифра: 211, М8О, 101БВ"
    ),
    institute_id: PositiveInt32 | None = Query(default=None),
    course: int | None = Query(default=None, ge=1, le=6),
    level: str | None = Query(
        default=None, max_length=16, description="Б | БВ | С | СВ | М | А"
    ),
    limit: int = Query(default=50, ge=1, le=500),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    if institute_id is not None and not await structure_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")

    raw = q.strip() if q and q.strip() else None
    pattern = contains_pattern(raw) if raw else None
    level_value = level.strip().upper() if level and level.strip() else None

    rows = await structure_repo.list_groups(
        db,
        institute_id=institute_id,
        course=course,
        level=level_value,
        pattern=pattern,
        limit=limit,
        offset=offset,
    )
    items = [GroupOut(**{k: v for k, v in row.items() if k != "total"}) for row in rows]
    if rows:
        total = int(rows[0]["total"])
    elif offset > 0:
        total = await structure_repo.count_groups(
            db,
            institute_id=institute_id,
            course=course,
            level=level_value,
            pattern=pattern,
        )
    else:
        total = 0
    response.headers["X-Total-Count"] = str(total)
    return GroupListOut(
        items=items,
        total=total,
        offset=offset,
        limit=limit,
        has_more=(offset + len(items)) < total,
    )


@router.get("/groups/{group_id}/subjects", response_model=GroupSubjectsOut)
async def list_group_subjects(
    group_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    group = await _load_group(db, group_id)
    rows = await structure_repo.list_group_links(db, group_id)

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
        raw_names = await structure_repo.list_subject_names(db, list(subjects))
        names = {sid: (name, 0) for sid, name in raw_names.items()}
        for sid, cnt in (await structure_repo.list_subject_material_counts(db, group.institute_id)).items():
            if sid in names:
                name, _ = names[sid]
                names[sid] = (name, cnt)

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


@router.get("/groups/{group_id}/subjects/{subject_id}", response_model=GroupSubjectDetailOut)
async def get_group_subject(
    group_id: PositiveInt32,
    subject_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    from app.services.subject_alias_cache import resolve_subject_redirect

    group = await _load_group(db, group_id)
    subject_id = await resolve_subject_redirect(db, subject_id) or subject_id

    subject_row = await structure_repo.get_subject_row(db, subject_id)
    if subject_row is None:
        raise HTTPException(404, "Subject not found")
    if not await structure_repo.is_subject_taught_in_group(db, group_id, subject_id):
        raise HTTPException(404, "Subject is not taught in this group")

    group_rows = await structure_repo.list_group_subject_teachers(db, group_id, subject_id)
    group_teachers = [_teacher_out(row, row["lesson_types"]) for row in group_rows]
    exclude_ids = [teacher.id for teacher in group_teachers]

    inst_rows = await structure_repo.list_institute_subject_teachers(
        db, subject_id=subject_id, institute_id=group.institute_id, exclude_ids=exclude_ids
    )
    relevant_rows, other_rows, other_count = await structure_repo.list_group_subject_materials(
        db,
        subject_id=subject_id,
        teacher_ids=exclude_ids,
        institute_id=group.institute_id,
        course=group.course,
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
