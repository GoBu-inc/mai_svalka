"""Единый пул подключений Redis (async + sync) для backend (W1-02, W5-03 / B-6.2).

Все вызовы `from_url(` в `backend/app/` сосредоточены строго в этом модуле.
Поддерживает разделение на два инстанса:
* основной `redis` (`noeviction` + AOF): Celery broker, rate-limits, LLM-бюджет/breaker, бот FSM;
* кэш `redis-cache` (`allkeys-lru`): `ai_answer:v6:*`, версии каталога/профиля, `mv:*`.
Если `REDIS_CACHE_URL` не задан — безопасный fallback на `REDIS_URL`.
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


def resolve_cache_url(url: str | None = None) -> str:
    """Возвращает URL кэш-Redis (`REDIS_CACHE_URL`, иначе fallback на `REDIS_URL`)."""
    if url is not None:
        return str(url).strip()
    return str(getattr(settings, "effective_redis_cache_url", "") or settings.redis_url or "").strip()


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


def get_redis(url: str | None = None, *, decode_responses: bool = True) -> aioredis.Redis:
    """Алиас `get_async_redis` для основного broker/state Redis (`noeviction`)."""
    return get_async_redis(url, decode_responses=decode_responses)


def get_cache_redis(
    url: str | None = None, *, decode_responses: bool = True
) -> aioredis.Redis:
    """Возвращает async-клиент кэш-Redis (`allkeys-lru`, fallback на `REDIS_URL`)."""
    return get_async_redis(resolve_cache_url(url), decode_responses=decode_responses)


class AsyncRedisProxy:
    """Ленивый loop-aware прокси над общим async-клиентом Redis (`broker` или `cache`)."""

    def __init__(
        self,
        url: str | None = None,
        *,
        decode_responses: bool = True,
        use_cache: bool = False,
    ) -> None:
        self._url = url
        self._decode_responses = bool(decode_responses)
        self._use_cache = bool(use_cache)

    def _client(self) -> aioredis.Redis:
        if self._use_cache:
            return get_cache_redis(self._url, decode_responses=self._decode_responses)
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


def get_sync_cache_redis(
    url: str | None = None, *, decode_responses: bool = True
) -> redis_sync.Redis:
    """Возвращает sync-клиент кэш-Redis (`allkeys-lru`, fallback на `REDIS_URL`)."""
    return get_sync_redis(resolve_cache_url(url), decode_responses=decode_responses)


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
    "get_cache_redis",
    "get_redis",
    "get_sync_cache_redis",
    "get_sync_redis",
    "resolve_cache_url",
]
