"""Анонимная cookie-идентификация и прозрачная миграция TG HMAC-токенов (W1-05 / P1-26)."""
from __future__ import annotations

import logging
import secrets

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_db
from .models import AnonymousUser
from .services.rate_limit import is_trusted_proxy
from .services.tg_identity import (
    hash_token,
    is_valid_bot_token,
    legacy_tg_anon_token,
    tg_anon_token,
)

logger = logging.getLogger(__name__)
COOKIE = "anon_token"


def _hash(token: str) -> str:
    return hash_token(token)


def _header_value(headers: object, name: str) -> str:
    if isinstance(headers, dict):
        lowered = name.lower()
        for key, value in headers.items():
            if str(key).lower() == lowered and value is not None:
                return str(value)
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        val = getter(name)
        return str(val) if val is not None else ""
    return ""


def is_https_request(request: object | None) -> bool:
    """Определяет HTTPS по `cookie_secure`, `public_web_url`, `url.scheme` или `X-Forwarded-Proto`."""
    if bool(settings.cookie_secure) or str(settings.public_web_url or "").startswith("https://"):
        return True
    if request is None:
        return False
    url = getattr(request, "url", None)
    if str(getattr(url, "scheme", "") or "").lower() == "https":
        return True
    client = getattr(request, "client", None)
    peer = getattr(client, "host", None) if client is not None else None
    if not is_trusted_proxy(peer):
        return False
    headers = getattr(request, "headers", None)
    if headers is None:
        return False
    xf_proto = _header_value(headers, "x-forwarded-proto").split(",")[0].strip().lower()
    return xf_proto == "https"


async def _migrate_legacy_tg_identity(
    db: AsyncSession, legacy_hash: str, new_hash: str
) -> bool:
    """Одноразовый перенос `anon_profiles`/`anon_favorites` со старого sha256 на HMAC."""
    if not legacy_hash or legacy_hash == new_hash:
        return False
    has_old = (
        await db.execute(
            text(
                "SELECT 1 FROM anon_profiles WHERE user_token_hash = :old "
                "UNION ALL "
                "SELECT 1 FROM anon_favorites WHERE user_token_hash = :old "
                "LIMIT 1"
            ),
            {"old": legacy_hash},
        )
    ).first()
    if has_old is None:
        return False

    await db.execute(
        text(
            "INSERT INTO anon_profiles (user_token_hash, institute_id, group_id, course, updated_at) "
            "SELECT :new, institute_id, group_id, course, updated_at "
            "FROM anon_profiles WHERE user_token_hash = :old "
            "ON CONFLICT (user_token_hash) DO NOTHING"
        ),
        {"new": new_hash, "old": legacy_hash},
    )
    await db.execute(
        text("DELETE FROM anon_profiles WHERE user_token_hash = :old"),
        {"old": legacy_hash},
    )
    await db.execute(
        text(
            "INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id, created_at) "
            "SELECT :new, entity_type, entity_id, created_at "
            "FROM anon_favorites WHERE user_token_hash = :old "
            "ON CONFLICT (user_token_hash, entity_type, entity_id) DO NOTHING"
        ),
        {"new": new_hash, "old": legacy_hash},
    )
    await db.execute(
        text("DELETE FROM anon_favorites WHERE user_token_hash = :old"),
        {"old": legacy_hash},
    )
    await db.commit()
    logger.info("TG identity migrated from legacy sha256 to HMAC key")
    return True


async def get_or_issue_user(
    request: Request, response: Response, db: AsyncSession
) -> AnonymousUser:
    raw = request.cookies.get(COOKIE)
    if not raw:
        raw = secrets.token_urlsafe(32)
        response.set_cookie(
            COOKIE,
            raw,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            max_age=60 * 60 * 24 * 365,
        )
    h = _hash(raw)
    user = await db.get(AnonymousUser, h)
    if not user:
        await db.execute(
            pg_insert(AnonymousUser)
            .values(token_hash=h, reputation=0, is_banned=False)
            .on_conflict_do_nothing(index_elements=["token_hash"])
        )
        await db.commit()
        user = await db.get(AnonymousUser, h)
        if user is None:
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "user creation failed")

    if user.is_banned:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "banned")

    # Бесшовная миграция legacy sha256 → HMAC строго при валидном X-Bot-Token + X-TG-User-Id.
    # Без валидного X-Bot-Token заголовок X-TG-User-Id полностью игнорируется (P1-26).
    x_tg_user_id = (request.headers.get("x-tg-user-id") or "").strip()
    x_bot_token = request.headers.get("x-bot-token")
    if (
        x_tg_user_id
        and x_tg_user_id.isascii()
        and x_tg_user_id.isdigit()
        and 1 <= int(x_tg_user_id) <= 9_223_372_036_854_775_807
        and is_valid_bot_token(x_bot_token)
    ):
        expected_new_h = _hash(tg_anon_token(x_tg_user_id))
        if secrets.compare_digest(h, expected_new_h):
            legacy_h = _hash(legacy_tg_anon_token(x_tg_user_id))
            migrated = await _migrate_legacy_tg_identity(db, legacy_h, expected_new_h)
            if migrated:
                refreshed = await db.get(AnonymousUser, h)
                if refreshed is not None:
                    user = refreshed
    return user


async def current_user(
    request: Request, response: Response, db: AsyncSession = Depends(get_db)
) -> AnonymousUser:
    return await get_or_issue_user(request, response, db)
