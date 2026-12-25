"""Сервис ИИ-поиска (RAG v2, Redis-кэш v6, singleflight, Confidence Gate, SSE).

Вынесен из `app/routers/search.py` в W5-02 (P2-03), чтобы роутер оставался
тонким HTTP-контроллером без прямого доступа к Redis/SQL/ML/LLM.
"""
from __future__ import annotations

import inspect
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from .. import ai_service, ml_rerank
from ..config import settings
from ..db import SessionLocal, get_db
from ..llm_client import provider_used
from ..ml_embed import run_ml_inference
from ..observability import StageTimer, metrics, safe_query_meta
from ..redis_client import AsyncRedisProxy
from ..repositories import search_repo
from .ai_cache import (
    AI_ANSWER_TTL_SECONDS,
    build_ai_cache_key,
    get_cached_student_profile,
    get_content_versions,
    run_singleflight,
)
from .chunk_filters import (
    build_chunk_search_sql,
    build_search_filters,
    filter_levels,
    normalize_candidate_limit,
)
from .citation_guard import validate_citations
from .extractors import strip_chunk_header
from .query_expansion import expand_search_query
from .rate_limit import ai_rate_limiter, client_ip
from .search_guard import guard_ai_query, sanitize_ai_answer
from .tg_identity import resolve_rate_limit_identity
from .student_profile import (
    load_student_profile,
    material_context,
    profile_cache_suffix,
    profile_context_line,
)
from .teacher_context import (
    build_teacher_context,
    detect_teachers,
    dossier_version,
    get_articles_for,
    load_dossier_by_pk,
    load_dossiers,
)

logger = logging.getLogger(__name__)

ANON_COOKIE = "anon_token"
redis_client = AsyncRedisProxy(use_cache=True)

NO_CONFIDENT_CONTEXT_ANSWER = (
    "В материалах библиотеки пока нет достоверной информации по этому запросу. "
    "Попробуйте переформулировать вопрос или снять часть фильтров."
)


def _predict_rerank(pairs: list[list[str]]):
    """Вызов реранкера: уважает тестовый monkeypatch `ai_service.reranker_model`."""
    patched = ai_service.__dict__.get("reranker_model")
    if patched is not None:
        return patched.predict(pairs)
    return ml_rerank.predict_rerank(pairs)


def _teachers_payload(dossiers: list[dict]) -> list[dict]:
    return [
        {
            "id": t["id"],
            "full_name": t["full_name"],
            "aliases": t.get("aliases", []),
            "department_code": t.get("department_code"),
        }
        for t in dossiers
    ]


def _sources_payload(rows: list) -> tuple[list[str], list[dict]]:
    sources: list[str] = []
    source_items: list[dict] = []
    seen_titles: set[str] = set()
    seen_ids: set[int] = set()
    for row in rows:
        title = row.title
        if title and title not in seen_titles:
            seen_titles.add(title)
            sources.append(title)
        material_id = getattr(row, "material_id", None)
        if material_id is not None and int(material_id) not in seen_ids:
            seen_ids.add(int(material_id))
            source_items.append(
                {
                    "id": int(material_id),
                    "title": title,
                    "index": len(source_items) + 1,
                }
            )
    return sources, source_items


@dataclass(slots=True)
class ChunkRow:
    """Снапшот строки чанка вне активной сессии БД."""

    material_id: int
    title: str
    content: str
    score: float
    chunk_id: int | None = None
    page_number: int | None = None
    section_heading: str | None = None


@dataclass(slots=True)
class RagPreparedContext:
    """Готовый контекст RAG v2 (все сессии БД уже закрыты)."""

    teachers_ctx: list[dict]
    articles: list[dict]
    accepted_rows: list[tuple[ChunkRow, float]]
    top_rows: list[ChunkRow]
    sources: list[str]
    source_items: list[dict]
    context_chunks: list[str]
    max_source_index: int
    teacher_ctx: str
    applied_context: dict
    requested_context: dict
    context_fallback: str
    no_confident_context: bool = False
    reranked_rows: list[tuple[ChunkRow, float]] = field(default_factory=list)
    best_rerank_score: float | None = None


