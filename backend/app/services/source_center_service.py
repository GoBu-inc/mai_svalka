"""Сервис «Центра источников»: Web, GitHub/GitLab, Telegram-чаты и очередь sync."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException

from ..models_knowledge import TrackedRepository, WebSource
from ..repositories import scraper_admin_repo
from ..schemas_knowledge import (
    AddRepoOut,
    DiscoveredPageOut,
    DiscoveredSourceOut,
    RepoRunOut,
    SourceOut,
    TgDialogCandidateOut,
    TgDialogDisableOut,
    TgDialogEnableOut,
    TgDialogListOut,
    TrackedRepoListOut,
    TrackedRepositoryOut,
)
from . import source_commands, source_registration

_TG_USERNAME_EXTRACT_RE = re.compile(
    r"(?:^@|(?:t(?:elegram)?\.me)/)([A-Za-z0-9_]{3,64})",
    re.IGNORECASE,
)
_SKIP_TG_PATHS = frozenset({"joinchat", "c", "s", "share", "addstickers", "proxy", "socks", "iv"})


def compute_tg_link(
    tg_username: str | None,
    tg_chat_id: int | None,
    tg_topic_id: int | None = None,
) -> str | None:
    uname = str(tg_username or "").strip().lstrip("@")
    if uname and uname.lower() not in _SKIP_TG_PATHS:
        if tg_topic_id and int(tg_topic_id) > 0:
            return f"https://t.me/{uname}/{int(tg_topic_id)}"
        return f"https://t.me/{uname}"
    if tg_chat_id is not None:
        chat_s = str(int(tg_chat_id))
        if chat_s.startswith("-100") and len(chat_s) > 4:
            clean_id = chat_s[4:]
            topic = int(tg_topic_id) if (tg_topic_id and int(tg_topic_id) > 0) else 1
            return f"https://t.me/c/{clean_id}/{topic}"
    return None


def _extract_tg_username(source: WebSource) -> str | None:
    if getattr(source, "tg_username", None):
        return str(source.tg_username).strip().lstrip("@") or None
    for candidate in (source.chat_ref, source.base_url):
        match = _TG_USERNAME_EXTRACT_RE.search(str(candidate or "").strip())
        if match:
            val = match.group(1)
            if val.lower() not in _SKIP_TG_PATHS:
                return val
    return None


def source_to_out(
    source: WebSource,
    *,
    items_collected: int = 0,
    materials_published: int = 0,
) -> SourceOut:
    out = SourceOut.model_validate(source)
    out.items_collected = int(items_collected)
    out.materials_published = int(materials_published)
    if not out.display_title:
        raw_name = str(source.name or "")
        out.display_title = (
            re.sub(r"^TG:\s*@?", "", raw_name).strip() or raw_name
            if source.source_type == "telegram"
            else raw_name
        )
    if source.source_type == "telegram":
        out.tg_username = _extract_tg_username(source)
        out.tg_link = compute_tg_link(out.tg_username, source.tg_chat_id, out.tg_topic_id)
    return out


async def list_sources_enriched(db: Any, *, is_active: bool | None = None) -> list[SourceOut]:
    rows = await scraper_admin_repo.list_sources(db, is_active=is_active)
    return [
        source_to_out(src, items_collected=collected, materials_published=published)
        for src, collected, published in rows
    ]


async def _sync_tg_source_files(source: WebSource, *, active: bool) -> None:
    uname = _extract_tg_username(source)
    chat_ref = str(source.chat_ref or "").strip()
    if uname or (chat_ref and not chat_ref.startswith("-100")):
        handle = f"@{(uname or chat_ref).lstrip('@')}"
        fn = (
            source_registration.add_handle_to_channels_yaml
            if active
            else source_registration.remove_handle_from_channels_yaml
        )
        await asyncio.to_thread(fn, source_registration.tg_channels_path(), handle)
    if source.tg_chat_id is not None or chat_ref.startswith("-100"):
        chat_id_str = str(source.tg_chat_id) if source.tg_chat_id is not None else chat_ref
        fn_chat = (
            source_registration.add_chat_id_to_file
            if active
            else source_registration.remove_chat_id_from_file
        )
        await asyncio.to_thread(fn_chat, source_registration.tg_chats_path(), chat_id_str)


async def update_source_with_sync(
    db: Any, source_id: int, fields: dict[str, Any]
) -> SourceOut | None:
    source = await scraper_admin_repo.get_source(db, source_id)
    if source is None:
        return None
    was_active = bool(source.is_active)
    updated = await scraper_admin_repo.update_source(db, source, fields)
    if updated.source_type == "telegram" and "is_active" in fields:
        now_active = bool(updated.is_active)
        if now_active != was_active:
            await scraper_admin_repo.sync_tg_candidates_enabled_by_source(
                db, int(updated.id), now_active
            )
            await _sync_tg_source_files(updated, active=now_active)
    collected, published = await scraper_admin_repo.get_source_material_counts(
        db, int(updated.id)
    )
    return source_to_out(updated, items_collected=collected, materials_published=published)


async def trigger_source_run(db: Any, source_id: int) -> dict[str, Any] | None:
    source = await scraper_admin_repo.get_source(db, source_id)
    if source is None:
        return None
    await scraper_admin_repo.request_source_run(db, source)
    if source.source_type == "telegram":
        ref = str(source.chat_ref or source.tg_chat_id or _extract_tg_username(source) or "").strip()
        if ref:
            await source_registration.enqueue_sync_request({"kind": "tg", "ref": ref})
    elif source.adapter_name in {"yandex_disk", "universal"} or source.adapter_name != "github_mai":
        url = str(source.base_url or "").strip()
        await source_registration.enqueue_sync_request(
            {"kind": "site", "source_id": int(source.id), "url": url}
        )
    return {"queued": True, "source_id": int(source.id)}


def _repo_to_out(repo: TrackedRepository, materials_published: int = 0) -> TrackedRepositoryOut:
    out = TrackedRepositoryOut.model_validate(repo)
    out.materials_published = int(materials_published)
    return out


async def list_repositories(
    db: Any,
    *,
    provider: str = "all",
    status: str = "all",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> TrackedRepoListOut:
    rows, total, counts = await scraper_admin_repo.list_tracked_repos(
        db, provider=provider, status=status, q=q, limit=limit, offset=offset
    )
    return TrackedRepoListOut(
        items=[_repo_to_out(repo, pub) for repo, pub in rows],
        total=total,
        counts=counts,
    )


def parse_repo_input(raw: str) -> tuple[str, str, str]:
    value = str(raw or "").strip()
    if not value:
        return "", "", "Укажите ссылку на GitHub/GitLab или путь owner/repo."
    if "://" in value or value.lower().startswith(("github.com/", "gitlab.com/", "www.")):
        probe = value if "://" in value else f"https://{value}"
        parsed = urlparse(probe)
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host == "gitlab.com":
            repo, err = source_commands.parse_add_gitlab(value)
            return ("gitlab", repo, err)
        if host == "github.com":
            repo, err = source_commands.parse_add_github(value)
            return ("github", repo, err)
        return "", "", "Поддерживаются только репозитории github.com и gitlab.com."
    repo, err = source_commands.parse_add_github(value)
    return ("github", repo, err)


async def add_repository(db: Any, raw_value: str) -> AddRepoOut:
    provider, repo_name, err = parse_repo_input(raw_value)
    if err:
        raise HTTPException(400, err)
    if provider == "gitlab":
        res = await source_commands.add_gitlab_source(db, repo_name, commit=True)
    else:
        res = await source_commands.add_github_source(db, repo_name, commit=True)
    if not res.get("ok"):
        raise HTTPException(400, str(res.get("error") or "Не удалось добавить репозиторий"))
    tracked = await scraper_admin_repo.get_tracked_repo_by_name(db, provider, repo_name)
    if tracked is None:
        raise HTTPException(500, "Репозиторий не сохранён в tracked_repositories")
    pub = (await scraper_admin_repo.get_repo_published_counts(db, [tracked])).get(int(tracked.id), 0)
    return AddRepoOut(
        ok=True,
        provider="gitlab" if provider == "gitlab" else "github",
        full_name=tracked.full_name,
        repository=_repo_to_out(tracked, pub),
        added=bool(res.get("added")),
        queued=bool(res.get("queued")),
        message=str(res.get("message") or ""),
    )


async def update_repository(
    db: Any, repo_id: int, *, is_active: bool | None = None, reset_status: bool = False
) -> TrackedRepositoryOut:
    repo = await scraper_admin_repo.get_tracked_repo(db, repo_id)
    if repo is None:
        raise HTTPException(404, "Repository not found")
    if is_active is not None:
        repo.is_active = bool(is_active)
    if reset_status:
        repo.last_status = None
        repo.last_error = None
    repo.updated_at = datetime.now(timezone.utc)
    repo = await scraper_admin_repo.commit_and_refresh(db, repo)
    pub = (await scraper_admin_repo.get_repo_published_counts(db, [repo])).get(int(repo.id), 0)
    return _repo_to_out(repo, pub)


async def run_repository(db: Any, repo_id: int) -> RepoRunOut:
    repo = await scraper_admin_repo.get_tracked_repo(db, repo_id)
    if repo is None:
        await scraper_admin_repo.release_readonly_tx(db)
        raise HTTPException(404, "Repository not found")
    r_id = int(repo.id)
    s_id = int(repo.source_id)
    provider = str(repo.provider)
    full_name = str(repo.full_name)
    await scraper_admin_repo.release_readonly_tx(db)
    queued = await source_registration.enqueue_sync_request(
        {
            "kind": provider,
            "repo": full_name,
            "repo_id": r_id,
            "source_id": s_id,
        }
    )
    return RepoRunOut(queued=queued, repo_id=r_id, provider=provider, full_name=full_name)


async def list_tg_dialogs(
    db: Any, *, q: str = "", kind: str = "all", limit: int = 200, offset: int = 0
) -> TgDialogListOut:
    rows, total, last_synced = await scraper_admin_repo.list_tg_dialogs(
        db, q=q, kind=kind, limit=limit, offset=offset
    )
    items = []
    for row in rows:
        dto = TgDialogCandidateOut.model_validate(row)
        dto.tg_link = compute_tg_link(
            row.tg_username, row.tg_chat_id, row.topic_id if row.topic_id > 0 else None
        )
        items.append(dto)
    return TgDialogListOut(items=items, total=total, last_synced_at=last_synced, refresh_queued=False)


async def request_tg_dialogs_refresh() -> dict[str, bool]:
    queued = await source_registration.enqueue_sync_request({"kind": "tg_dialogs_refresh"})
    return {"ok": bool(queued)}


async def enable_tg_dialogs(
    db: Any,
    *,
    dialog_ids: list[int],
    default_institute_id: int | None,
    trigger_sync: bool,
) -> TgDialogEnableOut:
    if default_institute_id is not None:
        inst = await scraper_admin_repo.get_institute(db, default_institute_id)
        if inst is None:
            raise HTTPException(404, "Institute not found")
    candidates = await scraper_admin_repo.get_tg_dialogs_by_ids(db, dialog_ids)
    if not candidates:
        raise HTTPException(404, "Telegram dialog candidates not found")

    post_actions: list[dict[str, Any]] = []
    source_ids: list[int] = []
    enabled = 0
    for cand in candidates:
        if cand.kind not in {"channel", "megagroup", "group"}:
            continue
        uname = str(cand.tg_username or "").strip().lstrip("@") or None
        topic = int(cand.topic_id) if int(cand.topic_id or 0) > 0 else None
        disp_title = (
            f"{cand.title} · {cand.topic_title}" if cand.topic_title else cand.title
        )[:300]
        base_name = f"TG: {disp_title}"[:200]
        source = await scraper_admin_repo.find_tg_web_source(
            db, tg_chat_id=cand.tg_chat_id, tg_username=uname, name=base_name
        )
        if source is None:
            existing_name = await scraper_admin_repo.get_source_by_name(db, base_name)
            src_name = f"TG: {disp_title} ({cand.tg_chat_id})"[:200] if existing_name else base_name
            tg_url = compute_tg_link(uname, cand.tg_chat_id, topic) or f"https://t.me/{cand.tg_chat_id}"
            source = WebSource(
                name=src_name, base_url=tg_url[:600], source_type="telegram", adapter_name="telethon",
                crawl_interval_hours=24, max_pages=100, allowed_domains=[],
                config_json={"topic_id": topic} if topic else {}, is_active=True,
                chat_ref=(f"@{uname}" if uname else str(cand.tg_chat_id)),
                tg_chat_id=int(cand.tg_chat_id), display_title=disp_title, tg_username=uname,
                tg_topic_id=topic, default_institute_id=default_institute_id,
            )
            db.add(source)
            await db.flush()
        else:
            source.is_active = True
            source.display_title = disp_title
            if uname and not source.tg_username:
                source.tg_username = uname
            if source.tg_chat_id is None:
                source.tg_chat_id = int(cand.tg_chat_id)
            if topic is not None and source.tg_topic_id is None:
                source.tg_topic_id = topic
            if default_institute_id is not None:
                source.default_institute_id = default_institute_id
            await db.flush()

        cand.is_enabled = True
        cand.source_id = int(source.id)
        if int(source.id) not in source_ids:
            source_ids.append(int(source.id))
        enabled += 1

        if uname:
            post_actions.append({"action": "write_tg_channel", "path": source_registration.tg_channels_path(), "value": f"@{uname}"})
        else:
            post_actions.append({"action": "write_tg_chat", "path": source_registration.tg_chats_path(), "value": str(cand.tg_chat_id)})
        if trigger_sync:
            ref = f"@{uname}" if uname else str(cand.tg_chat_id)
            post_actions.append({"action": "sync_job", "job": {"kind": "tg", "ref": ref}})

    await db.commit()
    await source_commands.flush_post_commit_actions(post_actions)
    queued = sum(1 for a in post_actions if a.get("action") == "sync_job")
    return TgDialogEnableOut(ok=True, enabled=enabled, queued=queued, source_ids=source_ids)


async def disable_tg_dialogs(db: Any, *, dialog_ids: list[int]) -> TgDialogDisableOut:
    candidates = await scraper_admin_repo.get_tg_dialogs_by_ids(db, dialog_ids)
    disabled = 0
    file_ops: list[WebSource] = []
    for cand in candidates:
        cand.is_enabled = False
        disabled += 1
        if cand.source_id is not None:
            src = await scraper_admin_repo.get_source(db, int(cand.source_id))
            if src is not None and src.is_active:
                src.is_active = False
                file_ops.append(src)
    await db.commit()
    for src in file_ops:
        await _sync_tg_source_files(src, active=False)
    return TgDialogDisableOut(ok=True, disabled=disabled)


async def list_discovered_page(
    db: Any, *, status: str, source_type: str | None, q: str, limit: int, offset: int
) -> DiscoveredPageOut:
    items, total, counts = await scraper_admin_repo.list_discovered_page(
        db, status=status, source_type=source_type, q=q, limit=limit, offset=offset
    )
    return DiscoveredPageOut(
        items=[DiscoveredSourceOut.model_validate(item) for item in items],
        total=total,
        counts_by_status=counts,
    )
