"""Зависимости FastAPI: проверка служебных токенов."""
import secrets

from fastapi import Header, HTTPException, status

from .config import settings


#: Значение из `.env.example`/дефолта — считается «не настроенным» (C-1).
_INSECURE_INGEST_TOKENS = frozenset({"", "dev-ingest-token", "change-me", "changeme"})


async def require_ingest_token(
    x_ingest_token: str | None = Header(default=None, alias="X-Ingest-Token"),
) -> None:
    """Внутренний эндпоинт приёма файлов от сервиса scraper — **fail-closed**.

    Аудит Фазы 10 (C-1): раньше пустой `SCRAPER_INGEST_TOKEN` означал «проверка
    выключена», и `/internal/ingest/material` мог писать в библиотеку кто угодно
    из docker-сети. Теперь:
    * токен не задан или равен дефолтному `dev-ingest-token` → **503** (сервис
      закрыт, пока владелец не задаст реальный токен);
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


async def require_admin(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    """Админские ручки — **fail-closed**.

    Если `ADMIN_API_TOKEN` не задан в окружении, доступ ЗАКРЫТ (403): раньше пустой
    токен означал «проверка выключена», и `GET /scraper/moderation` без авторизации
    отдавал ссылки на личные репозитории студентов (аудит 11.12.2026, P0-4).
    Для локальной отладки задайте `ADMIN_API_TOKEN` в `.env`.
    """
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
    """Внутренний UGC-эндпоинт Telegram-бота — **fail-closed**.

    Источник токена: `BOT_INGEST_TOKEN`, а если он не задан — уже существующий
    `SCRAPER_INGEST_TOKEN` (`bot` и `scraper` работают в разных контейнерах/образах
    одной внутренней docker-сети; для разделения доменов доверия рекомендуется
    задавать отдельный `BOT_INGEST_TOKEN`).
    * ни один токен не настроен или он равен дефолтному `dev-ingest-token` →
      503 (эндпоинт закрыт);
    * токен задан, но не совпал → 403.
    """
    expected = (settings.bot_ingest_token or settings.scraper_ingest_token or "").strip()
    if expected.lower() in _INSECURE_INGEST_TOKENS:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "bot upload is disabled: BOT_INGEST_TOKEN/SCRAPER_INGEST_TOKEN is not configured",
        )
    if not x_bot_token or not secrets.compare_digest(x_bot_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid bot token")


def is_admin_token(value: str | None) -> bool:
    """Совпадает ли переданный `X-Admin-Token` с настроенным (без исключений).

    Нужно роутерам, где админ — лишь один из вариантов (UGC: админ публикует
    сразу, обычный студент уходит в карантин).
    """
    expected = (settings.admin_api_token or "").strip()
    return bool(expected) and bool(value) and secrets.compare_digest(value, expected)

