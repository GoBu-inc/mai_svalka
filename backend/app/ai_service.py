"""Обратно совместимый ленивый фасад над `ml_embed`, `ml_rerank` и `rag_prompts`.

W1-02 (P1-09, B-0.6):
* импорт `app.ai_service` НЕ загружает `torch` и `sentence_transformers`;
* `embed_model` и `reranker_model` доступны лениво через PEP 562 (`__getattr__`);
* функции промптов делегируются в `app.rag_prompts` с передачей `chat`/`chat_sync`
  для обратной совместимости с monkeypatch в существующих тестах.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from . import rag_prompts
from .llm_client import chat, chat_stream, chat_sync
from .ml_embed import get_embedding, get_embeddings, run_ml_inference


async def ask_llm(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
) -> str:
    """Отправляет вопрос и контекст в LLM; `student_context` изолирован в `<student_profile>`."""
    return await rag_prompts.ask_llm(
        question,
        context_chunks,
        extra_instructions=extra_instructions,
        student_context=student_context,
        _chat_fn=chat,
    )


async def ask_llm_stream(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый ответ LLM с теми же изоляцией тегов и промптом цитирования."""
    async for piece in rag_prompts.ask_llm_stream(
        question,
        context_chunks,
        extra_instructions=extra_instructions,
        student_context=student_context,
        _chat_stream_fn=chat_stream,
    ):
        yield piece


async def extract_search_keywords(question: str) -> str:
    """Извлекает ключевые слова из вопроса с защитой от prompt injection."""
    return await rag_prompts.extract_search_keywords(question, _chat_fn=chat)


async def extract_metadata_from_text(text: str) -> dict[str, Any]:
    """Извлекает метаданные из первых страниц документа (async)."""
    return await rag_prompts.extract_metadata_from_text(text, _chat_fn=chat)


def extract_metadata_sync(
    text: str,
    *,
    provider: str | None = None,
    is_code: bool = False,
    context_hint: str = "",
) -> dict[str, Any]:
    """Извлекает метаданные из первых страниц документа (sync, для Celery worker)."""
    return rag_prompts.extract_metadata_sync(
        text,
        provider=provider,
        is_code=is_code,
        context_hint=context_hint,
        _chat_sync_fn=chat_sync,
    )


def __getattr__(name: str) -> Any:
    if name == "embed_model":
        from .ml_embed import get_embed_model

        return get_embed_model()
    if name == "reranker_model":
        from .ml_rerank import get_reranker_model

        return get_reranker_model()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ask_llm",
    "ask_llm_stream",
    "extract_metadata_from_text",
    "extract_metadata_sync",
    "extract_search_keywords",
    "get_embedding",
    "get_embeddings",
    "run_ml_inference",
]
