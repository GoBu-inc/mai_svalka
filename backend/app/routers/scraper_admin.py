"""Управление парсером: источники, ручной запуск, журнал обходов, модерация."""
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_admin
from ..services import source_commands
from ..models_knowledge import (
    CrawlRun,
    DiscoveredSource,
    Institute,
    ScrapedItem,
    Subject,
    Teacher,
    WebSource,
)
from ..services.text_safety import NulSafeModel
from ..schemas_knowledge import (
    DiscoveredApproveOut,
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
from ..services.material_types import normalize_material_type

router = APIRouter(prefix="/scraper", tags=["scraper"])


def _queue_out(item: ScrapedItem, source: WebSource | None = None) -> QueueItemOut:
    """QueueItemOut + имя/тип источника (join, без N+1)."""
    data = QueueItemOut.model_validate(item)
    if source is not None:
        data.source_name = source.name
        data.source_type = source.source_type
    return data


async def _load_item_with_source(
    db: AsyncSession, item_id: int
) -> tuple[ScrapedItem, WebSource | None]:
    row = (
        await db.execute(
            select(ScrapedItem, WebSource)
            .join(WebSource, ScrapedItem.source_id == WebSource.id)
            .where(ScrapedItem.id == item_id)
        )
    ).first()
    if not row:
        raise HTTPException(404, "Queue item not found")
    return row[0], row[1]


@router.get("/sources", response_model=list[SourceOut], dependencies=[Depends(require_admin)])
async def list_sources(
    is_active: bool | None = None,
    db: AsyncSession = Depends(get_db),
):
    stmt = select(WebSource).order_by(WebSource.name)
    if is_active is not None:
        stmt = stmt.where(WebSource.is_active.is_(is_active))
    return list((await db.execute(stmt)).scalars().all())


@router.post("/sources", response_model=SourceOut, status_code=201, dependencies=[Depends(require_admin)])
async def create_source(data: SourceCreateIn, db: AsyncSession = Depends(get_db)):
    exists = (
        await db.execute(select(WebSource).where(WebSource.name == data.name))
    ).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "Source with this name already exists")

    source = WebSource(**data.model_dump())
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


@router.patch("/sources/{source_id}", response_model=SourceOut, dependencies=[Depends(require_admin)])
async def update_source(source_id: int, data: SourceUpdateIn, db: AsyncSession = Depends(get_db)):
    source = await db.get(WebSource, source_id)
    if not source:
        raise HTTPException(404, "Source not found")

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(source, field, value)

    await db.commit()
    await db.refresh(source)
    return source


@router.post("/sources/{source_id}/run", dependencies=[Depends(require_admin)])
async def request_run(source_id: int, db: AsyncSession = Depends(get_db)):
    """Ставит метку ручного запуска: планировщик scraper подхватит её в течение тика."""
    source = await db.get(WebSource, source_id)
    if not source:
        raise HTTPException(404, "Source not found")

    source.run_requested_at = datetime.now(timezone.utc)
    await db.commit()
    return {"queued": True, "source_id": source_id}


