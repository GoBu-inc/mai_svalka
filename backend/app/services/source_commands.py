"""Админ-команды добавления источников: `/add_tg`, `/add_github`, `/add_site`.

Чистые функции разбора (без aiogram/БД) вынесены сюда, чтобы бот и тесты
использовали один контракт:

* `parse_add_tg`     → `("public", "@handle", "")` | `("private", "-100...", "")`;
* `parse_add_github` → `("owner/repo", "")`;
* `parse_add_site`   → `("https://example.ru/path", "")`.

После сохранения источника в конфиг scraper (`seed/tg_channels.yaml`,
`.state/tg_chats.txt`, `web_sources.config_json`) в Redis кладётся точечная
задача `sync_single_source` (список `scraper:sync_requests`), чтобы скрапер
выкачал источник сразу, не дожидаясь тика планировщика.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SYNC_QUEUE_KEY = "scraper:sync_requests"

_PRIVATE_CHAT_RE = re.compile(r"^-100\d{5,}$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TG_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})/?$", re.IGNORECASE
)
_GH_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_SKIP_HANDLES = frozenset(
    {"joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage", "s"}
)

#: --- SSRF-защита `/add_site` (Фаза 24) -------------------------------------
#: Имена docker-сервисов/локальных хостов: даже с точкой (например
#: `host.docker.internal`) обход в внутреннюю сеть недопустим.
FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "host.docker.internal",
        "db",
        "redis",
        "minio",
        "backend",
        "scraper",
        "worker",
        "worker-bulk",
        "bot",
        "frontend",
        "gateway.docker.internal",
    }
)
FORBIDDEN_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home", ".docker")
#: Числовые хосты в нестандартной записи (`2130706433`, `0x7f.1`, `127.1`).
_NUMERIC_HOST_RE = re.compile(r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE)


def is_forbidden_host(host: str) -> bool:
    """True, если хост локальный/приватный/служебный (SSRF-защита `/add_site`).

    Проверка через `ipaddress` (все не-глобальные адреса: loopback, private,
    link-local, reserved, multicast, unspecified) + валидация hostname.
    """
    value = str(host or "").strip().strip(".").lower()
    if not value:
        return True
    if value in FORBIDDEN_HOSTS:
        return True
    if any(value == suffix.lstrip(".") or value.endswith(suffix) for suffix in FORBIDDEN_HOST_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        # Не IP-литерал: числовой вид вроде `2130706433`/`0x7f.1` — тоже SSRF.
        return bool(_NUMERIC_HOST_RE.match(value))
    return not address.is_global


def parse_add_tg(raw: str) -> tuple[str, str, str]:
    """`/add_tg @handle | t.me/... | -100...` → (kind, normalized, error)."""
    value = str(raw or "").strip()
    if not value:
        return "", "", "Укажите @handle, ссылку t.me/... или id вида -1001234567890."
    if _PRIVATE_CHAT_RE.match(value):
        return "private", value, ""
    if value.startswith("-") and value[1:].isdigit():
        return "", "", "Приватный чат должен быть id вида -100... (например -1001234567890)."
    handle = ""
    match = _TG_LINK_RE.match(value)
    if match:
        handle = match.group(1).lower()
    else:
        candidate = value.lstrip("@")
        if _HANDLE_RE.match(candidate):
            handle = candidate.lower()
    if not handle or handle in _SKIP_HANDLES:
        return "", "", "Не удалось разобрать канал: нужен @handle, t.me/... или -100...."
    return "public", f"@{handle}", ""


def parse_add_github(raw: str) -> tuple[str, str]:
    """`/add_github <url | owner/repo>` → (`owner/repo`, error)."""
    value = str(raw or "").strip()
    if not value:
        return "", "Укажите репозиторий: owner/repo или https://github.com/owner/repo."
    match = _GH_LINK_RE.match(value)
    if match:
        owner, name = match.group(1), match.group(2)
    else:
        cleaned = value.strip("/")
        if not _REPO_RE.match(cleaned):
            return "", "Формат репозитория: owner/repo (например vitosotdihaet/mai-labs)."
        owner, name = cleaned.split("/", 1)
    repo = f"{owner}/{name}".strip("/")
    if not _REPO_RE.match(repo) or repo.lower().endswith(".git"):
        return "", "Некорректное имя репозитория GitHub."
    return repo, ""


def parse_add_site(raw: str) -> tuple[str, str]:
    """`/add_site <url>` → (нормализованный URL, error).

    Фаза 24 (SSRF-защита, аудит P3): локальные, приватные, link-local и
    служебные хосты (localhost, 127.0.0.0/8, 10.0.0.0/8, 172.16.0.0/12,
    192.168.0.0/16, 169.254.0.0/16, ::1, fc00::/7, `.local`/`.internal`,
    docker-сервисы `db`/`redis`/`minio`/`backend`/`scraper`) отклоняются:
    иначе админ-команда превращалась в SSRF-щуп внутренней сети.
    """
    value = str(raw or "").strip()
    if not value:
        return "", "Укажите URL сайта, например https://example.ru/materials"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "https://" + value
    parts = urlparse(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "", "Некорректный URL сайта."
    host = (parts.hostname or "").lower()
    if not host or "." not in host:
        return "", "URL должен содержать домен (например mai.ru)."
    if is_forbidden_host(host):
        return (
            "",
            "URL указывает на локальный или служебный адрес — такие сайты добавлять нельзя.",
        )
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    normalized = f"{parts.scheme}://{parts.netloc}{'' if path == '/' else path}"
    if parts.query:
        normalized += f"?{parts.query}"
    return normalized, ""


# --- Файлы конфигурации scraper (bind-mount ./scraper в backend) ----------------


def scraper_dir() -> Path:
    return Path(str(os.getenv("SCRAPER_DIR") or "/scraper").strip() or "/scraper")


def tg_channels_path(base: str | Path | None = None) -> Path:
    root = Path(base) if base else scraper_dir()
    return root / "seed" / "tg_channels.yaml"


def tg_chats_path(base: str | Path | None = None) -> Path:
    custom = str(os.getenv("TG_CHATS_FILE") or "").strip()
    if custom and base is None:
        return Path(custom)
    root = Path(base) if base else scraper_dir()
    return root / ".state" / "tg_chats.txt"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def add_handle_to_channels_yaml(path: str | Path, handle: str) -> bool:
    """Добавляет `@handle` в `approved:` без потери комментариев (идемпотентно)."""
    target = Path(path)
    normalized = str(handle or "").strip().lstrip("@").lower()
    if not normalized:
        return False
    try:
        text_value = target.read_text(encoding="utf-8")
    except OSError:
        text_value = "seeds: []\napproved: []\n"
    lines = text_value.splitlines()
    in_approved = False
    approved_index: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith("#") and ":" in line:
            key = stripped.split(":", 1)[0].strip()
            in_approved = key == "approved"
            if in_approved:
                approved_index = index
            continue
        if in_approved and stripped.startswith("-"):
            item = stripped[1:].strip().strip("'\"").lstrip("@").lower()
            if item == normalized:
                return False
    if approved_index is not None:
        # `approved: []` (пустой inline-список) → многострочный блок перед вставкой.
        if lines[approved_index].split(":", 1)[1].strip() in {"[]", "[ ]"}:
            lines[approved_index] = "approved:"
        lines.insert(approved_index + 1, f'  - "@{normalized}"')
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("approved:")
        lines.append(f'  - "@{normalized}"')
    _atomic_write(target, "\n".join(lines) + "\n")
    return True


def add_chat_id_to_file(path: str | Path, chat_id: str) -> bool:
    """Добавляет числовой id приватного чата в `tg_chats.txt` (идемпотентно)."""
    target = Path(path)
    value = str(chat_id or "").strip()
    if not _PRIVATE_CHAT_RE.match(value):
        return False
    existing: list[str] = []
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        raw = ""
    for line in raw.splitlines():
        item = line.split("#", 1)[0].strip()
        if item:
            existing.append(item)
    if value in existing:
        return False
    body = raw
    if body and not body.endswith("\n"):
        body += "\n"
    body += value + "\n"
    _atomic_write(target, body)
    return True


# --- Очередь Redis для scraper -------------------------------------------------


async def enqueue_sync_request(job: dict[str, Any]) -> bool:
    """Кладёт точечную задачу `sync_single_source` в Redis-список scraper."""
    try:
        import redis.asyncio as redis

        from ..config import settings

        client = redis.from_url(settings.redis_url, decode_responses=True)
        try:
            await client.rpush(SYNC_QUEUE_KEY, json.dumps(job, ensure_ascii=False))
        finally:
            await client.aclose()
        return True
    except Exception:  # noqa: BLE001 — источник сохранён даже без Redis
        return False


def _added_flag(added: bool) -> str:
    return "добавлен" if added else "уже был в конфиге"


def remove_handle_from_channels_yaml(path: str | Path, handle: str) -> bool:
    """Убирает `@handle` из `approved:` (Пакет F1: авто-отключение мусорного TG-канала)."""
    target = Path(path)
    normalized = str(handle or "").strip().lstrip("@").lower()
    if not normalized:
        return False
    try:
        text_value = target.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text_value.splitlines()
    kept: list[str] = []
    in_approved = False
    removed = False
    for line in lines:
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith("#") and ":" in line:
            in_approved = stripped.split(":", 1)[0].strip() == "approved"
            kept.append(line)
            continue
        if in_approved and stripped.startswith("-"):
            item = stripped[1:].strip().strip("'\"").lstrip("@").lower()
            if item == normalized:
                removed = True
                continue
        kept.append(line)
    if removed:
        _atomic_write(target, "\n".join(kept) + "\n")
    return removed


def remove_chat_id_from_file(path: str | Path, chat_id: str) -> bool:
    """Убирает числовой id приватного чата из `tg_chats.txt` (Пакет F1)."""
    target = Path(path)
    value = str(chat_id or "").strip()
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return False
    kept: list[str] = []
    removed = False
    for line in raw.splitlines():
        item = line.split("#", 1)[0].strip()
        if item and item == value:
            removed = True
            continue
        kept.append(line)
    if removed:
        _atomic_write(target, "\n".join(kept) + ("\n" if kept else ""))
    return removed


async def add_tg_source(raw: str, *, base_dir: str | Path | None = None) -> dict[str, Any]:
    kind, normalized, error = parse_add_tg(raw)
    if error:
        return {"ok": False, "error": error}
    if kind == "private":
        path = tg_chats_path(base_dir)
        added = add_chat_id_to_file(path, normalized)
        ref = normalized
    else:
        path = tg_channels_path(base_dir)
        added = add_handle_to_channels_yaml(path, normalized)
        ref = normalized.lstrip("@")
    queued = await enqueue_sync_request({"kind": "tg", "ref": ref})
    return {
        "ok": True,
        "kind": kind,
        "value": normalized,
        "file": str(path),
        "added": added,
        "queued": queued,
        "message": f"Telegram-источник {normalized} {_added_flag(added)}"
        + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
    }


async def add_github_source(
    db: Any, raw: str, *, base_dir: str | Path | None = None
) -> dict[str, Any]:
    from sqlalchemy import select

    from ..models_knowledge import WebSource

    repo, error = parse_add_github(raw)
    if error:
        return {"ok": False, "error": error}
    source = (
        await db.execute(select(WebSource).where(WebSource.adapter_name == "github_mai"))
    ).scalars().first()
    if source is None:
        return {"ok": False, "error": "Источник github_mai не найден в web_sources."}
    config = dict(source.config_json or {})
    repos = [str(item) for item in (config.get("seed_repos") or [])]
    added = repo.lower() not in {item.lower() for item in repos}
    if added:
        repos.append(repo)
    config["seed_repos"] = repos
    config["max_file_mb"] = 100
    source.config_json = config
    source.is_active = True
    await db.commit()
    queued = await enqueue_sync_request(
        {"kind": "github", "repo": repo, "source_id": int(source.id)}
    )
    return {
        "ok": True,
        "kind": "github",
        "value": repo,
        "source_id": int(source.id),
        "added": added,
        "queued": queued,
        "message": f"GitHub-репозиторий {repo} {_added_flag(added)}"
        + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
    }


async def add_site_source(db: Any, raw: str) -> dict[str, Any]:
    from sqlalchemy import select

    from ..models_knowledge import WebSource

    url, error = parse_add_site(raw)
    if error:
        return {"ok": False, "error": error}
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    base_url = f"{parsed.scheme}://{host}/"
    name = f"Сайт: {host}"
    source = (
        await db.execute(select(WebSource).where(WebSource.name == name))
    ).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    added = source is None
    if source is None:
        source = WebSource(
            name=name[:200],
            base_url=base_url[:600],
            source_type="edu_archive",
            adapter_name="universal",
            crawl_interval_hours=24,
            max_pages=10,
            allowed_domains=[host],
            config_json={
                "seed_urls": [url],
                "max_depth": 1,
                "save_articles": True,
                "max_files_per_page": 10,
            },
            is_active=True,
            run_requested_at=now,
        )
        db.add(source)
    else:
        source.is_active = True
        source.run_requested_at = now
        config = dict(source.config_json or {})
        seeds = [str(item) for item in (config.get("seed_urls") or [])]
        if url not in seeds:
            seeds.append(url)
            added = True
        config["seed_urls"] = seeds
        source.config_json = config
    await db.commit()
    await db.refresh(source)
    queued = await enqueue_sync_request(
        {"kind": "site", "source_id": int(source.id), "url": url}
    )
    return {
        "ok": True,
        "kind": "site",
        "value": url,
        "source_id": int(source.id),
        "added": added,
        "queued": queued,
        "message": f"Сайт {url} {_added_flag(added)}"
        + (" — обход запущен." if queued else " (очередь Redis недоступна)."),
    }


#: Пакет H: хосты публичных ссылок Яндекс.Диска (адаптер `yandex_disk`).
_YANDEX_DISK_HOSTS = (
    "disk.yandex.ru",
    "disk.yandex.com",
    "disk.yandex.by",
    "disk.yandex.kz",
    "disk.yandex.ua",
    "disk.yandex.com.tr",
    "yadi.sk",
)


def is_yandex_public_link(url: str) -> bool:
    """Публичная ссылка Я.Диска (`/d/<id>`, `/i/<id>`, `?public_key=...`)."""
    try:
        parts = urlparse(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _YANDEX_DISK_HOSTS:
        return False
    path = parts.path or ""
    return "/d/" in path or "/i/" in path or "public_key=" in (parts.query or "")


async def add_cloud_folder_source(db: Any, raw: str) -> dict[str, Any]:
    """Пакет H: публичная папка Я.Диска → `web_sources` с адаптером `yandex_disk`.

    Сборщик читает активные `web_sources.source_type <> 'telegram'`
    (`repository.due_sources`), а `crawler.run_source` роутит
    `adapter_name='yandex_disk'` в `run_yandex_source` (публичный cloud-api).
    Для не-яндексовых облаков/страниц — обычный сайт (`add_site_source`).
    """
    from sqlalchemy import select

    from ..models_knowledge import WebSource

    url, error = parse_add_site(raw)
    if error:
        return {"ok": False, "error": error}
    if not is_yandex_public_link(url):
        return await add_site_source(db, url)
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    name = f"Я.Диск: {url}"[:200]
    source = (
        await db.execute(select(WebSource).where(WebSource.name == name))
    ).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    added = source is None
    if source is None:
        source = WebSource(
            name=name,
            base_url=url[:600],
            source_type="edu_archive",
            adapter_name="yandex_disk",
            crawl_interval_hours=24,
            max_pages=1,
            allowed_domains=[host, "disk.yandex.ru", "yadi.sk", "cloud-api.yandex.net"],
            config_json={"max_depth": 4, "max_files": 40, "max_files_per_run": 5},
            is_active=True,
            run_requested_at=now,
        )
        db.add(source)
    else:
        source.is_active = True
        source.run_requested_at = now
        source.adapter_name = "yandex_disk"
        source.base_url = url[:600]
    await db.commit()
    await db.refresh(source)
    queued = await enqueue_sync_request(
        {"kind": "site", "source_id": int(source.id), "url": url}
    )
    return {
        "ok": True,
        "kind": "cloud_folder",
        "value": url,
        "source_id": int(source.id),
        "adapter": "yandex_disk",
        "added": added,
        "queued": queued,
        "message": f"Папка Я.Диска {url} {_added_flag(added)}"
        + (" — сбор запущен." if queued else " (очередь Redis недоступна)."),
    }


# --- Пакет D: approve кандидата `discovered_sources` → рабочий источник -------


async def approve_discovered_source(db: Any, item: Any) -> dict[str, Any]:
    """Регистрирует одобренного кандидата в рабочем списке сбора.

    * `telegram` — `add_tg_source` (`@handle` → YAML, `-100…` → `tg_chats.txt`);
    * `github`   — `add_github_source` (`seed_repos` источника github_mai);
    * `cloud_folder` — `add_cloud_folder_source` (папка Я.Диска → `web_sources`
      с адаптером `yandex_disk`, иначе `add_site_source`);
    * `website` — `add_site_source` (SSRF-проверка `parse_add_site`).

    Возвращает результат соответствующей команды (`ok`, `message`, …).
    """
    kind = str(getattr(item, "source_type", "") or "").strip().lower()
    identifier = str(getattr(item, "identifier", "") or "").strip()
    url = str(getattr(item, "url", "") or "").strip()
    if kind == "telegram":
        return await add_tg_source(identifier)
    if kind == "github":
        return await add_github_source(db, identifier)
    if kind == "cloud_folder":
        return await add_cloud_folder_source(db, url or identifier)
    if kind == "website":
        return await add_site_source(db, url or identifier)
    return {"ok": False, "error": f"Неизвестный тип источника: {kind}"}


__all__ = [
    "SYNC_QUEUE_KEY",
    "FORBIDDEN_HOSTS",
    "is_forbidden_host",
    "is_yandex_public_link",
    "add_chat_id_to_file",
    "add_cloud_folder_source",
    "add_github_source",
    "add_handle_to_channels_yaml",
    "add_site_source",
    "add_tg_source",
    "approve_discovered_source",
    "enqueue_sync_request",
    "parse_add_github",
    "parse_add_site",
    "parse_add_tg",
    "remove_chat_id_from_file",
    "remove_handle_from_channels_yaml",
    "scraper_dir",
    "tg_channels_path",
    "tg_chats_path",
]


