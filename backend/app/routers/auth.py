"""Маршруты аутентификации: профиль `/me` и пилот Telegram Mini App `/auth/telegram-webapp`."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import COOKIE, _hash, _migrate_legacy_tg_identity, current_user, is_https_request
from ..config import settings
from ..db import get_db
from ..models import AnonymousUser
from ..repositories import auth_repo
from ..schemas_api import MeOut, PowChallengeOut
from ..services.pow_service import issue_pow_challenge
from ..services.rate_limit import (
    auth_tma_rate_limiter,
    client_ip,
    pow_challenge_rate_limiter,
)
from ..services.text_safety import NulSafeModel
from ..services.tg_identity import (
    TG_VERIFIED_COOKIE,
    consume_tma_init_data_replay,
    legacy_tg_anon_token,
    resolve_rate_limit_identity,
    sign_tg_verified_cookie,
    tg_anon_token,
)
from ..services.tma_auth import (
    TmaAuthError,
    resolve_webapp_secret_bytes,
    verify_telegram_init_data,
)

router = APIRouter(prefix="/me", tags=["auth"])
tma_router = APIRouter(prefix="/auth", tags=["auth"])


class TmaAuthIn(NulSafeModel):
    init_data: str = Field(min_length=1, max_length=16_384)


class TmaAuthOut(BaseModel):
    ok: bool = True
    synced: bool = True


@router.get("", response_model=MeOut)
async def me(user: AnonymousUser = Depends(current_user)):
    return MeOut(reputation=user.reputation)


@tma_router.post("/telegram-webapp", response_model=TmaAuthOut)
async def auth_telegram_webapp(
    body: TmaAuthIn,
    response: Response,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Проверяет `initData` TMA и синхронизирует общий `anon_token` с Telegram-ботом (W4-05)."""
    if request is not None:
        ip = client_ip(request)
        decision = await auth_tma_rate_limiter.check(ip=ip or None)
        if not decision.allowed:
            raise HTTPException(
                status_code=429,
                detail="Слишком много попыток входа через Telegram. Повторите позже.",
                headers={"Retry-After": str(max(1, decision.retry_after))},
            )

    if not getattr(settings, "enable_tma", True):
        raise HTTPException(status_code=503, detail="Telegram Mini App временно отключён")

    secret_bytes = resolve_webapp_secret_bytes()
    if secret_bytes is None:
        raise HTTPException(status_code=503, detail="Проверка Telegram Mini App не настроена")

    max_age_sec = int(getattr(settings, "tg_webapp_max_age_seconds", 86_400) or 86_400)
    try:
        tma_user = verify_telegram_init_data(
            body.init_data,
            secret_bytes,
            max_age_seconds=max_age_sec,
        )
    except TmaAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    first_use = await consume_tma_init_data_replay(body.init_data, ttl_seconds=max_age_sec)
    if not first_use:
        raise HTTPException(status_code=401, detail="Данные авторизации Telegram уже использованы")

    token = tg_anon_token(tma_user.user_id)
    token_hash = _hash(token)

    await auth_repo.upsert_anon_user_if_missing(db, token_hash)
    user = await auth_repo.get_anon_user(db, token_hash)
    if user is not None and user.is_banned:
        raise HTTPException(status_code=403, detail="banned")

    legacy_hash = _hash(legacy_tg_anon_token(tma_user.user_id))
    await _migrate_legacy_tg_identity(db, legacy_hash, token_hash)

    is_https = is_https_request(request)
    samesite_mode = "none" if is_https else "lax"
    response.set_cookie(
        key=COOKIE,
        value=token,
        httponly=True,
        secure=is_https,
        samesite=samesite_mode,
        max_age=365 * 24 * 3600,
        path="/",
    )
    verified_ttl = int(
        getattr(settings, "tg_verified_cookie_ttl_seconds", 30 * 24 * 3600) or 30 * 24 * 3600
    )
    verified_cookie = sign_tg_verified_cookie(tma_user.user_id, ttl_seconds=verified_ttl)
    if verified_cookie:
        response.set_cookie(
            key=TG_VERIFIED_COOKIE,
            value=verified_cookie,
            httponly=True,
            secure=is_https,
            samesite=samesite_mode,
            max_age=verified_ttl,
            path="/",
        )
    return TmaAuthOut(ok=True, synced=True)


@tma_router.get("/pow-challenge", response_model=PowChallengeOut)
async def get_pow_challenge(request: Request, response: Response):
    """Выдаёт HMAC-подписанную SHA-256 PoW-задачу для `anon_web` (0 SQL, `verified_tg` → `required=False`)."""
    identity = resolve_rate_limit_identity(request)
    decision = await pow_challenge_rate_limiter.check(
        ip=identity.ip or None,
        subject_key=identity.subject_key if identity.is_verified_tg else None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много запросов проверки браузера. Подождите минуту и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )
    response.headers["Cache-Control"] = "no-store"
    return PowChallengeOut(**issue_pow_challenge(request))
