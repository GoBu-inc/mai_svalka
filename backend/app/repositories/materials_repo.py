"""Репозиторий материалов (`/materials/*`)."""
from __future__ import annotations

import re

from sqlalchemy import Float, Integer, column, func, select, text, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Material, MaterialFile
from ..services.applicability_service import (
    acquire_material_lock_async,
    refresh_material_applicability_async,
)
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.outbox import stage_index_material
from ..services.query_expansion import (
    EXACT_STUDENT_ABBREVIATIONS,
    PREFIX_STUDENT_ABBREVIATIONS,
    QUERY_STOP_WORDS,
    expand_search_query,
)

_EXTRA_STOP_WORDS: frozenset[str] = QUERY_STOP_WORDS | frozenset(
    {"к", "о", "об", "курс", "курса", "курсу", "курсом", "курсе", "год", "семестр"}
)
_COURSE_IN_QUERY_RE = re.compile(
    r"\b([1-6])\s*(?:-\s*[йея]|й)?\s*курс[аеу]?\b", re.IGNORECASE
)
_SAFE_FTS_TOKEN_RE = re.compile(r"[a-zа-я0-9]+")


def _parse_search_terms(raw: str) -> tuple[str, int | None, list[list[str]], list[str]]:
    """Извлекает `N курс`, очищает предлоги/стоп-слова и строит группы синонимов."""
    course_match = _COURSE_IN_QUERY_RE.search(raw)
    inferred_course = int(course_match.group(1)) if course_match else None
    cleaned_q = re.sub(r"\s+", " ", _COURSE_IN_QUERY_RE.sub(" ", raw)).strip()
    words = re.findall(r"[а-яёa-z0-9]+", cleaned_q.lower().replace("ё", "е"))

    term_groups: list[list[str]] = []
    flat_terms: list[str] = []
    seen_flat: set[str] = set()
    for word in words:
        if word in _EXTRA_STOP_WORDS:
            continue
        if inferred_course is not None and word == str(inferred_course):
            continue
        if not _SAFE_FTS_TOKEN_RE.fullmatch(word):
            continue
        group: list[str] = [word]
        exact = EXACT_STUDENT_ABBREVIATIONS.get(word)
        if exact and _SAFE_FTS_TOKEN_RE.fullmatch(exact) and exact not in group:
            group.append(exact)
        else:
            for prefix, stem in PREFIX_STUDENT_ABBREVIATIONS.items():
                if word.startswith(prefix) and _SAFE_FTS_TOKEN_RE.fullmatch(stem):
                    if stem not in group:
                        group.append(stem)
                    break
        if len(term_groups) < 8:
            term_groups.append(group)
        for item in group:
            if item not in seen_flat and len(flat_terms) < 10:
                seen_flat.add(item)
                flat_terms.append(item)
    return cleaned_q, inferred_course, term_groups, flat_terms


