"""Досье преподавателей: поиск, карточка, ручная правка профиля, отзывы (Фаза F.1)."""
from __future__ import annotations

import hashlib
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..deps import require_admin
from ..models import AnonymousUser
from ..models_knowledge import Department, Teacher
from ..repositories import teachers_repo
from ..schemas import NonNegInt32, PageInt32, PositiveInt32
from ..schemas_knowledge import (
    TeacherBriefOut,
    TeacherDetailOut,
    TeacherListOut,
    TeacherReviewCreateIn,
    TeacherReviewOut,
    TeacherUpdateIn,
)
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    check_text,
    classify_links,
)
from ..services.material_delivery import release_readonly_session
from ..services.pow_service import require_pow_for_anon
from ..services.privacy import mask_contacts
from ..services.public_sanitize import (
    sanitize_official_url,
    sanitize_review_source_url,
    sanitize_review_text,
    sanitize_teacher_list,
    sanitize_teacher_reviews_cached,
    sanitize_teacher_text,
)
from ..services.rate_limit import review_rate_limiter
from ..services.search_guard import guard_search_query
from ..services.teacher_context import normalize_aliases
from ..services.tg_identity import resolve_rate_limit_identity

router = APIRouter(prefix="/teachers", tags=["teachers"])


def _brief(
    t: Teacher, dep: Department | None, institute_number: int | None = None
) -> TeacherBriefOut:
    return TeacherBriefOut(
        id=t.id,
        full_name=t.full_name,
        surname=t.surname,
        aliases=sanitize_teacher_list(t.aliases),
        department_id=t.department_id,
        department_code=dep.code if dep else None,
        institute_number=institute_number,
        academic_degree=t.academic_degree,
        teaching_style=sanitize_teacher_text(t.teaching_style),
        strictness_score=float(t.strictness_score) if t.strictness_score else None,
        reviews_count=t.reviews_count or 0,
        has_profile=t.profile_updated_at is not None,
    )


