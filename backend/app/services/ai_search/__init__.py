"""ООП-пакет сервиса ИИ-поиска (RAG v2, кэш v6, singleflight, SSE)."""
from __future__ import annotations

from .models import (
    ANON_COOKIE,
    NO_CONFIDENT_CONTEXT_ANSWER,
    ChunkRow,
    RagPreparedContext,
    _build_no_confident_payload,
    _chunk_cache_key,
    _chunk_meta_suffix,
    _select_top_rows,
    _sources_payload,
    _teachers_payload,
    format_chunk_for_llm,
    format_chunk_for_rerank,
)
from .responder import AiSearchOrchestrator, _prepare_ai_request, handle_ai_search
from .retriever import RagRetriever, retrieve_rag_context
from .streaming import SseStreamRenderer, _sse_event, _static_sse_response, handle_ai_search_stream

__all__ = [
    "ANON_COOKIE",
    "AiSearchOrchestrator",
    "ChunkRow",
    "NO_CONFIDENT_CONTEXT_ANSWER",
    "RagPreparedContext",
    "RagRetriever",
    "SseStreamRenderer",
    "_build_no_confident_payload",
    "_chunk_cache_key",
    "_chunk_meta_suffix",
    "_prepare_ai_request",
    "_select_top_rows",
    "_sources_payload",
    "_sse_event",
    "_static_sse_response",
    "_teachers_payload",
    "format_chunk_for_llm",
    "format_chunk_for_rerank",
    "handle_ai_search",
    "handle_ai_search_stream",
    "retrieve_rag_context",
]
