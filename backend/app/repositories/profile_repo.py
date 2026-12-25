"""Репозиторий анонимного профиля и избранного (`/me/profile`, `/me/favorites`)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

ENTITY_TABLES = {
    "group": "study_groups",
    "subject": "subjects",
    "teacher": "teachers",
    "material": "materials",
}

_PROFILE_SQL = """
SELECT p.institute_id, p.group_id, p.course,
       i.number AS inst_number, i.name AS inst_name, i.short_name AS inst_short,
       g.id AS g_id, g.code AS g_code, g.institute_id AS g_institute_id,
       gi.number AS g_inst_number, g.course AS g_course, g.group_no, g.level,
       g.form, g.enrollment_year, g.track_key
FROM anon_profiles p
LEFT JOIN institutes i ON i.id = p.institute_id
LEFT JOIN study_groups g ON g.id = p.group_id
LEFT JOIN institutes gi ON gi.id = g.institute_id
WHERE p.user_token_hash = :h
"""

_FAVORITES_SQL = """
SELECT af.entity_type, af.entity_id, af.created_at
FROM anon_favorites af
WHERE af.user_token_hash = :h
  AND (
    (af.entity_type = 'material' AND EXISTS (
      SELECT 1 FROM materials m
      WHERE m.id = af.entity_id AND m.moderation_status = 'approved'
    ))
    OR (af.entity_type = 'group' AND EXISTS (
      SELECT 1 FROM study_groups g WHERE g.id = af.entity_id
    ))
    OR (af.entity_type = 'subject' AND EXISTS (
      SELECT 1 FROM subjects s WHERE s.id = af.entity_id
    ))
    OR (af.entity_type = 'teacher' AND EXISTS (
      SELECT 1 FROM teachers t WHERE t.id = af.entity_id
    ))
  )
ORDER BY af.created_at DESC, af.id DESC
"""

_GROUP_BY_ID_SQL = """
SELECT g.id, g.code, g.institute_id, i.number AS institute_number, g.course,
       g.group_no, g.level, g.form, g.enrollment_year, g.track_key
FROM study_groups g
LEFT JOIN institutes i ON i.id = g.institute_id
WHERE g.id = :gid
"""

_FAV_GROUP_SQL = """
SELECT g.id, g.code, g.institute_id, i.number AS institute_number, g.course,
       g.group_no, g.level, g.form, g.enrollment_year, g.track_key
FROM study_groups g
LEFT JOIN institutes i ON i.id = g.institute_id
WHERE g.id = ANY(CAST(:ids AS integer[]))
ORDER BY g.code
"""

_FAV_TEACHER_SQL = """
SELECT t.id, t.full_name, d.code AS department_code, t.reviews_count,
       (t.profile_updated_at IS NOT NULL) AS has_profile
FROM teachers t
LEFT JOIN departments d ON d.id = t.department_id
WHERE t.id = ANY(CAST(:ids AS integer[]))
ORDER BY t.full_name
"""

_FAV_MATERIAL_SQL = """
SELECT id, title, type, course, semester, score, created_at, teacher_id
FROM materials
WHERE id = ANY(CAST(:ids AS integer[]))
  AND moderation_status = 'approved'
ORDER BY created_at DESC, id DESC
"""


async def get_profile_row(db: AsyncSession, token_hash: str) -> dict | None:
    row = (await db.execute(text(_PROFILE_SQL), {"h": token_hash})).mappings().first()
    return dict(row) if row is not None else None


async def list_favorite_refs(db: AsyncSession, token_hash: str) -> list[dict]:
    rows = (await db.execute(text(_FAVORITES_SQL), {"h": token_hash})).mappings().all()
    return [dict(r) for r in rows]


async def get_group_row(db: AsyncSession, group_id: int) -> dict | None:
    row = (await db.execute(text(_GROUP_BY_ID_SQL), {"gid": group_id})).mappings().first()
    return dict(row) if row is not None else None


async def institute_exists(db: AsyncSession, institute_id: int) -> bool:
    row = (
        await db.execute(text("SELECT 1 FROM institutes WHERE id = :iid"), {"iid": institute_id})
    ).first()
    return row is not None


async def upsert_profile(
    db: AsyncSession,
    *,
    token_hash: str,
    institute_id: int,
    group_id: int | None,
    course: int,
) -> None:
    await db.execute(
        text(
            """
            INSERT INTO anon_profiles (user_token_hash, institute_id, group_id, course, updated_at)
            VALUES (:h, :inst, :grp, :course, now())
            ON CONFLICT (user_token_hash) DO UPDATE
            SET institute_id = EXCLUDED.institute_id,
                group_id = EXCLUDED.group_id,
                course = EXCLUDED.course,
                updated_at = now()
            """
        ),
        {"h": token_hash, "inst": institute_id, "grp": group_id, "course": course},
    )
    await db.commit()


async def delete_profile(db: AsyncSession, token_hash: str) -> None:
    await db.execute(
        text("DELETE FROM anon_profiles WHERE user_token_hash = :h"),
        {"h": token_hash},
    )
    await db.commit()


async def load_favorite_groups(db: AsyncSession, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    return [dict(r) for r in (await db.execute(text(_FAV_GROUP_SQL), {"ids": ids})).mappings().all()]


async def load_favorite_subjects(db: AsyncSession, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    rows = (
        await db.execute(
            text(
                "SELECT id, canonical_name FROM subjects "
                "WHERE id = ANY(CAST(:ids AS integer[])) ORDER BY canonical_name"
            ),
            {"ids": ids},
        )
    ).mappings().all()
    return [dict(r) for r in rows]


async def load_favorite_teachers(db: AsyncSession, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    return [
        dict(r)
        for r in (await db.execute(text(_FAV_TEACHER_SQL), {"ids": ids})).mappings().all()
    ]


async def load_favorite_materials(db: AsyncSession, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    return [
        dict(r)
        for r in (await db.execute(text(_FAV_MATERIAL_SQL), {"ids": ids})).mappings().all()
    ]


async def entity_exists(db: AsyncSession, entity_type: str, entity_id: int) -> bool:
    table = ENTITY_TABLES[entity_type]
    row = (
        await db.execute(text(f"SELECT 1 FROM {table} WHERE id = :eid"), {"eid": entity_id})
    ).first()
    return row is not None


async def material_is_approved(db: AsyncSession, material_id: int) -> bool:
    # Карантин/отклонённые материалы в избранное не добавляем (404 как у карточки).
    row = (
        await db.execute(
            text(
                "SELECT 1 FROM materials WHERE id = :eid "
                "AND moderation_status = 'approved'"
            ),
            {"eid": material_id},
        )
    ).first()
    return row is not None


async def insert_favorite(
    db: AsyncSession, *, token_hash: str, entity_type: str, entity_id: int
) -> bool:
    result = await db.execute(
        text(
            """
            INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id)
            VALUES (:h, :etype, :eid)
            ON CONFLICT (user_token_hash, entity_type, entity_id) DO NOTHING
            """
        ),
        {"h": token_hash, "etype": entity_type, "eid": entity_id},
    )
    await db.commit()
    return bool(result.rowcount)


async def delete_favorite(
    db: AsyncSession, *, token_hash: str, entity_type: str, entity_id: int
) -> bool:
    result = await db.execute(
        text(
            "DELETE FROM anon_favorites "
            "WHERE user_token_hash = :h AND entity_type = :etype AND entity_id = :eid"
        ),
        {"h": token_hash, "etype": entity_type, "eid": entity_id},
    )
    await db.commit()
    return bool(result.rowcount)
