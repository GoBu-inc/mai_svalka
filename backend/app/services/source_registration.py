"""Регистрация рабочих источников сбора (Web/GitHub/Я.Диск/Telegram) и файлы scraper."""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

SYNC_QUEUE_KEY = "scraper:sync_requests"
_PRIVATE_CHAT_RE = re.compile(r"^-100\d{5,}$")
_YANDEX_DISK_HOSTS = (
    "disk.yandex.ru", "disk.yandex.com", "disk.yandex.by",
    "disk.yandex.kz", "disk.yandex.ua", "disk.yandex.com.tr", "yadi.sk",
)


def scraper_dir() -> Path:
    return Path(str(os.getenv("SCRAPER_DIR") or "/scraper").strip() or "/scraper")

def tg_channels_path(base: str | Path | None = None) -> Path:
    return (Path(base) if base else scraper_dir()) / "seed" / "tg_channels.yaml"

def tg_chats_path(base: str | Path | None = None) -> Path:
    custom = str(os.getenv("TG_CHATS_FILE") or "").strip()
    return Path(custom) if custom and base is None else (Path(base) if base else scraper_dir()) / ".state" / "tg_chats.txt"

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    try:
        tmp.replace(path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        if exc.errno == errno.EBUSY:
            path.write_text(text, encoding="utf-8", newline="\n")
        else:
            raise


def add_handle_to_channels_yaml(path: str | Path, handle: str) -> bool:
    target = Path(path)
    normalized = str(handle or "").strip().lstrip("@").lower()
    if not normalized:
        return False
    try:
        text_value = target.read_text(encoding="utf-8")
    except OSError:
        text_value = "seeds: []\napproved: []\n"
    lines = text_value.splitlines()
    in_approved, approved_index = False, None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith("#") and ":" in line:
            in_approved = stripped.split(":", 1)[0].strip() == "approved"
            if in_approved:
                approved_index = index
            continue
        if in_approved and stripped.startswith("-"):
            if stripped[1:].strip().strip("'\"").lstrip("@").lower() == normalized:
                return False
    if approved_index is not None:
        if lines[approved_index].split(":", 1)[1].strip() in {"[]", "[ ]"}:
            lines[approved_index] = "approved:"
        lines.insert(approved_index + 1, f'  - "@{normalized}"')
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["approved:", f'  - "@{normalized}"'])
    _atomic_write(target, "\n".join(lines) + "\n")
    return True


def add_chat_id_to_file(path: str | Path, chat_id: str) -> bool:
    target, value = Path(path), str(chat_id or "").strip()
    if not _PRIVATE_CHAT_RE.match(value):
        return False
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        raw = ""
    existing = [line.split("#", 1)[0].strip() for line in raw.splitlines() if line.split("#", 1)[0].strip()]
    if value in existing:
        return False
    body = raw + ("\n" if raw and not raw.endswith("\n") else "") + value + "\n"
    _atomic_write(target, body)
    return True


def remove_handle_from_channels_yaml(path: str | Path, handle: str) -> bool:
    target = Path(path)
    normalized = str(handle or "").strip().lstrip("@").lower()
    if not normalized:
        return False
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    kept, in_approved, removed = [], False, False
    for line in lines:
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith("#") and ":" in line:
            in_approved = stripped.split(":", 1)[0].strip() == "approved"
            kept.append(line)
            continue
        if in_approved and stripped.startswith("-") and stripped[1:].strip().strip("'\"").lstrip("@").lower() == normalized:
            removed = True
            continue
        kept.append(line)
    if removed:
        _atomic_write(target, "\n".join(kept) + "\n")
    return removed


def remove_chat_id_from_file(path: str | Path, chat_id: str) -> bool:
    target, value = Path(path), str(chat_id or "").strip()
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return False
    kept, removed = [], False
    for line in raw.splitlines():
        item = line.split("#", 1)[0].strip()
        if item and item == value:
            removed = True
            continue
        kept.append(line)
    if removed:
        _atomic_write(target, "\n".join(kept) + ("\n" if kept else ""))
    return removed


