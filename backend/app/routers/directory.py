"""Справочники МАИ: институты, кафедры, предметы, лёгкий список преподавателей."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import Material
from ..models_knowledge import Department, Institute, Subject, Teacher
from ..schemas_knowledge import (
    DepartmentOut,
    InstituteOut,
    SubjectOut,
    TeacherDirectoryOut,
    TeacherDirectoryPageOut,
)
from ..services.search_guard import guard_search_query
from ..services.teacher_search import subject_teacher_condition

router = APIRouter(prefix="/directory", tags=["directory"])


@router.get("/institutes", response_model=list[InstituteOut])
async def list_institutes(db: AsyncSession = Depends(get_db)):
    stmt = select(Institute).order_by(Institute.number)
    return list((await db.execute(stmt)).scalars().all())


@router.get("/departments", response_model=list[DepartmentOut])
async def list_departments(
    institute_number: int | None = Query(default=None, ge=1, le=99),
    q: str | None = None,
    limit: int = Query(default=500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Department, Institute.number).outerjoin(
        Institute, Department.institute_id == Institute.id
    )
    if institute_number:
        stmt = stmt.where(Institute.number == institute_number)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Department.code.ilike(pattern), Department.name.ilike(pattern)))
    stmt = stmt.order_by(Department.code).limit(limit)

    rows = (await db.execute(stmt)).all()
    return [
        DepartmentOut(
            id=dep.id,
            code=dep.code,
            name=dep.name,
            institute_id=dep.institute_id,
            institute_number=inst_number,
        )
        for dep, inst_number in rows
    ]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/subjects", response_model=list[SubjectOut])
async def list_subjects(
    response: Response,
    q: str | None = None,
    department_code: str | None = None,
    institute_id: int | None = Query(
        default=None, ge=1, description="предметы кафедр института и/или его материалов"
    ),
    with_materials: bool = Query(
        default=False,
        description=(
            "Пакет F1: только предметы, по которым есть approved-материалы "
            "(фильтр библиотеки вместо 1662 строк справочника расписания)"
        ),
    ),
    limit: int = Query(default=100, ge=1, le=5000),
    include_id: int | None = Query(
        default=None,
        ge=1,
        description="если задан и не попал в срез limit — добрать эту запись для подписи селекта",
    ),
    db: AsyncSession = Depends(get_db),
):
    filters = []
    stmt = select(Subject)
    if department_code:
        stmt = stmt.join(Department, Subject.department_id == Department.id)
        filters.append(Department.code == department_code)
    if with_materials:
        filters.append(
            Subject.id.in_(
                select(Material.subject_id).where(
                    Material.moderation_status == "approved",
                    Material.subject_id.is_not(None),
                )
            )
        )
    if institute_id is not None:
        exists = (
            await db.execute(select(Institute.id).where(Institute.id == institute_id))
        ).scalar_one_or_none()
        if exists is None:
            raise HTTPException(404, "Institute not found")
        # Каскад для селектов: предметы кафедр института ИЛИ предметы его материалов.
        filters.append(
            or_(
                Subject.department_id.in_(
                    select(Department.id).where(Department.institute_id == institute_id)
                ),
                Subject.id.in_(
                    select(Material.subject_id).where(
                        Material.institute_id == institute_id,
                        # W0-02a (P1-23): карантин (pending/rejected) не светит предметы.
                        Material.moderation_status == "approved",
                        Material.subject_id.is_not(None),
                    )
                ),
            )
        )
    if q and q.strip():
        norm_q = q.strip().lower().replace("ё", "е")
        pattern = f"%{_escape_like(norm_q)}%"
        # W4-01 (P2-21): поиск по каноническому названию и JSONB-алиасам с нормализацией ё→е.
        filters.append(
            or_(
                func.replace(func.lower(Subject.canonical_name), "ё", "е").like(
                    pattern, escape="\\"
                ),
                func.replace(func.lower(cast(Subject.aliases, Text)), "ё", "е").like(
                    pattern, escape="\\"
                ),
            )
        )
    if filters:
        stmt = stmt.where(*filters)

    count_stmt = select(func.count(Subject.id))
    if department_code:
        count_stmt = count_stmt.join(Department, Subject.department_id == Department.id)
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    response.headers["X-Total-Count"] = str(total)

    stmt = stmt.order_by(Subject.canonical_name).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    if include_id is not None and not any(row.id == include_id for row in rows):
        extra = (
            await db.execute(select(Subject).where(Subject.id == include_id))
        ).scalar_one_or_none()
        if extra is not None:
            rows.append(extra)
    return rows


@router.get("/teachers", response_model=TeacherDirectoryPageOut)
async def list_teachers_directory(
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    q: str | None = None,
    limit: int = Query(default=500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """Все преподаватели А–Я для выпадающих списков (без обрезки на 200 записях).

    Фильтры каскадные: институт → предмет. `total` считается без `limit`,
    чтобы в UI показывать «Любой (237)».
    """
    # W1-03 (P2-16): входная цензура до SQL (200 OK, 0 запросов к БД).
    if q and guard_search_query(q) is not None:
        return TeacherDirectoryPageOut(items=[], total=0)

    stmt = (
        select(Teacher.id, Teacher.full_name, Department.code, Institute.id, Institute.number)
        .outerjoin(Department, Teacher.department_id == Department.id)
        .outerjoin(Institute, Department.institute_id == Institute.id)
    )

    if institute_id is not None:
        exists = (
            await db.execute(select(Institute.id).where(Institute.id == institute_id))
        ).scalar_one_or_none()
        if exists is None:
            raise HTTPException(404, "Institute not found")
        stmt = stmt.where(Department.institute_id == institute_id)

    if subject_id is not None:
        subject = (
            await db.execute(select(Subject).where(Subject.id == subject_id))
        ).scalar_one_or_none()
        if subject is None:
            raise HTTPException(404, "Subject not found")
        stmt = stmt.where(subject_teacher_condition(subject))

    if q and q.strip():
        norm = q.strip().lower().replace("ё", "е")
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Teacher.normalized_name.like(f"{norm}%"),
                Teacher.full_name.ilike(pattern),
                cast(Teacher.aliases, Text).ilike(f"%{norm}%"),
            )
        )

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.order_by(Teacher.full_name).limit(limit))).all()

    items = [
        TeacherDirectoryOut(
            id=row[0],
            full_name=row[1],
            department_code=row[2],
            institute_id=row[3],
            institute_number=row[4],
        )
        for row in rows
    ]
    return TeacherDirectoryPageOut(items=items, total=int(total))