@router.get("", response_model=TeacherListOut)
async def list_teachers(
    q: str | None = Query(default=None, max_length=200),
    department_code: str | None = Query(default=None, max_length=32),
    institute_number: int | None = Query(default=None, ge=1, le=99),
    institute_id: PositiveInt32 | None = Query(default=None),
    subject_id: PositiveInt32 | None = Query(default=None),
    has_profile: bool | None = Query(default=None),
    subject: str | None = Query(default=None, max_length=200),
    sort: Literal["relevance", "name", "reviews", "rating"] | None = Query(default=None),
    page: PageInt32 = 1,
    page_size: int = Query(default=20, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    if q and guard_search_query(q) is not None:
        return TeacherListOut(items=[], total=0, page=page, page_size=page_size)

    subject_row = None
    if subject_id is not None:
        subject_row = await teachers_repo.get_subject(db, subject_id)
        if subject_row is None:
            raise HTTPException(404, "Subject not found")

    has_q = bool(q and q.strip())
    effective_sort = sort or ("relevance" if has_q else "name")
    rows, total = await teachers_repo.list_teachers(
        db,
        q=q,
        department_code=department_code,
        institute_number=institute_number,
        institute_id=institute_id,
        subject_row=subject_row,
        has_profile=has_profile,
        subject_text=subject,
        effective_sort=effective_sort,
        page=page,
        page_size=page_size,
    )
    items = [_brief(t, dep, institute_number=inst_number) for t, dep, inst_number in rows]
    return TeacherListOut(items=items, total=total, page=page, page_size=page_size)


@router.get("/{teacher_id}", response_model=TeacherDetailOut)
async def get_teacher(
    teacher_id: PositiveInt32,
    reviews_limit: int = Query(default=20, ge=1, le=100),
    reviews_offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    bundle = await teachers_repo.get_teacher_detail_bundle(
        db,
        teacher_id,
        reviews_limit=reviews_limit,
        reviews_offset=reviews_offset,
    )
    if bundle is None:
        raise HTTPException(404, "Teacher not found")
    teacher, institute_number, reviews_count, avg_rating, reviews, material_rows = bundle

    # STR-001: закрываем AsyncSession сразу после чтения bundle, до CPU/Redis-обработки.
    base = _brief(teacher, teacher.department, institute_number=institute_number)
    base.reviews_count = reviews_count
    base.avg_rating = avg_rating
    official_url = sanitize_official_url(teacher.official_url)
    subjects_json = sanitize_teacher_list(teacher.subjects_json)
    bio_raw = sanitize_teacher_text(teacher.bio_raw)
    requirements_summary = sanitize_teacher_text(teacher.requirements_summary)
    exam_tips = sanitize_teacher_text(teacher.exam_tips)
    profile_updated_at = teacher.profile_updated_at
    reviews_hash = getattr(teacher, "reviews_hash", None)
    materials_payload = [
        {"id": mid, "title": title, "type": mtype, "discipline": discipline}
        for mid, title, mtype, discipline in material_rows
    ]
    review_snapshots = [
        {
            "id": int(r.id),
            "source_url": r.source_url,
            "raw_text": r.raw_text,
            "rating": r.rating,
            "review_date": r.review_date,
            "created_at": r.created_at,
        }
        for r in reviews
    ]
    await release_readonly_session(db)

    try:
        sanitized_reviews = await sanitize_teacher_reviews_cached(
            teacher_id,
            review_snapshots,
            limit=reviews_limit,
            offset=reviews_offset,
            reviews_hash=reviews_hash,
        )
        review_models = [TeacherReviewOut(**item) for item in sanitized_reviews]
    except Exception:  # noqa: BLE001 — защитный fallback без падения ручки
        review_models = [
            TeacherReviewOut(
                id=r["id"],
                source_url=sanitize_review_source_url(r["source_url"]),
                raw_text=sanitize_review_text(mask_contacts(r["raw_text"] or "")),
                rating=r["rating"],
                review_date=r["review_date"],
                created_at=r["created_at"],
            )
            for r in review_snapshots
        ]

    return TeacherDetailOut(
        **base.model_dump(),
        official_url=official_url,
        subjects_json=subjects_json,
        bio_raw=bio_raw,
        requirements_summary=requirements_summary,
        exam_tips=exam_tips,
        profile_updated_at=profile_updated_at,
        reviews=review_models,
        materials=materials_payload,
    )


@router.post(
    "/{teacher_id}/reviews",
    response_model=TeacherReviewOut,
    status_code=201,
    dependencies=[Depends(require_pow_for_anon)],
)
async def create_teacher_review(
    teacher_id: PositiveInt32,
    data: TeacherReviewCreateIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
) -> TeacherReviewOut:
    teacher = await teachers_repo.get_teacher(db, teacher_id)
    if teacher is None:
        raise HTTPException(404, "Teacher not found")

    identity = resolve_rate_limit_identity(request)
    rate_token = identity.subject_key if identity.is_verified_tg else user.token_hash
    decision = await review_rate_limiter.check(
        token=rate_token,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много отзывов подряд. "
                "Лимит: 5 в час на пользователя, 20 в час на адрес, 100 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    raw_text = str(data.text or "").replace("\x00", "").strip()
    verdict = check_text(raw_text)
    if verdict.action == ACTION_REJECT or PROFANITY_CATEGORY in verdict.categories:
        raise HTTPException(
            422,
            "Отзыв отклонён: содержит запрещённый контент или оскорбительные выражения.",
        )
    links = classify_links(raw_text)
    if verdict.action == ACTION_PENDING or links["blocked"] or links["suspicious"] or links["unknown"]:
        raise HTTPException(
            422,
            "Отзыв отклонён: ссылки в отзывах разрешены только на доверенные учебные ресурсы "
            "(mai.ru, github.com, wikipedia.org и т.п.).",
        )
    cleaned = mask_contacts(raw_text).replace("\x00", "").strip()
    if len(cleaned) < 5:
        raise HTTPException(422, "Отзыв слишком короткий — опишите опыт подробнее.")

    norm_text = re.sub(r"\s+", " ", cleaned.lower().replace("ё", "е")).strip()
    review_hash = hashlib.sha256(
        f"tg-review:{teacher_id}:{norm_text}".encode("utf-8", "ignore")
    ).hexdigest()
    if await teachers_repo.find_duplicate_review(
        db, teacher_id=teacher_id, review_hash=review_hash, norm_text=norm_text
    ):
        raise HTTPException(409, "Такой отзыв уже был отправлен.")

    review = await teachers_repo.insert_review_and_refresh_stats(
        db,
        teacher=teacher,
        cleaned_text=cleaned,
        rating=int(data.rating),
        review_hash=review_hash,
    )
    await bump_ai_cache_epoch()
    return TeacherReviewOut(
        id=review.id,
        source_url=sanitize_review_source_url(review.source_url),
        raw_text=sanitize_review_text(review.raw_text),
        rating=review.rating,
        review_date=review.review_date,
        created_at=review.created_at,
    )


@router.patch("/{teacher_id}", response_model=TeacherDetailOut, dependencies=[Depends(require_admin)])
async def update_teacher(
    teacher_id: PositiveInt32,
    data: TeacherUpdateIn,
    db: AsyncSession = Depends(get_db),
):
    teacher = await teachers_repo.get_teacher(db, teacher_id)
    if not teacher:
        raise HTTPException(404, "Teacher not found")

    payload = data.model_dump(exclude_unset=True)
    if "aliases" in payload:
        payload["aliases"] = normalize_aliases(payload["aliases"])

    await teachers_repo.update_teacher_fields(db, teacher, payload)
    await bump_ai_cache_epoch()
    return await get_teacher(teacher_id, db=db)
