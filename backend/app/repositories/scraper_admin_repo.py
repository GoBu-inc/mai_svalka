"""Репозиторий управления парсером и источниками (`/scraper/*`)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material
from ..models_knowledge import (
    CrawlRun,
    DiscoveredSource,
    Institute,
    ScrapedItem,
    Subject,
    Teacher,
    TgDialogCandidate,
    TrackedRepository,
    WebSource,
)


async def list_sources(
    db: AsyncSession, *, is_active: bool | None = None
) -> list[tuple[WebSource, int, int]]:
    agg = (
        select(
            ScrapedItem.source_id.label("source_id"),
            func.count(ScrapedItem.id).label("items_collected"),
            func.count(func.distinct(Material.id))
            .filter(Material.moderation_status == "approved")
            .label("materials_published"),
        )
        .select_from(ScrapedItem)
        .outerjoin(Material, Material.id == ScrapedItem.material_id)
        .group_by(ScrapedItem.source_id)
        .subquery()
    )
    stmt = (
        select(
            WebSource,
            func.coalesce(agg.c.items_collected, 0),
            func.coalesce(agg.c.materials_published, 0),
        )
        .outerjoin(agg, agg.c.source_id == WebSource.id)
        .order_by(WebSource.name)
    )
    if is_active is not None:
        stmt = stmt.where(WebSource.is_active.is_(is_active))
    rows = (await db.execute(stmt)).all()
    return [(row[0], int(row[1] or 0), int(row[2] or 0)) for row in rows]


async def get_source_material_counts(db: AsyncSession, source_id: int) -> tuple[int, int]:
    row = (
        await db.execute(
            select(
                func.count(ScrapedItem.id),
                func.count(func.distinct(Material.id)).filter(Material.moderation_status == "approved"),
            )
            .select_from(ScrapedItem)
            .outerjoin(Material, Material.id == ScrapedItem.material_id)
            .where(ScrapedItem.source_id == int(source_id))
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


async def get_source_by_name(db: AsyncSession, name: str) -> WebSource | None:
    return (await db.execute(select(WebSource).where(WebSource.name == name))).scalar_one_or_none()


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
    db: AsyncSession, *, source_id: int | None, status: str | None, limit: int
) -> list[CrawlRun]:
    stmt = select(CrawlRun).order_by(CrawlRun.started_at.desc()).limit(limit)
    if source_id:
        stmt = stmt.where(CrawlRun.source_id == source_id)
    if status:
        stmt = stmt.where(CrawlRun.status == status)
    return list((await db.execute(stmt)).scalars().all())


async def list_moderation_items(
    db: AsyncSession, *, status: str, source_type: str | None, notified: bool | None, limit: int
) -> list[tuple[ScrapedItem, WebSource]]:
    stmt = select(ScrapedItem, WebSource).join(WebSource, ScrapedItem.source_id == WebSource.id)
    if status:
        stmt = stmt.where(ScrapedItem.moderation_status == status)
    if source_type:
        stmt = stmt.where(WebSource.source_type == source_type)
    if notified is False:
        stmt = stmt.where(ScrapedItem.notified_at.is_(None))
    elif notified is True:
        stmt = stmt.where(ScrapedItem.notified_at.is_not(None))
    return list((await db.execute(stmt.order_by(ScrapedItem.created_at.desc()).limit(limit))).all())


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
    row = (
        await db.execute(
            select(
                func.count(DiscoveredSource.id)
                .filter(DiscoveredSource.status == "candidate", DiscoveredSource.created_at >= since)
                .label("new_count"),
                func.count(DiscoveredSource.id)
                .filter(DiscoveredSource.status == "candidate")
                .label("total"),
                func.count(DiscoveredSource.id)
                .filter(
                    DiscoveredSource.status == "approved",
                    DiscoveredSource.decided_by.like("auto:%"),
                    DiscoveredSource.decided_at >= since,
                )
                .label("auto_approved"),
                func.count(DiscoveredSource.id)
                .filter(
                    DiscoveredSource.status == "rejected",
                    DiscoveredSource.decided_by.like("auto:%"),
                    DiscoveredSource.decided_at >= since,
                )
                .label("auto_rejected"),
            )
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)


async def list_discovered(
    db: AsyncSession, *, status: str, source_type: str | None, limit: int
) -> list[DiscoveredSource]:
    stmt = select(DiscoveredSource)
    if status and status.lower() != "all":
        stmt = stmt.where(DiscoveredSource.status == status.lower())
    if source_type:
        stmt = stmt.where(DiscoveredSource.source_type == source_type.lower())
    stmt = stmt.order_by(DiscoveredSource.score.desc(), DiscoveredSource.created_at.desc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all())


async def list_discovered_page(
    db: AsyncSession,
    *,
    status: str,
    source_type: str | None,
    q: str,
    limit: int,
    offset: int,
) -> tuple[list[DiscoveredSource], int, dict[str, int]]:
    status_rows = (
        await db.execute(
            select(DiscoveredSource.status, func.count(DiscoveredSource.id)).group_by(
                DiscoveredSource.status
            )
        )
    ).all()
    counts = {"candidate": 0, "approved": 0, "rejected": 0}
    for st, cnt in status_rows:
        counts[str(st)] = int(cnt or 0)
    counts["all"] = sum(counts.get(k, 0) for k in ("candidate", "approved", "rejected"))

    conditions = []
    if status and status.lower() != "all":
        conditions.append(DiscoveredSource.status == status.lower())
    if source_type and source_type.lower() != "all":
        conditions.append(DiscoveredSource.source_type == source_type.lower())
    cleaned_q = q.strip()
    if cleaned_q:
        pat = f"%{cleaned_q}%"
        conditions.append(
            or_(
                DiscoveredSource.identifier.ilike(pat),
                DiscoveredSource.title.ilike(pat),
                DiscoveredSource.url.ilike(pat),
                DiscoveredSource.discovered_from.ilike(pat),
            )
        )
    stmt = select(DiscoveredSource)
    count_stmt = select(func.count(DiscoveredSource.id))
    if conditions:
        stmt = stmt.where(*conditions)
        count_stmt = count_stmt.where(*conditions)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    items = list(
        (
            await db.execute(
                stmt.order_by(DiscoveredSource.score.desc(), DiscoveredSource.created_at.desc())
                .offset(max(0, int(offset)))
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    return items, total, counts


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


# --- Tracked repositories (GitHub / GitLab) ---------------------------------


async def resolve_repo_parent_source(db: AsyncSession, provider: str) -> WebSource | None:
    prov = str(provider or "").strip().lower()
    if prov == "gitlab":
        order_expr = case(
            (WebSource.adapter_name == "gitlab_mai", 0),
            (WebSource.adapter_name == "gitlab", 1),
            else_=2,
        )
        stmt = (
            select(WebSource)
            .where(WebSource.adapter_name.in_(["gitlab_mai", "gitlab", "github_mai"]))
            .order_by(order_expr, WebSource.id)
            .limit(1)
        )
    else:
        stmt = (
            select(WebSource)
            .where(WebSource.adapter_name == "github_mai")
            .order_by(WebSource.id)
            .limit(1)
        )
    return (await db.execute(stmt)).scalars().first()


async def get_tracked_repo(db: AsyncSession, repo_id: int) -> TrackedRepository | None:
    return await db.get(TrackedRepository, repo_id)


async def get_tracked_repo_by_name(
    db: AsyncSession, provider: str, full_name: str
) -> TrackedRepository | None:
    return (
        await db.execute(
            select(TrackedRepository)
            .where(
                TrackedRepository.provider == provider.lower(),
                func.lower(TrackedRepository.full_name) == full_name.strip().strip("/").lower(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def get_repo_published_counts(
    db: AsyncSession, repos: list[TrackedRepository]
) -> dict[int, int]:
    if not repos:
        return {}
    repo_ids = [int(r.id) for r in repos]
    needle = func.concat("/", func.lower(TrackedRepository.full_name), "/")
    url_match = or_(
        func.strpos(func.concat(func.lower(ScrapedItem.url), "/"), needle) > 0,
        func.strpos(func.concat(func.lower(func.coalesce(ScrapedItem.file_url, "")), "/"), needle) > 0,
    )
    rows = (
        await db.execute(
            select(TrackedRepository.id, func.count(func.distinct(Material.id)))
            .select_from(TrackedRepository)
            .outerjoin(ScrapedItem, url_match)
            .outerjoin(
                Material,
                (Material.id == ScrapedItem.material_id) & (Material.moderation_status == "approved"),
            )
            .where(TrackedRepository.id.in_(repo_ids))
            .group_by(TrackedRepository.id)
        )
    ).all()
    return {int(rid): int(cnt or 0) for rid, cnt in rows}


async def list_tracked_repos(
    db: AsyncSession,
    *,
    provider: str = "all",
    status: str = "all",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[tuple[TrackedRepository, int]], int, dict[str, int]]:
    cnt_row = (
        await db.execute(
            select(
                func.count(TrackedRepository.id),
                func.count(TrackedRepository.id).filter(TrackedRepository.provider == "github"),
                func.count(TrackedRepository.id).filter(TrackedRepository.provider == "gitlab"),
                func.count(TrackedRepository.id).filter(TrackedRepository.is_active.is_(True)),
                func.count(TrackedRepository.id).filter(TrackedRepository.is_active.is_(False)),
                func.count(TrackedRepository.id).filter(TrackedRepository.last_status == "error"),
            )
        )
    ).one()
    counts = {
        "all": int(cnt_row[0] or 0),
        "github": int(cnt_row[1] or 0),
        "gitlab": int(cnt_row[2] or 0),
        "active": int(cnt_row[3] or 0),
        "paused": int(cnt_row[4] or 0),
        "error": int(cnt_row[5] or 0),
    }

    conditions = []
    prov = (provider or "all").strip().lower()
    if prov in {"github", "gitlab"}:
        conditions.append(TrackedRepository.provider == prov)
    st = (status or "all").strip().lower()
    if st == "active":
        conditions.append(TrackedRepository.is_active.is_(True))
    elif st == "paused":
        conditions.append(TrackedRepository.is_active.is_(False))
    elif st == "error":
        conditions.append(TrackedRepository.last_status == "error")
    elif st == "pending":
        conditions.append(TrackedRepository.pending_files_count > 0)
    cleaned_q = q.strip()
    if cleaned_q:
        pat = f"%{cleaned_q}%"
        conditions.append(or_(TrackedRepository.full_name.ilike(pat), TrackedRepository.html_url.ilike(pat)))

    count_stmt = select(func.count(TrackedRepository.id))
    stmt = select(TrackedRepository)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        stmt = stmt.where(*conditions)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    repos = list(
        (
            await db.execute(
                stmt.order_by(TrackedRepository.is_active.desc(), TrackedRepository.id.desc())
                .offset(max(0, int(offset)))
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    published_map = await get_repo_published_counts(db, repos)
    return [(r, published_map.get(int(r.id), 0)) for r in repos], total, counts


async def upsert_tracked_repo_sync_batch(db: AsyncSession, items: list[dict[str, Any]]) -> int:
    if not items:
        return 0
    now = datetime.now(timezone.utc)
    updated = 0
    for item in items:
        prov = str(item.get("provider") or "").strip().lower()
        name = str(item.get("full_name") or "").strip().strip("/")
        if prov not in {"github", "gitlab"} or not name:
            continue
        existing = await get_tracked_repo_by_name(db, prov, name)
        if existing is None:
            parent = await resolve_repo_parent_source(db, prov)
            if parent is None:
                continue
            host = "gitlab.com" if prov == "gitlab" else "github.com"
            existing = TrackedRepository(
                source_id=int(parent.id),
                provider=prov,
                full_name=name[:255],
                html_url=str(item.get("html_url") or f"https://{host}/{name}")[:600],
            )
            db.add(existing)
        for field in (
            "html_url", "default_branch", "last_commit_sha", "etag",
            "last_status", "last_error", "files_total", "files_ingested",
            "pending_files_count", "institute_number",
        ):
            if field in item and item[field] is not None:
                setattr(existing, field, item[field])
        if item.get("last_status"):
            existing.last_crawled_at = now
        existing.updated_at = now
        updated += 1
    await db.commit()
    return updated


# --- Telegram dialog candidates ---------------------------------------------


async def list_tg_dialogs(
    db: AsyncSession, *, q: str = "", kind: str = "all", limit: int = 200, offset: int = 0
) -> tuple[list[TgDialogCandidate], int, datetime | None]:
    last_synced = (await db.execute(select(func.max(TgDialogCandidate.synced_at)))).scalar_one_or_none()
    conditions = []
    k = (kind or "all").strip().lower()
    if k in {"channel", "megagroup", "group"}:
        conditions.append(TgDialogCandidate.kind == k)
    elif k == "forum":
        conditions.append(TgDialogCandidate.is_forum.is_(True))
    cleaned_q = q.strip()
    if cleaned_q:
        pat = f"%{cleaned_q}%"
        conditions.append(
            or_(
                TgDialogCandidate.title.ilike(pat),
                TgDialogCandidate.topic_title.ilike(pat),
                TgDialogCandidate.tg_username.ilike(pat),
            )
        )
    count_stmt = select(func.count(TgDialogCandidate.id))
    stmt = select(TgDialogCandidate)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        stmt = stmt.where(*conditions)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    rows = list(
        (
            await db.execute(
                stmt.order_by(
                    TgDialogCandidate.is_enabled.desc(),
                    TgDialogCandidate.participants_count.desc(),
                    TgDialogCandidate.id.asc(),
                )
                .offset(max(0, int(offset)))
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    return rows, total, last_synced


async def upsert_tg_dialogs_batch(db: AsyncSession, items: list[dict[str, Any]]) -> int:
    if not items:
        return 0
    now = datetime.now(timezone.utc)
    tg_sources = list(
        (await db.execute(select(WebSource).where(WebSource.source_type == "telegram"))).scalars().all()
    )
    by_chat_id = {int(s.tg_chat_id): s for s in tg_sources if s.tg_chat_id is not None}
    saved = 0
    for raw in items:
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in {"channel", "megagroup", "group"}:
            continue
        chat_id, topic_id = int(raw["tg_chat_id"]), max(0, int(raw.get("topic_id") or 0))
        title = str(raw.get("title") or "").strip()[:300]
        if not title:
            continue
        username = (str(raw.get("tg_username") or "").strip().lstrip("@")[:100]) or None
        matched_src = by_chat_id.get(chat_id)
        values = {
            "tg_chat_id": chat_id,
            "topic_id": topic_id,
            "title": title,
            "topic_title": (str(raw.get("topic_title") or "").strip()[:300]) or None,
            "kind": kind,
            "tg_username": username,
            "participants_count": max(0, int(raw.get("participants_count") or 0)),
            "is_forum": bool(raw.get("is_forum", False)),
            "is_enabled": bool(matched_src.is_active) if matched_src is not None else False,
            "source_id": int(matched_src.id) if matched_src is not None else None,
            "synced_at": now,
            "created_at": now,
            "updated_at": now,
        }
        update_set = {
            k: values[k]
            for k in ("title", "topic_title", "kind", "tg_username", "participants_count", "is_forum", "synced_at", "updated_at")
        }
        await db.execute(
            pg_insert(TgDialogCandidate)
            .values(**values)
            .on_conflict_do_update(index_elements=["tg_chat_id", "topic_id"], set_=update_set)
        )
        saved += 1
    await db.commit()
    return saved


async def get_tg_dialogs_by_ids(db: AsyncSession, dialog_ids: list[int]) -> list[TgDialogCandidate]:
    if not dialog_ids:
        return []
    return list(
        (await db.execute(select(TgDialogCandidate).where(TgDialogCandidate.id.in_(dialog_ids)))).scalars().all()
    )


async def find_tg_web_source(
    db: AsyncSession, *, tg_chat_id: int | None, tg_username: str | None, name: str
) -> WebSource | None:
    conds = []
    if tg_chat_id is not None:
        conds.append(WebSource.tg_chat_id == int(tg_chat_id))
    if tg_username:
        uname = tg_username.strip().lstrip("@").lower()
        conds.append(func.lower(WebSource.tg_username) == uname)
        conds.append(func.lower(WebSource.chat_ref).in_([uname, f"@{uname}"]))
    conds.append(WebSource.name == name)
    return (await db.execute(select(WebSource).where(or_(*conds)).limit(1))).scalars().first()


async def sync_tg_candidates_enabled_by_source(
    db: AsyncSession, source_id: int, is_enabled: bool
) -> None:
    candidates = list(
        (await db.execute(select(TgDialogCandidate).where(TgDialogCandidate.source_id == int(source_id)))).scalars().all()
    )
    if not candidates:
        return
    for cand in candidates:
        cand.is_enabled = bool(is_enabled)
    await db.commit()


async def release_readonly_tx(db: AsyncSession) -> None:
    in_tx = getattr(db, "in_transaction", None)
    if callable(in_tx):
        if in_tx() and not (
            getattr(db, "new", None)
            or getattr(db, "dirty", None)
            or getattr(db, "deleted", None)
        ):
            await db.rollback()
    elif hasattr(db, "rollback"):
        await db.rollback()
