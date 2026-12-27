"""Персистентное FSM-хранилище и курсоры бота поверх HTTP API backend → Redis.

Бот НЕ подключается к Redis напрямую (сохраняется least-privilege `W1-05`): все
операции идут через `/internal/bot/state/{key}` с `X-Bot-Token`. При недоступности
backend (или в offline unit-тестах) используется ограниченный LRU/TTL fallback.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from typing import Any, Mapping
from urllib.parse import quote

import httpx
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

from ..http_clients import use_async_http_client
from ..services.tg_identity import resolve_bot_ingest_token

logger = logging.getLogger(__name__)

_API_URL = (os.getenv("BOT_BACKEND_URL") or "http://backend:8000").rstrip("/")
_STATE_TIMEOUT = 3.0
_DEFAULT_FSM_TTL = 86_400
_MAX_LOCAL_FALLBACK = 2000
_MAX_KEY_LOCKS = 2000
_RETRY_BACKOFFS = (0.1, 0.3)

#: Отдельный пул AsyncClient для state-хранилища, чтобы тесты, патчащие `httpx.AsyncClient`
#: для поиска/UGC, не считали служебное чтение FSM как «обращение к поиску backend».
_REAL_ASYNC_CLIENT = httpx.AsyncClient

#: Ограниченный LRU/TTL локальный fallback на случай offline-тестов или сбоя backend.
_LOCAL_FALLBACK: OrderedDict[str, tuple[float, Any]] = OrderedDict()
#: Ограниченный LRU-пул per-key блокировок для атомарного `update_data`.
_KEY_LOCKS: OrderedDict[str, asyncio.Lock] = OrderedDict()


def _encode_key(key: str) -> str:
    """Экранирует ключ состояния для безопасной подстановки в URL."""
    return quote(str(key), safe=":")


def _headers() -> dict[str, str]:
    token, _is_fb, _err = resolve_bot_ingest_token()
    return {"X-Bot-Token": token} if token else {}


def _evict_expired_and_overflow(now: float) -> None:
    expired = [k for k, (exp, _val) in _LOCAL_FALLBACK.items() if exp > 0 and now > exp]
    for k in expired:
        _LOCAL_FALLBACK.pop(k, None)
    while len(_LOCAL_FALLBACK) >= _MAX_LOCAL_FALLBACK:
        _LOCAL_FALLBACK.popitem(last=False)


def _fallback_get(key: str) -> tuple[bool, Any]:
    entry = _LOCAL_FALLBACK.get(key)
    if entry is None:
        return False, None
    expires_at, value = entry
    if expires_at > 0 and time.monotonic() > expires_at:
        _LOCAL_FALLBACK.pop(key, None)
        return False, None
    _LOCAL_FALLBACK.move_to_end(key)
    return True, value


def _fallback_put(key: str, value: Any, ttl_seconds: int) -> None:
    now = time.monotonic()
    if key in _LOCAL_FALLBACK:
        _LOCAL_FALLBACK.move_to_end(key)
    else:
        _evict_expired_and_overflow(now)
    _LOCAL_FALLBACK[key] = (now + max(1, int(ttl_seconds)), value)


def _fallback_delete(key: str) -> None:
    _LOCAL_FALLBACK.pop(key, None)


def _fsm_key_prefix(key: StorageKey) -> str:
    return f"fsm:{key.bot_id}:{key.chat_id}:{key.user_id}"


async def bot_state_get(key: str) -> tuple[bool, Any]:
    """Читает JSON-значение из `/internal/bot/state/{key}` (с retry на 503 и fallback)."""
    for attempt in range(len(_RETRY_BACKOFFS) + 1):
        try:
            async with use_async_http_client(
                "bot_state",
                timeout=_STATE_TIMEOUT,
                trust_env=False,
                client_cls=_REAL_ASYNC_CLIENT,
            ) as (client, is_pooled):
                req_kwargs = {"timeout": _STATE_TIMEOUT} if is_pooled else {}
                resp = await client.get(
                    f"{_API_URL}/internal/bot/state/{_encode_key(key)}",
                    headers=_headers(),
                    **req_kwargs,
                )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and "found" in payload:
                    if payload.get("found"):
                        val = payload.get("value")
                        _fallback_put(key, val, _DEFAULT_FSM_TTL)
                        return True, val
                    _fallback_delete(key)
                    return False, None
                break
            if resp.status_code == 503 and attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            break
        except httpx.TransportError as exc:
            if attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            logger.debug("bot_state_get(%s) fallback: %s", key, exc)
            break
        except Exception as exc:
            logger.debug("bot_state_get(%s) fallback: %s", key, exc)
            break
    return _fallback_get(key)


async def bot_state_put(key: str, value: Any, ttl_seconds: int = _DEFAULT_FSM_TTL) -> bool:
    """Пишет JSON-значение в `/internal/bot/state/{key}` (с retry на 503 и fallback)."""
    _fallback_put(key, value, ttl_seconds)
    for attempt in range(len(_RETRY_BACKOFFS) + 1):
        try:
            async with use_async_http_client(
                "bot_state",
                timeout=_STATE_TIMEOUT,
                trust_env=False,
                client_cls=_REAL_ASYNC_CLIENT,
            ) as (client, is_pooled):
                req_kwargs = {"timeout": _STATE_TIMEOUT} if is_pooled else {}
                resp = await client.put(
                    f"{_API_URL}/internal/bot/state/{_encode_key(key)}",
                    json={"value": value, "ttl_seconds": int(ttl_seconds)},
                    headers=_headers(),
                    **req_kwargs,
                )
            if resp.status_code == 200:
                return True
            if resp.status_code == 503 and attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            logger.warning("bot_state_put(%s) HTTP %s", key, resp.status_code)
            return False
        except httpx.TransportError as exc:
            if attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            logger.warning("bot_state_put(%s) transport error: %s", key, exc)
            return False
        except Exception as exc:
            logger.warning("bot_state_put(%s) fallback: %s", key, exc)
            return False
    return False


async def bot_state_delete(key: str) -> bool:
    _fallback_delete(key)
    for attempt in range(len(_RETRY_BACKOFFS) + 1):
        try:
            async with use_async_http_client(
                "bot_state",
                timeout=_STATE_TIMEOUT,
                trust_env=False,
                client_cls=_REAL_ASYNC_CLIENT,
            ) as (client, is_pooled):
                req_kwargs = {"timeout": _STATE_TIMEOUT} if is_pooled else {}
                resp = await client.delete(
                    f"{_API_URL}/internal/bot/state/{_encode_key(key)}",
                    headers=_headers(),
                    **req_kwargs,
                )
            if resp.status_code == 200:
                return True
            if resp.status_code == 503 and attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            return False
        except httpx.TransportError as exc:
            if attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            logger.debug("bot_state_delete(%s) fallback: %s", key, exc)
            return False
        except Exception as exc:
            logger.debug("bot_state_delete(%s) fallback: %s", key, exc)
            return False
    return False


class BackendHttpStorage(BaseStorage):
    """aiogram `BaseStorage` поверх `/internal/bot/state/{key}` (Redis на backend)."""

    def __init__(self, ttl_seconds: int = _DEFAULT_FSM_TTL) -> None:
        self._ttl_seconds = max(60, int(ttl_seconds))
        self._key_locks: OrderedDict[str, asyncio.Lock] = _KEY_LOCKS

    def _acquire_key_lock(self, key: StorageKey) -> asyncio.Lock:
        prefix = _fsm_key_prefix(key)
        existing = self._key_locks.get(prefix)
        if existing is not None:
            self._key_locks.move_to_end(prefix)
            return existing
        while len(self._key_locks) >= _MAX_KEY_LOCKS:
            evicted = False
            for old_key, old_lock in list(self._key_locks.items()):
                if not old_lock.locked():
                    self._key_locks.pop(old_key, None)
                    evicted = True
                    break
            if not evicted:
                break
        lock = asyncio.Lock()
        self._key_locks[prefix] = lock
        return lock

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        state_key = f"{_fsm_key_prefix(key)}:state"
        raw = state.state if isinstance(state, State) else state
        if raw is None:
            await bot_state_delete(state_key)
        else:
            await bot_state_put(state_key, str(raw), ttl_seconds=self._ttl_seconds)

    async def get_state(self, key: StorageKey) -> str | None:
        state_key = f"{_fsm_key_prefix(key)}:state"
        found, value = await bot_state_get(state_key)
        return str(value) if found and value is not None else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        data_key = f"{_fsm_key_prefix(key)}:data"
        payload = dict(data)
        if not payload:
            await bot_state_delete(data_key)
        else:
            await bot_state_put(data_key, payload, ttl_seconds=self._ttl_seconds)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        data_key = f"{_fsm_key_prefix(key)}:data"
        found, value = await bot_state_get(data_key)
        return dict(value) if found and isinstance(value, dict) else {}

    async def update_data(self, key: StorageKey, data: Mapping[str, Any]) -> dict[str, Any]:
        """Атомарное чтение-обновление-запись FSM-данных под per-key блокировкой."""
        lock = self._acquire_key_lock(key)
        async with lock:
            current = await self.get_data(key)
            current.update(data)
            await self.set_data(key, current)
            return current

    async def close(self) -> None:
        return None
