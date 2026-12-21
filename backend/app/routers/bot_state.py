"""Внутреннее HTTP-хранилище состояния Telegram-бота поверх Redis backend.

Позволяет `bot` хранить FSM-состояния и курсоры уведомлений (дайджест автопилота,
просмотренные жалобы) персистентно без выдачи боту прямого доступа к Redis/PG
(инвариант least-privilege W1-05). Снаружи `/internal/*` закрыто Caddy `403`.
"""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..deps import require_bot_token
from ..redis_client import get_async_redis

router = APIRouter(
    prefix="/internal/bot/state",
    tags=["bot-state-internal"],
    dependencies=[Depends(require_bot_token)],
)

_KEY_RE = re.compile(r"^[a-zA-Z0-9:_-]{1,160}$")
_REDIS_PREFIX = "bot_state:"
_MAX_VALUE_BYTES = 65_536
_MIN_TTL_SECONDS = 1
_MAX_TTL_SECONDS = 2_592_000  # 30 суток
_DEFAULT_TTL_SECONDS = 86_400


class BotStatePutIn(BaseModel):
    value: Any = None
    ttl_seconds: int = Field(
        default=_DEFAULT_TTL_SECONDS,
        ge=_MIN_TTL_SECONDS,
        le=_MAX_TTL_SECONDS,
    )


def _validate_key(key: str) -> str:
    if not _KEY_RE.match(key or ""):
        raise HTTPException(status_code=400, detail="Invalid state key")
    return f"{_REDIS_PREFIX}{key}"


@router.get("/{key}")
async def get_bot_state(key: str) -> dict[str, Any]:
    redis_key = _validate_key(key)
    client = await get_async_redis()
    if client is None:
        raise HTTPException(status_code=503, detail="State backend unavailable")
    raw = await client.get(redis_key)
    if raw is None:
        return {"found": False, "value": None}
    try:
        return {"found": True, "value": json.loads(raw)}
    except (TypeError, ValueError):
        return {"found": False, "value": None}


@router.put("/{key}")
async def put_bot_state(key: str, body: BotStatePutIn) -> dict[str, Any]:
    redis_key = _validate_key(key)
    try:
        encoded = json.dumps(body.value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Value is not JSON-serializable") from exc
    if len(encoded.encode("utf-8")) > _MAX_VALUE_BYTES:
        raise HTTPException(status_code=413, detail="State value too large")
    client = await get_async_redis()
    if client is None:
        raise HTTPException(status_code=503, detail="State backend unavailable")
    await client.setex(redis_key, int(body.ttl_seconds), encoded)
    return {"ok": True}


@router.delete("/{key}")
async def delete_bot_state(key: str) -> dict[str, Any]:
    redis_key = _validate_key(key)
    client = await get_async_redis()
    if client is None:
        raise HTTPException(status_code=503, detail="State backend unavailable")
    await client.delete(redis_key)
    return {"ok": True}
