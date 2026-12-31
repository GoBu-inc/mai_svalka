"""Pure-stdlib SSRF validation and DNS/IP pinning core (`mai_common`, Phase F.1).

Zero third-party dependencies at module import time (`contextvars`, `ipaddress`,
`re`, `socket`, `time`, `urllib.parse` only). Shared by backend and scraper.
"""
from __future__ import annotations

import contextvars
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")
_ULA_NET = ipaddress.ip_network("fc00::/7")

FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "db",
        "postgres",
        "pgbouncer",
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

_NUMERIC_HOST_RE = re.compile(
    r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE
)
_UNSAFE_URL_CHARS_RE = re.compile(r'[^\x21-\x7e]|["<>\\^`{|}\s]')
_NXDOMAIN_MSG_MARKERS = (
    "name or service not known",
    "nodename nor servname",
    "no address associated",
    "nxdomain",
    "getaddrinfo failed",
)

PIN_TTL_SECONDS = 30.0
_PINNED_IPS: contextvars.ContextVar[dict[str, tuple[float, tuple[str, ...]]] | None] = (
    contextvars.ContextVar("mai_ssrf_pinned_ips", default=None)
)


class SsrfError(ValueError):
    """URL or host resolves to a local, private, or service address."""


class DnsResolutionError(SsrfError):
    """DNS resolution error (including NXDOMAIN) while validating public host."""

    def __init__(self, message: str, *, host: str = "", is_nxdomain: bool = False) -> None:
        super().__init__(message)
        self.host = host
        self.is_nxdomain = bool(is_nxdomain)


SSRFError = SsrfError
SsrfGuardError = SsrfError


def has_ctrl_or_space(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value)


