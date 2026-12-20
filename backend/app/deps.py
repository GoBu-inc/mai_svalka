"""Зависимости FastAPI: проверка служебных токенов (fail-closed)."""
import secrets

from fastapi import Header, HTTPException, status

from .config import settings
from .services.tg_identity import INSECURE_INGEST_TOKENS, resolve_bot_ingest_token


#: Значение из `.env.example`/дефолта — считается «не настроенным» (C-1).
_INSECURE_INGEST_TOKENS = INSECURE_INGEST_TOKENS


async def require_ingest_token(
    x_ingest_token: str | None = Header(default=None, alias="X-Ingest-Token"),
) -> None:
    """Внутренний эндпоинт приёма файлов от сервиса scraper — **fail-closed**.

    * токен не задан или равен дефолтному `dev-ingest-token` → **503**;
    * токен задан, но не совпал → **403**;
    * токен задан и совпал → доступ.
    """
    expected = (settings.scraper_ingest_token or "").strip()
    if expected.lower() in _INSECURE_INGEST_TOKENS:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "ingest is disabled: SCRAPER_INGEST_TOKEN is not configured",
        )
    if not x_ingest_token or not secrets.compare_digest(x_ingest_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid ingest token")


async def require_admin(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """Админские ручки — **fail-closed**."""
    expected = settings.admin_api_token
    if not expected:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "admin token is not configured (set ADMIN_API_TOKEN)",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin token required")


async def require_bot_token(
    x_bot_token: str | None = Header(default=None, alias="X-Bot-Token"),
) -> None:
    """Внутренний UGC-эндпоинт Telegram-бота — **fail-closed** (W1-05 / P1-26).

    * при `ALLOW_BOT_TOKEN_FALLBACK=false` (дефолт и строго в prod): пустой/
      дефолтный `BOT_INGEST_TOKEN` или совпадение с `SCRAPER_INGEST_TOKEN` → **503**;
    * передача неверного токена (в т.ч. `SCRAPER_INGEST_TOKEN` при разделении) → **403**;
    * при `ALLOW_BOT_TOKEN_FALLBACK=true` (явно только в dev): временный фолбэк с WARNING.
    """
    expected, _is_fb, error_reason = resolve_bot_ingest_token()
    if not expected:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"bot upload is disabled: {error_reason}",
        )
    if not x_bot_token or not secrets.compare_digest(x_bot_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid bot token")


def is_admin_token(value: str | None) -> bool:
    """Совпадает ли переданный `X-Admin-Token` с настроенным (без исключений)."""
    expected = (settings.admin_api_token or "").strip()
    return bool(expected) and bool(value) and secrets.compare_digest(value, expected)