def build_materials_relevance_order(
    *,
    q_text: str,
    fts_query: str | None = None,
    plain_text: str | None = None,
    matched_subject_id: int | None = None,
    canon_lower: str | None = None,
    scope_subq=None,
    inferred_course: int | None = None,
):
    """Строит SQL-выражение релевантности для `GET /materials?sort=relevance` (W3-03 / P1-18)."""
    q_lower = str(q_text or "").strip().lower()
    params: dict[str, object] = {
        "rel_q_lower": q_lower,
        "rel_q_pat": contains_pattern(q_lower),
    }
    terms: list[str] = [
        "CASE WHEN lower(coalesce(materials.title, '')) = :rel_q_lower THEN 10.0 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.title, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 3.0 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.discipline, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.teacher, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 3.5 ELSE 0.0 END",
        "2.5 * similarity(lower(coalesce(materials.title, '')), :rel_q_lower)",
    ]
    if matched_subject_id is not None:
        terms.append("CASE WHEN materials.subject_id = :rel_sid THEN 5.0 ELSE 0.0 END")
        params["rel_sid"] = int(matched_subject_id)
    if inferred_course is not None:
        terms.append("CASE WHEN materials.course = :rel_inferred_course THEN 4.0 ELSE 0.0 END")
        params["rel_inferred_course"] = int(inferred_course)
    canon_clean = str(canon_lower or "").strip().lower()
    if canon_clean and canon_clean != q_lower:
        params["rel_canon_lower"] = canon_clean
        params["rel_canon_pat"] = contains_pattern(canon_clean)
        terms.extend(
            [
                "CASE WHEN lower(coalesce(materials.title, '')) = :rel_canon_lower THEN 9.0 ELSE 0.0 END",
                "CASE WHEN lower(coalesce(materials.title, '')) LIKE :rel_canon_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
                "CASE WHEN lower(coalesce(materials.discipline, '')) LIKE :rel_canon_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
                "1.5 * similarity(lower(coalesce(materials.title, '')), :rel_canon_lower)",
            ]
        )
    if fts_query:
        params["rel_fts_q"] = fts_query
        terms.extend(
            [
                "CASE WHEN to_tsvector('russian', coalesce(materials.title, '')) @@ to_tsquery('russian', :rel_fts_q) THEN 3.5 ELSE 0.0 END",
                "CASE WHEN to_tsvector('russian', coalesce(materials.discipline, '')) @@ to_tsquery('russian', :rel_fts_q) THEN 2.0 ELSE 0.0 END",
                "4.0 * ts_rank_cd(materials.search_tsv, to_tsquery('russian', :rel_fts_q), 32)",
                "0.25 * LEAST(ts_rank_cd(materials.search_tsv, to_tsquery('russian', :rel_fts_q)), 10.0)",
            ]
        )
    plain_clean = str(plain_text or "").strip()
    if plain_clean:
        params["rel_plain_q"] = plain_clean
        terms.extend(
            [
                "CASE WHEN to_tsvector('russian', coalesce(materials.title, '')) @@ plainto_tsquery('russian', :rel_plain_q) THEN 2.0 ELSE 0.0 END",
                "2.0 * ts_rank_cd(materials.search_tsv, plainto_tsquery('russian', :rel_plain_q), 32)",
            ]
        )
    sql_expr = "(" + " + ".join(terms) + ")"
    if scope_subq is not None:
        sql_expr = (
            f"({sql_expr} + "
            "CASE _ms.rank_tier WHEN 1 THEN 1.2 WHEN 2 THEN 0.8 WHEN 3 THEN 0.4 ELSE 0.0 END + "
            "COALESCE(_ms.relevance_score, 0.0) * 0.3)"
        )
    return text(f"{sql_expr} DESC").bindparams(**params)


async def get_material_with_files(db: AsyncSession, material_id: int) -> Material | None:
    result = await db.execute(
        select(Material)
        .where(Material.id == material_id)
        .options(selectinload(Material.files))
    )
    return result.scalar_one_or_none()


async def get_material(db: AsyncSession, material_id: int) -> Material | None:
    return await db.get(Material, material_id)


async def get_material_files(db: AsyncSession, material_id: int) -> list[MaterialFile]:
    result = await db.execute(
        select(MaterialFile)
        .where(MaterialFile.material_id == material_id)
        .order_by(MaterialFile.id)
    )
    return list(result.scalars().all())


def _apply_q_filter(base_stmt, q_str: str, fts_expr: str | None, sid: int | None):
    pattern = contains_pattern(q_str)
    q_branches = [
        select(Material.id).where(Material.title.ilike(pattern, escape=LIKE_ESCAPE)),
        select(Material.id).where(Material.teacher.ilike(pattern, escape=LIKE_ESCAPE)),
        select(Material.id).where(Material.discipline.ilike(pattern, escape=LIKE_ESCAPE)),
    ]
    if sid is not None:
        q_branches.append(select(Material.id).where(Material.subject_id == sid))
    if fts_expr:
        q_branches.append(
            select(Material.id).where(
                text("search_tsv @@ to_tsquery('russian', :fts_q)").bindparams(fts_q=fts_expr)
            )
        )
    q_candidates = union(*q_branches).subquery("q_candidates")
    return base_stmt.where(Material.id.in_(select(q_candidates.c.id)))


