"""Автодополнение справочников и «больше не спрашивать» для загрузки."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..deps import require_bot_token
from ..models import AnonymousUser
from ..repositories import autocomplete_repo
from ..schemas_api import (
    AutocompleteItemOut,
    AutocompleteOut,
    StatusResetOut,
    UploadPrefsOut,
)
from ..services.like_utils import contains_pattern
from ..services.rate_limit import autocomplete_rate_limiter
from ..services.search_guard import guard_search_query
from ..services.tg_identity import resolve_rate_limit_identity
from ..services.upload_prefs import (
    delete_prefs,
    delete_prefs_tg,
    get_prefs,
    get_prefs_tg,
    owner_key_web,
    save_prefs,
    save_prefs_tg,
)

router = APIRouter(tags=["autocomplete"])
internal_router = APIRouter(prefix="/internal", tags=["autocomplete-internal"])

KINDS = ("institutes", "subjects", "teachers", "groups")


class UploadPrefsIn(BaseModel):
    institute_id: int | None = None
    group_id: int | None = None
    subject_id: int | None = None
    skip_prompts: bool = True


def _like(query: str) -> str:
    return contains_pattern(query.strip())


def _prefs_out(prefs: dict | None) -> dict:
    prefs = prefs or {}
    return {
        "institute_id": prefs.get("institute_id"),
        "group_id": prefs.get("group_id"),
        "subject_id": prefs.get("subject_id"),
        "skip_prompts": bool(prefs.get("skip_prompts")),
    }


@router.get(
    "/autocomplete",
    response_model=AutocompleteOut,
    summary="Подсказки институтов/предметов/преподавателей/групп",
)
async def autocomplete(
    request: Request,
    kind: str = Query(default="subjects", description="institutes|subjects|teachers|groups"),
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    identity = resolve_rate_limit_identity(request)
    decision = await autocomplete_rate_limiter.check(
        ip=identity.ip or None,
        subject_key=identity.subject_key if identity.is_verified_tg else None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много запросов подсказок. Подождите минуту и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )
    if kind not in KINDS:
        raise HTTPException(400, f"Unknown autocomplete kind: {kind}")
    # W1-03 (P2-16): входная цензура до SQL (контракт UI — `{"items": []}`).
    if q and guard_search_query(q) is not None:
        return {"items": []}
    pattern = _like(q)

    if kind == "institutes":
        rows = await autocomplete_repo.search_institutes(
            db, pattern=pattern, exact=q.strip(), limit=limit
        )
        return AutocompleteOut(
            items=[
                AutocompleteItemOut(
                    id=int(row["id"]),
                    label=f"И{row['number']} · {row['short_name'] or row['name']}",
                    extra=row["name"],
                )
                for row in rows
            ]
        )

    if kind == "subjects":
        from app.services.subject_normalizer import normalize_alias_key

        q_norm = normalize_alias_key(q)
        if not q_norm:
            rows = await autocomplete_repo.search_subjects_all(db, limit=limit)
        else:
            rows = await autocomplete_repo.search_subjects_fuzzy(
                db, q_norm=q_norm, pattern=pattern, limit=limit
            )
        return AutocompleteOut(
            items=[
                AutocompleteItemOut(
                    id=int(row["id"]),
                    label=row["canonical_name"],
                    extra=row["department_code"] or "",
                )
                for row in rows
            ]
        )

    if kind == "teachers":
        rows = await autocomplete_repo.search_teachers(db, pattern=pattern, limit=limit)
        return AutocompleteOut(
            items=[
                AutocompleteItemOut(
                    id=int(row["id"]),
                    label=row["full_name"],
                    extra=row["department_code"] or "",
                )
                for row in rows
            ]
        )

    rows = await autocomplete_repo.search_groups(db, pattern=pattern, limit=limit)
    return AutocompleteOut(
        items=[
            AutocompleteItemOut(
                id=int(row["id"]),
                label=row["code"],
                extra=f"{row['course']} курс",
            )
            for row in rows
        ]
    )


@router.get(
    "/me/upload-prefs",
    response_model=UploadPrefsOut,
    summary="Мои предпочтения загрузки (cookie)",
)
async def get_my_upload_prefs(
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    return _prefs_out(await get_prefs(db, owner_key_web(user.token_hash)))


@router.put(
    "/me/upload-prefs",
    response_model=UploadPrefsOut,
    summary="Сохранить предпочтения загрузки",
)
async def put_my_upload_prefs(
    payload: UploadPrefsIn,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    saved = await save_prefs(db, owner_key_web(user.token_hash), **payload.model_dump())
    return _prefs_out(saved)


@router.delete(
    "/me/upload-prefs",
    response_model=StatusResetOut,
    summary="Сбросить «больше не спрашивать»",
)
async def delete_my_upload_prefs(
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    await delete_prefs(db, owner_key_web(user.token_hash))
    return {"status": "reset"}


@internal_router.get(
    "/upload-prefs",
    response_model=UploadPrefsOut,
    dependencies=[Depends(require_bot_token)],
    summary="Предпочтения загрузки автора (бот)",
)
async def get_bot_upload_prefs(
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
    db: AsyncSession = Depends(get_db),
):
    return _prefs_out(await get_prefs_tg(db, x_tg_user_id))


@internal_router.put(
    "/upload-prefs",
    response_model=UploadPrefsOut,
    dependencies=[Depends(require_bot_token)],
    summary="Сохранить предпочтения загрузки (бот)",
)
async def put_bot_upload_prefs(
    payload: UploadPrefsIn,
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
    db: AsyncSession = Depends(get_db),
):
    return _prefs_out(await save_prefs_tg(db, x_tg_user_id, **payload.model_dump()))


@internal_router.delete(
    "/upload-prefs",
    response_model=StatusResetOut,
    dependencies=[Depends(require_bot_token)],
    summary="Сбросить предпочтения загрузки (бот)",
)
async def delete_bot_upload_prefs(
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
    db: AsyncSession = Depends(get_db),
):
    await delete_prefs_tg(db, x_tg_user_id)
    return {"status": "reset"}


__all__ = ["internal_router", "router"]
