"""Единый пул подключений Redis (async + sync) для backend (W1-02 / P1-05, B-1.1).

Все вызовы `from_url(` в `backend/app/` сосредоточены строго в этом модуле.
Async-клиенты привязываются к текущему `asyncio.get_running_loop()`, чтобы
последовательные `asyncio.run(...)` в тестах не падали с `Event loop is closed`.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

import redis as redis_sync
import redis.asyncio as aioredis

from .config import settings

logger = logging.getLogger(__name__)

REDIS_SOCKET_CONNECT_TIMEOUT = 1.5
REDIS_SOCKET_TIMEOUT = 2.0
REDIS_HEALTH_CHECK_INTERVAL = 30

_lock = threading.Lock()
_async_clients: dict[tuple[str, bool, int], tuple[asyncio.AbstractEventLoop, aioredis.Redis]] = {}
_sync_clients: dict[tuple[str, bool], redis_sync.Redis] = {}


def _resolve_url(url: str | None) -> str:
    return str(url if url is not None else settings.redis_url or "").strip()


def get_async_redis(
    url: str | None = None, *, decode_responses: bool = True
) -> aioredis.Redis:
    """Возвращает общий async-клиент Redis, привязанный к текущему event loop."""
    target_url = _resolve_url(url)
    loop = asyncio.get_running_loop()
    key = (target_url, bool(decode_responses), id(loop))
    with _lock:
        stale_keys = [
            cache_key
            for cache_key, (saved_loop, _client) in _async_clients.items()
            if saved_loop.is_closed()
        ]
        for cache_key in stale_keys:
            _async_clients.pop(cache_key, None)

        existing = _async_clients.get(key)
        if existing is not None and existing[0] is loop:
            return existing[1]

        client = aioredis.from_url(
            target_url,
            decode_responses=decode_responses,
            socket_connect_timeout=REDIS_SOCKET_CONNECT_TIMEOUT,
            socket_timeout=REDIS_SOCKET_TIMEOUT,
            health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
        )
        _async_clients[key] = (loop, client)
        return client


class AsyncRedisProxy:
    """Ленивый loop-aware прокси над общим async-клиентом Redis."""

    def __init__(self, url: str | None = None, *, decode_responses: bool = True) -> None:
        self._url = url
        self._decode_responses = bool(decode_responses)

    def _client(self) -> aioredis.Redis:
        return get_async_redis(self._url, decode_responses=self._decode_responses)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client(), name)

    async def aclose(self) -> None:
        await close_async_redis(current_loop_only=True)


async def close_async_redis(*, current_loop_only: bool = False) -> None:
    """Закрывает async-клиенты Redis без `RuntimeError` на закрытых loop."""
    try:
        current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    to_close: list[tuple[asyncio.AbstractEventLoop, aioredis.Redis]] = []
    with _lock:
        if current_loop_only:
            keys_to_pop = [
                cache_key
                for cache_key, (saved_loop, _client) in _async_clients.items()
                if saved_loop.is_closed() or (current_loop is not None and saved_loop is current_loop)
            ]
        else:
            keys_to_pop = list(_async_clients.keys())
        for cache_key in keys_to_pop:
            entry = _async_clients.pop(cache_key, None)
            if entry is not None:
                to_close.append(entry)

    for saved_loop, client in to_close:
        if saved_loop.is_closed():
            continue
        if current_loop is not None and saved_loop is current_loop:
            try:
                await client.aclose()
            except Exception as exc:  # noqa: BLE001 — штатный shutdown
                logger.debug("Ошибка закрытия async Redis: %s", exc)


def get_sync_redis(
    url: str | None = None, *, decode_responses: bool = True
) -> redis_sync.Redis:
    """Возвращает общий sync-клиент Redis с пулом соединений и таймаутами."""
    target_url = _resolve_url(url)
    key = (target_url, bool(decode_responses))
    with _lock:
        existing = _sync_clients.get(key)
        if existing is not None:
            return existing
        client = redis_sync.Redis.from_url(
            target_url,
            decode_responses=decode_responses,
            socket_connect_timeout=REDIS_SOCKET_CONNECT_TIMEOUT,
            socket_timeout=REDIS_SOCKET_TIMEOUT,
            health_check_interval=REDIS_HEALTH_CHECK_INTERVAL,
        )
        _sync_clients[key] = client
        return client


def close_sync_redis() -> None:
    """Закрывает все sync-клиенты Redis и разрывает их пулы соединений."""
    with _lock:
        clients = list(_sync_clients.values())
        _sync_clients.clear()
    for client in clients:
        try:
            client.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ошибка close() sync Redis: %s", exc)
        try:
            client.connection_pool.disconnect()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ошибка disconnect() пула sync Redis: %s", exc)


__all__ = [
    "REDIS_HEALTH_CHECK_INTERVAL",
    "REDIS_SOCKET_CONNECT_TIMEOUT",
    "REDIS_SOCKET_TIMEOUT",
    "AsyncRedisProxy",
    "close_async_redis",
    "close_sync_redis",
    "get_async_redis",
    "get_sync_redis",
]
