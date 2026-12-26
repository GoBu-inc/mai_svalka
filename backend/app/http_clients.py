"""Единый пул HTTP-клиентов `httpx` с keep-alive (W1-02 / P1-05, P2-06, B-1.1, F.1)."""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_ORIG_ASYNC_CLIENT = httpx.AsyncClient
_ORIG_SYNC_CLIENT = httpx.Client

DEFAULT_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=20,
    keepalive_expiry=30.0,
)

_lock = threading.Lock()
_async_clients: dict[tuple[Any, ...], tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}
_sync_clients: dict[tuple[Any, ...], httpx.Client] = {}


def _verify_cache_key(verify: Any) -> Any:
    if isinstance(verify, (bool, str, bytes)):
        return ("val", verify)
    if verify is None:
        return ("none", None)
    return ("obj", id(verify))


def get_async_http_client(
    name: str,
    *,
    timeout: float | httpx.Timeout = 30.0,
    trust_env: bool = True,
    follow_redirects: bool = False,
    verify: Any = True,
    limits: httpx.Limits | None = None,
    setup: Callable[[httpx.AsyncClient], None] | None = None,
) -> httpx.AsyncClient:
    """Возвращает переиспользуемый `httpx.AsyncClient` для текущего event loop."""
    loop = asyncio.get_running_loop()
    key = (
        str(name),
        bool(follow_redirects),
        _verify_cache_key(verify),
        bool(trust_env),
        id(loop),
    )
    with _lock:
        stale_keys = [
            cache_key
            for cache_key, (saved_loop, saved_client) in _async_clients.items()
            if saved_loop.is_closed() or getattr(saved_client, "is_closed", False)
        ]
        for cache_key in stale_keys:
            _async_clients.pop(cache_key, None)

        existing = _async_clients.get(key)
        if existing is not None and existing[0] is loop and not existing[1].is_closed:
            return existing[1]

        client = _ORIG_ASYNC_CLIENT(
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
            limits=limits or DEFAULT_LIMITS,
        )
        if setup is not None:
            setup(client)
        _async_clients[key] = (loop, client)
        return client


def get_sync_http_client(
    name: str,
    *,
    timeout: float | httpx.Timeout = 30.0,
    trust_env: bool = True,
    follow_redirects: bool = False,
    verify: Any = True,
    limits: httpx.Limits | None = None,
) -> httpx.Client:
    """Возвращает переиспользуемый `httpx.Client` с connection pooling."""
    key = (
        str(name),
        bool(follow_redirects),
        _verify_cache_key(verify),
        bool(trust_env),
    )
    with _lock:
        existing = _sync_clients.get(key)
        if existing is not None and not existing.is_closed:
            return existing
        client = _ORIG_SYNC_CLIENT(
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
            limits=limits or DEFAULT_LIMITS,
        )
        _sync_clients[key] = client
        return client


@asynccontextmanager
async def use_async_http_client(
    name: str,
    *,
    client_cls: Any = None,
    timeout: float | httpx.Timeout = 30.0,
    trust_env: bool = True,
    follow_redirects: bool = False,
    verify: Any = True,
    limits: httpx.Limits | None = None,
    setup: Callable[[Any], None] | None = None,
) -> AsyncIterator[tuple[Any, bool]]:
    """Выдаёт `(client, is_pooled)`: пул в рантайме, контекстный мок в тестах."""
    cls = httpx.AsyncClient if client_cls is None else client_cls
    if cls is not _ORIG_ASYNC_CLIENT:
        async with cls(
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
        ) as mock_client:
            if setup is not None:
                setup(mock_client)
            yield mock_client, False
        return
    yield (
        get_async_http_client(
            name,
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
            limits=limits,
            setup=setup,
        ),
        True,
    )


@contextmanager
def use_sync_http_client(
    name: str,
    *,
    client_cls: Any = None,
    timeout: float | httpx.Timeout = 30.0,
    trust_env: bool = True,
    follow_redirects: bool = False,
    verify: Any = True,
    limits: httpx.Limits | None = None,
) -> Iterator[tuple[Any, bool]]:
    """Выдаёт `(client, is_pooled)`: пул в рантайме, контекстный мок в тестах."""
    cls = httpx.Client if client_cls is None else client_cls
    if cls is not _ORIG_SYNC_CLIENT:
        with cls(
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
        ) as mock_client:
            yield mock_client, False
        return
    yield (
        get_sync_http_client(
            name,
            timeout=timeout,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
            verify=verify,
            limits=limits,
        ),
        True,
    )


async def close_async_http_clients(*, current_loop_only: bool = False) -> None:
    """Закрывает async HTTP-клиенты без `RuntimeError` на закрытых loop."""
    try:
        current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    to_close: list[tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = []
    with _lock:
        if current_loop_only:
            keys_to_pop = [
                cache_key
                for cache_key, (saved_loop, saved_client) in _async_clients.items()
                if saved_loop.is_closed()
                or getattr(saved_client, "is_closed", False)
                or (current_loop is not None and saved_loop is current_loop)
            ]
        else:
            keys_to_pop = list(_async_clients.keys())
        for cache_key in keys_to_pop:
            entry = _async_clients.pop(cache_key, None)
            if entry is not None:
                to_close.append(entry)

    for saved_loop, client in to_close:
        if saved_loop.is_closed() or getattr(client, "is_closed", False):
            continue
        if current_loop is not None and saved_loop is current_loop:
            try:
                await client.aclose()
            except Exception as exc:  # noqa: BLE001 — штатный shutdown
                logger.debug("Ошибка закрытия async HTTP-клиента: %s", exc)


async def aclose() -> None:
    """Алиас закрытия всех async HTTP-клиентов при shutdown."""
    await close_async_http_clients(current_loop_only=False)


def close_sync_http_clients() -> None:
    """Закрывает все sync HTTP-клиенты."""
    with _lock:
        clients = list(_sync_clients.values())
        _sync_clients.clear()
    for client in clients:
        if getattr(client, "is_closed", False):
            continue
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ошибка закрытия sync HTTP-клиента: %s", exc)


__all__ = [
    "DEFAULT_LIMITS",
    "aclose",
    "close_async_http_clients",
    "close_sync_http_clients",
    "get_async_http_client",
    "get_sync_http_client",
    "use_async_http_client",
    "use_sync_http_client",
]
