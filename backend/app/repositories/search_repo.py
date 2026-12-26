"""Репозиторий полнотекстового и векторного поиска (`/search`, `/search/ai`)."""
from __future__ import annotations

import re

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material
from ..services.like_utils import LIKE_ESCAPE, contains_pattern


async def materials_version(db: AsyncSession) -> str:
    """Лёгкая версия опубликованных готовых материалов для кэша `/search/ai`.

    Учитывает строго `status='ready' AND moderation_status='approved'` (P2-16):
    карантин `pending`/`rejected` не влияет на версию публичной библиотеки.
    """
    row = (
        await db.execute(
            text(
                "SELECT count(*) AS cnt, "
                "coalesce(max(updated_at), 'epoch'::timestamptz) AS ts "
                "FROM materials WHERE status = 'ready' AND moderation_status = 'approved'"
            )
        )
    ).one()
    return f"{row.cnt}:{int(row.ts.timestamp())}"


async def search_materials_fts(
    db: AsyncSession,
    *,
    q: str,
    discipline: str | None,
    normalized_type: str | None,
    course: int | None,
    institute: str | None,
    semester: int | None,
    teacher: str | None,
    page: int,
    page_size: int,
) -> tuple[list[Material], int, bool, bool]:
    """Возвращает `(rows, total, stopword_only, empty_tokens)`."""
    offset = (page - 1) * page_size
    stmt = select(Material).where(Material.moderation_status == "approved")

    search_query = ""
    stopword_only = False
    if q.strip():
        from app.services.subject_alias_cache import resolve_subject_query
        from app.services.subject_normalizer import SHORT_ACADEMIC_TERMS, normalize_query_tokens

        norm_res = await resolve_subject_query(db, q, trgm_threshold=0.62)
        if norm_res.is_pure_subject and norm_res.subject_id is not None and norm_res.fts_terms:
            words = list(norm_res.fts_terms)[:8]
            search_query = " & ".join(
                [f"{word}:*" for word in words if re.match(r"^[a-zа-я0-9]+$", word)]
            )
            subj_cond = Material.subject_id == norm_res.subject_id
            if search_query:
                stmt = stmt.where(
                    or_(
                        subj_cond,
                        text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query),
                    )
                )
            else:
                stmt = stmt.where(subj_cond)
            stopword_only = False
        else:
            tokens = normalize_query_tokens(q)
            clean_words = [
                w
                for w in tokens
                if re.match(r"^[a-zа-я0-9]+$", w) and (len(w) > 1 or w in SHORT_ACADEMIC_TERMS)
            ]
            if not clean_words:
                clean_q = re.sub(r"[^\w\s]", "", q, flags=re.UNICODE)
                clean_words = [word for word in clean_q.split() if len(word) > 1]
            if not clean_words:
                return [], 0, False, True
            search_query = " & ".join([f"{word}:*" for word in clean_words])
            if norm_res.subject_id is not None:
                stmt = stmt.where(
                    or_(
                        Material.subject_id == norm_res.subject_id,
                        text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query),
                    )
                )
            else:
                stmt = stmt.where(
                    text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query)
                )
            stopword_only = all(
                len(word) <= 3 and word not in SHORT_ACADEMIC_TERMS for word in clean_words
            )

    filter_conditions = []
    if discipline:
        filter_conditions.append(
            Material.discipline.ilike(contains_pattern(discipline), escape=LIKE_ESCAPE)
        )
    if teacher:
        filter_conditions.append(
            Material.teacher.ilike(contains_pattern(teacher), escape=LIKE_ESCAPE)
        )
    if institute:
        filter_conditions.append(
            Material.institute.ilike(contains_pattern(institute), escape=LIKE_ESCAPE)
        )
    if course:
        filter_conditions.append(Material.course == course)
    if semester:
        filter_conditions.append(Material.semester == semester)
    if normalized_type:
        filter_conditions.append(Material.type == normalized_type)

    # W3-02 (B-4.5): строгое пересечение фильтров (`AND` вместо `OR`).
    if filter_conditions:
        stmt = stmt.where(and_(*filter_conditions))

    if search_query:
        stmt = stmt.order_by(
            text("ts_rank(search_tsv, to_tsquery('russian', :q)) DESC").bindparams(q=search_query),
            Material.created_at.desc(),
            Material.id.desc(),
        )
    else:
        stmt = stmt.order_by(Material.created_at.desc(), Material.id.desc())

    total = int((await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
    stmt = stmt.offset(offset).limit(page_size)
    rows = [row[0] for row in (await db.execute(stmt)).all()]
    return rows, total, stopword_only, False


async def query_chunk_candidates(
    db: AsyncSession,
    *,
    sql_text: str,
    sql_params: dict,
    query_vector: list[float],
    fts_q: str,
) -> list:
    await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    await db.execute(text("SET LOCAL hnsw.max_scan_tuples = 20000"))
    attempt = await db.execute(
        text(sql_text),
        {**sql_params, "vec": str(query_vector), "fts_q": fts_q},
    )
    return list(attempt.all())
