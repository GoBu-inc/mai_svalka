"""Анонимный личный кабинет: профиль (институт/группа/курс) и избранное."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..models import AnonymousUser
from ..repositories import profile_repo
from ..schemas import PositiveInt32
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
from ..services.ai_cache import invalidate_student_profile_cache
from ..services.pow_service import require_pow_for_anon
from ..services.rate_limit import profile_rate_limiter
from ..services.tg_identity import resolve_rate_limit_identity

router = APIRouter(prefix="/me", tags=["profile"])


async def _check_profile_limit(request: Request, user: AnonymousUser) -> None:
    identity = resolve_rate_limit_identity(request)
    rate_token = identity.subject_key if identity.is_verified_tg else user.token_hash
    decision = await profile_rate_limiter.check(
        ip=identity.ip or None,
        subject_key=rate_token,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много изменений профиля. Подождите минуту и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )


def _group_row_to_out(row: dict) -> GroupOut:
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
    row = await profile_repo.get_profile_row(db, token_hash)
    favorites = [
        FavoriteRefOut(
            entity_type=item["entity_type"],
            entity_id=int(item["entity_id"]),
            created_at=item["created_at"],
        )
        for item in await profile_repo.list_favorite_refs(db, token_hash)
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
    return ProfileOut(institute=institute, group=group, course=course, favorites=favorites)


@router.get("/profile", response_model=ProfileOut)
async def get_profile(
    user: AnonymousUser = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    return await _profile_payload(db, user.token_hash)


@router.put(
    "/profile",
    response_model=ProfileOut,
    dependencies=[Depends(require_pow_for_anon)],
)
async def update_profile(
    request: Request,
    payload: ProfileUpdateIn,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    await _check_profile_limit(request, user)
    if payload.group_id is not None:
        group_row = await profile_repo.get_group_row(db, payload.group_id)
        if group_row is None:
            raise HTTPException(404, "Group not found")
        institute_id = group_row["institute_id"]
        group_id = int(group_row["id"])
        course = int(group_row["course"])
        if institute_id is None:
            raise HTTPException(422, "Group has no institute")
    elif payload.institute_id is not None and payload.course is not None:
        if not await profile_repo.institute_exists(db, payload.institute_id):
            raise HTTPException(404, "Institute not found")
        institute_id = payload.institute_id
        group_id = None
        course = int(payload.course)
    else:
        raise HTTPException(422, "Нужен group_id или пара institute_id + course")

    await profile_repo.upsert_profile(
        db,
        token_hash=user.token_hash,
        institute_id=institute_id,
        group_id=group_id,
        course=course,
    )
    await invalidate_student_profile_cache(user.token_hash)
    return await _profile_payload(db, user.token_hash)


@router.delete(
    "/profile",
    response_model=FavoriteMutationOut,
    dependencies=[Depends(require_pow_for_anon)],
)
async def reset_profile(
    request: Request,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    await _check_profile_limit(request, user)
    await profile_repo.delete_profile(db, user.token_hash)
    await invalidate_student_profile_cache(user.token_hash)
    return FavoriteMutationOut(ok=True, deleted=True)


@router.get("/favorites", response_model=FavoritesOut)
async def list_favorites(
    user: AnonymousUser = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    refs = await profile_repo.list_favorite_refs(db, user.token_hash)
    ids: dict[str, list[int]] = {"group": [], "subject": [], "teacher": [], "material": []}
    for ref in refs:
        if ref["entity_type"] in ids:
            ids[ref["entity_type"]].append(int(ref["entity_id"]))

    groups = [_group_row_to_out(r) for r in await profile_repo.load_favorite_groups(db, ids["group"])]
    subjects = [
        FavoriteSubjectOut(id=int(r["id"]), canonical_name=r["canonical_name"])
        for r in await profile_repo.load_favorite_subjects(db, ids["subject"])
    ]
    teachers = [
        FavoriteTeacherOut(
            id=int(r["id"]),
            full_name=r["full_name"],
            department_code=r["department_code"],
            reviews_count=int(r["reviews_count"] or 0),
            has_profile=bool(r["has_profile"]),
        )
        for r in await profile_repo.load_favorite_teachers(db, ids["teacher"])
    ]
    materials = [
        MaterialBriefOut(
            id=int(r["id"]),
            title=r["title"],
            type=r["type"],
            course=r["course"],
            semester=r["semester"],
            score=int(r["score"] or 0),
            created_at=r["created_at"],
            teacher_id=r["teacher_id"],
        )
        for r in await profile_repo.load_favorite_materials(db, ids["material"])
    ]
    return FavoritesOut(
        groups=groups, subjects=subjects, teachers=teachers, materials=materials
    )


@router.post(
    "/favorites",
    response_model=FavoriteMutationOut,
    dependencies=[Depends(require_pow_for_anon)],
)
async def add_favorite(
    request: Request,
    payload: FavoriteIn,
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    await _check_profile_limit(request, user)
    if not await profile_repo.entity_exists(db, payload.entity_type, payload.entity_id):
        raise HTTPException(404, f"{payload.entity_type} not found")
    if payload.entity_type == "material" and not await profile_repo.material_is_approved(
        db, payload.entity_id
    ):
        raise HTTPException(404, "material not found")

    created = await profile_repo.insert_favorite(
        db,
        token_hash=user.token_hash,
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
    )
    return FavoriteMutationOut(ok=True, created=created)


@router.delete(
    "/favorites/{entity_type}/{entity_id}",
    response_model=FavoriteMutationOut,
    dependencies=[Depends(require_pow_for_anon)],
)
async def remove_favorite(
    request: Request,
    entity_type: str = Path(..., max_length=32),
    entity_id: int = Path(..., ge=1, le=2_147_483_647),
    user: AnonymousUser = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    await _check_profile_limit(request, user)
    if entity_type not in profile_repo.ENTITY_TABLES:
        raise HTTPException(422, "Unknown entity_type")
    deleted = await profile_repo.delete_favorite(
        db,
        token_hash=user.token_hash,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    return FavoriteMutationOut(ok=True, deleted=deleted)
