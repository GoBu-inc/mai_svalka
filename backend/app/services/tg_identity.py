"""Единый чистый stdlib-модуль идентификации Telegram-бота и токена `BOT_INGEST_TOKEN` (W1-05 / P1-26).

Используется одновременно `backend` (auth/deps/upload_prefs/ugc/autocomplete) и
`bot` (`bot.py`/`bot_routers/common.py`).

Инварианты:
* 0 импортов `aiogram`, `torch`, `fastapi`, `sqlalchemy`;
* НЕ импортирует `app.config` на уровне модуля, чтобы контейнер `bot` в prod
  работал по принципу least privilege без `DATABASE_URL`/`REDIS_URL`/`MINIO_*`;
* если `app.config` уже загружен (в `backend` и тестах), читает значения из
  `app.config.settings` (поддержка monkeypatch), иначе — напрямую из `os.getenv`.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sys

logger = logging.getLogger(__name__)

INSECURE_INGEST_TOKENS: frozenset[str] = frozenset(
    {"", "dev-ingest-token", "change-me", "changeme"}
)
_INSECURE_HMAC_SECRETS: frozenset[str] = frozenset({"", "change-me", "changeme"})
_DEV_HMAC_FALLBACK = b"mai-svalka-dev-hmac-fallback"

_warned_flags: set[str] = set()


def _warn_once(flag: str, message: str) -> None:
    if flag not in _warned_flags:
        _warned_flags.add(flag)
        logger.warning(message)


def _reset_warnings_for_tests() -> None:
    _warned_flags.clear()


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _cfg(attr: str, env_name: str, default: object = "") -> object:
    cfg_mod = sys.modules.get("app.config")
    if cfg_mod is not None:
        settings_obj = getattr(cfg_mod, "settings", None)
        if settings_obj is not None and hasattr(settings_obj, attr):
            val = getattr(settings_obj, attr)
            return default if val is None else val
    return os.getenv(env_name, "" if default is None else str(default))


def resolve_bot_ingest_token() -> tuple[str, bool, str]:
    """Возвращает `(expected_token, is_fallback, error_reason)`.

    * `allow_bot_token_fallback == False` (дефолт и строго в prod):
      - пустой/дефолтный `BOT_INGEST_TOKEN` → отказ (`""`);
      - совпадение с непустым `SCRAPER_INGEST_TOKEN` → отказ (`""`);
    * `allow_bot_token_fallback == True` (явно только в dev compose):
      - разрешён временный фолбэк на `SCRAPER_INGEST_TOKEN` с однократным `WARNING`.
    """
    bot_token = str(_cfg("bot_ingest_token", "BOT_INGEST_TOKEN", "")).strip()
    scraper_token = str(_cfg("scraper_ingest_token", "SCRAPER_INGEST_TOKEN", "")).strip()
    allow_fallback = _parse_bool(
        _cfg("allow_bot_token_fallback", "ALLOW_BOT_TOKEN_FALLBACK", False)
    )

    if not allow_fallback:
        if bot_token.lower() in INSECURE_INGEST_TOKENS:
            return "", False, "BOT_INGEST_TOKEN is not configured"
        if (
            scraper_token
            and scraper_token.lower() not in INSECURE_INGEST_TOKENS
            and secrets.compare_digest(bot_token, scraper_token)
        ):
            return "", False, "BOT_INGEST_TOKEN must differ from SCRAPER_INGEST_TOKEN"
        return bot_token, False, ""

    if bot_token.lower() not in INSECURE_INGEST_TOKENS:
        return bot_token, False, ""
    if scraper_token.lower() not in INSECURE_INGEST_TOKENS:
        _warn_once(
            "bot_token_fallback",
            "BOT_INGEST_TOKEN не задан: временно используется SCRAPER_INGEST_TOKEN "
            "(ALLOW_BOT_TOKEN_FALLBACK=true). Задайте отдельный BOT_INGEST_TOKEN для разделения доменов доверия.",
        )
        return scraper_token, True, ""
    return "", False, "BOT_INGEST_TOKEN/SCRAPER_INGEST_TOKEN is not configured"


def is_valid_bot_token(x_bot_token: str | None) -> bool:
    """Проверяет заголовок `X-Bot-Token` через `secrets.compare_digest`."""
    expected, _is_fb, _err = resolve_bot_ingest_token()
    if not expected or not x_bot_token:
        return False
    return secrets.compare_digest(str(x_bot_token), expected)


def resolve_hmac_secret() -> bytes:
    """Возвращает секрет HMAC-SHA256 для производных ключей Telegram-пользователей."""
    explicit = str(_cfg("anon_token_hmac_secret", "ANON_TOKEN_HMAC_SECRET", "")).strip()
    if explicit.lower() not in _INSECURE_HMAC_SECRETS:
        return explicit.encode("utf-8")

    bot_token = str(_cfg("bot_ingest_token", "BOT_INGEST_TOKEN", "")).strip()
    if bot_token.lower() not in INSECURE_INGEST_TOKENS:
        _warn_once(
            "hmac_from_bot_token",
            "ANON_TOKEN_HMAC_SECRET не задан: используется HMAC-соль от BOT_INGEST_TOKEN.",
        )
        return bot_token.encode("utf-8")

    allow_fallback = _parse_bool(
        _cfg("allow_bot_token_fallback", "ALLOW_BOT_TOKEN_FALLBACK", False)
    )
    scraper_token = str(_cfg("scraper_ingest_token", "SCRAPER_INGEST_TOKEN", "")).strip()
    if allow_fallback and scraper_token.lower() not in INSECURE_INGEST_TOKENS:
        _warn_once(
            "hmac_from_scraper_token",
            "ANON_TOKEN_HMAC_SECRET не задан: в dev-режиме используется HMAC-соль от SCRAPER_INGEST_TOKEN.",
        )
        return scraper_token.encode("utf-8")

    _warn_once(
        "hmac_dev_fallback",
        "ANON_TOKEN_HMAC_SECRET не задан: используется локальный dev-fallback (в prod обязателен случайный секрет).",
    )
    return _DEV_HMAC_FALLBACK


def hash_token(raw: str) -> str:
    """SHA-256 hex-хэш cookie-токена (в БД хранится только хэш)."""
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def tg_anon_token(user_id: int | str) -> str:
    """HMAC-солёный `anon_token` Telegram-пользователя (нельзя угадать по `user_id`)."""
    ident = str(user_id if user_id not in (None, "") else 0)
    digest = hmac.new(
        resolve_hmac_secret(),
        f"telegram-bot:{ident}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:40]
    return "tg" + digest


def legacy_tg_anon_token(user_id: int | str) -> str:
    """Старый несолёный формат `anon_token` — только для одноразовой прозрачной миграции."""
    ident = str(user_id if user_id not in (None, "") else 0)
    return "tg" + hashlib.sha256(f"telegram-bot:{ident}".encode("utf-8")).hexdigest()[:40]


def tg_owner_key(tg_user_id: str | int | None) -> str | None:
    """HMAC-солёный `owner_key` для `upload_prefs` Telegram-пользователя."""
    raw = str(tg_user_id if tg_user_id is not None else "").strip()
    if not raw:
        return None
    digest = hmac.new(
        resolve_hmac_secret(),
        f"upload-prefs:{raw}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    return "tg:" + digest


def legacy_tg_owner_key(tg_user_id: str | int | None) -> str | None:
    """Старый несолёный формат `owner_key` — только для одноразовой прозрачной миграции."""
    raw = str(tg_user_id if tg_user_id is not None else "").strip()
    if not raw:
        return None
    return "tg:" + hashlib.sha256(f"telegram-bot:{raw}".encode("utf-8")).hexdigest()[:32]


__all__ = [
    "INSECURE_INGEST_TOKENS",
    "hash_token",
    "is_valid_bot_token",
    "legacy_tg_anon_token",
    "legacy_tg_owner_key",
    "resolve_bot_ingest_token",
    "resolve_hmac_secret",
    "tg_anon_token",
    "tg_owner_key",
]
