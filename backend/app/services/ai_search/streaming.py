"""SSE-стриминг `/search/ai/stream`."""
from __future__ import annotations

import json
import logging
import sys

from fastapi import Request
from fastapi.responses import StreamingResponse

from ... import ai_service as _ai_service
from ...config import settings
from ...llm_client import provider_used as _provider_used
from ...observability import StageTimer, metrics
from ..ai_cache import AI_ANSWER_TTL_SECONDS
from ..citation_guard import validate_citations
from ..extractors import strip_chunk_header
from ..search_guard import guard_ai_query, sanitize_ai_answer
from ..student_profile import profile_context_line
from .models import _build_no_confident_payload, _teachers_payload
from .responder import _prepare_ai_request as _default_prepare
from .retriever import retrieve_rag_context as _default_retrieve

logger = logging.getLogger(__name__)


def _facade():
    return sys.modules.get("app.services.ai_search_service")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


def _sse_event(event_name: str, payload: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class SseStreamRenderer:
    """Рендер статических и потоковых SSE-ответов RAG v2."""

    @staticmethod
    def static_response(payload: dict, *, cached: bool) -> StreamingResponse:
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

    async def handle_stream(
        self,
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
            return self.static_response(refused, cached=False)

        prepare_fn = _dep("_prepare_ai_request", _default_prepare)
        retrieve_fn = _dep("retrieve_rag_context", _default_retrieve)
        redis_client = _dep("redis_client", None)
        if redis_client is None:
            from ..ai_search_service import redis_client
        provider_fn = _dep("provider_used", _provider_used)
        ai_svc = _dep("ai_service", _ai_service)

        requested, norm_res, student_profile, cache_key = await prepare_fn(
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
                    return self.static_response(json.loads(cached_raw), cached=True)
            except Exception as e:
                logger.warning("search/ai/stream: ошибка Redis (чтение): %s", e)

            metrics.inc_cache("miss")
            ctx = await retrieve_fn(
                request,
                q,
                requested,
                norm_res=norm_res,
                student_profile=student_profile,
            )
            if ctx.no_confident_context:
                metrics.inc_zero_sources()
                return self.static_response(_build_no_confident_payload(ctx), cached=False)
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
            stream_fn = getattr(ai_svc, "ask_llm_stream", None)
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
                        full = await ai_svc.ask_llm(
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
            llm_prov = provider_fn()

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


def _static_sse_response(payload: dict, *, cached: bool) -> StreamingResponse:
    return SseStreamRenderer.static_response(payload, cached=cached)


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
    return await SseStreamRenderer().handle_stream(
        request,
        q=q,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
        skip_rate_limit=skip_rate_limit,
    )
