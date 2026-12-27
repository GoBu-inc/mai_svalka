"""Тонкий фасад сервиса ИИ-поиска (обратная совместимость и lazy lookup для тестов).

Реализация вынесена в пакет `app.services.ai_search` (Трек C).
"""
from __future__ import annotations

import inspect
from contextlib import asynccontextmanager

from fastapi import Request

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
from .ai_search import (
    ANON_COOKIE,
    NO_CONFIDENT_CONTEXT_ANSWER,
    AiSearchOrchestrator,
    ChunkRow,
    RagPreparedContext,
    RagRetriever,
    SseStreamRenderer,
    _build_no_confident_payload,
    _chunk_cache_key,
    _chunk_meta_suffix,
    _prepare_ai_request,
    _select_top_rows,
    _sources_payload,
    _sse_event,
    _static_sse_response,
    _teachers_payload,
    format_chunk_for_llm,
    format_chunk_for_rerank,
    handle_ai_search,
    handle_ai_search_stream,
    retrieve_rag_context,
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
from .tg_identity import resolve_rate_limit_identity

redis_client = AsyncRedisProxy(use_cache=True)


def _predict_rerank(pairs: list[list[str]]):
    """Вызов реранкера: уважает тестовый monkeypatch `ai_service.reranker_model`."""
    patched = ai_service.__dict__.get("reranker_model")
    if patched is not None:
        return patched.predict(pairs)
    return ml_rerank.predict_rerank(pairs)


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


__all__ = [
    "AI_ANSWER_TTL_SECONDS",
    "ANON_COOKIE",
    "AiSearchOrchestrator",
    "AsyncRedisProxy",
    "ChunkRow",
    "NO_CONFIDENT_CONTEXT_ANSWER",
    "RagPreparedContext",
    "RagRetriever",
    "SessionLocal",
    "SseStreamRenderer",
    "StageTimer",
    "_build_no_confident_payload",
    "_chunk_cache_key",
    "_chunk_meta_suffix",
    "_open_search_db",
    "_predict_rerank",
    "_prepare_ai_request",
    "_select_top_rows",
    "_sources_payload",
    "_sse_event",
    "_static_sse_response",
    "_teachers_payload",
    "ai_rate_limiter",
    "ai_service",
    "build_ai_cache_key",
    "build_chunk_search_sql",
    "build_search_filters",
    "build_teacher_context",
    "client_ip",
    "detect_teachers",
    "dossier_version",
    "expand_search_query",
    "filter_levels",
    "format_chunk_for_llm",
    "format_chunk_for_rerank",
    "get_articles_for",
    "get_cached_student_profile",
    "get_content_versions",
    "get_db",
    "guard_ai_query",
    "handle_ai_search",
    "handle_ai_search_stream",
    "load_dossier_by_pk",
    "load_dossiers",
    "load_student_profile",
    "material_context",
    "metrics",
    "ml_rerank",
    "normalize_candidate_limit",
    "profile_cache_suffix",
    "profile_context_line",
    "provider_used",
    "redis_client",
    "resolve_rate_limit_identity",
    "retrieve_rag_context",
    "run_ml_inference",
    "run_singleflight",
    "safe_query_meta",
    "sanitize_ai_answer",
    "search_repo",
    "settings",
    "strip_chunk_header",
    "validate_citations",
]
