"""Репозиторий аутентификации и анонимных пользователей."""
from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AnonymousUser


async def upsert_anon_user_if_missing(db: AsyncSession, token_hash: str) -> None:
    """Создаёт `anonymous_users` при первом визите через TMA (идемпотентно)."""
    await db.execute(
        pg_insert(AnonymousUser)
        .values(token_hash=token_hash, reputation=0, is_banned=False)
        .on_conflict_do_nothing(index_elements=["token_hash"])
    )
    await db.commit()


async def get_anon_user(db: AsyncSession, token_hash: str) -> AnonymousUser | None:
    return await db.get(AnonymousUser, token_hash)
