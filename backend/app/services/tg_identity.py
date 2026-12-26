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
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger(__name__)

INSECURE_INGEST_TOKENS: frozenset[str] = frozenset(
    {"", "dev-ingest-token", "change-me", "changeme"}
)
_INSECURE_HMAC_SECRETS: frozenset[str] = frozenset({"", "change-me", "changeme"})
_DEV_HMAC_FALLBACK = b"mai-svalka-dev-hmac-fallback"

TG_VERIFIED_COOKIE = "tg_verified"
TG_VERIFIED_COOKIE_VERSION = "v1"
TG_VERIFIED_DEFAULT_TTL_SECONDS = 30 * 24 * 3600

_warned_flags: set[str] = set()
_TMA_REPLAY_FALLBACK: OrderedDict[str, float] = OrderedDict()
_MAX_TMA_REPLAY_FALLBACK = 10_000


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
    """Возвращает секрет HMAC-SHA256 для производных ключей Telegram-пользователей.

    В prod (`APP_ENV=prod|production`) работает fail-closed: пустой или
    небезопасный `ANON_TOKEN_HMAC_SECRET` поднимает `RuntimeError`.
    """
    explicit = str(_cfg("anon_token_hmac_secret", "ANON_TOKEN_HMAC_SECRET", "")).strip()
    if explicit.lower() not in _INSECURE_HMAC_SECRETS:
        return explicit.encode("utf-8")

    app_env = str(_cfg("app_env", "APP_ENV", "dev")).strip().lower()
    if app_env in {"prod", "production"}:
        raise RuntimeError("ANON_TOKEN_HMAC_SECRET is required in prod")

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


async def consume_tma_init_data_replay(init_data: str, *, ttl_seconds: int = 300) -> bool:
    """Однократное гашение `initData` TMA (`tg_webapp_seen:{hash}`) против replay-атак."""
    digest = hashlib.sha256(str(init_data or "").strip().encode("utf-8")).hexdigest()
    key = f"tg_webapp_seen:{digest}"
    ttl = max(30, min(86_400, int(ttl_seconds)))
    try:
        from ..redis_client import get_async_redis

        client = get_async_redis()
        if client is not None:
            ok = await client.set(key, "1", nx=True, ex=ttl)
            return bool(ok)
    except Exception as exc:  # noqa: BLE001 — fallback на память процесса
        logger.debug("consume_tma_init_data_replay fallback: %s", exc)

    now = time.monotonic()
    expires = _TMA_REPLAY_FALLBACK.get(key)
    if expires is not None:
        if expires >= now:
            _TMA_REPLAY_FALLBACK.move_to_end(key)
            return False
        _TMA_REPLAY_FALLBACK.pop(key, None)

    if len(_TMA_REPLAY_FALLBACK) >= _MAX_TMA_REPLAY_FALLBACK:
        expired = [k for k, exp in _TMA_REPLAY_FALLBACK.items() if exp < now]
        for k in expired:
            _TMA_REPLAY_FALLBACK.pop(k, None)
        while len(_TMA_REPLAY_FALLBACK) >= _MAX_TMA_REPLAY_FALLBACK:
            _TMA_REPLAY_FALLBACK.popitem(last=False)

    _TMA_REPLAY_FALLBACK[key] = now + ttl
    return True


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


def resolve_strict_hmac_secret() -> bytes | None:
    """Возвращает секрет HMAC-SHA256 или `None` (fail-closed, без захардкоженного фолбэка).

    * В prod (`APP_ENV=prod|production`) принимается ТОЛЬКО `ANON_TOKEN_HMAC_SECRET`.
    * В dev при пустом `ANON_TOKEN_HMAC_SECRET` допускается фолбэк на настроенный
      `BOT_INGEST_TOKEN` или (при `ALLOW_BOT_TOKEN_FALLBACK=true`) на `SCRAPER_INGEST_TOKEN`.
    * Если подходящего секрета нет — возвращает `None` (fail-closed).
    """
    explicit = str(_cfg("anon_token_hmac_secret", "ANON_TOKEN_HMAC_SECRET", "")).strip()
    if explicit.lower() not in _INSECURE_HMAC_SECRETS:
        return explicit.encode("utf-8")

    app_env = str(_cfg("app_env", "APP_ENV", "dev")).strip().lower()
    if app_env in {"prod", "production"}:
        return None

    bot_token = str(_cfg("bot_ingest_token", "BOT_INGEST_TOKEN", "")).strip()
    if bot_token.lower() not in INSECURE_INGEST_TOKENS:
        _warn_once(
            "strict_hmac_from_bot_token",
            "ANON_TOKEN_HMAC_SECRET не задан: в dev-режиме для tg_verified/PoW используется BOT_INGEST_TOKEN.",
        )
        return bot_token.encode("utf-8")

    allow_fallback = _parse_bool(
        _cfg("allow_bot_token_fallback", "ALLOW_BOT_TOKEN_FALLBACK", False)
    )
    scraper_token = str(_cfg("scraper_ingest_token", "SCRAPER_INGEST_TOKEN", "")).strip()
    if allow_fallback and scraper_token.lower() not in INSECURE_INGEST_TOKENS:
        _warn_once(
            "strict_hmac_from_scraper_token",
            "ANON_TOKEN_HMAC_SECRET не задан: в dev-режиме для tg_verified/PoW используется SCRAPER_INGEST_TOKEN.",
        )
        return scraper_token.encode("utf-8")

    return None


