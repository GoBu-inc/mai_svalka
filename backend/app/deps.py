"""Зависимости FastAPI: проверка служебных токенов (fail-closed) и заголовков."""
import hmac

from fastapi import Header, HTTPException, status

from .config import settings
from .services.tg_identity import INSECURE_INGEST_TOKENS, resolve_bot_ingest_token

#: Значение из `.env.example`/дефолта — считается «не настроенным» (C-1).
_INSECURE_INGEST_TOKENS = INSECURE_INGEST_TOKENS
_MAX_PG_INT64 = 9_223_372_036_854_775_807


async def require_ingest_token(
    x_ingest_token: str | None = Header(default=None, alias="X-Ingest-Token"),
) -> None:
    """Внутренний эндпоинт приёма файлов от сервиса scraper — **fail-closed**."""
    expected = (settings.scraper_ingest_token or "").strip()
    if expected.lower() in _INSECURE_INGEST_TOKENS:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "ingest is disabled: SCRAPER_INGEST_TOKEN is not configured",
        )
    if not x_ingest_token or not hmac.compare_digest(x_ingest_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid ingest token")


async def require_admin(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """Админские ручки — **fail-closed**."""
    expected = (settings.admin_api_token or "").strip()
    if not expected:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "admin token is not configured (set ADMIN_API_TOKEN)",
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin token required")


async def require_bot_token(
    x_bot_token: str | None = Header(default=None, alias="X-Bot-Token"),
) -> None:
    """Внутренний UGC-эндпоинт Telegram-бота — **fail-closed** (W1-05 / P1-26)."""
    expected, _is_fb, error_reason = resolve_bot_ingest_token()
    if not expected:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"bot upload is disabled: {error_reason}",
        )
    if not x_bot_token or not hmac.compare_digest(x_bot_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid bot token")


async def require_tg_user_id(
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
) -> int:
    """Строгая валидация заголовка `X-TG-User-Id` (`1 <= uid <= int64_max`, иначе 422)."""
    raw = str(x_tg_user_id or "").strip()
    if not raw or len(raw) > 20 or not (raw.isascii() and raw.isdigit()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="invalid_tg_user_id",
        )
    uid = int(raw)
    if uid < 1 or uid > _MAX_PG_INT64 or str(uid) != raw:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="invalid_tg_user_id",
        )
    return uid


def is_admin_token(value: str | None) -> bool:
    """Совпадает ли переданный `X-Admin-Token` с настроенным (без исключений)."""
    expected = (settings.admin_api_token or "").strip()
    candidate = str(value or "").strip()
    return bool(expected) and bool(candidate) and hmac.compare_digest(candidate, expected)
