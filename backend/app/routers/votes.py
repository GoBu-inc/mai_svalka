"""Атомарное голосование за материалы с rate-limit (W1-05 / P2-11)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import COOKIE as ANON_COOKIE, get_or_issue_user
from ..db import get_db
from ..models import Vote
from ..schemas import VoteIn, VoteOut
from ..services.rate_limit import client_ip, vote_rate_limiter

router = APIRouter(prefix="/materials", tags=["votes"])


@router.post("/{mid}/vote", response_model=VoteOut)
async def vote(
    mid: int,
    body: VoteIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    # Rate-limit ДО создания AnonymousUser и записи в БД: сброс cookie не позволяет
    # накручивать голоса сверх per-IP/day лимита.
    decision = await vote_rate_limiter.check(
        token=request.cookies.get(ANON_COOKIE),
        ip=client_ip(request),
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много оценок подряд. Подождите немного и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    user = await get_or_issue_user(request, response, db)

    # Блокировка строки материала в транзакции сериализует конкурентный пересчёт score.
    row = (
        await db.execute(
            text("SELECT id, moderation_status FROM materials WHERE id = :mid FOR UPDATE"),
            {"mid": mid},
        )
    ).mappings().first()
    if row is None or (row["moderation_status"] or "approved") != "approved":
        await db.rollback()
        raise HTTPException(404)

    if body.value == 0:
        await db.execute(
            text("DELETE FROM votes WHERE token_hash = :h AND material_id = :mid"),
            {"h": user.token_hash, "mid": mid},
        )
    else:
        await db.execute(
            pg_insert(Vote)
            .values(token_hash=user.token_hash, material_id=mid, value=body.value)
            .on_conflict_do_update(
                index_elements=["token_hash", "material_id"],
                set_={"value": body.value},
            )
        )

    # Обновляем score прямым SQL (без изменения `updated_at`, чтобы не сбрасывать кэш /search/ai v6).
    new_score = (
        await db.execute(
            text(
                "UPDATE materials "
                "SET score = (SELECT COALESCE(SUM(value), 0) FROM votes WHERE material_id = :mid) "
                "WHERE id = :mid "
                "RETURNING score"
            ),
            {"mid": mid},
        )
    ).scalar_one()
    await db.commit()
    return {"material_id": int(mid), "score": int(new_score), "user_vote": int(body.value)}
