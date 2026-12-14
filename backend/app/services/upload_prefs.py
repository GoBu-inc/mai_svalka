"""«Больше не спрашивать»: сохранённые предпочтения загрузки (web + бот).

`owner_key` не содержит ПДн: `web:<sha256 anon-cookie>` или
`tg:<sha256 tg_user_id>`. Хранится институт/группа/предмет по умолчанию и
флаг `skip_prompts`; данные нужны только для автоподстановки при следующей
загрузке.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def owner_key_web(token_hash: str | None) -> str | None:
    """Ключ владельца для сайта (sha256 cookie уже приходит из `current_user`)."""
    value = str(token_hash or "").strip()
    return f"web:{value[:64]}" if value else None


def owner_key_tg(tg_user_id: str | int | None) -> str | None:
    """Ключ владельца для Telegram-бота без хранения самого id."""
    import hashlib

    raw = str(tg_user_id or "").strip()
    if not raw:
        return None
    return "tg:" + hashlib.sha256(f"telegram-bot:{raw}".encode()).hexdigest()[:32]


async def get_prefs(db: AsyncSession, owner_key: str | None) -> dict | None:
    """Текущие предпочтения или `None` (пустой ключ/нет записи)."""
    if not owner_key:
        return None
    row = (
        await db.execute(
            text(
                "SELECT owner_key, institute_id, group_id, subject_id, skip_prompts "
                "FROM upload_prefs WHERE owner_key = :k"
            ),
            {"k": owner_key},
        )
    ).mappings().first()
    return dict(row) if row else None


async def save_prefs(
    db: AsyncSession,
    owner_key: str | None,
    *,
    institute_id: int | None = None,
    group_id: int | None = None,
    subject_id: int | None = None,
    skip_prompts: bool = True,
) -> dict | None:
    """Upsert предпочтений. Возвращает сохранённую запись (или `None`)."""
    if not owner_key:
        return None
    await db.execute(
        text(
            "INSERT INTO upload_prefs "
            "(owner_key, institute_id, group_id, subject_id, skip_prompts, updated_at) "
            "VALUES (:k, :i, :g, :s, :skip, now()) "
            "ON CONFLICT (owner_key) DO UPDATE SET "
            "institute_id = EXCLUDED.institute_id, "
            "group_id = EXCLUDED.group_id, "
            "subject_id = EXCLUDED.subject_id, "
            "skip_prompts = EXCLUDED.skip_prompts, "
            "updated_at = now()"
        ),
        {
            "k": owner_key,
            "i": institute_id,
            "g": group_id,
            "s": subject_id,
            "skip": bool(skip_prompts),
        },
    )
    await db.commit()
    return await get_prefs(db, owner_key)


async def delete_prefs(db: AsyncSession, owner_key: str | None) -> None:
    """Сброс режима «больше не спрашивать»."""
    if not owner_key:
        return
    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key = :k"), {"k": owner_key})
    await db.commit()


__all__ = [
    "delete_prefs",
    "get_prefs",
    "owner_key_tg",
    "owner_key_web",
    "save_prefs",
]
