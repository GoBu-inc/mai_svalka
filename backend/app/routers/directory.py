"""Справочники МАИ: институты, кафедры, предметы, лёгкий список преподавателей."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import directory_repo
from ..schemas import PositiveInt32
from ..schemas_knowledge import (
    DepartmentOut,
    InstituteOut,
    SubjectOut,
    TeacherDirectoryOut,
    TeacherDirectoryPageOut,
)
from ..services.search_guard import guard_search_query

router = APIRouter(prefix="/directory", tags=["directory"])


@router.get("/institutes", response_model=list[InstituteOut])
async def list_institutes(db: AsyncSession = Depends(get_db)):
    return await directory_repo.list_institutes(db)


@router.get("/departments", response_model=list[DepartmentOut])
async def list_departments(
    institute_number: int | None = Query(default=None, ge=1, le=99),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    rows = await directory_repo.list_departments(
        db, institute_number=institute_number, q=q, limit=limit
    )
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


@router.get("/subjects", response_model=list[SubjectOut])
async def list_subjects(
    response: Response,
    q: str | None = Query(default=None, max_length=120),
    department_code: str | None = Query(default=None, max_length=40),
    institute_id: PositiveInt32 | None = Query(
        default=None, description="предметы кафедр института и/или его материалов"
    ),
    with_materials: bool = Query(
        default=False,
        description="только предметы, по которым есть approved-материалы",
    ),
    limit: int = Query(default=100, ge=1, le=5000),
    include_id: PositiveInt32 | None = Query(
        default=None,
        description="если задан и не попал в срез limit — добрать эту запись для подписи селекта",
    ),
    db: AsyncSession = Depends(get_db),
):
    if institute_id is not None and not await directory_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")
    rows, total = await directory_repo.list_subjects(
        db,
        q=q,
        department_code=department_code,
        institute_id=institute_id,
        with_materials=with_materials,
        limit=limit,
        include_id=include_id,
    )
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.get("/teachers", response_model=TeacherDirectoryPageOut)
async def list_teachers_directory(
    institute_id: PositiveInt32 | None = Query(default=None),
    subject_id: PositiveInt32 | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """Все преподаватели А–Я для выпадающих списков (без обрезки на 200 записях)."""
    # W1-03 (P2-16): входная цензура до SQL (200 OK, 0 запросов к БД).
    if q and guard_search_query(q) is not None:
        return TeacherDirectoryPageOut(items=[], total=0)

    if institute_id is not None and not await directory_repo.institute_exists(db, institute_id):
        raise HTTPException(404, "Institute not found")

    subject = None
    if subject_id is not None:
        subject = await directory_repo.get_subject(db, subject_id)
        if subject is None:
            raise HTTPException(404, "Subject not found")

    rows, total = await directory_repo.list_teachers_directory(
        db, institute_id=institute_id, subject=subject, q=q, limit=limit
    )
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
