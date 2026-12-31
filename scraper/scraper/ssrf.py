"""SSRF-защита исходящих HTTP-запросов scraper (W0-05, P1-27).

Единая проверка для краулера сайтов, скачивания вложений, облачных ссылок,
GitHub API и редиректов:
* строгая статическая гигиена URL (`http`/`https`, запрет userinfo, `\\`,
  пробелов/управляющих символов, служебных docker-хостов, суффиксов
  `.local/.internal/.nip.io/.sslip.io/...`, обфусцированных IPv4);
* проверка IP (`is_forbidden_ip`): отклоняет IPv6 zone index (`%`),
  рекурсивно распаковывает `ipv4_mapped`, `sixtofour`, `teredo`, блокирует
  `not is_global`, `100.64.0.0/10` (CGNAT), `198.18.0.0/15` (benchmarking);
* реальный DNS-резолв `resolve_public_ips` (fail-closed при `gaierror`/пустом
  ответе и при любом приватном адресе в round-robin A/AAAA);
* транспортный IP-pinning (`install_ssrf_pinning`): перехватывает
  `connect_tcp` у `httpcore` и открывает сокет строго на провалидированный
  числовой IP из `ContextVar` (или резолвленный прямо перед коннектом),
  сохраняя `Origin` и TLS SNI (`server_hostname` / `tls_ca`).

На уровне модуля используются ТОЛЬКО библиотеки stdlib (`httpcore`/`httpx`
импортируются лениво внутри `install_ssrf_pinning`).
"""
from __future__ import annotations

import contextvars
import importlib.util
import ipaddress
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.ssrf_core import (  # noqa: E402
    has_ctrl_no_space as _has_ctrl_no_space,
    normalize_fetch_url,
)

_NXDOMAIN_MSG_MARKERS = (
    "name or service not known",
    "nodename nor servname",
    "no address associated",
    "nxdomain",
    "getaddrinfo failed",
)

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")

FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "db",
        "pgbouncer",
        "postgres",
        "redis",
        "redis-cache",
        "minio",
        "ml-service",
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
    contextvars.ContextVar("scraper_ssrf_pinned_ips", default=None)
)


class SsrfError(ValueError):
    """URL или хост ведёт на локальный/приватный/служебный адрес."""


class DnsResolutionError(SsrfError):
    """Ошибка DNS-резолва (включая подтверждённый NXDOMAIN)."""

    def __init__(self, message: str, *, host: str = "", is_nxdomain: bool = False) -> None:
        super().__init__(message)
        self.host = host
        self.is_nxdomain = bool(is_nxdomain)


SSRFError = SsrfError


def _has_ctrl_or_space(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value)


def _normalize_host(host: str) -> str | None:
    """Нормализация хоста (без `[...]`, хвостовой точки, IDNA); None — невалидный хост."""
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
    """Парсит hex/octal/decimal/укороченный IPv4 через `socket.inet_aton`.

    Возвращает None, если хост не является числовой записью IPv4.
    Бросает `SsrfError`, если строка похожа на числовой IPv4, но невалидна (fail-closed).
    """
    if not _NUMERIC_HOST_RE.match(value):
        return None
    try:
        packed = socket.inet_aton(value)
    except OSError as exc:
        raise SsrfError(f"invalid numeric host: {value}") from exc
    return ipaddress.IPv4Address(packed)


def is_forbidden_host_static(host: str) -> bool:
    """Статическая проверка хоста (без DNS): списки, суффиксы, IP, обфусцированный IPv4."""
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
    """Резолвит хост в публичные IP (fail-closed при сбое DNS или любом приватном IP).

    Возвращает кортеж уникальных IP-строк (IPv4 перед IPv6).
    """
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
        nxdomain_errnos = {
            code
            for code in (
                getattr(socket, "EAI_NONAME", None),
                getattr(socket, "EAI_NODATA", None),
                11001,
                11004,
            )
            if isinstance(code, int)
        }
        err_no = getattr(exc, "errno", None)
        msg_low = str(exc).lower()
        is_nxdomain = isinstance(exc, socket.gaierror) and (
            err_no in nxdomain_errnos
            or any(marker in msg_low for marker in _NXDOMAIN_MSG_MARKERS)
        )
        raise DnsResolutionError(
            f"dns resolution failed for {cleaned[:120]}: {exc}",
            host=cleaned,
            is_nxdomain=is_nxdomain,
        ) from exc

    if not infos:
        raise DnsResolutionError(
            f"dns returned no addresses for {cleaned[:120]}",
            host=cleaned,
            is_nxdomain=False,
        )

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


