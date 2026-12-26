"""Репозиторий справочников МАИ (`/directory/*`)."""
from __future__ import annotations

from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material
from ..models_knowledge import Department, Institute, Subject, Teacher
from ..services.like_utils import LIKE_ESCAPE, contains_pattern, escape_like, starts_with_pattern
from ..services.teacher_search import subject_teacher_condition


def _escape_like(value: str) -> str:
    return escape_like(value)


async def list_institutes(db: AsyncSession) -> list[Institute]:
    stmt = select(Institute).order_by(Institute.number)
    return list((await db.execute(stmt)).scalars().all())


async def list_departments(
    db: AsyncSession,
    *,
    institute_number: int | None,
    q: str | None,
    limit: int,
) -> list[tuple[Department, int | None]]:
    stmt = select(Department, Institute.number).outerjoin(
        Institute, Department.institute_id == Institute.id
    )
    if institute_number:
        stmt = stmt.where(Institute.number == institute_number)
    if q and q.strip():
        pattern = contains_pattern(q.strip())
        stmt = stmt.where(
            or_(
                Department.code.ilike(pattern, escape=LIKE_ESCAPE),
                Department.name.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    stmt = stmt.order_by(Department.code).limit(limit)
    return list((await db.execute(stmt)).all())


async def institute_exists(db: AsyncSession, institute_id: int) -> bool:
    found = (
        await db.execute(select(Institute.id).where(Institute.id == institute_id))
    ).scalar_one_or_none()
    return found is not None


async def get_subject(db: AsyncSession, subject_id: int) -> Subject | None:
    return (
        await db.execute(select(Subject).where(Subject.id == subject_id))
    ).scalar_one_or_none()


async def list_subjects(
    db: AsyncSession,
    *,
    q: str | None,
    department_code: str | None,
    institute_id: int | None,
    with_materials: bool,
    limit: int,
    include_id: int | None,
) -> tuple[list[Subject], int]:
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

    stmt = stmt.order_by(Subject.canonical_name).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    if include_id is not None and not any(row.id == include_id for row in rows):
        extra = await get_subject(db, include_id)
        if extra is not None:
            rows.append(extra)
    return rows, total


async def list_teachers_directory(
    db: AsyncSession,
    *,
    institute_id: int | None,
    subject: Subject | None,
    q: str | None,
    limit: int,
) -> tuple[list[tuple], int]:
    stmt = (
        select(
            Teacher.id,
            Teacher.full_name,
            Department.code,
            Institute.id,
            Institute.number,
            func.count().over().label("_total"),
        )
        .outerjoin(Department, Teacher.department_id == Department.id)
        .outerjoin(Institute, Department.institute_id == Institute.id)
    )
    if institute_id is not None:
        stmt = stmt.where(Department.institute_id == institute_id)
    if subject is not None:
        stmt = stmt.where(subject_teacher_condition(subject))
    if q and q.strip():
        raw_q = q.strip()
        norm = raw_q.lower().replace("ё", "е")
        stmt = stmt.where(
            or_(
                Teacher.normalized_name.like(starts_with_pattern(norm), escape=LIKE_ESCAPE),
                Teacher.full_name.ilike(contains_pattern(raw_q), escape=LIKE_ESCAPE),
                cast(Teacher.aliases, Text).ilike(contains_pattern(norm), escape=LIKE_ESCAPE),
            )
        )
    raw_rows = list((await db.execute(stmt.order_by(Teacher.full_name).limit(limit))).all())
    total = int(raw_rows[0][5] or 0) if raw_rows else 0
    rows = [tuple(r[:5]) for r in raw_rows]
    return rows, total
