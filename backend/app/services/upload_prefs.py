"""«Больше не спрашивать»: сохранённые предпочтения загрузки (web + бот).

`owner_key` не содержит ПДн: `web:<sha256 anon-cookie>` или
`tg:<hmac-sha256 tg_user_id>` (W1-05 / P1-26). Для существующих записей
выполняется одноразовая прозрачная миграция со старого несолёного ключа.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .tg_identity import legacy_tg_owner_key, tg_owner_key


def owner_key_web(token_hash: str | None) -> str | None:
    """Ключ владельца для сайта (sha256 cookie уже приходит из `current_user`)."""
    value = str(token_hash or "").strip()
    return f"web:{value[:64]}" if value else None


def owner_key_tg(tg_user_id: str | int | None) -> str | None:
    """HMAC-солёный ключ владельца для Telegram-бота без хранения самого id."""
    return tg_owner_key(tg_user_id)


async def _migrate_legacy_prefs(
    db: AsyncSession, old_key: str | None, new_key: str | None
) -> None:
    if not old_key or not new_key or old_key == new_key:
        return
    await db.execute(
        text(
            "INSERT INTO upload_prefs (owner_key, institute_id, group_id, subject_id, skip_prompts, updated_at) "
            "SELECT :new, institute_id, group_id, subject_id, skip_prompts, updated_at "
            "FROM upload_prefs WHERE owner_key = :old "
            "ON CONFLICT (owner_key) DO NOTHING"
        ),
        {"new": new_key, "old": old_key},
    )
    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key = :old"), {"old": old_key})
    await db.commit()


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


async def get_prefs_tg(db: AsyncSession, tg_user_id: str | int | None) -> dict | None:
    """Предпочтения TG-пользователя с одноразовой миграцией legacy → HMAC."""
    new_key = tg_owner_key(tg_user_id)
    if not new_key:
        return None
    existing = await get_prefs(db, new_key)
    if existing is not None:
        return existing
    old_key = legacy_tg_owner_key(tg_user_id)
    if old_key and old_key != new_key:
        legacy = await get_prefs(db, old_key)
        if legacy is not None:
            await _migrate_legacy_prefs(db, old_key, new_key)
            return await get_prefs(db, new_key)
    return None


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


async def save_prefs_tg(
    db: AsyncSession,
    tg_user_id: str | int | None,
    *,
    institute_id: int | None = None,
    group_id: int | None = None,
    subject_id: int | None = None,
    skip_prompts: bool = True,
) -> dict | None:
    """Сохраняет предпочтения под HMAC-ключом и удаляет возможную legacy-запись."""
    new_key = tg_owner_key(tg_user_id)
    if not new_key:
        return None
    saved = await save_prefs(
        db,
        new_key,
        institute_id=institute_id,
        group_id=group_id,
        subject_id=subject_id,
        skip_prompts=skip_prompts,
    )
    old_key = legacy_tg_owner_key(tg_user_id)
    if old_key and old_key != new_key:
        await delete_prefs(db, old_key)
    return saved


async def delete_prefs(db: AsyncSession, owner_key: str | None) -> None:
    """Сброс режима «больше не спрашивать»."""
    if not owner_key:
        return
    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key = :k"), {"k": owner_key})
    await db.commit()


async def delete_prefs_tg(db: AsyncSession, tg_user_id: str | int | None) -> None:
    """Сбрасывает предпочтения TG-пользователя (и новый HMAC, и возможный legacy)."""
    new_key = tg_owner_key(tg_user_id)
    old_key = legacy_tg_owner_key(tg_user_id)
    if new_key:
        await delete_prefs(db, new_key)
    if old_key and old_key != new_key:
        await delete_prefs(db, old_key)


__all__ = [
    "delete_prefs",
    "delete_prefs_tg",
    "get_prefs",
    "get_prefs_tg",
    "owner_key_tg",
    "owner_key_web",
    "save_prefs",
    "save_prefs_tg",
]