async def _exec_paged_materials(
    db: AsyncSession, stmt, order_clauses: tuple, *, page: int, page_size: int
) -> tuple[list[Material], int]:
    paged_stmt = (
        stmt.add_columns(func.count().over().label("_total"))
        .order_by(*order_clauses)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result_rows = (await db.execute(paged_stmt)).all()
    if result_rows:
        return [row[0] for row in result_rows], int(result_rows[0][1] or 0)
    if page > 1:
        total = int(
            (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
        )
        return [], total
    return [], 0


async def list_materials(
    db: AsyncSession,
    *,
    q: str | None,
    status: str | None,
    normalized_type: str | None,
    institute_id: int | None,
    subject_id: int | None,
    no_subject: bool,
    teacher_id: int | None,
    group_id: int | None,
    scope_mode: str,
    include_all_institutes: bool,
    course: int | None,
    effective_sort: str,
    page: int,
    page_size: int,
    is_admin_pending: bool,
) -> tuple[list[Material], int]:
    has_q = bool(q and q.strip())
    base_stmt = select(Material)
    if not is_admin_pending:
        base_stmt = base_stmt.where(Material.moderation_status == "approved")

    if status:
        base_stmt = base_stmt.where(Material.status == status)
    if normalized_type:
        base_stmt = base_stmt.where(Material.type == normalized_type)

    scope_subq = None
    if institute_id is not None:
        from app.services.material_scope import (
            build_institute_material_ids_sql,
            is_applicability_scope_enabled,
        )

        if is_applicability_scope_enabled() and not is_admin_pending:
            scope_sql = build_institute_material_ids_sql(
                scope_mode=scope_mode,  # type: ignore[arg-type]
                include_all_institutes=include_all_institutes,
                group_id=group_id,
            )
            params_scope: dict = {"scope_inst_id": institute_id}
            if group_id is not None and scope_mode == "applicable":
                params_scope["scope_group_id"] = group_id
            scope_subq = (
                text(scope_sql)
                .columns(
                    column("material_id", Integer),
                    column("rank_tier", Integer),
                    column("relevance_score", Float),
                )
                .bindparams(**params_scope)
                .subquery("_ms")
            )
            base_stmt = base_stmt.join(scope_subq, Material.id == scope_subq.c.material_id)
        else:
            base_stmt = base_stmt.where(Material.institute_id == institute_id)
    elif group_id is not None and not is_admin_pending:
        from app.services.material_scope import (
            build_group_only_material_ids_sql,
            is_applicability_scope_enabled,
        )

        if is_applicability_scope_enabled():
            g_sql = build_group_only_material_ids_sql()
            scope_subq = (
                text(g_sql)
                .columns(
                    column("material_id", Integer),
                    column("rank_tier", Integer),
                    column("relevance_score", Float),
                )
                .bindparams(scope_group_id=group_id)
                .subquery("_ms")
            )
            base_stmt = base_stmt.join(scope_subq, Material.id == scope_subq.c.material_id)

    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        base_stmt = base_stmt.where(Material.subject_id == subject_id)
    if no_subject:
        base_stmt = base_stmt.where(Material.subject_id.is_(None))
    if teacher_id is not None:
        base_stmt = base_stmt.where(Material.teacher_id == teacher_id)
    if course is not None:
        base_stmt = base_stmt.where(Material.course == course)

    rel_q_text: str | None = None
    rel_fts_query: str | None = None
    rel_plain_text: str | None = None
    rel_matched_subject_id: int | None = None
    rel_canon_lower: str | None = None
    soft_course: int | None = None
    candidate_stmts: list = [base_stmt]

    if has_q:
        from app.services.subject_alias_cache import resolve_subject_query

        raw = q.strip()
        cleaned_q, inferred_course, term_groups, flat_terms = _parse_search_terms(raw)
        effective_q = cleaned_q or raw
        norm_res = await resolve_subject_query(db, effective_q, trgm_threshold=0.62)
        soft_course = inferred_course if (course is None and inferred_course is not None) else None

        if norm_res.is_pure_subject and norm_res.subject_id is not None and norm_res.canonical_name:
            canon_pattern = contains_pattern(norm_res.canonical_name)
            safe_canon_terms = [
                t for t in dict.fromkeys(norm_res.fts_terms) if _SAFE_FTS_TOKEN_RE.fullmatch(t)
            ]
            canon_branches = [
                select(Material.id).where(Material.subject_id == norm_res.subject_id),
                select(Material.id).where(Material.title.ilike(canon_pattern, escape=LIKE_ESCAPE)),
                select(Material.id).where(Material.discipline.ilike(canon_pattern, escape=LIKE_ESCAPE)),
            ]
            canon_fts = " & ".join(safe_canon_terms) if safe_canon_terms else None
            if canon_fts:
                canon_branches.append(
                    select(Material.id).where(
                        text("search_tsv @@ to_tsquery('russian', :fts_q)").bindparams(fts_q=canon_fts)
                    )
                )
            q_candidates = union(*canon_branches).subquery("q_candidates")
            pure_stmt = base_stmt.where(Material.id.in_(select(q_candidates.c.id)))
            candidate_stmts = (
                [pure_stmt.where(Material.course == soft_course), pure_stmt]
                if soft_course is not None
                else [pure_stmt]
            )
            rel_q_text = norm_res.canonical_name
            rel_plain_text = norm_res.canonical_name
            rel_fts_query = canon_fts
            rel_matched_subject_id = norm_res.subject_id
            rel_canon_lower = norm_res.canonical_name.lower()
        else:
            expanded = expand_search_query(effective_q, pre_resolved=norm_res)
            or_terms = [
                t
                for t in dict.fromkeys(flat_terms + list(norm_res.fts_terms))
                if _SAFE_FTS_TOKEN_RE.fullmatch(t)
            ][:10]
            or_fts = " | ".join(or_terms) if or_terms else None
            rank_fts_terms = [
                t
                for t in dict.fromkeys(or_terms + list(expanded.fts_terms))
                if _SAFE_FTS_TOKEN_RE.fullmatch(t)
            ][:10]

            if len(term_groups) >= 2:
                and_fts = " & ".join(
                    f"({' | '.join(g)})" if len(g) > 1 else g[0] for g in term_groups
                )
                and_stmt = _apply_q_filter(base_stmt, effective_q, and_fts, norm_res.subject_id)
                or_stmt = _apply_q_filter(base_stmt, effective_q, or_fts, norm_res.subject_id)
                if soft_course is not None:
                    candidate_stmts = [
                        and_stmt.where(Material.course == soft_course),
                        and_stmt,
                        or_stmt.where(Material.course == soft_course),
                        or_stmt,
                    ]
                else:
                    candidate_stmts = [and_stmt, or_stmt]
            elif not cleaned_q and soft_course is not None:
                candidate_stmts = [base_stmt.where(Material.course == soft_course), base_stmt]
            else:
                single_stmt = _apply_q_filter(base_stmt, effective_q, or_fts, norm_res.subject_id)
                candidate_stmts = (
                    [single_stmt.where(Material.course == soft_course), single_stmt]
                    if soft_course is not None
                    else [single_stmt]
                )

            rel_q_text = effective_q
            rel_plain_text = effective_q
            rel_fts_query = " | ".join(rank_fts_terms) if rank_fts_terms else None
            rel_matched_subject_id = norm_res.subject_id
            rel_canon_lower = norm_res.canonical_name.lower() if norm_res.canonical_name else None

    if effective_sort == "relevance":
        if has_q and rel_q_text:
            rel_order = build_materials_relevance_order(
                q_text=rel_q_text,
                fts_query=rel_fts_query,
                plain_text=rel_plain_text,
                matched_subject_id=rel_matched_subject_id,
                canon_lower=rel_canon_lower,
                scope_subq=scope_subq,
                inferred_course=soft_course,
            )
            order_clauses: tuple = (
                rel_order,
                Material.score.desc(),
                Material.downloads.desc(),
                Material.created_at.desc(),
                Material.id.desc(),
            )
        elif scope_subq is not None:
            order_clauses = (
                scope_subq.c.rank_tier.asc(),
                scope_subq.c.relevance_score.desc(),
                Material.score.desc(),
                Material.downloads.desc(),
                Material.created_at.desc(),
                Material.id.desc(),
            )
        else:
            order_clauses = (Material.score.desc(), Material.id.desc())
    elif effective_sort == "score":
        order_clauses = (Material.score.desc(), Material.id.desc())
    elif effective_sort == "downloads":
        order_clauses = (Material.downloads.desc(), Material.id.desc())
    else:
        order_clauses = (Material.created_at.desc(), Material.id.desc())

    for cand_stmt in candidate_stmts:
        rows, total = await _exec_paged_materials(
            db, cand_stmt, order_clauses, page=page, page_size=page_size
        )
        if rows or total > 0:
            return rows, total
    return [], 0


async def chunk_counts(db: AsyncSession, material_ids: list[int]) -> dict[int, int]:
    if not material_ids:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT material_id, count(*) FROM document_chunks "
                "WHERE material_id = ANY(:ids) GROUP BY material_id"
            ),
            {"ids": material_ids},
        )
    ).all()
    return {int(mid): int(count) for mid, count in rows}


