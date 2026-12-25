"""Репозиторий управления парсером и обнаруженными источниками (`/scraper/*`)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models_knowledge import (
    CrawlRun,
    DiscoveredSource,
    Institute,
    ScrapedItem,
    Subject,
    Teacher,
    WebSource,
)


async def list_sources(
    db: AsyncSession, *, is_active: bool | None = None
) -> list[WebSource]:
    stmt = select(WebSource).order_by(WebSource.name)
    if is_active is not None:
        stmt = stmt.where(WebSource.is_active.is_(is_active))
    return list((await db.execute(stmt)).scalars().all())


async def get_source_by_name(db: AsyncSession, name: str) -> WebSource | None:
    return (
        await db.execute(select(WebSource).where(WebSource.name == name))
    ).scalar_one_or_none()


async def get_source(db: AsyncSession, source_id: int) -> WebSource | None:
    return await db.get(WebSource, source_id)


async def create_source(db: AsyncSession, data: dict) -> WebSource:
    source = WebSource(**data)
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


async def update_source(db: AsyncSession, source: WebSource, fields: dict) -> WebSource:
    for field, value in fields.items():
        setattr(source, field, value)
    await db.commit()
    await db.refresh(source)
    return source


async def request_source_run(db: AsyncSession, source: WebSource) -> None:
    source.run_requested_at = datetime.now(timezone.utc)
    await db.commit()


async def list_runs(
    db: AsyncSession,
    *,
    source_id: int | None,
    status: str | None,
    limit: int,
) -> list[CrawlRun]:
    stmt = select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(limit)
    if source_id:
        stmt = stmt.where(CrawlRun.source_id == source_id)
    if status:
        stmt = stmt.where(CrawlRun.status == status)
    return list((await db.execute(stmt)).scalars().all())


async def list_moderation_items(
    db: AsyncSession,
    *,
    status: str,
    source_type: str | None,
    notified: bool | None,
    limit: int,
) -> list[tuple[ScrapedItem, WebSource]]:
    stmt = select(ScrapedItem, WebSource).join(
        WebSource, ScrapedItem.source_id == WebSource.id
    )
    if status:
        stmt = stmt.where(ScrapedItem.moderation_status == status)
    if source_type:
        stmt = stmt.where(WebSource.source_type == source_type)
    if notified is False:
        stmt = stmt.where(ScrapedItem.notified_at.is_(None))
    elif notified is True:
        stmt = stmt.where(ScrapedItem.notified_at.is_not(None))
    stmt = stmt.order_by(ScrapedItem.created_at.desc()).limit(limit)
    return list((await db.execute(stmt)).all())


async def get_item_with_source(
    db: AsyncSession, item_id: int
) -> tuple[ScrapedItem, WebSource] | None:
    row = (
        await db.execute(
            select(ScrapedItem, WebSource)
            .join(WebSource, ScrapedItem.source_id == WebSource.id)
            .where(ScrapedItem.id == item_id)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def get_scraped_item(db: AsyncSession, item_id: int) -> ScrapedItem | None:
    return await db.get(ScrapedItem, item_id)


async def get_subject(db: AsyncSession, subject_id: int) -> Subject | None:
    return await db.get(Subject, subject_id)


async def get_teacher(db: AsyncSession, teacher_id: int) -> Teacher | None:
    return await db.get(Teacher, teacher_id)


async def get_institute(db: AsyncSession, institute_id: int) -> Institute | None:
    return await db.get(Institute, institute_id)


async def commit_and_refresh(db: AsyncSession, entity):
    await db.commit()
    await db.refresh(entity)
    return entity


async def discovered_summary_counts(db: AsyncSession, *, hours: int) -> tuple[int, int, int, int]:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    new_count = (
        await db.execute(
            select(func.count())
            .select_from(DiscoveredSource)
            .where(
                DiscoveredSource.status == "candidate",
                DiscoveredSource.created_at >= since,
            )
        )
    ).scalar_one()
    total = (
        await db.execute(
            select(func.count())
            .select_from(DiscoveredSource)
            .where(DiscoveredSource.status == "candidate")
        )
    ).scalar_one()
    auto_approved = (
        await db.execute(
            select(func.count())
            .select_from(DiscoveredSource)
            .where(
                DiscoveredSource.status == "approved",
                DiscoveredSource.decided_by.like("auto:%"),
                DiscoveredSource.decided_at >= since,
            )
        )
    ).scalar_one()
    auto_rejected = (
        await db.execute(
            select(func.count())
            .select_from(DiscoveredSource)
            .where(
                DiscoveredSource.status == "rejected",
                DiscoveredSource.decided_by.like("auto:%"),
                DiscoveredSource.decided_at >= since,
            )
        )
    ).scalar_one()
    return (
        int(new_count or 0),
        int(total or 0),
        int(auto_approved or 0),
        int(auto_rejected or 0),
    )


async def list_discovered(
    db: AsyncSession,
    *,
    status: str,
    source_type: str | None,
    limit: int,
) -> list[DiscoveredSource]:
    stmt = select(DiscoveredSource)
    if status and status.lower() != "all":
        stmt = stmt.where(DiscoveredSource.status == status.lower())
    if source_type:
        stmt = stmt.where(DiscoveredSource.source_type == source_type.lower())
    stmt = stmt.order_by(DiscoveredSource.score.desc(), DiscoveredSource.created_at.desc()).limit(
        limit
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_discovered_by_identifier(
    db: AsyncSession, identifier: str
) -> DiscoveredSource | None:
    return (
        await db.execute(select(DiscoveredSource).where(DiscoveredSource.identifier == identifier))
    ).scalar_one_or_none()


async def get_discovered(db: AsyncSession, item_id: int) -> DiscoveredSource | None:
    return await db.get(DiscoveredSource, item_id)


async def create_discovered(db: AsyncSession, item: DiscoveredSource) -> DiscoveredSource:
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item
