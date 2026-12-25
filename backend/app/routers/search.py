"""Тонкий HTTP-контроллер поиска (`/search`, `/search/ai`, `/search/ai/stream`)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..repositories import search_repo
from ..repositories.search_repo import materials_version
from ..schemas import MaterialListOut, SearchResponse
from ..schemas_api import AiSearchOut
from ..services import ai_search_service
from ..services.ai_search_service import ANON_COOKIE, NO_CONFIDENT_CONTEXT_ANSWER
from ..services.material_types import normalize_material_type
from ..services.privacy import public_tags
from ..services.rate_limit import ai_rate_limiter, search_rate_limiter
from ..services.search_guard import guard_ai_query, guard_search_query
from ..services.tg_identity import resolve_rate_limit_identity

router = APIRouter(prefix="/search", tags=["search"])


@router.get("", response_model=SearchResponse)
async def search(
    request: Request,
    q: str = Query("", max_length=1000, description="query string"),
    discipline: str | None = None,
    type: str | None = None,
    course: int | None = Query(default=None, ge=1, le=6),
    institute: str | None = None,
    semester: int | None = Query(default=None, ge=1, le=12),
    teacher: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    identity = resolve_rate_limit_identity(request)
    decision = await search_rate_limiter.check(
        ip=identity.ip or None,
        subject_key=identity.subject_key if identity.is_verified_tg else None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много поисковых запросов. Подождите минуту и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    refused = guard_search_query(q)
    if refused is not None:
        return SearchResponse(
            items=[],
            total=0,
            page=page,
            page_size=page_size,
            message=refused,
        )

    normalized_type = None
    if type:
        normalized_type = normalize_material_type(type)
        if normalized_type is None:
            raise HTTPException(400, f"Unknown material type: {type}")

    rows, total, stopword_only, empty_tokens = await search_repo.search_materials_fts(
        db,
        q=q,
        discipline=discipline,
        normalized_type=normalized_type,
        course=course,
        institute=institute,
        semester=semester,
        teacher=teacher,
        page=page,
        page_size=page_size,
    )
    if empty_tokens:
        return SearchResponse(
            items=[],
            total=0,
            page=page,
            page_size=page_size,
            message="Уточните запрос: нужны буквы или цифры (например, «физика»).",
        )

    items = [
        MaterialListOut(
            id=m.id,
            title=m.title,
            teacher=m.teacher or "",
            discipline=m.discipline,
            institute=m.institute or "",
            type=m.type,
            tags=public_tags(m.tags),
            score=m.score,
            course=m.course,
            downloads=m.downloads or 0,
            status=m.status or "ready",
            created_at=m.created_at,
            chunk_count=int(getattr(m, "chunk_count", 0) or 0),
            source_kind=getattr(m, "source_kind", None) or "digital",
            page_count=getattr(m, "page_count", None),
            indexing_notice_code=getattr(m, "indexing_notice_code", None),
        )
        for m in rows
    ]
    return SearchResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        message=(
            None
            if total > 0
            else (
                "Запрос слишком короткий или общий — уточните, например «физика»."
                if stopword_only
                else "Совсем ничего не найдено 😔"
            )
        ),
    )


@router.get("/ai", response_model=AiSearchOut)
async def ai_search(
    request: Request,
    q: str = Query(..., min_length=2, max_length=500, description="Ваш вопрос"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    teacher_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(
        default=None, description="lecture|lab|test|exam|report|homework|coursework|other"
    ),
):
    refused = guard_ai_query(q)
    if refused is not None:
        return refused
    identity = resolve_rate_limit_identity(request)
    rate_token = identity.subject_key if identity.is_verified_tg else request.cookies.get(ANON_COOKIE)
    decision = await ai_rate_limiter.check(
        token=rate_token,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много запросов к ИИ. "
                "Лимит: 10 в час на пользователя, 60 в час на адрес, 300 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )
    return await ai_search_service.handle_ai_search(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=True,
    )


@router.get(
    "/ai/stream",
    response_class=StreamingResponse,
    response_model=None,
)
async def ai_search_stream(
    request: Request,
    q: str = Query(..., min_length=2, max_length=500, description="Ваш вопрос"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    teacher_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(
        default=None, description="lecture|lab|test|exam|report|homework|coursework|other"
    ),
):
    refused = guard_ai_query(q)
    if refused is not None:
        return ai_search_service._static_sse_response(refused, cached=False)
    identity = resolve_rate_limit_identity(request)
    rate_token = identity.subject_key if identity.is_verified_tg else request.cookies.get(ANON_COOKIE)
    decision = await ai_rate_limiter.check(
        token=rate_token,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много запросов к ИИ. "
                "Лимит: 10 в час на пользователя, 60 в час на адрес, 300 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )
    return await ai_search_service.handle_ai_search_stream(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=True,
    )
