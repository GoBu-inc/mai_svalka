"""«Больше не спрашивать»: сохранённые предпочтения загрузки (web + бот).

Единый канонический `owner_key` для web/TMA и Telegram-бота:
`web:<sha256(tg_anon_token(tg_user_id))>` (`TGB-CODE-013`).
При чтении/записи TG-предпочтений выполняется автоматическая миграция и слияние
устаревших записей (`tg:<hmac>` и `legacy_tg_owner_key`) в канонический ключ.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .tg_identity import hash_token, legacy_tg_owner_key, tg_anon_token, tg_owner_key

_PREF_FIELDS: tuple[str, ...] = ("institute_id", "group_id", "subject_id", "skip_prompts")


def owner_key_web(token_hash: str | None) -> str | None:
    """Ключ владельца для сайта (sha256 cookie уже приходит из `current_user`)."""
    value = str(token_hash or "").strip()
    return f"web:{value[:64]}" if value else None


def owner_key_tg(tg_user_id: str | int | None) -> str | None:
    """HMAC-солёный ключ для rate-limit идентификаторов Telegram-бота."""
    return tg_owner_key(tg_user_id)


def canonical_tg_owner_key(tg_user_id: str | int | None) -> str | None:
    """Единый канонический `owner_key` (`web:<sha256>`) для web/TMA и TG-бота."""
    raw = str(tg_user_id if tg_user_id is not None else "").strip()
    if not raw:
        return None
    return owner_key_web(hash_token(tg_anon_token(raw)))


async def _merge_and_migrate_tg_prefs(
    db: AsyncSession, tg_user_id: str | int | None
) -> str | None:
    canon_key = canonical_tg_owner_key(tg_user_id)
    if not canon_key:
        return None
    candidate_old = [
        key
        for key in (tg_owner_key(tg_user_id), legacy_tg_owner_key(tg_user_id))
        if key and key != canon_key
    ]
    if not candidate_old:
        return canon_key

    rows = (
        await db.execute(
            text(
                "SELECT owner_key, institute_id, group_id, subject_id, skip_prompts "
                "FROM upload_prefs WHERE owner_key = ANY(:keys)"
            ),
            {"keys": [canon_key, *candidate_old]},
        )
    ).mappings().all()
    by_key = {str(r["owner_key"]): dict(r) for r in rows}
    old_present = [k for k in candidate_old if k in by_key]
    if not old_present:
        return canon_key

    ordered_keys = [k for k in (canon_key, *candidate_old) if k in by_key]
    merged_inst = next(
        (by_key[k]["institute_id"] for k in ordered_keys if by_key[k]["institute_id"] is not None),
        None,
    )
    merged_grp = next(
        (by_key[k]["group_id"] for k in ordered_keys if by_key[k]["group_id"] is not None),
        None,
    )
    merged_subj = next(
        (by_key[k]["subject_id"] for k in ordered_keys if by_key[k]["subject_id"] is not None),
        None,
    )
    if canon_key in by_key:
        merged_skip = bool(by_key[canon_key]["skip_prompts"])
    else:
        merged_skip = any(bool(by_key[k]["skip_prompts"]) for k in ordered_keys)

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
            "k": canon_key,
            "i": merged_inst,
            "g": merged_grp,
            "s": merged_subj,
            "skip": merged_skip,
        },
    )
    await db.execute(
        text("DELETE FROM upload_prefs WHERE owner_key = ANY(:old_keys)"),
        {"old_keys": old_present},
    )
    await db.commit()
    return canon_key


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
    """Предпочтения TG-пользователя в каноническом `web:<sha256>` с авто-миграцией."""
    canon_key = await _merge_and_migrate_tg_prefs(db, tg_user_id)
    if not canon_key:
        return None
    return await get_prefs(db, canon_key)


async def save_prefs(
    db: AsyncSession,
    owner_key: str | None,
    *,
    institute_id: int | None = None,
    group_id: int | None = None,
    subject_id: int | None = None,
    skip_prompts: bool = True,
    fields_set: set[str] | frozenset[str] | None = None,
) -> dict | None:
    """Upsert предпочтений (с partial merge при заданном `fields_set`)."""
    if not owner_key:
        return None

    active_fields = (
        set(_PREF_FIELDS)
        if fields_set is None
        else {name for name in fields_set if name in _PREF_FIELDS}
    )
    if not active_fields and fields_set is not None:
        existing = await get_prefs(db, owner_key)
        if existing is not None:
            return existing

    insert_inst = institute_id if "institute_id" in active_fields else None
    insert_grp = group_id if "group_id" in active_fields else None
    insert_subj = subject_id if "subject_id" in active_fields else None
    insert_skip = bool(skip_prompts) if "skip_prompts" in active_fields else True

    set_clauses = [f"{col} = EXCLUDED.{col}" for col in _PREF_FIELDS if col in active_fields]
    set_clauses.append("updated_at = now()")
    update_sql = ", ".join(set_clauses)

    await db.execute(
        text(
            "INSERT INTO upload_prefs "
            "(owner_key, institute_id, group_id, subject_id, skip_prompts, updated_at) "
            "VALUES (:k, :i, :g, :s, :skip, now()) "
            f"ON CONFLICT (owner_key) DO UPDATE SET {update_sql}"
        ),
        {
            "k": owner_key,
            "i": insert_inst,
            "g": insert_grp,
            "s": insert_subj,
            "skip": insert_skip,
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
    fields_set: set[str] | frozenset[str] | None = None,
) -> dict | None:
    """Сохраняет предпочтения под каноническим ключом `web:<sha256>` (с миграцией)."""
    canon_key = await _merge_and_migrate_tg_prefs(db, tg_user_id)
    if not canon_key:
        return None
    return await save_prefs(
        db,
        canon_key,
        institute_id=institute_id,
        group_id=group_id,
        subject_id=subject_id,
        skip_prompts=skip_prompts,
        fields_set=fields_set,
    )


async def delete_prefs(db: AsyncSession, owner_key: str | None) -> None:
    """Сброс режима «больше не спрашивать»."""
    if not owner_key:
        return
    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key = :k"), {"k": owner_key})
    await db.commit()


async def delete_prefs_tg(db: AsyncSession, tg_user_id: str | int | None) -> None:
    """Сбрасывает предпочтения TG-пользователя (канонический и устаревшие ключи)."""
    keys = [
        k
        for k in (
            canonical_tg_owner_key(tg_user_id),
            tg_owner_key(tg_user_id),
            legacy_tg_owner_key(tg_user_id),
        )
        if k
    ]
    if not keys:
        return
    await db.execute(
        text("DELETE FROM upload_prefs WHERE owner_key = ANY(:keys)"),
        {"keys": list(dict.fromkeys(keys))},
    )
    await db.commit()


__all__ = [
    "canonical_tg_owner_key",
    "delete_prefs",
    "delete_prefs_tg",
    "get_prefs",
    "get_prefs_tg",
    "owner_key_tg",
    "owner_key_web",
    "save_prefs",
    "save_prefs_tg",
]
