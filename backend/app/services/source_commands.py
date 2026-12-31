"""Админ-команды добавления источников: `/add_tg`, `/add_github`, `/add_site`.

Парсинг аргументов и фасад регистрации источников. SSRF-ядро вынесено в
`mai_common.ssrf_core` + `services/ssrf_guard.py`, запись источников и файлов
scraper — в `services/source_registration.py`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import source_registration, ssrf_guard
from .source_registration import (
    SYNC_QUEUE_KEY,
    SourceRegistrationService,
    add_chat_id_to_file,
    add_handle_to_channels_yaml,
    enqueue_sync_request,
    is_gdrive_folder_link,
    is_yandex_public_link,
    remove_chat_id_from_file,
    remove_handle_from_channels_yaml,
    scraper_dir,
    tg_channels_path,
    tg_chats_path,
)
from .ssrf_guard import (
    FORBIDDEN_HOSTS,
    FORBIDDEN_HOST_SUFFIXES,
    PIN_TTL_SECONDS,
    SSRFError,
    SsrfError,
    clear_pinned_ips,
    is_forbidden_host_static,
    is_forbidden_ip,
    resolve_public_ips,
)

_PRIVATE_CHAT_RE = re.compile(r"^-100\d{5,}$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITLAB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){1,4}$")
_TG_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})/?$", re.IGNORECASE
)
_GH_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_GL_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?gitlab\.com/([^#?]+?)(?:/-/.*)?(?:\.git)?/?$",
    re.IGNORECASE,
)
_SKIP_HANDLES = frozenset(
    {"joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage", "s"}
)


def _has_ctrl_or_space(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value)


async def resolve_public_ips_async(host: str, port: int | None = None) -> tuple[str, ...]:
    return await ssrf_guard.resolve_public_ips_async(host, port, resolve_fn=resolve_public_ips)


def is_forbidden_host(host: str, *, resolve_dns: bool = True) -> bool:
    return ssrf_guard.is_forbidden_host(
        host, resolve_dns=resolve_dns, resolve_fn=resolve_public_ips
    )


async def is_forbidden_host_async(host: str) -> bool:
    return await ssrf_guard.is_forbidden_host_async(host, resolve_fn=resolve_public_ips)


def assert_public_url(url: str) -> str:
    return ssrf_guard.assert_public_url(url, resolve_fn=resolve_public_ips)


async def assert_public_url_async(url: str) -> str:
    return await ssrf_guard.assert_public_url_async(url, resolve_fn=resolve_public_ips)


def install_ssrf_pinning(client_or_transport: Any, *, allow_local: bool = False) -> Any:
    return ssrf_guard.install_ssrf_pinning(
        client_or_transport, allow_local=allow_local, resolve_fn=resolve_public_ips
    )


def parse_add_tg(raw: str) -> tuple[str, str, str]:
    """`/add_tg @handle | t.me/... | -100...` -> `(kind, normalized, error)`."""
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
    """`/add_github <url | owner/repo>` -> `('owner/repo', error)`."""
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


def parse_add_gitlab(raw: str) -> tuple[str, str]:
    """`<url | group/repo>` -> `('group/repo', error)` для GitLab."""
    value = str(raw or "").strip()
    if not value:
        return "", "Укажите репозиторий GitLab: group/repo или https://gitlab.com/group/repo."
    match = _GL_LINK_RE.match(value)
    cleaned = match.group(1).strip("/") if match else value.strip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    if not _GITLAB_REPO_RE.match(cleaned) or ".." in cleaned:
        return "", "Некорректное имя репозитория GitLab (нужно group/repo)."
    return cleaned, ""


def parse_add_site(raw: str, *, resolve_dns: bool = True) -> tuple[str, str]:
    """`/add_site <url>` -> `(normalized_url, error)` с полной SSRF-проверкой."""
    value = str(raw or "").strip()
    if not value:
        return "", "Укажите URL сайта, например https://example.ru/materials"
    if _has_ctrl_or_space(value):
        return "", "Некорректный URL сайта."
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "https://" + value
    try:
        parts = urlparse(value)
    except ValueError:
        return "", "Некорректный URL сайта."
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "", "Некорректный URL сайта."
    if (
        parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or "\\" in parts.netloc
        or _has_ctrl_or_space(parts.netloc)
    ):
        return (
            "",
            "URL указывает на локальный или служебный адрес — такие сайты добавлять нельзя.",
        )
    try:
        _ = parts.port
    except ValueError:
        return "", "Некорректный URL сайта."
    host = (parts.hostname or "").lower()
    if not host:
        return "", "URL должен содержать домен (например mai.ru)."
    if is_forbidden_host_static(host):
        return (
            "",
            "URL указывает на локальный или служебный адрес — такие сайты добавлять нельзя.",
        )
    if "." not in host:
        return "", "URL должен содержать домен (например mai.ru)."
    if resolve_dns and is_forbidden_host(host, resolve_dns=True):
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


async def parse_add_site_async(raw: str) -> tuple[str, str]:
    """Неблокирующий вариант `parse_add_site` (DNS-резолв в `asyncio.to_thread`)."""
    normalized, error = parse_add_site(raw, resolve_dns=False)
    if error:
        return "", error
    host = (urlparse(normalized).hostname or "").lower()
    if await is_forbidden_host_async(host):
        return (
            "",
            "URL указывает на локальный или служебный адрес — такие сайты добавлять нельзя.",
        )
    return normalized, ""


async def add_tg_source(
    raw: str,
    *,
    base_dir: str | Path | None = None,
    defer_io: bool = False,
) -> dict[str, Any]:
    kind, normalized, error = parse_add_tg(raw)
    if error:
        return {"ok": False, "error": error}
    return await SourceRegistrationService.register_tg(
        kind,
        normalized,
        base_dir=base_dir,
        defer_io=defer_io,
        channels_path_fn=tg_channels_path,
        chats_path_fn=tg_chats_path,
        enqueue_fn=enqueue_sync_request,
    )


async def add_github_source(
    db: Any,
    raw: str,
    *,
    base_dir: str | Path | None = None,  # noqa: ARG001
    commit: bool = True,
) -> dict[str, Any]:
    repo, error = parse_add_github(raw)
    if error:
        return {"ok": False, "error": error}
    return await SourceRegistrationService.register_github(
        db,
        repo,
        commit=commit,
        enqueue_fn=enqueue_sync_request,
    )


async def add_gitlab_source(
    db: Any,
    raw: str,
    *,
    commit: bool = True,
) -> dict[str, Any]:
    repo, error = parse_add_gitlab(raw)
    if error:
        return {"ok": False, "error": error}
    return await SourceRegistrationService.register_gitlab(
        db,
        repo,
        commit=commit,
        enqueue_fn=enqueue_sync_request,
    )


async def add_site_source(db: Any, raw: str, *, commit: bool = True) -> dict[str, Any]:
    url, error = await parse_add_site_async(raw)
    if error:
        return {"ok": False, "error": error}
    return await SourceRegistrationService.register_site(
        db,
        url,
        commit=commit,
        enqueue_fn=enqueue_sync_request,
    )


async def add_cloud_folder_source(
    db: Any, raw: str, *, commit: bool = True
) -> dict[str, Any]:
    url, error = await parse_add_site_async(raw)
    if error:
        return {"ok": False, "error": error}
    if not is_yandex_public_link(url) and not is_gdrive_folder_link(url):
        return await add_site_source(db, url, commit=commit)
    return await SourceRegistrationService.register_cloud_folder(
        db,
        url,
        commit=commit,
        enqueue_fn=enqueue_sync_request,
    )


async def approve_discovered_source(
    db: Any,
    item: Any,
    *,
    commit: bool = True,
) -> dict[str, Any]:
    """Регистрирует одобренного кандидата `discovered_sources` в рабочем списке сбора."""
    kind = str(getattr(item, "source_type", "") or "").strip().lower()
    identifier = str(getattr(item, "identifier", "") or "").strip()
    url = str(getattr(item, "url", "") or "").strip()
    if kind == "telegram":
        return await add_tg_source(identifier, defer_io=(not commit))
    if kind == "github":
        return await add_github_source(db, identifier, commit=commit)
    if kind == "gitlab":
        return await add_gitlab_source(db, url or identifier, commit=commit)
    if kind == "cloud_folder":
        return await add_cloud_folder_source(db, url or identifier, commit=commit)
    if kind == "website":
        return await add_site_source(db, url or identifier, commit=commit)
    return {"ok": False, "error": f"Неизвестный тип источника: {kind}"}


async def flush_post_commit_actions(actions: list[dict[str, Any]]) -> None:
    """Выполняет отложенные Redis/файловые операции после `db.commit()`."""
    await SourceRegistrationService.flush_post_commit(
        actions, enqueue_fn=enqueue_sync_request
    )


__all__ = [
    "FORBIDDEN_HOSTS",
    "FORBIDDEN_HOST_SUFFIXES",
    "PIN_TTL_SECONDS",
    "SSRFError",
    "SYNC_QUEUE_KEY",
    "SourceRegistrationService",
    "SsrfError",
    "add_chat_id_to_file",
    "add_cloud_folder_source",
    "add_github_source",
    "add_gitlab_source",
    "add_handle_to_channels_yaml",
    "add_site_source",
    "add_tg_source",
    "approve_discovered_source",
    "assert_public_url",
    "assert_public_url_async",
    "clear_pinned_ips",
    "enqueue_sync_request",
    "flush_post_commit_actions",
    "install_ssrf_pinning",
    "is_forbidden_host",
    "is_forbidden_host_async",
    "is_forbidden_host_static",
    "is_forbidden_ip",
    "is_gdrive_folder_link",
    "is_yandex_public_link",
    "parse_add_github",
    "parse_add_gitlab",
    "parse_add_site",
    "parse_add_site_async",
    "parse_add_tg",
    "remove_chat_id_from_file",
    "remove_handle_from_channels_yaml",
    "resolve_public_ips",
    "resolve_public_ips_async",
    "scraper_dir",
    "tg_channels_path",
    "tg_chats_path",
]
