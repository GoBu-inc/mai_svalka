"""Анонимный личный кабинет: профиль (институт/группа/курс) и избранное.

Фаза 7A. Используется существующая cookie `anon_token` (`app/auth.py`):
в `anonymous_users` лежит sha256 от значения cookie, он же PK в `anon_profiles`
и `anon_favorites`. Никакой регистрации и персональных данных.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..models import AnonymousUser
from ..services.ai_cache import invalidate_student_profile_cache
from ..schemas_structure import (
    FavoriteIn,
    FavoriteMutationOut,
    FavoriteRefOut,
    FavoritesOut,
    FavoriteSubjectOut,
    FavoriteTeacherOut,
    GroupOut,
    MaterialBriefOut,
    ProfileInstituteOut,
    ProfileOut,
    ProfileUpdateIn,
)

router = APIRouter(prefix="/me", tags=["profile"])

#: Белый список сущностей избранного → таблица проверки существования.
_ENTITY_TABLES = {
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


def _group_row_to_out(row) -> GroupOut:
    return GroupOut(
        id=int(row["id"]),
        code=row["code"],
        institute_id=row["institute_id"],
        institute_number=row["institute_number"],
        course=int(row["course"]),
        group_no=row["group_no"],
        level=row["level"],
        form=row["form"],
        enrollment_year=row["enrollment_year"],
        track_key=row["track_key"],
    )


async def _profile_payload(db: AsyncSession, token_hash: str) -> ProfileOut:
    """Текущий профиль + ссылки избранного (2 запроса, без N+1)."""
    row = (await db.execute(text(_PROFILE_SQL), {"h": token_hash})).mappings().first()
    favorites = [
        FavoriteRefOut(
            entity_type=item["entity_type"],
            entity_id=int(item["entity_id"]),
            created_at=item["created_at"],
        )
        for item in (await db.execute(text(_FAVORITES_SQL), {"h": token_hash})).mappings().all()
    ]

    if row is None:
        return ProfileOut(favorites=favorites)

    institute = None
    if row["inst_number"] is not None:
        institute = ProfileInstituteOut(
            id=int(row["institute_id"]),
            number=int(row["inst_number"]),
            name=row["inst_name"],
            short_name=row["inst_short"],
        )

    group = None
    if row["g_code"]:
        group = GroupOut(
            id=int(row["g_id"]),
            code=row["g_code"],
            institute_id=row["g_institute_id"],
            institute_number=row["g_inst_number"],
            course=int(row["g_course"]),
            group_no=row["group_no"],
            level=row["level"],
            form=row["form"],
            enrollment_year=row["enrollment_year"],
            track_key=row["track_key"],
        )

    course = row["course"] if row["course"] is not None else (group.course if group else None)
    return ProfileOut(
        institute=institute, group=group, course=course, favorites=favorites
    )


@router.get("/profile", response_model=ProfileOut)
async def get_profile(
    user: AnonymousUser = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    """Профиль по cookie `anon_token`: институт, группа, курс + ссылки избранного."""
    return await _profile_payload(db, user.token_hash)


@router.put("/profile", response_model=ProfileOut)
async def update_profile(
    payload: ProfileUpdateIn,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Задать группу (институт и курс подтянутся) либо институт+курс вручную."""
    if payload.group_id is not None:
        group_row = (
            await db.execute(text(_GROUP_BY_ID_SQL), {"gid": payload.group_id})
        ).mappings().first()
        if group_row is None:
            raise HTTPException(404, "Group not found")
        institute_id = group_row["institute_id"]
        group_id = int(group_row["id"])
        course = int(group_row["course"])
        if institute_id is None:
            raise HTTPException(422, "Group has no institute")
    elif payload.institute_id is not None and payload.course is not None:
        exists = (
            await db.execute(
                text("SELECT 1 FROM institutes WHERE id = :iid"), {"iid": payload.institute_id}
            )
        ).first()
        if exists is None:
            raise HTTPException(404, "Institute not found")
        institute_id = payload.institute_id
        group_id = None
        course = int(payload.course)
    else:
        raise HTTPException(
            422, "Нужен group_id или пара institute_id + course"
        )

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
        {"h": user.token_hash, "inst": institute_id, "grp": group_id, "course": course},
    )
    await db.commit()
    await invalidate_student_profile_cache(user.token_hash)
    return await _profile_payload(db, user.token_hash)


