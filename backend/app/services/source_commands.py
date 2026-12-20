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

import asyncio
import contextvars
import ipaddress
import json
import logging
import os
import re
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit

logger = logging.getLogger(__name__)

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

#: --- SSRF-защита `/add_site` и автопилота (W0-05, P1-27) ------------------
#: Синхронизировано с `scraper/scraper/ssrf.py`: только stdlib на уровне модуля.
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")

FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "db",
        "postgres",
        "redis",
        "minio",
        "backend",
        "worker",
        "worker-bulk",
        "bot",
        "scraper",
        "frontend",
        "proxy",
        "gateway",
        "caddy",
        "tg_collector",
        "host.docker.internal",
        "gateway.docker.internal",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)
FORBIDDEN_HOST_SUFFIXES = (
    ".local",
    ".internal",
    ".localhost",
    ".lan",
    ".home",
    ".docker",
    ".corp",
    ".intranet",
    ".nip.io",
    ".sslip.io",
    ".xip.io",
    ".localtest.me",
    ".lvh.me",
    ".vcap.me",
    ".traefik.me",
)
#: Числовые хосты в нестандартной записи (`2130706433`, `0x7f.0.0.1`, `0177.0.0.1`, `127.1`).
_NUMERIC_HOST_RE = re.compile(
    r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE
)

PIN_TTL_SECONDS = 30.0
_PINNED_IPS: contextvars.ContextVar[dict[str, tuple[float, tuple[str, ...]]] | None] = (
    contextvars.ContextVar("backend_ssrf_pinned_ips", default=None)
)


class SsrfError(ValueError):
    """URL или хост ведёт на локальный/приватный/служебный адрес."""


SSRFError = SsrfError


def _has_ctrl_or_space(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value)


def _normalize_host(host: str) -> str | None:
    raw = str(host or "").strip()
    if not raw or _has_ctrl_or_space(raw):
        return None
    if any(ch in raw for ch in ("@", "\\", "/", "%", "?", "#")):
        return None
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    elif "[" in raw or "]" in raw:
        return None
    if not raw or raw.startswith("."):
        return None
    value = raw.rstrip(".").lower()
    if not value:
        return None
    if any(ord(ch) > 127 for ch in value):
        try:
            value = value.encode("idna").decode("ascii").rstrip(".").lower()
        except UnicodeError:
            return None
        if not value or value.startswith(".") or _has_ctrl_or_space(value):
            return None
        if any(ch in value for ch in ("@", "\\", "/", "%", "?", "#")):
            return None
    return value


