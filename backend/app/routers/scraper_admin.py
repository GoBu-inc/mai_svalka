"""Управление парсером: источники, ручной запуск, журнал обходов, модерация."""
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_admin
from ..models_knowledge import DiscoveredSource, ScrapedItem, WebSource
from ..repositories import scraper_admin_repo
from ..schemas import PositiveInt32
from ..schemas_api import (
    AddSourceOut,
    AddTgSourceOut,
    AlertsStatusOut,
    ScraperHealthOut,
    SourceRunOut,
)
from ..schemas_knowledge import (
    DiscoveredApproveOut,
    DiscoveredPageOut,
    DiscoveredSourceIn,
    DiscoveredSourceOut,
    DiscoverySummaryOut,
    ModerationDecisionIn,
    ModerationResolveIn,
    QueueItemOut,
    RunOut,
    SourceCreateIn,
    SourceOut,
    SourceUpdateIn,
)
from ..services import source_center_service, source_commands
from ..services.material_types import normalize_material_type
from ..services.text_safety import NulSafeModel

router = APIRouter(prefix="/scraper", tags=["scraper"])


def _queue_out(item: ScrapedItem, source: WebSource | None = None) -> QueueItemOut:
    data = QueueItemOut.model_validate(item)
    if source is not None:
        data.source_name = source.name
        data.source_type = source.source_type
    return data


async def _load_item_with_source(
    db: AsyncSession, item_id: int
) -> tuple[ScrapedItem, WebSource]:
    row = await scraper_admin_repo.get_item_with_source(db, item_id)
    if not row:
        raise HTTPException(404, "Queue item not found")
    return row