def _coerce_strict_secret(secret: bytes | str | None) -> bytes | None:
    if secret is None:
        return resolve_strict_hmac_secret()
    if isinstance(secret, bytes):
        cleaned = secret.strip()
        if not cleaned:
            return None
        try:
            if cleaned.decode("utf-8").lower() in _INSECURE_HMAC_SECRETS:
                return None
        except UnicodeDecodeError:
            pass
        return cleaned
    if isinstance(secret, str):
        cleaned_str = secret.strip()
        if cleaned_str.lower() in _INSECURE_HMAC_SECRETS:
            return None
        return cleaned_str.encode("utf-8")
    return None


def _parse_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw or len(raw) > 20 or not (raw.isascii() and raw.isdigit()):
            return None
        parsed = int(raw)
        if parsed <= 0 or str(parsed) != raw:
            return None
        return parsed
    return None


def sign_tg_verified_cookie(
    tg_user_id: int | str,
    *,
    ttl_seconds: int | None = None,
    now: int | None = None,
    secret: bytes | str | None = None,
) -> str | None:
    """Генерирует подписанную cookie `tg_verified` формата `v1.<tg_user_id>.<exp_ts>.<hmac_hex>`.

    Fail-closed: возвращает `None`, если секрет пуст/небезопасен или `tg_user_id` некорректен.
    """
    uid = _parse_positive_int(tg_user_id)
    if uid is None:
        return None
    secret_bytes = _coerce_strict_secret(secret)
    if secret_bytes is None:
        return None
    if ttl_seconds is None:
        raw_ttl = _cfg(
            "tg_verified_cookie_ttl_seconds",
            "TG_VERIFIED_COOKIE_TTL_SECONDS",
            TG_VERIFIED_DEFAULT_TTL_SECONDS,
        )
        try:
            ttl = int(raw_ttl)
        except (TypeError, ValueError):
            ttl = TG_VERIFIED_DEFAULT_TTL_SECONDS
    else:
        ttl = int(ttl_seconds)
    if ttl <= 0:
        return None
    current_ts = int(time.time()) if now is None else int(now)
    exp_ts = current_ts + ttl
    payload = f"tg_verified:{TG_VERIFIED_COOKIE_VERSION}:{uid}:{exp_ts}".encode("utf-8")
    sig = hmac.new(secret_bytes, payload, hashlib.sha256).hexdigest()
    return f"{TG_VERIFIED_COOKIE_VERSION}.{uid}.{exp_ts}.{sig}"


def verify_tg_verified_cookie(
    cookie_value: str | None,
    *,
    now: int | None = None,
    secret: bytes | str | None = None,
) -> int | None:
    """Проверяет подпись (constant-time) и TTL cookie `tg_verified`; возвращает `tg_user_id` или `None`."""
    if not isinstance(cookie_value, str):
        return None
    raw = cookie_value.strip()
    if not raw or len(raw) > 256:
        return None
    parts = raw.split(".")
    if len(parts) != 4:
        return None
    version, uid_str, exp_str, sig_hex = parts
    if version != TG_VERIFIED_COOKIE_VERSION or len(sig_hex) != 64:
        return None
    if not (uid_str.isascii() and uid_str.isdigit() and exp_str.isascii() and exp_str.isdigit()):
        return None
    uid = _parse_positive_int(uid_str)
    exp_ts = _parse_positive_int(exp_str)
    if uid is None or exp_ts is None or str(uid) != uid_str or str(exp_ts) != exp_str:
        return None
    secret_bytes = _coerce_strict_secret(secret)
    if secret_bytes is None:
        return None
    payload = f"tg_verified:{version}:{uid}:{exp_ts}".encode("utf-8")
    expected_sig = hmac.new(secret_bytes, payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, sig_hex):
        return None
    current_ts = int(time.time()) if now is None else int(now)
    if exp_ts <= current_ts:
        return None
    return uid