def _parse_and_check_url(url: str) -> tuple[str, str, int]:
    """Статическая проверка URL; возвращает `(cleaned_url, host, port)`."""
    raw = str(url or "").strip()
    if not raw or _has_ctrl_no_space(raw):
        raise SsrfError(f"invalid url: {raw[:120]}")
    normalized = normalize_fetch_url(raw)
    if not normalized or _has_ctrl_or_space(normalized):
        raise SsrfError(f"invalid url: {raw[:120]}")
    try:
        parts = urlsplit(normalized)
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
    return normalized, host, resolved_port


def _pin_ips(host: str, ips: tuple[str, ...]) -> None:
    cleaned = _normalize_host(host)
    if not cleaned or not ips:
        return
    current = dict(_PINNED_IPS.get() or {})
    now = time.monotonic()
    # Подчищаем устаревшие записи и не мутируем предыдущий dict из ContextVar.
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


def url_is_forbidden(url: str, *, resolve_dns: bool = True) -> bool:
    """True, если URL не http(s), нарушает гигиену authority или ведёт на запрещённый адрес."""
    try:
        _cleaned, host, port = _parse_and_check_url(url)
    except SsrfError:
        return True
    if is_forbidden_host_static(host):
        return True
    if not resolve_dns:
        return False
    try:
        resolve_public_ips(host, port)
    except SsrfError:
        return True
    return False


def resolve_public_url(
    url: str, *, allow_local: bool = False
) -> tuple[str, tuple[str, ...]]:
    """Валидирует URL, резолвит публичные IP и пинит их в `ContextVar`."""
    if allow_local:
        raw = str(url or "").strip()
        try:
            parts = urlsplit(raw)
        except ValueError as exc:
            raise SsrfError(f"invalid url: {raw[:120]}") from exc
        if (parts.scheme or "").lower() not in {"http", "https"}:
            raise SsrfError(f"invalid scheme: {raw[:120]}")
        return raw, ()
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
    return cleaned, ips


def assert_public_url(url: str, *, allow_local: bool = False) -> str:
    """Бросает `SsrfError` при попытке уйти во внутреннюю сеть; возвращает URL."""
    cleaned, _ips = resolve_public_url(url, allow_local=allow_local)
    return cleaned


def _validated_connect_ips(host: str, port: int) -> tuple[str, ...]:
    """Выбирает провалидированные числовые IP для `connect_tcp` (без TOCTOU)."""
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


def install_ssrf_pinning(client_or_transport: Any, *, allow_local: bool = False) -> Any:
    """Оборачивает `httpcore` network backend для IP-pinning без потери TLS SNI.

    Работает прозрачно с `tls_ca` (`_pool._ssl_context`), сохраняя `Origin` и
    `server_hostname`. Идемпотентно; прокси-пулы (`HTTPProxy`/`SOCKSProxy`) и
    `MockTransport` не затрагиваются.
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
            ips = _validated_connect_ips(host, int(port))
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


__all__ = [
    "DnsResolutionError",
    "FORBIDDEN_HOSTS",
    "FORBIDDEN_HOST_SUFFIXES",
    "PIN_TTL_SECONDS",
    "SSRFError",
    "SsrfError",
    "assert_public_url",
    "clear_pinned_ips",
    "install_ssrf_pinning",
    "is_forbidden_host",
    "is_forbidden_host_static",
    "is_forbidden_ip",
    "normalize_fetch_url",
    "resolve_public_ips",
    "resolve_public_url",
    "url_is_forbidden",
]