def has_ctrl_no_space(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def normalize_fetch_url(url: str) -> str:
    """IDNA-encodes hostname and percent-encodes non-ASCII/spaces/ctrl in path & query.

    Preserves existing percent-escapes such as `%2F` (needed for GitLab API v4).
    """
    raw = str(url or "").strip()
    if not raw or has_ctrl_no_space(raw):
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    scheme = (parts.scheme or "").lower()
    netloc = parts.netloc or ""
    if (
        scheme not in {"http", "https"}
        or not netloc
        or has_ctrl_or_space(netloc)
        or parts.username is not None
        or parts.password is not None
        or "@" in netloc
        or "\\" in netloc
    ):
        return raw
    try:
        port = parts.port
    except ValueError:
        return raw
    host = (parts.hostname or "").strip().rstrip(".").lower()
    if not host:
        return raw
    if any(ord(ch) > 127 for ch in host):
        try:
            host = host.encode("idna").decode("ascii").rstrip(".").lower()
        except UnicodeError:
            return raw
    rebuilt_netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        rebuilt_netloc = f"{rebuilt_netloc}:{port}"
    path = _UNSAFE_URL_CHARS_RE.sub(lambda m: quote(m.group(0), safe=""), parts.path or "")
    query = _UNSAFE_URL_CHARS_RE.sub(lambda m: quote(m.group(0), safe=""), parts.query or "")
    fragment = _UNSAFE_URL_CHARS_RE.sub(
        lambda m: quote(m.group(0), safe=""), parts.fragment or ""
    )
    return urlunsplit((scheme, rebuilt_netloc, path, query, fragment))


def normalize_host(host: str) -> str | None:
    """Normalizes hostname (strips brackets/trailing dot, IDNA); None if invalid."""
    raw = str(host or "").strip()
    if not raw or has_ctrl_or_space(raw):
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
        if not value or value.startswith(".") or has_ctrl_or_space(value):
            return None
        if any(ch in value for ch in ("@", "\\", "/", "%", "?", "#")):
            return None
    return value


def is_forbidden_ip(
    ip_or_str: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """True if IP address is not a safe public unicast address."""
    if isinstance(ip_or_str, str):
        raw = ip_or_str.strip()
        if not raw or "%" in raw or has_ctrl_or_space(raw):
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
        if address in _ULA_NET:
            return True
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


assert_public_ip = is_forbidden_ip  # helper alias


def parse_numeric_ipv4(value: str) -> ipaddress.IPv4Address | None:
    if not _NUMERIC_HOST_RE.match(value):
        return None
    try:
        packed = socket.inet_aton(value)
    except OSError as exc:
        raise SsrfError(f"invalid numeric host: {value}") from exc
    return ipaddress.IPv4Address(packed)


def is_forbidden_host_static(host: str) -> bool:
    """Static host validation without DNS."""
    value = normalize_host(host)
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
            obfuscated = parse_numeric_ipv4(value)
        except SsrfError:
            return True
        if obfuscated is not None:
            return is_forbidden_ip(obfuscated)
        return False
    return is_forbidden_ip(address)


def resolve_public_ips(host: str, port: int | None = None) -> tuple[str, ...]:
    """Resolves host to public IPv4/IPv6 addresses (fail-closed)."""
    cleaned = normalize_host(host)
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

    obfuscated = parse_numeric_ipv4(cleaned)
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


def is_forbidden_host(
    host: str,
    *,
    resolve_dns: bool = True,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> bool:
    """True if host is local/private/service or fails public DNS resolution."""
    if is_forbidden_host_static(host):
        return True
    if not resolve_dns:
        return False
    resolver = resolve_fn or resolve_public_ips
    try:
        resolver(host, None)
    except SsrfError:
        return True
    return False


def parse_and_check_url(url: str) -> tuple[str, str, int]:
    raw = str(url or "").strip()
    if not raw or has_ctrl_no_space(raw):
        raise SsrfError(f"invalid url: {raw[:120]}")
    normalized = normalize_fetch_url(raw)
    if not normalized or has_ctrl_or_space(normalized):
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
        or has_ctrl_or_space(netloc)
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


def pin_ips(host: str, ips: tuple[str, ...]) -> None:
    cleaned = normalize_host(host)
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


def evict_pin(host: str) -> None:
    cleaned = normalize_host(host)
    existing = _PINNED_IPS.get()
    if not cleaned or not existing or cleaned not in existing:
        return
    updated = dict(existing)
    updated.pop(cleaned, None)
    _PINNED_IPS.set(updated)


def get_pinned_ips(host: str) -> tuple[str, ...] | None:
    cleaned = normalize_host(host)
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
        evict_pin(cleaned)
        return None
    return ips


def clear_pinned_ips() -> None:
    """Clears pinned IP cache in current context."""
    _PINNED_IPS.set(None)


def validate_public_http_url(
    url: str,
    *,
    resolve_dns: bool = True,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> str:
    """Validates HTTP(S) URL against SSRF and pins resolved public IPs."""
    cleaned, host, port = parse_and_check_url(url)
    if is_forbidden_host_static(host):
        evict_pin(host)
        raise SsrfError(f"forbidden host: {host[:120]}")
    if resolve_dns:
        resolver = resolve_fn or resolve_public_ips
        try:
            ips = resolver(host, port)
        except SsrfError:
            evict_pin(host)
            raise
        pin_ips(host, ips)
    return cleaned


def assert_public_url(
    url: str,
    *,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> str:
    return validate_public_http_url(url, resolve_dns=True, resolve_fn=resolve_fn)


assert_public_url_sync = assert_public_url


def validated_connect_ips(
    host: str,
    port: int,
    *,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    if is_forbidden_host_static(host):
        evict_pin(host)
        raise SsrfError(f"forbidden host: {str(host)[:120]}")
    pinned = get_pinned_ips(host)
    if pinned is not None:
        if any(is_forbidden_ip(ip_str) for ip_str in pinned):
            evict_pin(host)
            raise SsrfError(f"forbidden pinned ip for {str(host)[:120]}")
        return pinned
    resolver = resolve_fn or resolve_public_ips
    ips = resolver(host, port)
    pin_ips(host, ips)
    return ips


__all__ = [
    "DnsResolutionError",
    "FORBIDDEN_HOSTS",
    "FORBIDDEN_HOST_SUFFIXES",
    "PIN_TTL_SECONDS",
    "SSRFError",
    "SsrfError",
    "SsrfGuardError",
    "assert_public_url",
    "assert_public_url_sync",
    "clear_pinned_ips",
    "evict_pin",
    "get_pinned_ips",
    "has_ctrl_no_space",
    "has_ctrl_or_space",
    "is_forbidden_host",
    "is_forbidden_host_static",
    "is_forbidden_ip",
    "normalize_fetch_url",
    "normalize_host",
    "parse_and_check_url",
    "parse_numeric_ipv4",
    "pin_ips",
    "resolve_public_ips",
    "validate_public_http_url",
    "validated_connect_ips",
]