async def get_teacher_origin_info(
    db: AsyncSession, teacher_id: int | None
) -> tuple[int | None, int | None]:
    """Возвращает `(department_id, institute_id)` верифицированного преподавателя."""
    if teacher_id is None:
        return None, None
    row = (
        await db.execute(
            text(
                "SELECT t.department_id, d.institute_id "
                "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                "WHERE t.id = :tid"
            ),
            {"tid": int(teacher_id)},
        )
    ).first()
    if row is None:
        return None, None
    return (
        int(row[0]) if row[0] is not None else None,
        int(row[1]) if row[1] is not None else None,
    )


async def lock_material_tx(db: AsyncSession, material_id: int) -> None:
    """Берёт `pg_advisory_xact_lock(:mid)` ДО любого `UPDATE materials`/`flush()` (защита от deadlock)."""
    await acquire_material_lock_async(db, material_id)


async def validate_origin_links(
    db: AsyncSession,
    *,
    origin_institute_id: int | None = None,
    origin_department_id: int | None = None,
    origin_teacher_id: int | None = None,
) -> str | None:
    """Проверяет существование явно переданных FK `origin_*` (422 вместо 500 IntegrityError)."""
    checks = (
        ("origin_institute_id", origin_institute_id, "SELECT 1 FROM institutes WHERE id = :id"),
        ("origin_department_id", origin_department_id, "SELECT 1 FROM departments WHERE id = :id"),
        ("origin_teacher_id", origin_teacher_id, "SELECT 1 FROM teachers WHERE id = :id"),
    )
    for field_name, value, sql in checks:
        if value is None:
            continue
        exists = (await db.execute(text(sql), {"id": int(value)})).scalar_one_or_none()
        if exists is None:
            return f"Invalid {field_name}: {int(value)} not found"
    return None


