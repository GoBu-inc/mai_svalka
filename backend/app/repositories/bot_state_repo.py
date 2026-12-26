"""Репозиторий Redis-состояния Telegram-бота (`/internal/bot/state/{key}`)."""
from __future__ import annotations

import json
from typing import Any

from redis.exceptions import RedisError

from ..redis_client import get_async_redis


class BotStateUnavailableError(RuntimeError):
    """Ошибка недоступности Redis-хранилища состояния бота."""


def _redis_client():
    client = get_async_redis()
    if client is None:
        raise BotStateUnavailableError("State backend unavailable")
    return client


async def get_state(redis_key: str) -> tuple[bool, Any]:
    try:
        client = _redis_client()
        raw = await client.get(redis_key)
    except BotStateUnavailableError:
        raise
    except RedisError as exc:
        raise BotStateUnavailableError("State backend unavailable") from exc
    if raw is None:
        return False, None
    try:
        return True, json.loads(raw)
    except (TypeError, ValueError):
        return False, None


async def set_state(redis_key: str, encoded_value: str, ttl_seconds: int) -> None:
    try:
        client = _redis_client()
        await client.setex(redis_key, int(ttl_seconds), encoded_value)
    except BotStateUnavailableError:
        raise
    except RedisError as exc:
        raise BotStateUnavailableError("State backend unavailable") from exc


async def delete_state(redis_key: str) -> None:
    try:
        client = _redis_client()
        await client.delete(redis_key)
    except BotStateUnavailableError:
        raise
    except RedisError as exc:
        raise BotStateUnavailableError("State backend unavailable") from exc