@dataclass(frozen=True, slots=True)
class RateLimitIdentity:
    """Stateless 0-SQL идентификатор контура rate-limiting и PoW (Трек A.3)."""

    tier: Literal["verified_tg", "anon_web"]
    subject_key: str
    tg_user_id: int | None
    ip: str
    is_verified_tg: bool


def _header_get(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        val = getter(name)
        if val is not None:
            return str(val)
    if isinstance(headers, dict):
        lowered = name.lower()
        for k, v in headers.items():
            if str(k).lower() == lowered and v is not None:
                return str(v)
    return None


def _resolve_request_ip(request: Any, ip_override: str | None) -> str:
    if ip_override is not None:
        return str(ip_override).strip()
    try:
        from .rate_limit import client_ip as _client_ip

        return str(_client_ip(request) or "").strip()
    except Exception:  # noqa: BLE001 — standalone-вызов без app.config (например, bot)
        client = getattr(request, "client", None)
        return str(getattr(client, "host", None) or "").strip()


def resolve_rate_limit_identity(
    request: Any,
    *,
    ip: str | None = None,
    now: int | None = None,
) -> RateLimitIdentity:
    """Stateless 0-SQL определение контура (`verified_tg` vs `anon_web`).

    `verified_tg` выдаётся СТРОГО в двух случаях:
    1) валидный `X-Bot-Token` + положительный числовой `X-TG-User-Id`;
    2) валидная, непросроченная HMAC-подписанная cookie `tg_verified`.
    Любые неподписанные заголовки и битые cookie всегда падают в `anon_web`.
    """
    resolved_ip = _resolve_request_ip(request, ip)
    headers = getattr(request, "headers", None)
    cookies = getattr(request, "cookies", None) or {}

    x_bot_token = _header_get(headers, "x-bot-token")
    x_tg_raw = _header_get(headers, "x-tg-user-id")
    bot_tg_uid = _parse_positive_int(x_tg_raw)
    if bot_tg_uid is not None and is_valid_bot_token(x_bot_token):
        return RateLimitIdentity(
            tier="verified_tg",
            subject_key=f"tg:{bot_tg_uid}",
            tg_user_id=bot_tg_uid,
            ip=resolved_ip,
            is_verified_tg=True,
        )

    verified_cookie = cookies.get(TG_VERIFIED_COOKIE) if hasattr(cookies, "get") else None
    cookie_tg_uid = verify_tg_verified_cookie(verified_cookie, now=now)
    if cookie_tg_uid is not None:
        return RateLimitIdentity(
            tier="verified_tg",
            subject_key=f"tg:{cookie_tg_uid}",
            tg_user_id=cookie_tg_uid,
            ip=resolved_ip,
            is_verified_tg=True,
        )

    raw_anon = cookies.get("anon_token") if hasattr(cookies, "get") else None
    raw_anon_str = str(raw_anon or "").strip()
    if raw_anon_str:
        subject_key = f"tok:{hashlib.sha256(raw_anon_str.encode('utf-8')).hexdigest()[:16]}"
    elif resolved_ip:
        subject_key = f"ip:{resolved_ip}"
    else:
        subject_key = "anon"
    return RateLimitIdentity(
        tier="anon_web",
        subject_key=subject_key,
        tg_user_id=None,
        ip=resolved_ip,
        is_verified_tg=False,
    )


__all__ = [
    "INSECURE_INGEST_TOKENS",
    "RateLimitIdentity",
    "TG_VERIFIED_COOKIE",
    "TG_VERIFIED_COOKIE_VERSION",
    "TG_VERIFIED_DEFAULT_TTL_SECONDS",
    "consume_tma_init_data_replay",
    "hash_token",
    "is_valid_bot_token",
    "legacy_tg_anon_token",
    "legacy_tg_owner_key",
    "resolve_bot_ingest_token",
    "resolve_hmac_secret",
    "resolve_rate_limit_identity",
    "resolve_strict_hmac_secret",
    "sign_tg_verified_cookie",
    "tg_anon_token",
    "tg_owner_key",
    "verify_tg_verified_cookie",
]
