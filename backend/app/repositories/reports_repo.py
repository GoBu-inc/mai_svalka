"""Репозиторий жалоб и баг-репортов (`/reports/*`)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material, UserReport
from ..services.reports_service import ACTIVE_STATUSES, triage_report


async def get_material(db: AsyncSession, material_id: int) -> Material | None:
    return await db.get(Material, material_id)


async def get_material_title(db: AsyncSession, material_id: int) -> str | None:
    return (
        await db.execute(select(Material.title).where(Material.id == material_id))
    ).scalar_one_or_none()


async def has_active_report(
    db: AsyncSession, *, material_id: int, reporter_key: str
) -> bool:
    existing = (
        await db.execute(
            select(UserReport.id)
            .where(
                UserReport.material_id == material_id,
                UserReport.reporter_key == reporter_key,
                UserReport.status.in_(ACTIVE_STATUSES),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return existing is not None


async def create_and_triage_report(db: AsyncSession, report: UserReport) -> UserReport:
    db.add(report)
    try:
        await db.flush()
        await triage_report(db, report)
        await db.commit()
        await db.refresh(report)
        return report
    except Exception:
        await db.rollback()
        raise


async def rollback_session(db: AsyncSession) -> None:
    await db.rollback()


async def list_reports(
    db: AsyncSession,
    *,
    status: str | None,
    kind: str | None,
    limit: int,
) -> list[tuple[UserReport, str | None]]:
    stmt = select(UserReport, Material.title).outerjoin(
        Material, Material.id == UserReport.material_id
    )
    if status:
        stmt = stmt.where(UserReport.status == status)
    if kind:
        stmt = stmt.where(UserReport.kind == kind)
    stmt = stmt.order_by(UserReport.created_at.desc(), UserReport.id.desc()).limit(limit)
    return list((await db.execute(stmt)).all())


async def get_report(
    db: AsyncSession, report_id: int, *, populate_existing: bool = False
) -> UserReport | None:
    return await db.get(UserReport, report_id, populate_existing=populate_existing)


async def commit_and_refresh(db: AsyncSession, report: UserReport) -> UserReport:
    await db.commit()
    await db.refresh(report)
    return report