async def sync_origin_fields_on_patch(
    db: AsyncSession,
    material: Material,
    update_data: dict,
    *,
    prev_teacher_id: int | None,
) -> None:
    """Синхронизирует `origin_*` при `PATCH /materials/{mid}` без `COALESCE` из `subjects.department_id`."""
    if "origin_group_code" in update_data:
        raw_gc = str(material.origin_group_code or "").strip()
        material.origin_group_code = raw_gc[:40] or None

    if (
        ("institute_id" in update_data or "institute" in update_data)
        and "origin_institute_id" not in update_data
    ):
        material.origin_institute_id = material.institute_id

    if (
        ("teacher_id" in update_data or "teacher" in update_data)
        and "origin_teacher_id" not in update_data
    ):
        material.origin_teacher_id = material.teacher_id
        _old_dept, old_t_inst = await get_teacher_origin_info(db, prev_teacher_id)
        new_t_dept, new_t_inst = await get_teacher_origin_info(db, material.teacher_id)
        if "origin_department_id" not in update_data:
            material.origin_department_id = new_t_dept
        if (
            "origin_institute_id" not in update_data
            and material.institute_id is None
            and not material.origin_group_code
        ):
            if (
                material.origin_institute_id is None
                or (old_t_inst is not None and material.origin_institute_id == old_t_inst)
            ):
                material.origin_institute_id = new_t_inst


