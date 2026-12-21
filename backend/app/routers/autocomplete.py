"""Автодополнение справочников и «больше не спрашивать» для загрузки.

Эндпоинты:
* `GET /autocomplete?kind=institutes|subjects|teachers|groups&q=…` — подсказки
  для формы загрузки (web) и бота; один быстрый запрос с `ILIKE` по индексам;
* `GET/PUT /me/upload-prefs` — предпочтения по cookie сайта;
* `GET/PUT/DELETE /internal/upload-prefs` — те же предпочтения для бота
  (`X-Bot-Token`, `owner_key` считается из `X-TG-User-Id`).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..deps import require_bot_token
from ..models import AnonymousUser
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.rate_limit import autocomplete_rate_limiter, client_ip
from ..services.search_guard import guard_search_query
from ..services.upload_prefs import (
    delete_prefs,
    delete_prefs_tg,
    get_prefs,
    get_prefs_tg,
    owner_key_tg,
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


@router.get("/autocomplete", summary="Подсказки институтов/предметов/преподавателей/групп")
async def autocomplete(
    request: Request,
    kind: str = Query(default="subjects", description="institutes|subjects|teachers|groups"),
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    # Мягкий поминутный лимит по IP (Фаза 24, аудит P1-4): автодополнение дёргается
    # на каждое нажатие клавиши, поэтому лимит высокий — режет только скрипты.
    decision = await autocomplete_rate_limiter.check(ip=client_ip(request))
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
    params = {"pattern": pattern, "lim": limit}

    if kind == "institutes":
        sql = (
            "SELECT id, number, name, short_name FROM institutes "
            "WHERE (:pattern = '%%' OR name ILIKE :pattern ESCAPE :esc "
            "OR coalesce(short_name,'') ILIKE :pattern ESCAPE :esc "
            "OR number::text = :exact) "
            "ORDER BY number LIMIT :lim"
        )
        params["esc"] = LIKE_ESCAPE
        params["exact"] = q.strip()
        rows = (await db.execute(text(sql), params)).mappings().all()
        return {
            "items": [
                {
                    "id": int(row["id"]),
                    "label": f"И{row['number']} · {row['short_name'] or row['name']}",
                    "extra": row["name"],
                }
                for row in rows
            ]
        }

    if kind == "subjects":
        from app.services.subject_normalizer import normalize_alias_key

        q_norm = normalize_alias_key(q)
        if not q_norm:
            sql = (
                "SELECT s.id, s.canonical_name, d.code AS department_code "
                "FROM subjects s LEFT JOIN departments d ON d.id = s.department_id "
                "ORDER BY s.canonical_name LIMIT :lim"
            )
            rows = (await db.execute(text(sql), {"lim": limit})).mappings().all()
            return {
                "items": [
                    {
                        "id": int(row["id"]),
                        "label": row["canonical_name"],
                        "extra": row["department_code"] or "",
                    }
                    for row in rows
                ]
            }

        await db.execute(text("SELECT set_config('pg_trgm.similarity_threshold', '0.45', true)"))
        sql = (
            "WITH matched AS ("
            "  SELECT DISTINCT ON (s.id) s.id, s.canonical_name, d.code AS department_code, "
            "         sa.alias, sa.priority, "
            "         CASE WHEN sa.alias_norm = :q_norm THEN 2 "
            "              WHEN sa.alias_norm LIKE :prefix THEN 1 "
            "              ELSE 0 END AS match_rank, "
            "         similarity(sa.alias_norm, :q_norm) AS sim "
            "  FROM subject_aliases sa "
            "  JOIN subjects s ON s.id = sa.subject_id "
            "  LEFT JOIN departments d ON d.id = s.department_id "
            "  WHERE sa.alias_norm LIKE :prefix OR sa.alias_norm % :q_norm "
            "     OR s.canonical_name ILIKE :pattern ESCAPE :esc "
            "  ORDER BY s.id, match_rank DESC, sa.priority DESC, sim DESC"
            ") "
            "SELECT id, canonical_name, department_code, alias "
            "FROM matched "
            "ORDER BY match_rank DESC, priority DESC, sim DESC, canonical_name "
            "LIMIT :lim"
        )
        rows = (
            await db.execute(
                text(sql),
                {
                    "q_norm": q_norm,
                    "prefix": f"{q_norm}%",
                    "pattern": pattern,
                    "esc": LIKE_ESCAPE,
                    "lim": limit,
                },
            )
        ).mappings().all()
        return {
            "items": [
                {
                    "id": int(row["id"]),
                    "label": row["canonical_name"],
                    "extra": row["department_code"] or "",
                }
                for row in rows
            ]
        }

    if kind == "teachers":
        sql = (
            "SELECT t.id, t.full_name, d.code AS department_code "
            "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
            "WHERE (:pattern = '%%' OR t.full_name ILIKE :pattern ESCAPE :esc) "
            "ORDER BY t.full_name LIMIT :lim"
        )
        params["esc"] = LIKE_ESCAPE
        rows = (await db.execute(text(sql), params)).mappings().all()
        return {
            "items": [
                {
                    "id": int(row["id"]),
                    "label": row["full_name"],
                    "extra": row["department_code"] or "",
                }
                for row in rows
            ]
        }

    sql = (
        "SELECT g.id, g.code, g.course, g.institute_id FROM study_groups g "
        "WHERE (:pattern = '%%' OR g.code ILIKE :pattern ESCAPE :esc) "
        "ORDER BY g.code LIMIT :lim"
    )
    params["esc"] = LIKE_ESCAPE
    rows = (await db.execute(text(sql), params)).mappings().all()
    return {
        "items": [
            {
                "id": int(row["id"]),
                "label": row["code"],
                "extra": f"{row['course']} курс",
            }
            for row in rows
        ]
    }


# --- «Запомнить мой институт и группу (больше не спрашивать)" ---------------


@router.get("/me/upload-prefs", summary="Мои предпочтения загрузки (cookie)")
async def get_my_upload_prefs(
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    return _prefs_out(await get_prefs(db, owner_key_web(user.token_hash)))


@router.put("/me/upload-prefs", summary="Сохранить предпочтения загрузки")
async def put_my_upload_prefs(
    payload: UploadPrefsIn,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    saved = await save_prefs(
        db, owner_key_web(user.token_hash), **payload.model_dump()
    )
    return _prefs_out(saved)


@router.delete("/me/upload-prefs", summary="Сбросить «больше не спрашивать»")
async def delete_my_upload_prefs(
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    await delete_prefs(db, owner_key_web(user.token_hash))
    return {"status": "reset"}


@internal_router.get(
    "/upload-prefs",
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
    dependencies=[Depends(require_bot_token)],
    summary="Сохранить предпочтения загрузки (бот)",
)
async def put_bot_upload_prefs(
    payload: UploadPrefsIn,
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
    db: AsyncSession = Depends(get_db),
):
    return _prefs_out(
        await save_prefs_tg(db, x_tg_user_id, **payload.model_dump())
    )


@internal_router.delete(
    "/upload-prefs",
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