@router.delete("/profile", response_model=FavoriteMutationOut)
async def reset_profile(
    user: AnonymousUser = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    """Сброс профиля (группа/институт/курс). Избранное не трогаем."""
    await db.execute(
        text("DELETE FROM anon_profiles WHERE user_token_hash = :h"),
        {"h": user.token_hash},
    )
    await db.commit()
    await invalidate_student_profile_cache(user.token_hash)
    return FavoriteMutationOut(ok=True, deleted=True)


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


@router.get("/favorites", response_model=FavoritesOut)
async def list_favorites(
    user: AnonymousUser = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    """Избранное, сгруппированное по типам (развёрнутые карточки, 1 запрос на тип)."""
    refs = (await db.execute(text(_FAVORITES_SQL), {"h": user.token_hash})).mappings().all()
    ids: dict[str, list[int]] = {"group": [], "subject": [], "teacher": [], "material": []}
    for ref in refs:
        if ref["entity_type"] in ids:
            ids[ref["entity_type"]].append(int(ref["entity_id"]))

    groups: list[GroupOut] = []
    if ids["group"]:
        rows = (await db.execute(text(_FAV_GROUP_SQL), {"ids": ids["group"]})).mappings().all()
        groups = [_group_row_to_out(row) for row in rows]

    subjects: list[FavoriteSubjectOut] = []
    if ids["subject"]:
        rows = (
            await db.execute(
                text(
                    "SELECT id, canonical_name FROM subjects "
                    "WHERE id = ANY(CAST(:ids AS integer[])) ORDER BY canonical_name"
                ),
                {"ids": ids["subject"]},
            )
        ).mappings().all()
        subjects = [
            FavoriteSubjectOut(id=int(row["id"]), canonical_name=row["canonical_name"])
            for row in rows
        ]

    teachers: list[FavoriteTeacherOut] = []
    if ids["teacher"]:
        rows = (await db.execute(text(_FAV_TEACHER_SQL), {"ids": ids["teacher"]})).mappings().all()
        teachers = [
            FavoriteTeacherOut(
                id=int(row["id"]),
                full_name=row["full_name"],
                department_code=row["department_code"],
                reviews_count=int(row["reviews_count"] or 0),
                has_profile=bool(row["has_profile"]),
            )
            for row in rows
        ]

    materials: list[MaterialBriefOut] = []
    if ids["material"]:
        rows = (
            await db.execute(text(_FAV_MATERIAL_SQL), {"ids": ids["material"]})
        ).mappings().all()
        materials = [
            MaterialBriefOut(
                id=int(row["id"]),
                title=row["title"],
                type=row["type"],
                course=row["course"],
                semester=row["semester"],
                score=int(row["score"] or 0),
                created_at=row["created_at"],
                teacher_id=row["teacher_id"],
            )
            for row in rows
        ]

    return FavoritesOut(
        groups=groups, subjects=subjects, teachers=teachers, materials=materials
    )


@router.post("/favorites", response_model=FavoriteMutationOut)
async def add_favorite(
    payload: FavoriteIn,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Идемпотентно добавить в избранное (сущность обязана существовать)."""
    table = _ENTITY_TABLES[payload.entity_type]
    exists = (
        await db.execute(
            text(f"SELECT 1 FROM {table} WHERE id = :eid"), {"eid": payload.entity_id}
        )
    ).first()
    if exists is None:
        raise HTTPException(404, f"{payload.entity_type} not found")
    if payload.entity_type == "material":
        # Карантин/отклонённые материалы в избранное не добавляем (не подтверждаем
        # существование скрытой записи — 404 как у карточки).
        visible = (
            await db.execute(
                text(
                    "SELECT 1 FROM materials WHERE id = :eid "
                    "AND moderation_status = 'approved'"
                ),
                {"eid": payload.entity_id},
            )
        ).first()
        if visible is None:
            raise HTTPException(404, "material not found")

    result = await db.execute(
        text(
            """
            INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id)
            VALUES (:h, :etype, :eid)
            ON CONFLICT (user_token_hash, entity_type, entity_id) DO NOTHING
            """
        ),
        {"h": user.token_hash, "etype": payload.entity_type, "eid": payload.entity_id},
    )
    await db.commit()
    return FavoriteMutationOut(ok=True, created=bool(result.rowcount))


@router.delete("/favorites/{entity_type}/{entity_id}", response_model=FavoriteMutationOut)
async def remove_favorite(
    entity_type: str,
    entity_id: int,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Идемпотентно удалить из избранного (повторное удаление — не ошибка)."""
    if entity_type not in _ENTITY_TABLES:
        raise HTTPException(422, "Unknown entity_type")
    result = await db.execute(
        text(
            "DELETE FROM anon_favorites "
            "WHERE user_token_hash = :h AND entity_type = :etype AND entity_id = :eid"
        ),
        {"h": user.token_hash, "etype": entity_type, "eid": entity_id},
    )
    await db.commit()
    return FavoriteMutationOut(ok=True, deleted=bool(result.rowcount))



