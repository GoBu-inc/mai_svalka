"""Репозиторий досье преподавателей и отзывов (`/teachers/*`)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Text, case, cast, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Material
from ..models_knowledge import Department, Institute, Subject, Teacher, TeacherReview
from ..services.like_utils import LIKE_ESCAPE, contains_pattern, starts_with_pattern
from ..services.teacher_search import subject_teacher_condition


async def get_subject(db: AsyncSession, subject_id: int) -> Subject | None:
    return (
        await db.execute(select(Subject).where(Subject.id == subject_id))
    ).scalar_one_or_none()


async def list_teachers(
    db: AsyncSession,
    *,
    q: str | None,
    department_code: str | None,
    institute_number: int | None,
    institute_id: int | None,
    subject_row: Subject | None,
    has_profile: bool | None,
    subject_text: str | None,
    effective_sort: str,
    page: int,
    page_size: int,
) -> tuple[list[tuple[Teacher, Department | None, int | None]], int]:
    has_q = bool(q and q.strip())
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
    if subject_row is not None:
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
    if subject_text:
        stmt = stmt.where(
            cast(Teacher.subjects_json, Text).ilike(
                contains_pattern(subject_text.strip()), escape=LIKE_ESCAPE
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
    items = [(t, dep, inst_number) for t, dep, inst_number, _total in rows]
    total = int(rows[0][3]) if rows else 0
    return items, total


async def get_teacher_detail_bundle(
    db: AsyncSession,
    teacher_id: int,
    *,
    reviews_limit: int,
    reviews_offset: int,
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
        return None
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

    reviews = list(
        (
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
        )
        .scalars()
        .all()
    )

    material_rows = list(
        (
            await db.execute(
                select(Material.id, Material.title, Material.type, Material.discipline)
                .where(Material.moderation_status == "approved")
                .where(
                    or_(
                        Material.teacher_id == teacher.id,
                        Material.teacher.ilike(contains_pattern(teacher.surname), escape=LIKE_ESCAPE),
                        Material.teacher.ilike(contains_pattern(teacher.full_name), escape=LIKE_ESCAPE),
                    )
                )
                .order_by(Material.created_at.desc())
                .limit(10)
            )
        ).all()
    )
    return teacher, institute_number, reviews_count, avg_rating, reviews, material_rows


async def get_teacher(db: AsyncSession, teacher_id: int) -> Teacher | None:
    return await db.get(Teacher, teacher_id)


async def find_duplicate_review(
    db: AsyncSession, *, teacher_id: int, review_hash: str, norm_text: str
) -> bool:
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
    return existing is not None


async def insert_review_and_refresh_stats(
    db: AsyncSession,
    *,
    teacher: Teacher,
    cleaned_text: str,
    rating: int,
    review_hash: str,
) -> TeacherReview:
    # Сериализуем вставку и пересчёт агрегатов на строке преподавателя (CORE-001).
    await db.execute(
        text("SELECT id FROM teachers WHERE id = :tid FOR UPDATE"),
        {"tid": teacher.id},
    )
    review = TeacherReview(
        teacher_id=teacher.id,
        source_url="bot:review",
        raw_text=cleaned_text[:4000],
        rating=Decimal(int(rating)),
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
            {"tid": teacher.id},
        )
    ).mappings().one()
    await db.execute(
        update(Teacher)
        .where(Teacher.id == teacher.id)
        .values(
            reviews_count=int(stats_row["cnt"] or 0),
            reviews_hash=stats_row["calc"],
            updated_at=func.now(),
        )
    )
    await db.commit()
    await db.refresh(review)
    return review


async def update_teacher_fields(
    db: AsyncSession, teacher: Teacher, payload: dict
) -> None:
    values = dict(payload)
    values["updated_at"] = func.now()
    # Один атомарный UPDATE без лишнего dirty-flush ORM.
    await db.execute(
        update(Teacher).where(Teacher.id == teacher.id).values(**values)
    )
    await db.commit()