def is_forbidden_ip(
    ip_or_str: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """True, если IP-адрес не является безопасным публичным адресом."""
    if isinstance(ip_or_str, str):
        raw = ip_or_str.strip()
        if not raw or "%" in raw or _has_ctrl_or_space(raw):
            return True
        if raw.startswith("[") and raw.endswith("]"):
            raw = raw[1:-1]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            return True
    else:
        address = ip_or_str

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None and is_forbidden_ip(address.ipv4_mapped):
            return True
        if address.sixtofour is not None and is_forbidden_ip(address.sixtofour):
            return True
        teredo = address.teredo
        if teredo is not None:
            if is_forbidden_ip(teredo[0]) or is_forbidden_ip(teredo[1]):
                return True

    if (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return True

    if isinstance(address, ipaddress.IPv4Address):
        if address in _CGNAT_NET or address in _BENCHMARK_NET:
            return True

    return False


def _parse_numeric_ipv4(value: str) -> ipaddress.IPv4Address | None:
    if not _NUMERIC_HOST_RE.match(value):
        return None
    try:
        packed = socket.inet_aton(value)
    except OSError as exc:
        raise SsrfError(f"invalid numeric host: {value}") from exc
    return ipaddress.IPv4Address(packed)


def is_forbidden_host_static(host: str) -> bool:
    """Статическая проверка хоста без DNS."""
    value = _normalize_host(host)
    if value is None:
        return True
    if value in FORBIDDEN_HOSTS:
        return True
    if any(
        value == suffix.lstrip(".") or value.endswith(suffix)
        for suffix in FORBIDDEN_HOST_SUFFIXES
    ):
        return True
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        try:
            obfuscated = _parse_numeric_ipv4(value)
        except SsrfError:
            return True
        if obfuscated is not None:
            return is_forbidden_ip(obfuscated)
        return False
    return is_forbidden_ip(address)


def resolve_public_ips(host: str, port: int | None = None) -> tuple[str, ...]:
    """Резолвит хост в публичные IP (fail-closed при сбое DNS или любом приватном IP)."""
    cleaned = _normalize_host(host)
    if cleaned is None:
        raise SsrfError(f"invalid host: {str(host)[:120]}")
    if is_forbidden_host_static(host):
        raise SsrfError(f"forbidden host: {cleaned[:120]}")

    try:
        literal = ipaddress.ip_address(cleaned)
    except ValueError:
        literal = None
    if literal is not None:
        if is_forbidden_ip(literal):
            raise SsrfError(f"forbidden ip: {literal}")
        return (str(literal),)

    obfuscated = _parse_numeric_ipv4(cleaned)
    if obfuscated is not None:
        if is_forbidden_ip(obfuscated):
            raise SsrfError(f"forbidden ip: {obfuscated}")
        return (str(obfuscated),)

    target_port = int(port or 80)
    try:
        infos = socket.getaddrinfo(cleaned, target_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SsrfError(f"dns resolution failed for {cleaned[:120]}: {exc}") from exc

    if not infos:
        raise SsrfError(f"dns returned no addresses for {cleaned[:120]}")

    ipv4: list[str] = []
    ipv6: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0] if sockaddr else "")
        if not raw_ip or "%" in raw_ip:
            raise SsrfError(f"forbidden resolved ip for {cleaned[:120]}: {raw_ip}")
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SsrfError(f"invalid resolved ip for {cleaned[:120]}: {raw_ip}") from exc
        if is_forbidden_ip(addr):
            raise SsrfError(f"forbidden resolved ip for {cleaned[:120]}: {addr}")
        canonical = str(addr)
        if canonical not in seen:
            seen.add(canonical)
            if isinstance(addr, ipaddress.IPv4Address):
                ipv4.append(canonical)
            else:
                ipv6.append(canonical)

    result = tuple(ipv4 + ipv6)
    if not result:
        raise SsrfError(f"no public addresses for {cleaned[:120]}")
    return result


async def resolve_public_ips_async(host: str, port: int | None = None) -> tuple[str, ...]:
    """Неблокирующий DNS-резолв публичных IP для async-сервисов."""
    return await asyncio.to_thread(resolve_public_ips, host, port)


def is_forbidden_host(host: str, *, resolve_dns: bool = True) -> bool:
    """True, если хост локальный/приватный/служебный или не резолвится в публичные IP."""
    if is_forbidden_host_static(host):
        return True
    if not resolve_dns:
        return False
    try:
        resolve_public_ips(host)
    except SsrfError:
        return True
    return False


async def is_forbidden_host_async(host: str) -> bool:
    """Неблокирующая проверка хоста (статика + DNS-резолв)."""
    if is_forbidden_host_static(host):
        return True
    try:
        await resolve_public_ips_async(host)
    except SsrfError:
        return True
    return False


def _parse_and_check_url(url: str) -> tuple[str, str, int]:
    raw = str(url or "").strip()
    if not raw or _has_ctrl_or_space(raw):
        raise SsrfError(f"invalid url: {raw[:120]}")
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise SsrfError(f"invalid url: {raw[:120]}") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise SsrfError(f"invalid scheme: {raw[:120]}")
    netloc = parts.netloc or ""
    if (
        not netloc
        or parts.username is not None
        or parts.password is not None
        or "@" in netloc
        or "\\" in netloc
        or _has_ctrl_or_space(netloc)
    ):
        raise SsrfError(f"forbidden url authority: {raw[:120]}")
    try:
        port = parts.port
    except ValueError as exc:
        raise SsrfError(f"invalid port: {raw[:120]}") from exc
    host = parts.hostname or ""
    if not host:
        raise SsrfError(f"empty host: {raw[:120]}")
    resolved_port = int(port) if port is not None else (443 if scheme == "https" else 80)
    return raw, host, resolved_port


def _pin_ips(host: str, ips: tuple[str, ...]) -> None:
    cleaned = _normalize_host(host)
    if not cleaned or not ips:
        return
    current = dict(_PINNED_IPS.get() or {})
    now = time.monotonic()
    current = {
        key: entry
        for key, entry in current.items()
        if now - entry[0] < PIN_TTL_SECONDS
    }
    current[cleaned] = (now, tuple(ips))
    _PINNED_IPS.set(current)


def _evict_pin(host: str) -> None:
    cleaned = _normalize_host(host)
    existing = _PINNED_IPS.get()
    if not cleaned or not existing or cleaned not in existing:
        return
    updated = dict(existing)
    updated.pop(cleaned, None)
    _PINNED_IPS.set(updated)


def _get_pinned_ips(host: str) -> tuple[str, ...] | None:
    cleaned = _normalize_host(host)
    if not cleaned:
        return None
    existing = _PINNED_IPS.get()
    if not existing:
        return None
    entry = existing.get(cleaned)
    if entry is None:
        return None
    ts, ips = entry
    if time.monotonic() - ts >= PIN_TTL_SECONDS:
        _evict_pin(cleaned)
        return None
    return ips


def clear_pinned_ips() -> None:
    """Сбрасывает кэш провалидированных IP в текущем контексте."""
    _PINNED_IPS.set(None)


def assert_public_url(url: str) -> str:
    """Валидирует URL, резолвит публичные IP и пинит их в `ContextVar`."""
    cleaned, host, port = _parse_and_check_url(url)
    if is_forbidden_host_static(host):
        _evict_pin(host)
        raise SsrfError(f"forbidden host: {host[:120]}")
    try:
        ips = resolve_public_ips(host, port)
    except SsrfError:
        _evict_pin(host)
        raise
    _pin_ips(host, ips)
    return cleaned


async def assert_public_url_async(url: str) -> str:
    """Асинхронная валидация URL с пинингом провалидированных IP в `ContextVar`."""
    cleaned, host, port = _parse_and_check_url(url)
    if is_forbidden_host_static(host):
        _evict_pin(host)
        raise SsrfError(f"forbidden host: {host[:120]}")
    try:
        ips = await resolve_public_ips_async(host, port)
    except SsrfError:
        _evict_pin(host)
        raise
    _pin_ips(host, ips)
    return cleaned


def _validated_connect_ips(host: str, port: int) -> tuple[str, ...]:
    if is_forbidden_host_static(host):
        _evict_pin(host)
        raise SsrfError(f"forbidden host: {str(host)[:120]}")
    pinned = _get_pinned_ips(host)
    if pinned is not None:
        if any(is_forbidden_ip(ip_str) for ip_str in pinned):
            _evict_pin(host)
            raise SsrfError(f"forbidden pinned ip for {str(host)[:120]}")
        return pinned
    ips = resolve_public_ips(host, port)
    _pin_ips(host, ips)
    return ips


async def _validated_connect_ips_async(host: str, port: int) -> tuple[str, ...]:
    if is_forbidden_host_static(host):
        _evict_pin(host)
        raise SsrfError(f"forbidden host: {str(host)[:120]}")
    pinned = _get_pinned_ips(host)
    if pinned is not None:
        if any(is_forbidden_ip(ip_str) for ip_str in pinned):
            _evict_pin(host)
            raise SsrfError(f"forbidden pinned ip for {str(host)[:120]}")
        return pinned
    ips = await resolve_public_ips_async(host, port)
    _pin_ips(host, ips)
    return ips


def install_ssrf_pinning(client_or_transport: Any, *, allow_local: bool = False) -> Any:
    """Оборачивает `httpcore` network backend для IP-pinning без потери TLS SNI.

    Импортирует `httpcore`/`httpx` лениво, чтобы CI (без httpx) не ломался.
    """
    if allow_local or client_or_transport is None:
        return client_or_transport

    import httpcore
    import httpx

    class _SsrfPinnedSyncBackend(httpcore.NetworkBackend):
        _ssrf_pinned = True

        def __init__(self, inner: httpcore.NetworkBackend) -> None:
            self._inner = inner

        def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> httpcore.NetworkStream:
            ips = _validated_connect_ips(host, int(port))
            last_exc: Exception | None = None
            for ip_str in ips:
                try:
                    return self._inner.connect_tcp(
                        host=ip_str,
                        port=port,
                        timeout=timeout,
                        local_address=local_address,
                        socket_options=socket_options,
                    )
                except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                    last_exc = exc
            assert last_exc is not None
            raise last_exc

        def connect_unix_socket(
            self,
            path: str,
            timeout: float | None = None,
            socket_options: Any = None,
        ) -> httpcore.NetworkStream:
            raise SsrfError("unix socket forbidden")

        def sleep(self, seconds: float) -> None:
            self._inner.sleep(seconds)

    class _SsrfPinnedAsyncBackend(httpcore.AsyncNetworkBackend):
        _ssrf_pinned = True

        def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
            self._inner = inner

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> httpcore.AsyncNetworkStream:
            ips = await _validated_connect_ips_async(host, int(port))
            last_exc: Exception | None = None
            for ip_str in ips:
                try:
                    return await self._inner.connect_tcp(
                        host=ip_str,
                        port=port,
                        timeout=timeout,
                        local_address=local_address,
                        socket_options=socket_options,
                    )
                except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                    last_exc = exc
            assert last_exc is not None
            raise last_exc

        async def connect_unix_socket(
            self,
            path: str,
            timeout: float | None = None,
            socket_options: Any = None,
        ) -> httpcore.AsyncNetworkStream:
            raise SsrfError("unix socket forbidden")

        async def sleep(self, seconds: float) -> None:
            await self._inner.sleep(seconds)

    def _wrap_transport(transport: Any) -> None:
        pool = getattr(transport, "_pool", None)
        if pool is None:
            return
        if isinstance(
            pool,
            (
                httpcore.HTTPProxy,
                httpcore.AsyncHTTPProxy,
                httpcore.SOCKSProxy,
                httpcore.AsyncSOCKSProxy,
            ),
        ):
            return
        if not isinstance(pool, (httpcore.ConnectionPool, httpcore.AsyncConnectionPool)):
            return
        backend = getattr(pool, "_network_backend", None)
        if backend is None or getattr(backend, "_ssrf_pinned", False):
            return
        if isinstance(pool, httpcore.AsyncConnectionPool):
            pool._network_backend = _SsrfPinnedAsyncBackend(backend)
        else:
            pool._network_backend = _SsrfPinnedSyncBackend(backend)

    def _is_httpx_client(obj: Any) -> bool:
        return hasattr(obj, "_transport") and hasattr(obj, "_mounts")

    if _is_httpx_client(client_or_transport):
        _wrap_transport(getattr(client_or_transport, "_transport", None))
        mounts = getattr(client_or_transport, "_mounts", None) or {}
        for mounted in mounts.values():
            _wrap_transport(mounted)
    else:
        _wrap_transport(client_or_transport)
    return client_or_transport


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


def parse_add_site(raw: str, *, resolve_dns: bool = True) -> tuple[str, str]:
    """`/add_site <url>` → (нормализованный URL, error).

    W0-05 (SSRF-защита, P1-27): запрещены userinfo, обратные слэши,
    управляющие символы, локальные/приватные/CGNAT/benchmarking/mapped IP,
    docker-сервисы, суффиксы `.local/.internal/.nip.io/.sslip.io/...`,
    обфусцированные IPv4 и домены, резолвящиеся в непубличный IP (fail-closed).
    """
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
    # Статическая SSRF-проверка ДО проверки точки, чтобы localhost/db/2130706433
    # всегда возвращали понятную причину отказа ("локальный или служебный адрес").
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
        from ..redis_client import get_async_redis

        client = get_async_redis()
        await client.rpush(SYNC_QUEUE_KEY, json.dumps(job, ensure_ascii=False))
        return True
    except Exception as exc:  # noqa: BLE001 — источник сохранён даже без Redis
        logger.warning("source_commands: не удалось положить задачу sync в Redis: %s", exc)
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

    url, error = await parse_add_site_async(raw)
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

    url, error = await parse_add_site_async(raw)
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
    "FORBIDDEN_HOST_SUFFIXES",
    "PIN_TTL_SECONDS",
    "SSRFError",
    "SsrfError",
    "assert_public_url",
    "assert_public_url_async",
    "clear_pinned_ips",
    "install_ssrf_pinning",
    "is_forbidden_host",
    "is_forbidden_host_async",
    "is_forbidden_host_static",
    "is_forbidden_ip",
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