@router.get("/sources", response_model=list[SourceOut], dependencies=[Depends(require_admin)])
async def list_sources(
    is_active: bool | None = None,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.list_sources_enriched(db, is_active=is_active)


@router.post("/sources", response_model=SourceOut, status_code=201, dependencies=[Depends(require_admin)])
async def create_source(data: SourceCreateIn, db: AsyncSession = Depends(get_db)):
    if await scraper_admin_repo.get_source_by_name(db, data.name) is not None:
        raise HTTPException(409, "Source with this name already exists")
    created = await scraper_admin_repo.create_source(db, data.model_dump())
    return source_center_service.source_to_out(created)


@router.patch("/sources/{source_id}", response_model=SourceOut, dependencies=[Depends(require_admin)])
async def update_source(
    data: SourceUpdateIn,
    source_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    updated = await source_center_service.update_source_with_sync(
        db, source_id, data.model_dump(exclude_unset=True)
    )
    if not updated:
        raise HTTPException(404, "Source not found")
    return updated


@router.post(
    "/sources/{source_id}/run",
    response_model=SourceRunOut,
    dependencies=[Depends(require_admin)],
)
async def request_run(
    source_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    result = await source_center_service.trigger_source_run(db, source_id)
    if not result:
        raise HTTPException(404, "Source not found")
    return result


@router.get("/runs", response_model=list[RunOut], dependencies=[Depends(require_admin)])
async def list_runs(
    source_id: PositiveInt32 | None = None,
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    return await scraper_admin_repo.list_runs(
        db, source_id=source_id, status=status, limit=limit
    )


@router.get("/moderation", response_model=list[QueueItemOut], dependencies=[Depends(require_admin)])
async def list_moderation(
    status: str = Query(default="pending", max_length=32),
    source_type: str | None = Query(default=None, max_length=32),
    notified: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    rows = await scraper_admin_repo.list_moderation_items(
        db, status=status, source_type=source_type, notified=notified, limit=limit
    )
    return [_queue_out(item, source) for item, source in rows]


@router.post(
    "/moderation/{item_id}/resolve",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def resolve_item(
    data: ModerationResolveIn,
    item_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    item, source = await _load_item_with_source(db, item_id)

    override: dict[str, Any] = {}
    if data.subject_id is not None:
        subject = await scraper_admin_repo.get_subject(db, data.subject_id)
        if not subject:
            raise HTTPException(404, "Subject not found")
        override["subject_id"] = subject.id
        override["discipline"] = subject.canonical_name
    if data.teacher_id is not None:
        teacher = await scraper_admin_repo.get_teacher(db, data.teacher_id)
        if not teacher:
            raise HTTPException(404, "Teacher not found")
        override["teacher_id"] = teacher.id
        override["teacher"] = teacher.full_name
    if data.institute_id is not None:
        institute = await scraper_admin_repo.get_institute(db, data.institute_id)
        if not institute:
            raise HTTPException(404, "Institute not found")
        override["institute_id"] = institute.id
        override["institute_number"] = institute.number
    if data.discipline:
        override["discipline"] = data.discipline.strip()[:200]
    if data.teacher:
        override["teacher"] = data.teacher.strip()[:200]
    if data.material_type:
        canonical = normalize_material_type(data.material_type)
        if canonical is None:
            raise HTTPException(400, f"Unknown material_type: {data.material_type}")
        override["db_type"] = canonical

    if data.title:
        item.title = data.title.strip()[:300]
    if override:
        findings = dict(item.ai_classification or {})
        findings["manual_override"] = {**(findings.get("manual_override") or {}), **override}
        item.ai_classification = findings

    item.moderation_status = "approved" if data.decision == "approve" else "rejected"
    item.moderation_note = (data.note or f"{data.decision} via bot")[:2000]
    item.reviewed_at = datetime.now(timezone.utc)
    item = await scraper_admin_repo.commit_and_refresh(db, item)
    return _queue_out(item, source)


@router.post(
    "/moderation/{item_id}/notified",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def mark_notified(
    item_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    item, source = await _load_item_with_source(db, item_id)
    if item.notified_at is None:
        item.notified_at = datetime.now(timezone.utc)
        item = await scraper_admin_repo.commit_and_refresh(db, item)
    return _queue_out(item, source)


@router.post(
    "/moderation/{item_id}/approve",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def approve_item(
    item_id: PositiveInt32,
    data: ModerationDecisionIn | None = None,
    db: AsyncSession = Depends(get_db),
):
    item = await scraper_admin_repo.get_scraped_item(db, item_id)
    if not item:
        raise HTTPException(404, "Queue item not found")
    item.moderation_status = "approved"
    item.moderation_note = (data.note if data else None) or "approved manually"
    item.reviewed_at = datetime.now(timezone.utc)
    return await scraper_admin_repo.commit_and_refresh(db, item)


@router.post(
    "/moderation/{item_id}/reject",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def reject_item(
    item_id: PositiveInt32,
    data: ModerationDecisionIn | None = None,
    db: AsyncSession = Depends(get_db),
):
    item = await scraper_admin_repo.get_scraped_item(db, item_id)
    if not item:
        raise HTTPException(404, "Queue item not found")
    item.moderation_status = "rejected"
    item.moderation_note = (data.note if data else None) or "rejected manually"
    item.reviewed_at = datetime.now(timezone.utc)
    return await scraper_admin_repo.commit_and_refresh(db, item)


class AddSourceIn(NulSafeModel):
    value: str = Field(..., min_length=1, max_length=1000)


@router.post(
    "/sources/add-tg",
    response_model=AddTgSourceOut,
    dependencies=[Depends(require_admin)],
)
async def add_tg_source(data: AddSourceIn):
    result = await source_commands.add_tg_source(data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный Telegram-источник"))
    return result


@router.post(
    "/sources/add-github",
    response_model=AddSourceOut,
    dependencies=[Depends(require_admin)],
)
async def add_github_source(data: AddSourceIn, db: AsyncSession = Depends(get_db)):
    result = await source_commands.add_github_source(db, data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный GitHub-репозиторий"))
    return result


@router.post(
    "/sources/add-site",
    response_model=AddSourceOut,
    dependencies=[Depends(require_admin)],
)
async def add_site_source(data: AddSourceIn, db: AsyncSession = Depends(get_db)):
    result = await source_commands.add_site_source(db, data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный URL сайта"))
    return result


@router.get(
    "/discovered/summary",
    response_model=DiscoverySummaryOut,
    dependencies=[Depends(require_admin)],
)
async def discovered_summary(
    hours: int = Query(default=24, ge=1, le=24 * 30),
    db: AsyncSession = Depends(get_db),
):
    new_count, total, auto_approved, auto_rejected = (
        await scraper_admin_repo.discovered_summary_counts(db, hours=hours)
    )
    return DiscoverySummaryOut(
        new_candidates=new_count,
        total_candidates=total,
        auto_approved=auto_approved,
        auto_rejected=auto_rejected,
        hours=hours,
    )


@router.get(
    "/discovered",
    response_model=list[DiscoveredSourceOut],
    dependencies=[Depends(require_admin)],
)
async def list_discovered(
    status: str = Query(default="candidate", max_length=32),
    source_type: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    return await scraper_admin_repo.list_discovered(
        db, status=status, source_type=source_type, limit=limit
    )


@router.get(
    "/discovered/page",
    response_model=DiscoveredPageOut,
    dependencies=[Depends(require_admin)],
)
async def list_discovered_page(
    status: str = Query(default="candidate", max_length=32),
    source_type: str | None = Query(default=None, max_length=32),
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.list_discovered_page(
        db, status=status, source_type=source_type, q=q, limit=limit, offset=offset
    )


@router.post(
    "/discovered",
    response_model=DiscoveredSourceOut,
    status_code=201,
    dependencies=[Depends(require_admin)],
)
async def create_discovered(data: DiscoveredSourceIn, db: AsyncSession = Depends(get_db)):
    identifier = data.identifier.strip()
    if not identifier:
        raise HTTPException(400, "identifier is required")
    exists = await scraper_admin_repo.get_discovered_by_identifier(db, identifier)
    if exists is not None:
        return exists
    item = DiscoveredSource(
        source_type=data.source_type,
        identifier=identifier[:600],
        title=(data.title or None) and data.title[:300],
        url=(data.url or None) and data.url[:1000],
        discovered_from=(data.discovered_from or None) and data.discovered_from[:1000],
        preview_meta=dict(data.preview_meta or {}),
        score=int(data.score),
        status="candidate",
    )
    return await scraper_admin_repo.create_discovered(db, item)


@router.post(
    "/discovered/{item_id}/approve",
    response_model=DiscoveredApproveOut,
    dependencies=[Depends(require_admin)],
)
async def approve_discovered(
    item_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    item = await scraper_admin_repo.get_discovered(db, item_id)
    if not item:
        raise HTTPException(404, "Discovered source not found")
    if item.status == "approved":
        return DiscoveredApproveOut(
            source=DiscoveredSourceOut.model_validate(item),
            registered={"ok": True, "already": True, "message": "Уже одобрен"},
        )
    result = await source_commands.approve_discovered_source(db, item)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Не удалось добавить источник"))
    item.status = "approved"
    item.decided_at = datetime.now(timezone.utc)
    item.decided_by = "admin"
    item = await scraper_admin_repo.commit_and_refresh(db, item)
    return DiscoveredApproveOut(
        source=DiscoveredSourceOut.model_validate(item),
        registered=dict(result or {}),
    )


@router.post(
    "/discovered/{item_id}/reject",
    response_model=DiscoveredSourceOut,
    dependencies=[Depends(require_admin)],
)
async def reject_discovered(
    item_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    item = await scraper_admin_repo.get_discovered(db, item_id)
    if not item:
        raise HTTPException(404, "Discovered source not found")
    item.status = "rejected"
    item.decided_at = datetime.now(timezone.utc)
    item.decided_by = "admin"
    return await scraper_admin_repo.commit_and_refresh(db, item)


@router.get(
    "/health",
    response_model=ScraperHealthOut,
    dependencies=[Depends(require_admin)],
)
async def scraper_health():
    from ..http_clients import use_async_http_client

    try:
        async with use_async_http_client(
            "scraper_health",
            client_cls=httpx.AsyncClient,
            timeout=2.0,
        ) as (client, is_pooled):
            kwargs = {"timeout": 2.0} if is_pooled else {}
            response = await client.get(settings.scraper_health_url, **kwargs)
            return {"scraper": "ok", "details": response.json()}
    except Exception as exc:  # noqa: BLE001 — диагностика, не 500
        return {"scraper": "unreachable", "error": type(exc).__name__}


@router.get(
    "/alerts-status",
    response_model=AlertsStatusOut,
    dependencies=[Depends(require_admin)],
    summary="Агрегат статусов для периодических TG-алертов администратору",
)
async def scraper_alerts_status(db: AsyncSession = Depends(get_db)):
    from ..services.alerts_service import collect_alerts_status

    return await collect_alerts_status(db)