async def commit_material(
    db: AsyncSession, *, refresh_applicability_for: int | None = None
) -> None:
    if refresh_applicability_for is not None:
        mid = int(refresh_applicability_for)
        await acquire_material_lock_async(db, mid)
        await db.flush()
        await refresh_material_applicability_async(db, mid, recompute_centroid=None)
    await db.commit()


async def close_session(db: AsyncSession) -> None:
    await db.close()


async def get_file_with_material_by_id(
    db: AsyncSession, file_id: int
) -> tuple[MaterialFile, Material] | None:
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.id == file_id)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def get_file_with_material_by_key(
    db: AsyncSession, key: str
) -> tuple[MaterialFile, Material] | None:
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.storage_key == key)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def get_file_with_material_by_pair(
    db: AsyncSession, material_id: int, file_id: int
) -> tuple[MaterialFile, Material] | None:
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.id == file_id, MaterialFile.material_id == material_id)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def get_user_vote(db: AsyncSession, material_id: int, token_hash: str) -> int:
    vote_val = (
        await db.execute(
            text("SELECT value FROM votes WHERE material_id = :mid AND token_hash = :th"),
            {"mid": material_id, "th": token_hash},
        )
    ).scalar_one_or_none()
    return int(vote_val) if vote_val is not None else 0


async def increment_views_raw(db: AsyncSession, material_id: int) -> None:
    # W1-03 (B-4.4): сырой SQL не меняет `materials.updated_at` и не сбрасывает кэш `/search/ai`.
    await db.execute(
        text("UPDATE materials SET views = views + 1 WHERE id = :id"),
        {"id": material_id},
    )
    await db.commit()


async def stage_reprocess_files(
    db: AsyncSession, material: Material, indexable_files: list[MaterialFile]
) -> list[str]:
    # W1-04 (B-2.1/B-2.2): статус `processing` и события `outbox_events` фиксируются
    # одной транзакцией; недоступность Redis не теряет задачу и не даёт 503.
    from ..services import extractors

    material.status = "processing"
    material.error_message = None
    material.indexing_notice_code = None
    queued: list[str] = []
    for f in indexable_files:
        kind = extractors.detect_kind(f.filename, f.mime_type)
        if kind == extractors.KIND_OTHER and getattr(f, "original_ext", None):
            kind = extractors.detect_kind(f"file.{str(f.original_ext).lstrip('.')}", f.mime_type)
        await stage_index_material(
            db,
            material_id=int(material.id),
            storage_key=str(f.storage_key),
            queue=extractors.resolve_bulk_queue(kind),
            file_id=(int(f.id) if getattr(f, "id", None) is not None else None),
        )
        queued.append(f.filename)
    await db.commit()
    return queued
