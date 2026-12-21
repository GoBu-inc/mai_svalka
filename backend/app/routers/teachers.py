"""Досье преподавателей: поиск, карточка, ручная правка профиля, отзывы."""
import hashlib
import re
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import Text, case, cast, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..auth import current_user
from ..db import get_db
from ..deps import require_admin
from ..models import AnonymousUser, Material
from ..models_knowledge import Department, Institute, Subject, Teacher, TeacherReview
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    censor_mask,
    check_text,
    classify_links,
)
from ..services.like_utils import LIKE_ESCAPE, contains_pattern, starts_with_pattern
from ..services.privacy import mask_contacts
from ..services.public_sanitize import (
    sanitize_official_url,
    sanitize_review_source_url,
    sanitize_review_text,
    sanitize_teacher_list,
    sanitize_teacher_text,
)
from ..services.rate_limit import client_ip, review_rate_limiter
from ..services.search_guard import guard_search_query
from ..services.teacher_context import normalize_aliases
from ..services.teacher_search import subject_teacher_condition
from ..schemas_knowledge import (
    TeacherBriefOut,
    TeacherDetailOut,
    TeacherListOut,
    TeacherReviewCreateIn,
    TeacherReviewOut,
    TeacherUpdateIn,
)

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
    q: str | None = None,
    department_code: str | None = None,
    institute_number: int | None = Query(default=None, ge=1, le=99),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(
        default=None, ge=1, description="преподаватели кафедры предмета / его материалов"
    ),
    has_profile: bool | None = Query(
        default=None, description="true — только преподаватели с готовым ИИ-досье"
    ),
    subject: str | None = None,
    sort: Literal["relevance", "name", "reviews", "rating"] | None = Query(
        default=None,
        description="Сортировка: relevance|name|reviews|rating",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    # W1-03 (P2-16): входная цензура до SQL (200 OK, 0 запросов к БД).
    if q and guard_search_query(q) is not None:
        return TeacherListOut(items=[], total=0, page=page, page_size=page_size)

    has_q = bool(q and q.strip())
    effective_sort = sort or ("relevance" if has_q else "name")

    # `Institute` нужен всегда: в элементах отдаём `institute_number` (бейдж «Институт №3»).
    stmt = (
        select(Teacher, Department, Institute.number, func.count().over().label("total"))
        .outerjoin(Department, Teacher.department_id == Department.id)
        .outerjoin(Institute, Department.institute_id == Institute.id)
    )
    if institute_number:
        stmt = stmt.where(Institute.number == institute_number)
    if institute_id:
        stmt = stmt.where(Institute.id == institute_id)
    if subject_id is not None:
        subject_row = (
            await db.execute(select(Subject).where(Subject.id == subject_id))
        ).scalar_one_or_none()
        if subject_row is None:
            raise HTTPException(404, "Subject not found")
        stmt = stmt.where(subject_teacher_condition(subject_row))
    if has_profile is not None:
        stmt = stmt.where(
            Teacher.profile_updated_at.is_not(None)
            if has_profile
            else Teacher.profile_updated_at.is_(None)
        )
    if q and q.strip():
        norm = q.strip().lower().replace("ё", "е")
        # P2-5: `%`/`_` из ввода экранируем — иначе `q=%` возвращал всех.
        pattern = contains_pattern(q.strip())
        # `aliases` — JSONB: `CAST(... AS text)` отдаёт содержимое как UTF-8,
        # поэтому «светлый джедай» находится и для экранированных записей.
        stmt = stmt.where(
            or_(
                Teacher.normalized_name.like(
                    starts_with_pattern(norm), escape=LIKE_ESCAPE
                ),
                Teacher.full_name.ilike(pattern, escape=LIKE_ESCAPE),
                cast(Teacher.aliases, Text).ilike(
                    contains_pattern(norm), escape=LIKE_ESCAPE
                ),
                cast(Teacher.aliases, Text).ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    if department_code:
        stmt = stmt.where(Department.code == department_code)
    if subject:
        stmt = stmt.where(
            cast(Teacher.subjects_json, Text).ilike(
                contains_pattern(subject.strip()), escape=LIKE_ESCAPE
            )
        )

    if effective_sort == "relevance":
        if has_q:
            q_clean = q.strip()
            q_lower = q_clean.lower()
            q_norm = q_lower.replace("ё", "е")
            q_prefix_raw = starts_with_pattern(q_lower)
            q_prefix_norm = starts_with_pattern(q_norm)
            q_contains_raw = contains_pattern(q_lower)
            q_contains_norm = contains_pattern(q_norm)
            surname_lower = func.lower(Teacher.surname)
            surname_norm = func.replace(surname_lower, "ё", "е")
            # W3-03 (P1-18): точная фамилия → префикс фамилии → прозвища/префикс ФИО → отчество/имя.
            match_tier = case(
                (or_(surname_lower == q_lower, surname_norm == q_norm), 0),
                (
                    or_(
                        surname_lower.like(q_prefix_raw, escape=LIKE_ESCAPE),
                        surname_norm.like(q_prefix_norm, escape=LIKE_ESCAPE),
                    ),
                    1,
                ),
                (
                    or_(
                        func.lower(Teacher.full_name).like(q_prefix_raw, escape=LIKE_ESCAPE),
                        Teacher.normalized_name.like(q_prefix_norm, escape=LIKE_ESCAPE),
                        cast(Teacher.aliases, Text).ilike(q_contains_raw, escape=LIKE_ESCAPE),
                        cast(Teacher.aliases, Text).ilike(q_contains_norm, escape=LIKE_ESCAPE),
                    ),
                    2,
                ),
                else_=3,
            )
            stmt = stmt.order_by(
                match_tier.asc(),
                func.coalesce(Teacher.reviews_count, 0).desc(),
                Teacher.full_name.asc(),
                Teacher.id.asc(),
            )
        else:
            stmt = stmt.order_by(
                func.coalesce(Teacher.reviews_count, 0).desc(),
                Teacher.full_name.asc(),
                Teacher.id.asc(),
            )
    elif effective_sort == "reviews":
        stmt = stmt.order_by(
            func.coalesce(Teacher.reviews_count, 0).desc(),
            Teacher.full_name.asc(),
            Teacher.id.asc(),
        )
    elif effective_sort == "rating":
        rating_subq = (
            select(
                TeacherReview.teacher_id.label("teacher_id"),
                func.avg(TeacherReview.rating).label("avg_rating"),
            )
            .where(
                TeacherReview.moderation_status == "approved",
                TeacherReview.rating.is_not(None),
            )
            .group_by(TeacherReview.teacher_id)
            .subquery("tr_rating")
        )
        stmt = stmt.outerjoin(rating_subq, Teacher.id == rating_subq.c.teacher_id).order_by(
            rating_subq.c.avg_rating.desc().nullslast(),
            func.coalesce(Teacher.reviews_count, 0).desc(),
            Teacher.full_name.asc(),
            Teacher.id.asc(),
        )
    else:
        stmt = stmt.order_by(Teacher.full_name.asc(), Teacher.id.asc())

    stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = (await db.execute(stmt)).all()

    items = [
        _brief(t, dep, institute_number=inst_number)
        for t, dep, inst_number, _total in rows
    ]
    total = rows[0][3] if rows else 0
    return TeacherListOut(items=items, total=total, page=page, page_size=page_size)


@router.get("/{teacher_id}", response_model=TeacherDetailOut)
async def get_teacher(
    teacher_id: int,
    reviews_limit: int = Query(default=20, ge=1, le=100),
    reviews_offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(Teacher, Institute.number)
        .outerjoin(Department, Teacher.department_id == Department.id)
        .outerjoin(Institute, Department.institute_id == Institute.id)
        .where(Teacher.id == teacher_id)
        .options(selectinload(Teacher.department))
    )
    row = (await db.execute(stmt)).first()
    if not row:
        raise HTTPException(404, "Teacher not found")
    teacher, institute_number = row

    # W4-04 (P1-33): агрегат рейтинга и количества по ВСЕМ approved-отзывам + SQL-пагинация.
    agg_row = (
        await db.execute(
            select(
                func.count(TeacherReview.id),
                func.avg(TeacherReview.rating),
            ).where(
                TeacherReview.teacher_id == teacher.id,
                TeacherReview.moderation_status == "approved",
            )
        )
    ).one()
    reviews_count = int(agg_row[0] or 0)
    avg_rating = round(float(agg_row[1]), 2) if agg_row[1] is not None else None

    reviews = (
        await db.execute(
            select(TeacherReview)
            .where(
                TeacherReview.teacher_id == teacher.id,
                TeacherReview.moderation_status == "approved",
            )
            .order_by(
                TeacherReview.review_date.is_not(None).desc(),
                TeacherReview.review_date.desc(),
                TeacherReview.id.desc(),
            )
            .offset(reviews_offset)
            .limit(reviews_limit)
        )
    ).scalars().all()

    material_rows = (
        await db.execute(
            select(Material.id, Material.title, Material.type, Material.discipline)
            .where(Material.moderation_status == "approved")
            .where(
                or_(
                    Material.teacher_id == teacher.id,
                    Material.teacher.ilike(f"%{teacher.surname}%"),
                    Material.teacher.ilike(f"%{teacher.full_name}%"),
                )
            )
            .order_by(Material.created_at.desc())
            .limit(10)
        )
    ).all()

    base = _brief(teacher, teacher.department, institute_number=institute_number)
    base.reviews_count = reviews_count
    base.avg_rating = avg_rating
    return TeacherDetailOut(
        **base.model_dump(),
        official_url=sanitize_official_url(teacher.official_url),
        subjects_json=sanitize_teacher_list(teacher.subjects_json),
        bio_raw=sanitize_teacher_text(teacher.bio_raw),
        requirements_summary=sanitize_teacher_text(teacher.requirements_summary),
        exam_tips=sanitize_teacher_text(teacher.exam_tips),
        profile_updated_at=teacher.profile_updated_at,
        reviews=[
            TeacherReviewOut(
                id=r.id,
                source_url=sanitize_review_source_url(r.source_url),
                # Фаза 24 (P3): сайтовые e-mail/телефоны/личные ссылки в отзывах
                # маскируются на выдаче — тот же санитайзер, что у материалов.
                # Пакет C / W1-01b: мат, паспорта, студбилеты и шифры групп маскируются.
                raw_text=sanitize_review_text(censor_mask(mask_contacts(r.raw_text or ""))),
                rating=r.rating,
                review_date=r.review_date,
                created_at=r.created_at,
            )
            for r in reviews
        ],
        materials=[
            {"id": mid, "title": title, "type": mtype, "discipline": discipline}
            for mid, title, mtype, discipline in material_rows
        ],
    )


@router.post("/{teacher_id}/reviews", response_model=TeacherReviewOut, status_code=201)
async def create_teacher_review(
    teacher_id: int,
    data: TeacherReviewCreateIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
) -> TeacherReviewOut:
    """Отзыв о преподавателе (Пакет F2, бот/сайт): цензура, ПДн, антиспам.

    Жёсткий блок и мат → **422** (как у форума и UGC), контакты маскируются
    `mask_contacts`, лимит — `review_rate_limiter` (5/час на пользователя,
    20/час на IP, 100/сутки). Отзыв сразу публикуется (`approved`).
    """
    teacher = await db.get(Teacher, teacher_id)
    if teacher is None:
        raise HTTPException(404, "Teacher not found")

    decision = await review_rate_limiter.check(
        token=user.token_hash, ip=client_ip(request)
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
    # W0-02a (P1-20): ссылки в отзывах — только доверенные учебные домены. Сокращатели,
    # инвайты/каналы t.me, рефералки, userinfo, open-redirect и неизвестные домены → 422.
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
    existing = (
        await db.execute(
            text(
                "SELECT id FROM teacher_reviews "
                "WHERE review_hash = :rh "
                "   OR (teacher_id = :tid AND regexp_replace(lower(replace(btrim(raw_text), 'ё', 'е')), '\\s+', ' ', 'g') = :nt) "
                "LIMIT 1"
            ),
            {"rh": review_hash, "tid": teacher_id, "nt": norm_text},
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "Такой отзыв уже был отправлен.")

    review = TeacherReview(
        teacher_id=teacher_id,
        source_url="bot:review",
        raw_text=cleaned[:4000],
        rating=Decimal(int(data.rating)),
        review_date=date.today(),
        review_hash=review_hash,
        moderation_status="approved",
    )
    db.add(review)
    await db.flush()
    # W1-03 (P3-05) + W2-04: пересчёт строго по `moderation_status = 'approved'` + `reviews_hash`.
    stats_row = (
        await db.execute(
            text(
                "SELECT count(*) AS cnt, "
                "       md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc "
                "FROM teacher_reviews "
                "WHERE teacher_id = :tid AND moderation_status = 'approved'"
            ),
            {"tid": teacher_id},
        )
    ).mappings().one()
    teacher.reviews_count = int(stats_row["cnt"] or 0)
    await db.execute(
        update(Teacher)
        .where(Teacher.id == teacher_id)
        .values(
            reviews_count=int(stats_row["cnt"] or 0),
            reviews_hash=stats_row["calc"],
            updated_at=func.now(),
        )
    )
    await db.commit()
    await bump_ai_cache_epoch()
    await db.refresh(review)
    return TeacherReviewOut(
        id=review.id,
        source_url=sanitize_review_source_url(review.source_url),
        raw_text=sanitize_review_text(review.raw_text),
        rating=review.rating,
        review_date=review.review_date,
        created_at=review.created_at,
    )


@router.patch("/{teacher_id}", response_model=TeacherDetailOut, dependencies=[Depends(require_admin)])
async def update_teacher(teacher_id: int, data: TeacherUpdateIn, db: AsyncSession = Depends(get_db)):
    teacher = await db.get(Teacher, teacher_id)
    if not teacher:
        raise HTTPException(404, "Teacher not found")

    payload = data.model_dump(exclude_unset=True)
    if "aliases" in payload:
        # Та же нормализация, что в ИИ-профилировщике: lower, ё→е, стоп-слова, dedupe.
        payload["aliases"] = normalize_aliases(payload["aliases"])

    for field, value in payload.items():
        setattr(teacher, field, value)

    # Явный updated_at: от него зависят in-memory индекс и ключ кэша /search/ai.
    await db.execute(update(Teacher).where(Teacher.id == teacher_id).values(updated_at=func.now()))

    await db.commit()
    await bump_ai_cache_epoch()
    return await get_teacher(teacher_id, db)
