"""Атомарное голосование за материалы с rate-limit (W1-05 / P2-11)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import COOKIE as ANON_COOKIE, get_or_issue_user
from ..db import get_db
from ..repositories import votes_repo
from ..schemas import PositiveInt32, VoteIn, VoteOut
from ..services.pow_service import require_pow_for_anon
from ..services.rate_limit import vote_rate_limiter
from ..services.tg_identity import resolve_rate_limit_identity

router = APIRouter(prefix="/materials", tags=["votes"])


@router.post(
    "/{mid}/vote",
    response_model=VoteOut,
    dependencies=[Depends(require_pow_for_anon)],
)
async def vote(
    body: VoteIn,
    request: Request,
    response: Response,
    mid: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    # Rate-limit ДО создания AnonymousUser и записи в БД: сброс cookie не позволяет
    # накручивать голоса сверх per-IP/day лимита.
    identity = resolve_rate_limit_identity(request)
    rate_token = (
        identity.subject_key if identity.is_verified_tg else request.cookies.get(ANON_COOKIE)
    )
    decision = await vote_rate_limiter.check(
        token=rate_token,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много оценок подряд. Подождите немного и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    user = await get_or_issue_user(request, response, db)
    new_score = await votes_repo.apply_vote_tx(
        db, material_id=mid, token_hash=user.token_hash, value=body.value
    )
    if new_score is None:
        raise HTTPException(404)
    return {"material_id": int(mid), "score": int(new_score), "user_vote": int(body.value)}
