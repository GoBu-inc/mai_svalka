"""Репозиторий атомарного голосования за материалы (`POST /materials/{mid}/vote`)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Vote


async def apply_vote_tx(
    db: AsyncSession, *, material_id: int, token_hash: str, value: int
) -> int | None:
    """Атомарно обновляет голос и возвращает новый `score` либо `None` (404)."""
    # Блокировка строки материала в транзакции сериализует конкурентный пересчёт score.
    row = (
        await db.execute(
            text("SELECT id, moderation_status FROM materials WHERE id = :mid FOR UPDATE"),
            {"mid": material_id},
        )
    ).mappings().first()
    if row is None or (row["moderation_status"] or "approved") != "approved":
        await db.rollback()
        return None

    if value == 0:
        await db.execute(
            text("DELETE FROM votes WHERE token_hash = :h AND material_id = :mid"),
            {"h": token_hash, "mid": material_id},
        )
    else:
        await db.execute(
            pg_insert(Vote)
            .values(token_hash=token_hash, material_id=material_id, value=value)
            .on_conflict_do_update(
                index_elements=["token_hash", "material_id"],
                set_={"value": value},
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
            {"mid": material_id},
        )
    ).scalar_one()
    await db.commit()
    return int(new_score)