def _chunk_meta_suffix(row: ChunkRow) -> str:
    parts: list[str] = []
    if row.page_number is not None and int(row.page_number) >= 1:
        parts.append(f"стр. {int(row.page_number)}")
    if row.section_heading and str(row.section_heading).strip():
        parts.append(f"раздел: {str(row.section_heading).strip()}")
    return f" ({', '.join(parts)})" if parts else ""


def format_chunk_for_rerank(row: ChunkRow) -> str:
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip()
    if title:
        return f"Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()
    return clean_body


def format_chunk_for_llm(index: int, row: ChunkRow) -> str:
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip() or "Учебный материал"
    return f"[{int(index)}] Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()


def _select_top_rows(
    accepted_rows: list[tuple[ChunkRow, float]],
    *,
    max_chunks: int,
    max_chars: int,
    max_per_material: int,
) -> list[ChunkRow]:
    selected: list[ChunkRow] = []
    per_material: dict[int, int] = {}
    used_chars = 0
    chunk_limit = max(1, int(max_chunks))
    char_budget = max(200, int(max_chars))
    mat_limit = max(1, int(max_per_material))

    for row, _score in accepted_rows:
        if len(selected) >= chunk_limit:
            break
        if per_material.get(row.material_id, 0) >= mat_limit:
            continue
        clean_len = len(strip_chunk_header(row.content)) + len(str(row.title or "")) + 32
        if selected and (used_chars + clean_len) > char_budget:
            continue
        selected.append(row)
        per_material[row.material_id] = per_material.get(row.material_id, 0) + 1
        used_chars += clean_len
    return selected


