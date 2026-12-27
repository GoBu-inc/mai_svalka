"""Оркестрация JSON-поиска `/search/ai`: rate-limit, кэш v6, singleflight, LLM."""
from __future__ import annotations

import json
import logging
import sys

from fastapi import HTTPException, Request

from ... import ai_service as _ai_service
from ...config import settings
from ...llm_client import provider_used as _provider_used
from ...observability import StageTimer, metrics, safe_query_meta
from ...repositories import search_repo
from ..ai_cache import (
    AI_ANSWER_TTL_SECONDS,
    build_ai_cache_key,
    get_cached_student_profile as _get_cached_student_profile,
    get_content_versions as _get_content_versions,
    run_singleflight as _run_singleflight,
)
from ..chunk_filters import build_search_filters
from ..citation_guard import validate_citations
from ..extractors import strip_chunk_header
from ..rate_limit import ai_rate_limiter
from ..search_guard import guard_ai_query, sanitize_ai_answer
from ..student_profile import (
    load_student_profile,
    profile_cache_suffix,
    profile_context_line,
)
from ..teacher_context import dossier_version
from ..tg_identity import resolve_rate_limit_identity
from .models import (
    ANON_COOKIE,
    _build_no_confident_payload,
    _teachers_payload,
)
from .retriever import retrieve_rag_context as _retrieve_rag_context

logger = logging.getLogger(__name__)


def _facade():
    return sys.modules.get("app.services.ai_search_service")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


class AiSearchOrchestrator:
    """Подготовка запроса, singleflight и формирование ответа RAG v2."""

    async def prepare_request(
        self,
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

        open_db = _dep("_open_search_db", None)
        if open_db is None:
            from ..ai_search_service import _open_search_db as open_db

        redis_client = _dep("redis_client", None)
        if redis_client is None:
            from ..ai_search_service import redis_client
        get_versions_fn = _dep("get_content_versions", _get_content_versions)
        get_profile_fn = _dep("get_cached_student_profile", _get_cached_student_profile)

        if subject_id is not None:
            async with open_db(request) as db:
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
            async with open_db(request) as db:
                lib_ver = await search_repo.materials_version(db)
                dos_ver = ""
                if settings.ai_teacher_context:
                    try:
                        dos_ver = await dossier_version(db)
                    except Exception as e:
                        logger.warning("search/ai: версия досье недоступна: %s", e)
                return lib_ver, dos_ver

        epoch_ver, library_ver, dossier_ver = await get_versions_fn(
            fetch_db_versions=_fetch_versions,
            redis=redis_client,
            include_dossier=bool(settings.ai_teacher_context),
        )

        async def _fetch_profile(token_hash: str) -> dict | None:
            async with open_db(request) as db:
                return await load_student_profile(db, token_hash)

        student_profile = await get_profile_fn(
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

    async def handle_search(
        self,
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

        prepare_fn = _dep("_prepare_ai_request", self.prepare_request)
        requested, norm_res, student_profile, cache_key = await prepare_fn(
            request,
            q=q,
            institute_id=institute_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
            material_type=material_type,
            skip_rate_limit=skip_rate_limit,
        )

        redis_client = _dep("redis_client", None)
        if redis_client is None:
            from ..ai_search_service import redis_client
        retrieve_fn = _dep("retrieve_rag_context", _retrieve_rag_context)
        singleflight_fn = _dep("run_singleflight", _run_singleflight)
        provider_fn = _dep("provider_used", _provider_used)
        ai_svc = _dep("ai_service", _ai_service)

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
                ctx = await retrieve_fn(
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
                    answer = await ai_svc.ask_llm(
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
                    "llm_provider": provider_fn(),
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

            return await singleflight_fn(
                cache_key,
                _compute_answer,
                redis=redis_client,
                read_cache_fn=_read_cached_answer,
            )
        finally:
            metrics.dec_inflight()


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
    return await AiSearchOrchestrator().prepare_request(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=skip_rate_limit,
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
    return await AiSearchOrchestrator().handle_search(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=skip_rate_limit,
    )
