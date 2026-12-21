"""Криптографическая проверка `initData` Telegram Mini App (W4-05).

Использует производный ключ `HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN)` из
`TG_WEBAPP_DATA_SECRET` (hex 64 символа), чтобы прод-`backend` **не получал**
сам `TELEGRAM_BOT_TOKEN` (инвариант least-privilege `W1-05`). В локальном dev
при пустом `TG_WEBAPP_DATA_SECRET` допускается вычисление ключа на лету из
`os.getenv("TELEGRAM_BOT_TOKEN")`. Если оба отсутствуют — fail-closed (`None`).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from ..config import settings

_MAX_FUTURE_SKEW_SECONDS = 60


class TmaAuthError(ValueError):
    """Ошибка проверки подписи или срока жизни `initData`."""


@dataclass(frozen=True)
class TmaUser:
    user_id: int
    auth_date: int


def derive_webapp_secret_bytes(bot_token: str) -> bytes:
    """`HMAC_SHA256(key=b"WebAppData", msg=bot_token)` (32 байта)."""
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def derive_webapp_secret_hex(bot_token: str) -> str:
    return derive_webapp_secret_bytes(bot_token).hex()


def resolve_webapp_secret_bytes() -> bytes | None:
    """Возвращает 32-байтный ключ проверки `initData` либо `None` (fail-closed)."""
    raw_hex = (getattr(settings, "tg_webapp_data_secret", "") or "").strip()
    if raw_hex:
        try:
            key = bytes.fromhex(raw_hex)
            if len(key) == 32:
                return key
        except ValueError:
            return None
        return None
    # Dev-фолбэк: если в окружении есть TELEGRAM_BOT_TOKEN (например, локальный стенд).
    bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if bot_token:
        return derive_webapp_secret_bytes(bot_token)
    return None


def verify_telegram_init_data(
    init_data: str,
    secret_key_bytes: bytes,
    *,
    max_age_seconds: int = 86_400,
    now: int | None = None,
) -> TmaUser:
    """Проверяет HMAC-SHA256 подпись и свежесть `initData` Telegram WebApp."""
    raw = (init_data or "").strip()
    if not raw:
        raise TmaAuthError("Пустые данные авторизации Telegram")
    if not secret_key_bytes or len(secret_key_bytes) != 32:
        raise TmaAuthError("Ключ проверки Telegram не настроен")

    pairs = parse_qsl(raw, keep_blank_values=True)
    if not pairs:
        raise TmaAuthError("Некорректный формат initData")

    data_map: dict[str, str] = {}
    check_parts: list[tuple[str, str]] = []
    for k, v in pairs:
        data_map[k] = v
        if k != "hash":
            check_parts.append((k, v))

    received_hash = (data_map.get("hash") or "").strip().lower()
    if not received_hash or len(received_hash) != 64:
        raise TmaAuthError("Отсутствует или некорректен hash")

    check_parts.sort(key=lambda item: item[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in check_parts)
    expected_hash = hmac.new(
        secret_key_bytes,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        raise TmaAuthError("Недействительная подпись Telegram")

    raw_auth_date = (data_map.get("auth_date") or "").strip()
    try:
        auth_date = int(raw_auth_date)
    except ValueError as exc:
        raise TmaAuthError("Некорректное поле auth_date") from exc

    current_ts = int(time.time()) if now is None else int(now)
    if auth_date > current_ts + _MAX_FUTURE_SKEW_SECONDS:
        raise TmaAuthError("Некорректное время авторизации Telegram")
    if current_ts - auth_date > max(1, int(max_age_seconds)):
        raise TmaAuthError("Сессия Telegram устарела")

    raw_user = data_map.get("user") or ""
    try:
        user_obj = json.loads(raw_user)
    except (TypeError, ValueError) as exc:
        raise TmaAuthError("Отсутствуют или повреждены данные пользователя Telegram") from exc
    if not isinstance(user_obj, dict):
        raise TmaAuthError("Некорректный объект пользователя Telegram")
    raw_uid = user_obj.get("id")
    if not isinstance(raw_uid, int) or isinstance(raw_uid, bool) or raw_uid <= 0:
        raise TmaAuthError("Некорректный user.id Telegram")

    return TmaUser(user_id=raw_uid, auth_date=auth_date)