@router.get("/runs", response_model=list[RunOut], dependencies=[Depends(require_admin)])
async def list_runs(
    source_id: int | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(limit)
    if source_id:
        stmt = stmt.where(CrawlRun.source_id == source_id)
    if status:
        stmt = stmt.where(CrawlRun.status == status)
    return list((await db.execute(stmt)).scalars().all())


@router.get("/moderation", response_model=list[QueueItemOut], dependencies=[Depends(require_admin)])
async def list_moderation(
    status: str = Query(default="pending"),
    source_type: str | None = Query(default=None, description="например, telegram"),
    notified: bool | None = Query(
        default=None,
        description="false — карточка ещё не отправлена в TG_ADMIN_CHAT_ID",
    ),
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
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
    rows = (await db.execute(stmt)).all()
    return [_queue_out(item, source) for item, source in rows]


@router.post(
    "/moderation/{item_id}/resolve",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def resolve_item(
    item_id: int,
    data: ModerationResolveIn,
    db: AsyncSession = Depends(get_db),
):
    """Полуавтоматическая модерация из бота: решение + необязательные уточнения.

    Уточнения пишутся в `ai_classification.manual_override`, откуда их читает
    ингест (`scraper.tg.decision.merged_findings`) — сам файл не перекачивается.
    """
    item, source = await _load_item_with_source(db, item_id)

    override: dict[str, Any] = {}
    if data.subject_id is not None:
        subject = await db.get(Subject, data.subject_id)
        if not subject:
            raise HTTPException(404, "Subject not found")
        override["subject_id"] = subject.id
        override["discipline"] = subject.canonical_name
    if data.teacher_id is not None:
        teacher = await db.get(Teacher, data.teacher_id)
        if not teacher:
            raise HTTPException(404, "Teacher not found")
        override["teacher_id"] = teacher.id
        override["teacher"] = teacher.full_name
    if data.institute_id is not None:
        institute = await db.get(Institute, data.institute_id)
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
    await db.commit()
    await db.refresh(item)
    return _queue_out(item, source)


@router.post(
    "/moderation/{item_id}/notified",
    response_model=QueueItemOut,
    dependencies=[Depends(require_admin)],
)
async def mark_notified(item_id: int, db: AsyncSession = Depends(get_db)):
    """Отмечает, что карточка отправлена в админ-чат (анти-спам при бэкфилле)."""
    item, source = await _load_item_with_source(db, item_id)
    if item.notified_at is None:
        item.notified_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(item)
    return _queue_out(item, source)


@router.post("/moderation/{item_id}/approve", response_model=QueueItemOut, dependencies=[Depends(require_admin)])
async def approve_item(
    item_id: int,
    data: ModerationDecisionIn | None = None,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(ScrapedItem, item_id)
    if not item:
        raise HTTPException(404, "Queue item not found")

    item.moderation_status = "approved"
    item.moderation_note = (data.note if data else None) or "approved manually"
    item.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(item)
    return item


@router.post("/moderation/{item_id}/reject", response_model=QueueItemOut, dependencies=[Depends(require_admin)])
async def reject_item(
    item_id: int,
    data: ModerationDecisionIn | None = None,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(ScrapedItem, item_id)
    if not item:
        raise HTTPException(404, "Queue item not found")

    item.moderation_status = "rejected"
    item.moderation_note = (data.note if data else None) or "rejected manually"
    item.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(item)
    return item


class AddSourceIn(NulSafeModel):
    """Значение для `/add_tg`, `/add_github`, `/add_site`."""

    value: str


@router.post("/sources/add-tg", dependencies=[Depends(require_admin)])
async def add_tg_source(data: AddSourceIn):
    """Фаза 18: `/add_tg` из админ-бота — публичный канал в YAML, приватный в tg_chats.txt."""
    result = await source_commands.add_tg_source(data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный Telegram-источник"))
    return result


@router.post("/sources/add-github", dependencies=[Depends(require_admin)])
async def add_github_source(data: AddSourceIn, db: AsyncSession = Depends(get_db)):
    """Фаза 18: `/add_github` — добавляет репозиторий в конфиг GitHub-скрапера."""
    result = await source_commands.add_github_source(db, data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный GitHub-репозиторий"))
    return result


@router.post("/sources/add-site", dependencies=[Depends(require_admin)])
async def add_site_source(data: AddSourceIn, db: AsyncSession = Depends(get_db)):
    """Фаза 18: `/add_site` — добавляет учебный сайт в `web_sources`."""
    result = await source_commands.add_site_source(db, data.value)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "Некорректный URL сайта"))
    return result


# --- Пакет D: единая очередь находок `discovered_sources` ---------------------


@router.get(
    "/discovered/summary",
    response_model=DiscoverySummaryOut,
    dependencies=[Depends(require_admin)],
)
async def discovered_summary(
    hours: int = Query(default=24, ge=1, le=24 * 30),
    db: AsyncSession = Depends(get_db),
):
    """Сводка для тихого дайджеста: новые и всего кандидатов."""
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
    # Пакет F1: сколько источников автопилот принял/отсеял за окно — тихая сводка.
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
    return DiscoverySummaryOut(
        new_candidates=int(new_count or 0),
        total_candidates=int(total or 0),
        auto_approved=int(auto_approved or 0),
        auto_rejected=int(auto_rejected or 0),
        hours=hours,
    )


@router.get(
    "/discovered",
    response_model=list[DiscoveredSourceOut],
    dependencies=[Depends(require_admin)],
)
async def list_discovered(
    status: str = Query(default="candidate"),
    source_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """Кандидаты (`score DESC, created_at DESC`). `status=all` — без фильтра."""
    stmt = select(DiscoveredSource)
    if status and status.lower() != "all":
        stmt = stmt.where(DiscoveredSource.status == status.lower())
    if source_type:
        stmt = stmt.where(DiscoveredSource.source_type == source_type.lower())
    stmt = stmt.order_by(DiscoveredSource.score.desc(), DiscoveredSource.created_at.desc()).limit(
        limit
    )
    return list((await db.execute(stmt)).scalars().all())


@router.post(
    "/discovered",
    response_model=DiscoveredSourceOut,
    status_code=201,
    dependencies=[Depends(require_admin)],
)
async def create_discovered(data: DiscoveredSourceIn, db: AsyncSession = Depends(get_db)):
    """Создаёт кандидата с дедупом по `identifier` (существующий возвращается как есть)."""
    identifier = data.identifier.strip()
    if not identifier:
        raise HTTPException(400, "identifier is required")
    exists = (
        await db.execute(select(DiscoveredSource).where(DiscoveredSource.identifier == identifier))
    ).scalar_one_or_none()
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
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


@router.post(
    "/discovered/{item_id}/approve",
    response_model=DiscoveredApproveOut,
    dependencies=[Depends(require_admin)],
)
async def approve_discovered(item_id: int, db: AsyncSession = Depends(get_db)):
    """Одобряет кандидата и регистрирует источник в рабочем списке сбора.

    Для сайтов/облачных папок выполняется SSRF-проверка (`parse_add_site`):
    локальные и приватные адреса отклоняются с 400, статус не меняется.
    """
    item = await db.get(DiscoveredSource, item_id)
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
    await db.commit()
    await db.refresh(item)
    return DiscoveredApproveOut(
        source=DiscoveredSourceOut.model_validate(item), registered=dict(result or {})
    )


@router.post(
    "/discovered/{item_id}/reject",
    response_model=DiscoveredSourceOut,
    dependencies=[Depends(require_admin)],
)
async def reject_discovered(item_id: int, db: AsyncSession = Depends(get_db)):
    """Отклоняет кандидата: `rejected` — постоянный чёрный список для скрапера."""
    item = await db.get(DiscoveredSource, item_id)
    if not item:
        raise HTTPException(404, "Discovered source not found")
    item.status = "rejected"
    item.decided_at = datetime.now(timezone.utc)
    item.decided_by = "admin"
    await db.commit()
    await db.refresh(item)
    return item


@router.get("/health", dependencies=[Depends(require_admin)])
async def scraper_health():
    """Прокси к /health сервиса scraper (короткий таймаут, общий HTTP-пул)."""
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
        return {"scraper": "unreachable", "error": str(exc)}
