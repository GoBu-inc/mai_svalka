"""Внутреннее HTTP-хранилище состояния Telegram-бота поверх Redis backend."""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_bot_token
from ..repositories import bot_state_repo
from ..schemas import PositiveInt32
from ..schemas_api import BotStateGetOut, OkOut, TelegramFileIdIn, TelegramFileIdOut
from ..services.text_safety import NulSafeModel

router = APIRouter(
    prefix="/internal/bot/state",
    tags=["bot-state-internal"],
    dependencies=[Depends(require_bot_token)],
)

files_router = APIRouter(
    prefix="/internal/bot/files",
    tags=["bot-state-internal"],
    dependencies=[Depends(require_bot_token)],
)

_KEY_RE = re.compile(r"^[a-zA-Z0-9:_-]{1,160}$")
_REDIS_PREFIX = "bot_state:"
_MAX_VALUE_BYTES = 65_536
_MIN_TTL_SECONDS = 1
_MAX_TTL_SECONDS = 2_592_000  # 30 суток
_DEFAULT_TTL_SECONDS = 86_400


class BotStatePutIn(NulSafeModel):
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


@router.get("/{key}", response_model=BotStateGetOut)
async def get_bot_state(key: str) -> dict[str, Any]:
    redis_key = _validate_key(key)
    try:
        found, value = await bot_state_repo.get_state(redis_key)
    except (bot_state_repo.BotStateUnavailableError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="bot_state_unavailable") from exc
    return {"found": found, "value": value}


@router.put("/{key}", response_model=OkOut)
async def put_bot_state(key: str, body: BotStatePutIn) -> dict[str, Any]:
    redis_key = _validate_key(key)
    try:
        encoded = json.dumps(body.value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Value is not JSON-serializable") from exc
    if len(encoded.encode("utf-8")) > _MAX_VALUE_BYTES:
        raise HTTPException(status_code=413, detail="State value too large")
    try:
        await bot_state_repo.set_state(redis_key, encoded, int(body.ttl_seconds))
    except (bot_state_repo.BotStateUnavailableError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="bot_state_unavailable") from exc
    return {"ok": True}


@router.delete("/{key}", response_model=OkOut)
async def delete_bot_state(key: str) -> dict[str, Any]:
    redis_key = _validate_key(key)
    try:
        await bot_state_repo.delete_state(redis_key)
    except (bot_state_repo.BotStateUnavailableError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="bot_state_unavailable") from exc
    return {"ok": True}


@files_router.patch("/{file_id}/telegram-file-id", response_model=TelegramFileIdOut)
async def patch_bot_telegram_file_id(
    file_id: PositiveInt32,
    body: TelegramFileIdIn,
    db: AsyncSession = Depends(get_db),
) -> TelegramFileIdOut:
    """Обновляет или сбрасывает L2-кэш `telegram_file_id` для файла материала."""
    found, saved = await bot_state_repo.update_telegram_file_id(
        db, file_id, body.telegram_file_id
    )
    if not found:
        raise HTTPException(status_code=404, detail="Material file not found")
    return TelegramFileIdOut(ok=True, file_id=file_id, telegram_file_id=saved)
