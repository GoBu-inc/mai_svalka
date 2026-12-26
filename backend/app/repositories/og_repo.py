"""Репозиторий OpenGraph-превью (`/og/*`)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Material, Post, Thread
from ..models_knowledge import Department, Institute, Teacher, TeacherReview


async def get_catalog_stats(db: AsyncSession) -> tuple[int, int]:
    """Счётчики для общего превью: approved-материалы и преподаватели."""
    materials = (
        await db.execute(
            select(func.count())
            .select_from(Material)
            .where(Material.moderation_status == "approved")
        )
    ).scalar_one()
    teachers = (await db.execute(select(func.count()).select_from(Teacher))).scalar_one()
    return int(materials or 0), int(teachers or 0)


async def get_approved_material(db: AsyncSession, material_id: int) -> Material | None:
    return (
        await db.execute(
            select(Material).where(
                Material.id == material_id,
                Material.moderation_status == "approved",
            )
        )
    ).scalar_one_or_none()


async def get_teacher_with_department(db: AsyncSession, teacher_id: int):
    return (
        await db.execute(
            select(Teacher, Department, Institute.number)
            .outerjoin(Department, Teacher.department_id == Department.id)
            .outerjoin(Institute, Department.institute_id == Institute.id)
            .where(Teacher.id == teacher_id)
        )
    ).first()


async def get_teacher_review_stats(
    db: AsyncSession, teacher_id: int
) -> tuple[int, float | None]:
    # W1-03 (P3-05): количество отзывов и средний рейтинг — строго по `approved`.
    review_stats = (
        await db.execute(
            select(func.count(TeacherReview.id), func.avg(TeacherReview.rating)).where(
                TeacherReview.teacher_id == teacher_id,
                TeacherReview.moderation_status == "approved",
            )
        )
    ).one()
    return int(review_stats[0] or 0), (
        float(review_stats[1]) if review_stats[1] is not None else None
    )


async def get_approved_thread_with_posts(db: AsyncSession, thread_id: int) -> Thread | None:
    return (
        await db.execute(
            select(Thread)
            .where(Thread.id == thread_id, Thread.moderation_status == "approved")
            .options(selectinload(Thread.posts.and_(Post.moderation_status == "approved")))
        )
    ).scalar_one_or_none()
