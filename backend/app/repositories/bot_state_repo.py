"""Репозиторий Redis-состояния Telegram-бота (`/internal/bot/state/{key}`)."""
from __future__ import annotations

import json
from typing import Any

from ..redis_client import get_async_redis


async def get_state(redis_key: str) -> tuple[bool, Any]:
    client = await get_async_redis()
    if client is None:
        raise RuntimeError("State backend unavailable")
    raw = await client.get(redis_key)
    if raw is None:
        return False, None
    try:
        return True, json.loads(raw)
    except (TypeError, ValueError):
        return False, None


async def set_state(redis_key: str, encoded_value: str, ttl_seconds: int) -> None:
    client = await get_async_redis()
    if client is None:
        raise RuntimeError("State backend unavailable")
    await client.setex(redis_key, int(ttl_seconds), encoded_value)


async def delete_state(redis_key: str) -> None:
    client = await get_async_redis()
    if client is None:
        raise RuntimeError("State backend unavailable")
    await client.delete(redis_key)
