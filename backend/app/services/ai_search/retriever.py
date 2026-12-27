"""Retrieval + умная лестница фолбэков + Confidence Gate (W3-02)."""
from __future__ import annotations

import logging
import sys

from fastapi import Request

from ... import ai_service as _ai_service
from ...config import settings
from ...ml_embed import run_ml_inference
from ...observability import StageTimer
from ...repositories import search_repo
from ..chunk_filters import (
    build_chunk_search_sql,
    filter_levels,
    normalize_candidate_limit,
)
from ..query_expansion import expand_search_query
from ..student_profile import material_context
from ..teacher_context import (
    build_teacher_context,
    detect_teachers as _detect_teachers,
    get_articles_for as _get_articles_for,
    load_dossier_by_pk as _load_dossier_by_pk,
    load_dossiers as _load_dossiers,
)
from .models import (
    ChunkRow,
    RagPreparedContext,
    _chunk_cache_key,
    _select_top_rows,
    _sources_payload,
    format_chunk_for_llm,
    format_chunk_for_rerank,
)

logger = logging.getLogger(__name__)


def _facade():
    """Возвращает модуль-фасад для совместимости с `patch.object(ai_search_service, ...)`."""
    return sys.modules.get("app.services.ai_search_service")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


class RagRetriever:
    """Инкапсулирует retrieval, rerank, лестницу фолбэков и Confidence Gate."""

    async def retrieve(
        self,
        request: Request,
        q: str,
        requested,
        *,
        norm_res,
        student_profile: dict | None,
    ) -> RagPreparedContext:
        """Выполняет retrieval и возвращает готовый контекст без открытых DB-сессий."""
        from app.services.subject_alias_cache import (
            get_cached_alias_map_if_fresh,
            resolve_subject_query,
        )

        open_db = _dep("_open_search_db", None)
        if open_db is None:
            from ..ai_search_service import _open_search_db as open_db

        detect_teachers_fn = _dep("detect_teachers", _detect_teachers)
        load_dossier_fn = _dep("load_dossier_by_pk", _load_dossier_by_pk)
        load_dossiers_fn = _dep("load_dossiers", _load_dossiers)
        get_articles_fn = _dep("get_articles_for", _get_articles_for)
        ai_svc = _dep("ai_service", _ai_service)

        from ..ai_search_service import _predict_rerank as default_rerank

        predict_rerank_fn = _dep("_predict_rerank", default_rerank)

        teachers_ctx: list[dict] = []
        articles: list[dict] = []
        resolved_norm = norm_res
        alias_map = get_cached_alias_map_if_fresh()
        async with open_db(request) as db:
            if resolved_norm is None or resolved_norm.match_kind == "none":
                try:
                    resolved_norm = await resolve_subject_query(db, q, trgm_threshold=0.62)
                except Exception as e:
                    logger.warning("search/ai: резолв синонимов недоступен: %s", e)
                alias_map = get_cached_alias_map_if_fresh() or alias_map
            if settings.ai_teacher_context:
                try:
                    with StageTimer("db"):
                        if requested.teacher_id is not None:
                            dossier = await load_dossier_fn(db, requested.teacher_id)
                            teachers_ctx = [dossier] if dossier else []
                        else:
                            briefs = await detect_teachers_fn(db, q)
                            teachers_ctx = await load_dossiers_fn(db, briefs)
                        articles = await get_articles_fn(db, q)
                except Exception as e:
                    logger.warning("search/ai: контекст знаний недоступен: %s", e)

        expanded = expand_search_query(q, alias_map or {}, pre_resolved=resolved_norm)
        threshold = float(settings.ai_rerank_min_score)

        if articles:
            article_pairs = [
                [
                    q,
                    f"Статья: {str(a.get('title') or '').strip()}\n{str(a.get('snippet') or '').strip()}".strip(),
                ]
                for a in articles
            ]
            with StageTimer("rerank"):
                article_scores = await run_ml_inference(predict_rerank_fn, article_pairs)
            filtered_articles = [
                (a, float(sc))
                for a, sc in zip(articles, article_scores)
                if float(sc) >= threshold
            ]
            filtered_articles.sort(key=lambda item: item[1], reverse=True)
            articles = [a for a, _sc in filtered_articles]

        levels = filter_levels(requested)
        candidate_limit = normalize_candidate_limit(getattr(settings, "ai_rerank_candidates", None))
        scored_cache: dict[tuple, float] = {}
        material_meta: dict[int, tuple[int | None, int | None]] = {}

        async def _run_ladder(vec_text: str, fts_q: str):
            with StageTimer("embed"):
                query_vector = await run_ml_inference(ai_svc.get_embedding, vec_text)
            best_applied = requested
            best_fallback = "none" if requested.is_empty else "global"
            best_accepted: list[tuple[ChunkRow, float]] = []
            best_reranked: list[tuple[ChunkRow, float]] = []
            last_reranked: list[tuple[ChunkRow, float]] = []
            max_rerank_score: float | None = None

            for level_filters, level_name in levels:
                sql_text, sql_params = build_chunk_search_sql(
                    level_filters,
                    candidate_limit=candidate_limit,
                )
                level_rows: list[ChunkRow] = []
                async with open_db(request) as db:
                    with StageTimer("db"):
                        attempt_rows = await search_repo.query_chunk_candidates(
                            db,
                            sql_text=sql_text,
                            sql_params=sql_params,
                            query_vector=query_vector,
                            fts_q=fts_q,
                        )
                    if attempt_rows:
                        level_rows = [
                            ChunkRow(
                                material_id=int(r.material_id),
                                title=str(getattr(r, "title", "") or ""),
                                content=str(getattr(r, "content", "") or ""),
                                score=float(getattr(r, "score", 0.0) or 0.0),
                                chunk_id=(
                                    int(r.chunk_id)
                                    if getattr(r, "chunk_id", None) is not None
                                    else None
                                ),
                                page_number=(
                                    int(r.page_number)
                                    if getattr(r, "page_number", None) is not None
                                    else None
                                ),
                                section_heading=(
                                    str(r.section_heading)
                                    if getattr(r, "section_heading", None)
                                    else None
                                ),
                            )
                            for r in attempt_rows
                        ]
                        if student_profile:
                            missing_ids = [
                                row.material_id
                                for row in level_rows
                                if row.material_id not in material_meta
                            ]
                            if missing_ids:
                                fetched = await material_context(db, missing_ids)
                                material_meta.update(fetched)

                if not level_rows:
                    continue

                unscored_rows: list[ChunkRow] = []
                unscored_keys: list[tuple] = []
                seen_unscored: set[tuple] = set()
                for row in level_rows:
                    ck = _chunk_cache_key(row)
                    if ck not in scored_cache and ck not in seen_unscored:
                        seen_unscored.add(ck)
                        unscored_rows.append(row)
                        unscored_keys.append(ck)

                if unscored_rows:
                    pairs = [[q, format_chunk_for_rerank(r)] for r in unscored_rows]
                    with StageTimer("rerank"):
                        new_scores = await run_ml_inference(predict_rerank_fn, pairs)
                    for ck, sc in zip(unscored_keys, new_scores):
                        scored_cache[ck] = float(sc)

                reranked_rows = sorted(
                    ((row, scored_cache[_chunk_cache_key(row)]) for row in level_rows),
                    key=lambda item: item[1],
                    reverse=True,
                )

                if student_profile:
                    boosted = []
                    for row, score in reranked_rows:
                        inst_id, course = material_meta.get(row.material_id, (None, None))
                        bonus = 0.0
                        if student_profile.get("institute_id") and inst_id == student_profile["institute_id"]:
                            bonus += 0.03
                        if student_profile.get("course") and course == student_profile["course"]:
                            bonus += 0.02
                        boosted.append((row, score, bonus))
                    boosted.sort(key=lambda item: item[1] + item[2], reverse=True)
                    reranked_rows = [(row, score) for row, score, _bonus in boosted]

                if reranked_rows:
                    last_reranked = reranked_rows
                    top_step_score = float(reranked_rows[0][1])
                    max_rerank_score = (
                        top_step_score
                        if max_rerank_score is None
                        else max(max_rerank_score, top_step_score)
                    )

                level_accepted = [
                    (row, float(score))
                    for row, score in reranked_rows
                    if float(score) >= threshold
                ]
                if level_accepted:
                    best_accepted = level_accepted
                    best_reranked = reranked_rows
                    best_applied = level_filters
                    best_fallback = level_name
                    break

                logger.debug(
                    "search/ai: ступень %s дала %d чанков, но все ниже порога %.3f — расширяем",
                    level_name,
                    len(level_rows),
                    threshold,
                )

            return (
                best_accepted,
                best_applied,
                best_fallback,
                (best_reranked or last_reranked),
                max_rerank_score,
            )

        accepted_rows, applied, context_fallback, reranked_candidates, best_rerank_score = (
            await _run_ladder(expanded.embedding_text, expanded.fts_query)
        )

        if not accepted_rows and settings.ai_llm_keyword_fallback:
            llm_kw = await ai_svc.extract_search_keywords(q)
            llm_expanded = expand_search_query(llm_kw, alias_map or {})
            (
                accepted_rows,
                applied,
                context_fallback,
                reranked_candidates,
                best_rerank_score,
            ) = await _run_ladder(llm_kw, llm_expanded.fts_query)

        applied_context = applied.as_dict()
        requested_context = requested.as_dict()

        if context_fallback != ("none" if requested.is_empty else "global"):
            logger.debug("search/ai: фильтры дерева %s → ступень %s", requested.key(), context_fallback)

        if not accepted_rows and not teachers_ctx and not articles:
            return RagPreparedContext(
                teachers_ctx=teachers_ctx,
                articles=articles,
                accepted_rows=[],
                top_rows=[],
                sources=[],
                source_items=[],
                context_chunks=[],
                max_source_index=0,
                teacher_ctx="",
                applied_context=applied_context,
                requested_context=requested_context,
                context_fallback="no_confident_context",
                no_confident_context=True,
                reranked_rows=reranked_candidates,
                best_rerank_score=best_rerank_score,
            )

        top_rows = _select_top_rows(
            accepted_rows,
            max_chunks=int(getattr(settings, "ai_rag_top_chunks", 6) or 6),
            max_chars=int(getattr(settings, "ai_rag_max_context_chars", 6000) or 6000),
            max_per_material=int(getattr(settings, "ai_rag_max_chunks_per_material", 3) or 3),
        )
        sources, source_items = _sources_payload(top_rows)
        index_by_material = {item["id"]: item["index"] for item in source_items}
        context_chunks = [
            format_chunk_for_llm(index_by_material.get(r.material_id, pos + 1), r)
            for pos, r in enumerate(top_rows)
        ]
        next_index = len(source_items)
        for article in articles:
            next_index += 1
            context_chunks.append(
                f"[{next_index}] Статья: {article['title']}\n{article['snippet']}"
            )

        return RagPreparedContext(
            teachers_ctx=teachers_ctx,
            articles=articles,
            accepted_rows=accepted_rows,
            top_rows=top_rows,
            sources=sources,
            source_items=source_items,
            context_chunks=context_chunks,
            max_source_index=next_index,
            teacher_ctx=build_teacher_context(teachers_ctx),
            applied_context=applied_context,
            requested_context=requested_context,
            context_fallback=context_fallback,
            no_confident_context=False,
            reranked_rows=reranked_candidates,
            best_rerank_score=best_rerank_score,
        )


async def retrieve_rag_context(
    request: Request,
    q: str,
    requested,
    *,
    norm_res,
    student_profile: dict | None,
) -> RagPreparedContext:
    """Точка входа retrieval для фасада `ai_search_service`."""
    return await RagRetriever().retrieve(
        request,
        q,
        requested,
        norm_res=norm_res,
        student_profile=student_profile,
    )
