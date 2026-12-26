"""Async SSRF-guard над `mai_common.ssrf_core`: DNS-pinning и безопасные редиректы."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.ssrf_core import (  # noqa: E402, F401
    FORBIDDEN_HOSTS,
    FORBIDDEN_HOST_SUFFIXES,
    PIN_TTL_SECONDS,
    SSRFError,
    SsrfError,
    SsrfGuardError,
    assert_public_url,
    assert_public_url_sync,
    clear_pinned_ips,
    evict_pin,
    get_pinned_ips,
    is_forbidden_host,
    is_forbidden_host_static,
    is_forbidden_ip,
    parse_and_check_url,
    pin_ips,
    resolve_public_ips,
    validate_public_http_url,
    validated_connect_ips,
)

MAX_REDIRECT_HOPS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


async def resolve_public_ips_async(
    host: str,
    port: int | None = None,
    *,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    """Неблокирующий DNS-резолв публичных IP для async-сервисов."""
    resolver = resolve_fn or resolve_public_ips
    return await asyncio.to_thread(resolver, host, port)


async def is_forbidden_host_async(
    host: str,
    *,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> bool:
    """Неблокирующая проверка хоста (статика + DNS-резолв)."""
    if is_forbidden_host_static(host):
        return True
    try:
        await resolve_public_ips_async(host, resolve_fn=resolve_fn)
    except SsrfError:
        return True
    return False


async def assert_public_url_async(
    url: str,
    *,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> str:
    """Асинхронная валидация URL с пинингом провалидированных IP в `ContextVar`."""
    cleaned, host, port = parse_and_check_url(url)
    if is_forbidden_host_static(host):
        evict_pin(host)
        raise SsrfError(f"forbidden host: {host[:120]}")
    try:
        ips = await resolve_public_ips_async(host, port, resolve_fn=resolve_fn)
    except SsrfError:
        evict_pin(host)
        raise
    pin_ips(host, ips)
    return cleaned


async def _validated_connect_ips_async(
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
    ips = await resolve_public_ips_async(host, port, resolve_fn=resolve_fn)
    pin_ips(host, ips)
    return ips


def install_ssrf_pinning(
    client_or_transport: Any,
    *,
    allow_local: bool = False,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> Any:
    """Оборачивает `httpcore` network backend для IP-pinning без потери TLS SNI."""
    if allow_local or client_or_transport is None:
        return client_or_transport

    import httpcore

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
            ips = validated_connect_ips(host, int(port), resolve_fn=resolve_fn)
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
            ips = await _validated_connect_ips_async(host, int(port), resolve_fn=resolve_fn)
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

    if hasattr(client_or_transport, "_transport") and hasattr(client_or_transport, "_mounts"):
        _wrap_transport(getattr(client_or_transport, "_transport", None))
        for mounted in (getattr(client_or_transport, "_mounts", None) or {}).values():
            _wrap_transport(mounted)
    else:
        _wrap_transport(client_or_transport)
    return client_or_transport


async def safe_fetch_with_redirects(
    client: Any,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float | None = None,
    max_hops: int = MAX_REDIRECT_HOPS,
    resolve_fn: Callable[[str, int | None], tuple[str, ...]] | None = None,
) -> tuple[Any, str]:
    """Выполняет HTTP-запрос с `follow_redirects=False` и SSRF-перепроверкой каждого `Location`."""
    current = str(url)
    hops = max(1, int(max_hops))
    for hop in range(hops):
        checked = await assert_public_url_async(current, resolve_fn=resolve_fn)
        req_kwargs: dict[str, Any] = {"follow_redirects": False}
        if headers is not None:
            req_kwargs["headers"] = headers
        if params is not None and hop == 0:
            req_kwargs["params"] = params
        if timeout is not None:
            req_kwargs["timeout"] = timeout
        response = await client.request(method, checked, **req_kwargs)
        if response.status_code in _REDIRECT_STATUSES:
            location = response.headers.get("location")
            await response.aclose()
            if not location:
                return response, checked
            if hop >= hops - 1:
                raise SsrfError("too_many_redirects")
            current = urljoin(checked, str(location))
            continue
        return response, checked
    raise SsrfError("too_many_redirects")


__all__ = [
    "FORBIDDEN_HOSTS",
    "FORBIDDEN_HOST_SUFFIXES",
    "MAX_REDIRECT_HOPS",
    "PIN_TTL_SECONDS",
    "SSRFError",
    "SsrfError",
    "SsrfGuardError",
    "assert_public_url",
    "assert_public_url_async",
    "assert_public_url_sync",
    "clear_pinned_ips",
    "install_ssrf_pinning",
    "is_forbidden_host",
    "is_forbidden_host_async",
    "is_forbidden_host_static",
    "is_forbidden_ip",
    "resolve_public_ips",
    "resolve_public_ips_async",
    "safe_fetch_with_redirects",
    "validate_public_http_url",
]