def _build_no_confident_payload(ctx: RagPreparedContext) -> dict:
    return {
        "answer": NO_CONFIDENT_CONTEXT_ANSWER,
        "sources": [],
        "source_items": [],
        "teachers": _teachers_payload(ctx.teachers_ctx),
        "knowledge_articles": [
            {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
        ],
        "applied_context": ctx.applied_context,
        "requested_context": ctx.requested_context,
        "context_fallback": "no_confident_context",
        "llm_provider": None,
        "citations_valid": [],
        "citations_stripped": [],
    }


def _sse_event(event_name: str, payload: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@asynccontextmanager
async def _open_search_db(request: Request):
    """Открывает короткую сессию БД с поддержкой `app.dependency_overrides[get_db]`."""
    override = request.app.dependency_overrides.get(get_db)
    if override is None:
        async with SessionLocal() as session:
            yield session
        return
    if inspect.isasyncgenfunction(override):
        gen = override()
        try:
            yield await gen.__anext__()
        finally:
            await gen.aclose()
        return
    if inspect.isgeneratorfunction(override):
        gen = override()
        try:
            yield next(gen)
        finally:
            gen.close()
        return
    result = override()
    if inspect.isawaitable(result):
        result = await result
    yield result


def _chunk_cache_key(row: ChunkRow) -> tuple:
    if row.chunk_id is not None:
        return ("id", int(row.chunk_id))
    return ("mc", int(row.material_id), row.content)


async def retrieve_rag_context(
    request: Request,
    q: str,
    requested,
    *,
    norm_res,
    student_profile: dict | None,
) -> RagPreparedContext:
    """Retrieval + умная лестница фолбэков + Confidence Gate (W3-02).

    Все сессии БД открываются на короткий SQL-участок и закрываются ДО любого
    ML-инференса (`USER-bge-m3`, `CrossEncoder`) и вызова LLM.
    """
    from app.services.subject_alias_cache import (
        get_cached_alias_map_if_fresh,
        resolve_subject_query,
    )

    teachers_ctx: list[dict] = []
    articles: list[dict] = []
    resolved_norm = norm_res
    alias_map = get_cached_alias_map_if_fresh()
    async with _open_search_db(request) as db:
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
                        dossier = await load_dossier_by_pk(db, requested.teacher_id)
                        teachers_ctx = [dossier] if dossier else []
                    else:
                        briefs = await detect_teachers(db, q)
                        teachers_ctx = await load_dossiers(db, briefs)
                    articles = await get_articles_for(db, q)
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
            article_scores = await run_ml_inference(_predict_rerank, article_pairs)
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
            query_vector = await run_ml_inference(ai_service.get_embedding, vec_text)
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
            async with _open_search_db(request) as db:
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
                    new_scores = await run_ml_inference(_predict_rerank, pairs)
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
        llm_kw = await ai_service.extract_search_keywords(q)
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


async def _prepare_ai_request(
    request: Request,
    *,
    q: str,
    institute_id: int | None,
    subject_id: int | None,
    teacher_id: int | None,
    material_type: str | None,
    skip_rate_limit: bool = False,
):
    anon_token = request.cookies.get(ANON_COOKIE)
    if not skip_rate_limit:
        identity = resolve_rate_limit_identity(request)
        rate_token = identity.subject_key if identity.is_verified_tg else anon_token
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

    from app.services.subject_alias_cache import (
        resolve_subject_query_sync_cached,
        resolve_subject_redirect,
    )

    if subject_id is not None:
        async with _open_search_db(request) as db:
            subject_id = await resolve_subject_redirect(db, subject_id)

    requested = build_search_filters(
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
    )
    if material_type and requested.material_type is None:
        raise HTTPException(status_code=400, detail=f"Unknown material type: {material_type}")

    norm_res = resolve_subject_query_sync_cached(q)
    cache_q = q
    if norm_res is not None and norm_res.is_pure_subject and norm_res.canonical_name:
        cache_q = norm_res.canonical_name

    async def _fetch_versions() -> tuple[str, str]:
        async with _open_search_db(request) as db:
            lib_ver = await search_repo.materials_version(db)
            dos_ver = ""
            if settings.ai_teacher_context:
                try:
                    dos_ver = await dossier_version(db)
                except Exception as e:
                    logger.warning("search/ai: версия досье недоступна: %s", e)
            return lib_ver, dos_ver

    epoch_ver, library_ver, dossier_ver = await get_content_versions(
        fetch_db_versions=_fetch_versions,
        redis=redis_client,
        include_dossier=bool(settings.ai_teacher_context),
    )

    async def _fetch_profile(token_hash: str) -> dict | None:
        async with _open_search_db(request) as db:
            return await load_student_profile(db, token_hash)

    student_profile = await get_cached_student_profile(
        anon_token, fetch_profile=_fetch_profile, redis=redis_client
    )
    profile_suffix = profile_cache_suffix(student_profile) or ":p0"
    cache_key = build_ai_cache_key(
        cache_q,
        requested.key(),
        epoch=epoch_ver,
        library_ver=library_ver,
        dossier_ver=dossier_ver,
        profile_suffix=profile_suffix,
    )
    return requested, norm_res, student_profile, cache_key


def _static_sse_response(payload: dict, *, cached: bool) -> StreamingResponse:
    meta = {
        "sources": payload.get("sources", []),
        "source_items": payload.get("source_items", []),
        "teachers": payload.get("teachers", []),
        "knowledge_articles": payload.get("knowledge_articles", []),
        "applied_context": payload.get("applied_context", {}),
        "requested_context": payload.get("requested_context", {}),
        "context_fallback": payload.get("context_fallback", "none"),
        "cached": cached,
    }
    answer = str(payload.get("answer") or "")
    done = {
        "answer": answer,
        "llm_provider": payload.get("llm_provider"),
        "citations_valid": list(payload.get("citations_valid", [])),
        "citations_stripped": list(payload.get("citations_stripped", [])),
    }

    async def _gen():
        yield _sse_event("meta", meta)
        if answer:
            yield _sse_event("delta", {"text": answer})
        yield _sse_event("done", done)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def handle_ai_search(
    request: Request,
    *,
    q: str,
    institute_id: int | None,
    subject_id: int | None,
    teacher_id: int | None,
    material_type: str | None,
    skip_rate_limit: bool = False,
) -> dict:
    refused = guard_ai_query(q)
    if refused is not None:
        return refused

    requested, norm_res, student_profile, cache_key = await _prepare_ai_request(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=skip_rate_limit,
    )

    async def _read_cached_answer() -> dict | None:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                logger.debug("search/ai: cache hit %s", safe_query_meta(q))
                return json.loads(cached)
        except Exception as e:
            logger.warning("search/ai: ошибка Redis (чтение): %s", e)
        return None

    metrics.inc_inflight()
    try:
        cached_result = await _read_cached_answer()
        if cached_result is not None:
            metrics.inc_cache("hit")
            return cached_result
        metrics.inc_cache("miss")

        async def _compute_answer() -> dict:
            ctx = await retrieve_rag_context(
                request,
                q,
                requested,
                norm_res=norm_res,
                student_profile=student_profile,
            )
            if ctx.no_confident_context:
                metrics.inc_zero_sources()
                return _build_no_confident_payload(ctx)

            with StageTimer("llm"):
                answer = await ai_service.ask_llm(
                    q,
                    ctx.context_chunks,
                    extra_instructions=ctx.teacher_ctx or None,
                    student_context=profile_context_line(student_profile),
                )
            answer = sanitize_ai_answer(answer)
            cit = validate_citations(answer, max_source_index=ctx.max_source_index)
            answer = cit.cleaned_answer
            if not ctx.sources:
                metrics.inc_zero_sources()

            result = {
                "answer": answer,
                "llm_provider": provider_used(),
                "sources": ctx.sources,
                "source_items": ctx.source_items,
                "citations_valid": list(cit.valid_indices),
                "citations_stripped": list(cit.invalid_indices),
                "teachers": _teachers_payload(ctx.teachers_ctx),
                "knowledge_articles": [
                    {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
                ],
                "applied_context": ctx.applied_context,
                "requested_context": ctx.requested_context,
                "context_fallback": ctx.context_fallback,
                "debug_context": [
                    {
                        "rerank_score": round(float(score), 4),
                        "text": strip_chunk_header(r.content)[:300],
                    }
                    for r, score in ctx.accepted_rows[: len(ctx.top_rows)]
                ]
                if settings.ai_debug_context
                else [],
            }
            try:
                await redis_client.set(
                    cache_key, json.dumps(result), ex=AI_ANSWER_TTL_SECONDS
                )
            except Exception as e:
                logger.warning("search/ai: ошибка Redis (запись): %s", e)
            return result

        return await run_singleflight(
            cache_key,
            _compute_answer,
            redis=redis_client,
            read_cache_fn=_read_cached_answer,
        )
    finally:
        metrics.dec_inflight()


async def handle_ai_search_stream(
    request: Request,
    *,
    q: str,
    institute_id: int | None,
    subject_id: int | None,
    teacher_id: int | None,
    material_type: str | None,
    skip_rate_limit: bool = False,
) -> StreamingResponse:
    refused = guard_ai_query(q)
    if refused is not None:
        return _static_sse_response(refused, cached=False)

    requested, norm_res, student_profile, cache_key = await _prepare_ai_request(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=skip_rate_limit,
    )

    stream_inflight = False
    metrics.inc_inflight()
    stream_inflight = True
    try:
        try:
            cached_raw = await redis_client.get(cache_key)
            if cached_raw:
                metrics.inc_cache("hit")
                return _static_sse_response(json.loads(cached_raw), cached=True)
        except Exception as e:
            logger.warning("search/ai/stream: ошибка Redis (чтение): %s", e)

        metrics.inc_cache("miss")
        ctx = await retrieve_rag_context(
            request,
            q,
            requested,
            norm_res=norm_res,
            student_profile=student_profile,
        )
        if ctx.no_confident_context:
            metrics.inc_zero_sources()
            return _static_sse_response(_build_no_confident_payload(ctx), cached=False)
    finally:
        if stream_inflight:
            metrics.dec_inflight()

    meta_payload = {
        "sources": ctx.sources,
        "source_items": ctx.source_items,
        "teachers": _teachers_payload(ctx.teachers_ctx),
        "knowledge_articles": [
            {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
        ],
        "applied_context": ctx.applied_context,
        "requested_context": ctx.requested_context,
        "context_fallback": ctx.context_fallback,
        "cached": False,
    }
    student_ctx_line = profile_context_line(student_profile)

    async def _stream_gen():
        metrics.inc_inflight()
        yield _sse_event("meta", meta_payload)
        parts: list[str] = []
        stream_fn = getattr(ai_service, "ask_llm_stream", None)
        try:
            with StageTimer("llm"):
                if stream_fn is not None:
                    async for piece in stream_fn(
                        q,
                        ctx.context_chunks,
                        extra_instructions=ctx.teacher_ctx or None,
                        student_context=student_ctx_line,
                    ):
                        text_piece = str(piece or "")
                        if text_piece:
                            parts.append(text_piece)
                            yield _sse_event("delta", {"text": text_piece})
                else:
                    full = await ai_service.ask_llm(
                        q,
                        ctx.context_chunks,
                        extra_instructions=ctx.teacher_ctx or None,
                        student_context=student_ctx_line,
                    )
                    text_piece = str(full or "")
                    if text_piece:
                        parts.append(text_piece)
                        yield _sse_event("delta", {"text": text_piece})
        except Exception as exc:  # noqa: BLE001 — не утекаем стеками/секретами наружу
            logger.warning("search/ai/stream: ошибка генерации: %s", type(exc).__name__)
            yield _sse_event(
                "error",
                {"message": "Не удалось завершить генерацию ответа. Попробуйте повторить запрос."},
            )
            return
        finally:
            metrics.dec_inflight()

        raw_answer = sanitize_ai_answer("".join(parts))
        cit = validate_citations(raw_answer, max_source_index=ctx.max_source_index)
        final_answer = cit.cleaned_answer
        llm_prov = provider_used()

        cache_payload = {
            "answer": final_answer,
            "llm_provider": llm_prov,
            "sources": ctx.sources,
            "source_items": ctx.source_items,
            "citations_valid": list(cit.valid_indices),
            "citations_stripped": list(cit.invalid_indices),
            "teachers": meta_payload["teachers"],
            "knowledge_articles": meta_payload["knowledge_articles"],
            "applied_context": ctx.applied_context,
            "requested_context": ctx.requested_context,
            "context_fallback": ctx.context_fallback,
            "debug_context": [
                {
                    "rerank_score": round(float(score), 4),
                    "text": strip_chunk_header(r.content)[:300],
                }
                for r, score in ctx.accepted_rows[: len(ctx.top_rows)]
            ]
            if settings.ai_debug_context
            else [],
        }
        try:
            await redis_client.set(
                cache_key, json.dumps(cache_payload), ex=AI_ANSWER_TTL_SECONDS
            )
        except Exception as e:
            logger.warning("search/ai/stream: ошибка Redis (запись): %s", e)

        yield _sse_event(
            "done",
            {
                "answer": final_answer,
                "llm_provider": llm_prov,
                "citations_valid": list(cit.valid_indices),
                "citations_stripped": list(cit.invalid_indices),
            },
        )

    return StreamingResponse(
        _stream_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