async def enqueue_sync_request(job: dict[str, Any]) -> bool:
    try:
        from ..redis_client import get_async_redis

        await get_async_redis().rpush(SYNC_QUEUE_KEY, json.dumps(job, ensure_ascii=False))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("source_registration: не удалось положить задачу sync в Redis: %s", exc)
        return False


def is_yandex_public_link(url: str) -> bool:
    try:
        parts = urlparse(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _YANDEX_DISK_HOSTS:
        return False
    return "/d/" in (parts.path or "") or "/i/" in (parts.path or "") or "public_key=" in (parts.query or "")


def is_gdrive_folder_link(url: str) -> bool:
    try:
        parts = urlparse(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host == "drive.google.com" and "/folders/" in (parts.path or "")


def _added_flag(added: bool) -> str:
    return "добавлен" if added else "уже был в конфиге"


class SourceRegistrationService:
    """Сервис регистрации источников без удержания БД-транзакции на Redis/диск I/O."""

    @staticmethod
    async def flush_post_commit(actions: list[dict[str, Any]], *, enqueue_fn: Any = None) -> None:
        enqueue = enqueue_fn or enqueue_sync_request
        for act in actions:
            kind = act.get("action")
            if kind == "write_tg_chat":
                await asyncio.to_thread(add_chat_id_to_file, act["path"], act["value"])
            elif kind == "write_tg_channel":
                await asyncio.to_thread(add_handle_to_channels_yaml, act["path"], act["value"])
            elif kind == "sync_job":
                await enqueue(act["job"])

    @staticmethod
    async def register_tg(
        kind: str, normalized: str, *, base_dir: str | Path | None = None,
        defer_io: bool = False, channels_path_fn: Any = None, chats_path_fn: Any = None, enqueue_fn: Any = None,
    ) -> dict[str, Any]:
        get_chats, get_channels = chats_path_fn or tg_chats_path, channels_path_fn or tg_channels_path
        enqueue = enqueue_fn or enqueue_sync_request
        if kind == "private":
            path, ref = get_chats(base_dir), normalized
            write_action = {"action": "write_tg_chat", "path": path, "value": normalized}
        else:
            path, ref = get_channels(base_dir), normalized.lstrip("@")
            write_action = {"action": "write_tg_channel", "path": path, "value": normalized}
        job = {"kind": "tg", "ref": ref}
        if defer_io:
            return {
                "ok": True, "kind": kind, "value": normalized, "file": str(path),
                "added": True, "queued": False,
                "post_commit_actions": [write_action, {"action": "sync_job", "job": job}],
                "message": f"Telegram-источник {normalized} запланирован к добавлению.",
            }
        added = await asyncio.to_thread(
            add_chat_id_to_file if kind == "private" else add_handle_to_channels_yaml, path, normalized
        )
        queued = await enqueue(job)
        return {
            "ok": True, "kind": kind, "value": normalized, "file": str(path),
            "added": added, "queued": queued,
            "message": f"Telegram-источник {normalized} {_added_flag(added)}"
            + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
        }

    @staticmethod
    async def register_github(db: Any, repo: str, *, commit: bool = True, enqueue_fn: Any = None) -> dict[str, Any]:
        from sqlalchemy import func, select
        from ..models_knowledge import TrackedRepository, WebSource

        enqueue = enqueue_fn or enqueue_sync_request
        source = (await db.execute(select(WebSource).where(WebSource.adapter_name == "github_mai"))).scalars().first()
        if source is None:
            return {"ok": False, "error": "Источник github_mai не найден в web_sources."}
        config = dict(source.config_json or {})
        repos = [str(i) for i in (config.get("seed_repos") or [])]
        added = repo.lower() not in {i.lower() for i in repos}
        if added:
            repos.append(repo)
        config["seed_repos"], config["max_file_mb"] = repos, 100
        source.config_json, source.is_active = config, True
        await db.flush()
        source_id = int(source.id)

        tracked = (
            await db.execute(
                select(TrackedRepository)
                .where(
                    TrackedRepository.provider == "github",
                    func.lower(TrackedRepository.full_name) == repo.lower(),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if tracked is None:
            tracked = TrackedRepository(
                source_id=source_id,
                provider="github",
                full_name=repo[:255],
                html_url=f"https://github.com/{repo}"[:600],
                is_seed=True,
                is_active=True,
            )
            db.add(tracked)
            await db.flush()
            added = True
        else:
            tracked.is_seed = True
            tracked.is_active = True
            await db.flush()

        repo_id = int(tracked.id)
        job = {"kind": "github", "repo": repo, "repo_id": repo_id, "source_id": source_id}
        if not commit:
            return {
                "ok": True, "kind": "github", "value": repo, "source_id": source_id,
                "repo_id": repo_id,
                "added": added, "queued": False, "post_commit_actions": [{"action": "sync_job", "job": job}],
                "message": f"GitHub-репозиторий {repo} {_added_flag(added)}.",
            }
        await db.commit()
        queued = await enqueue(job)
        return {
            "ok": True, "kind": "github", "value": repo, "source_id": source_id,
            "repo_id": repo_id,
            "added": added, "queued": queued,
            "message": f"GitHub-репозиторий {repo} {_added_flag(added)}"
            + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
        }

    @staticmethod
    async def register_gitlab(db: Any, repo: str, *, commit: bool = True, enqueue_fn: Any = None) -> dict[str, Any]:
        from sqlalchemy import case, func, select
        from ..models_knowledge import TrackedRepository, WebSource

        enqueue = enqueue_fn or enqueue_sync_request
        order_expr = case(
            (WebSource.adapter_name == "gitlab_mai", 0),
            (WebSource.adapter_name == "gitlab", 1),
            else_=2,
        )
        source = (
            await db.execute(
                select(WebSource)
                .where(WebSource.adapter_name.in_(["gitlab_mai", "gitlab", "github_mai"]))
                .order_by(order_expr, WebSource.id)
                .limit(1)
            )
        ).scalars().first()
        if source is None:
            return {"ok": False, "error": "Базовый источник для GitLab не найден в web_sources."}
        source_id = int(source.id)
        tracked = (
            await db.execute(
                select(TrackedRepository)
                .where(
                    TrackedRepository.provider == "gitlab",
                    func.lower(TrackedRepository.full_name) == repo.lower(),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        added = tracked is None
        if tracked is None:
            tracked = TrackedRepository(
                source_id=source_id,
                provider="gitlab",
                full_name=repo[:255],
                html_url=f"https://gitlab.com/{repo}"[:600],
                is_seed=False,
                is_active=True,
            )
            db.add(tracked)
        else:
            tracked.is_active = True
        await db.flush()
        repo_id = int(tracked.id)
        job = {"kind": "gitlab", "repo": repo, "repo_id": repo_id, "source_id": source_id}
        if not commit:
            return {
                "ok": True, "kind": "gitlab", "value": repo, "source_id": source_id,
                "repo_id": repo_id,
                "added": added, "queued": False, "post_commit_actions": [{"action": "sync_job", "job": job}],
                "message": f"GitLab-репозиторий {repo} {_added_flag(added)}.",
            }
        await db.commit()
        queued = await enqueue(job)
        return {
            "ok": True, "kind": "gitlab", "value": repo, "source_id": source_id,
            "repo_id": repo_id,
            "added": added, "queued": queued,
            "message": f"GitLab-репозиторий {repo} {_added_flag(added)}"
            + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
        }

    @staticmethod
    async def register_site(db: Any, url: str, *, commit: bool = True, enqueue_fn: Any = None) -> dict[str, Any]:
        from sqlalchemy import select
        from ..models_knowledge import WebSource

        enqueue = enqueue_fn or enqueue_sync_request
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        name = f"Сайт: {host}"
        source = (await db.execute(select(WebSource).where(WebSource.name == name))).scalar_one_or_none()
        now, added = datetime.now(timezone.utc), source is None
        if source is None:
            source = WebSource(
                name=name[:200], base_url=f"{parsed.scheme}://{host}/"[:600],
                source_type="edu_archive", adapter_name="universal", crawl_interval_hours=24, max_pages=10,
                allowed_domains=[host],
                config_json={"seed_urls": [url], "max_depth": 1, "save_articles": True, "max_files_per_page": 10},
                is_active=True, run_requested_at=now,
            )
            db.add(source)
        else:
            source.is_active, source.run_requested_at = True, now
            config = dict(source.config_json or {})
            seeds = [str(i) for i in (config.get("seed_urls") or [])]
            if url not in seeds:
                seeds.append(url)
                added = True
            config["seed_urls"] = seeds
            source.config_json = config
        await db.flush()
        source_id = int(source.id)
        job = {"kind": "site", "source_id": source_id, "url": url}
        return await _finalize_web_source(
            db, source, kind="site", value=url, source_id=source_id, added=added,
            commit=commit, enqueue=enqueue, job=job, extra={},
            pending_msg=f"Сайт {url} {_added_flag(added)}.",
            live_suffix_ok=" — обход запущен.",
        )

    @staticmethod
    async def register_cloud_folder(db: Any, url: str, *, commit: bool = True, enqueue_fn: Any = None) -> dict[str, Any]:
        from sqlalchemy import select
        from ..models_knowledge import WebSource

        enqueue = enqueue_fn or enqueue_sync_request
        host = (urlparse(url).hostname or "").lower()
        is_gdrive = is_gdrive_folder_link(url)
        adapter_name = "gdrive_folder" if is_gdrive else "yandex_disk"
        prefix = "Google Диск" if is_gdrive else "Я.Диск"
        name = f"{prefix}: {url}"[:200]
        domains = (
            [host, "drive.google.com", "drive.usercontent.google.com"]
            if is_gdrive
            else [host, "disk.yandex.ru", "yadi.sk", "cloud-api.yandex.net"]
        )
        source = (await db.execute(select(WebSource).where(WebSource.name == name))).scalar_one_or_none()
        now, added = datetime.now(timezone.utc), source is None
        if source is None:
            source = WebSource(
                name=name, base_url=url[:600], source_type="edu_archive", adapter_name=adapter_name,
                crawl_interval_hours=24, max_pages=1,
                allowed_domains=domains,
                config_json={"max_depth": 4 if not is_gdrive else 3, "max_files": 40, "max_files_per_run": 5},
                is_active=True, run_requested_at=now,
            )
            db.add(source)
        else:
            source.is_active, source.run_requested_at = True, now
            source.adapter_name, source.base_url = adapter_name, url[:600]
        await db.flush()
        source_id = int(source.id)
        job = {"kind": "site", "source_id": source_id, "url": url}
        return await _finalize_web_source(
            db, source, kind="cloud_folder", value=url, source_id=source_id, added=added,
            commit=commit, enqueue=enqueue, job=job, extra={"adapter": adapter_name},
            pending_msg=f"Папка {'Google Диска' if is_gdrive else 'Я.Диска'} {url} {_added_flag(added)}.",
            live_suffix_ok=" — сбор запущен.",
        )


async def _finalize_web_source(
    db: Any, source: Any, *, kind: str, value: str, source_id: int, added: bool,
    commit: bool, enqueue: Any, job: dict[str, Any], extra: dict[str, Any],
    pending_msg: str, live_suffix_ok: str,
) -> dict[str, Any]:
    base = {"ok": True, "kind": kind, "value": value, "source_id": source_id, **extra, "added": added}
    if not commit:
        return {**base, "queued": False, "post_commit_actions": [{"action": "sync_job", "job": job}], "message": pending_msg}
    await db.commit()
    await db.refresh(source)
    queued = await enqueue(job)
    suffix = live_suffix_ok if queued else " (очередь Redis недоступна)."
    return {**base, "queued": queued, "message": pending_msg[:-1] + suffix}


__all__ = [
    "SYNC_QUEUE_KEY", "SourceRegistrationService", "add_chat_id_to_file",
    "add_handle_to_channels_yaml", "enqueue_sync_request", "is_gdrive_folder_link",
    "is_yandex_public_link", "remove_chat_id_from_file", "remove_handle_from_channels_yaml",
    "scraper_dir", "tg_channels_path", "tg_chats_path",
]
