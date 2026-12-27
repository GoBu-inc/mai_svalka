"""Репозиторий Redis-состояния Telegram-бота (`/internal/bot/state/{key}`) и кэша `telegram_file_id`."""
from __future__ import annotations

import json
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import MaterialFile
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


async def update_telegram_file_id(
    db: AsyncSession,
    file_id: int,
    telegram_file_id: str | None,
) -> tuple[bool, str | None]:
    """Сохраняет или сбрасывает кэшированный `telegram_file_id` для файла материала."""
    cleaned = str(telegram_file_id).strip() if telegram_file_id is not None else ""
    normalized: str | None = cleaned or None
    stmt = (
        update(MaterialFile)
        .where(MaterialFile.id == int(file_id))
        .values(telegram_file_id=normalized)
        .returning(MaterialFile.telegram_file_id)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        return False, None
    await db.commit()
    return True, row[0]
