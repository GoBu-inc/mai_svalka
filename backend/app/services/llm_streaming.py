"""Потоковый SSE-клиент DeepSeek и async Redis circuit-breaker (Фаза F.1).

Гарантии:
* единая реализация `chat_stream` / `deepseek_chat_stream` (`CORE-207`);
* учёт fallback usage в `finally:` при обрыве стрима (`emitted=True`), без
  `_record_live_usage` при пустом ответе (`not emitted`);
* async Redis circuit-breaker без sync Redis / `flock` на event loop (`CORE-203`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from .. import llm_budget
from ..http_clients import use_async_http_client

logger = logging.getLogger(__name__)


def _breaker_async_redis(cfg: Any):
    url = str(getattr(cfg, "redis_url", "") or "").strip()
    if not url.startswith("redis://") and not url.startswith("rediss://"):
        return None
    try:
        from ..redis_client import get_async_redis

        return get_async_redis(url, decode_responses=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM breaker: async Redis недоступен: %s", exc)
        return None


async def abreaker_remaining(name: str | None) -> float:
    from .. import llm_client as lc

    if not name:
        return 0.0
    local_rem = lc._local_breaker_rem(name)
    client = _breaker_async_redis(lc.settings)
    if client is not None:
        try:
            raw = await client.get(lc._breaker_key(name))
            return lc._update_local_breaker_from_raw(name, raw, local_rem)
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой чтения из async Redis: %s", exc)
    return local_rem


async def anote_failure(name: str, status: int | None) -> None:
    from .. import llm_client as lc

    seconds = lc._cooldown_seconds(status)
    if seconds <= 0:
        return
    lc._set_local_failure(name, seconds)
    client = _breaker_async_redis(lc.settings)
    if client is not None:
        try:
            await client.set(
                lc._breaker_key(name),
                f"{time.time() + seconds:.3f}",
                ex=max(1, int(math.ceil(seconds))),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой записи в async Redis: %s", exc)
    logger.warning(
        "LLM %s недоступен (status=%s): пауза %.0f c (общий Redis breaker)",
        name,
        status if status is not None else "network",
        seconds,
    )


async def anote_success(name: str, *, used_fallback: bool) -> None:
    from .. import llm_client as lc

    lc._set_local_success(name, used_fallback=used_fallback)
    client = _breaker_async_redis(lc.settings)
    if client is not None:
        try:
            await client.delete(lc._breaker_key(name))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой сброса в async Redis: %s", exc)


@dataclass(slots=True)
class DeepSeekStreamSession:
    """Счётчик отправленных символов и usage текущей SSE-сессии."""

    prompt_chars: int
    background: bool = False
    emitted: bool = False
    emitted_chars: int = 0
    usage_data: dict[str, Any] | None = None
    recorded: bool = False

    def note_piece(self, piece: str) -> None:
        if piece:
            self.emitted = True
            self.emitted_chars += len(piece)

    def build_usage_payload(self) -> dict[str, Any]:
        if self.usage_data:
            return {"usage": self.usage_data}
        est_prompt = max(1, self.prompt_chars // 4) if self.prompt_chars > 0 else 0
        est_completion = max(1, self.emitted_chars // 3) if self.emitted_chars > 0 else 0
        return {"usage": {"prompt_tokens": est_prompt, "completion_tokens": est_completion}}


def _extract_sse_piece(chunk: dict[str, Any]) -> str:
    choices = chunk.get("choices") or []
    if not choices:
        return ""
    delta = choices[0].get("delta") or {}
    content = delta.get("content")
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


async def deepseek_chat_stream(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    retries: int | None = None,
    background: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый вызов DeepSeek (SSE `stream=True`, `include_usage=True`)."""
    from .. import llm_client as lc

    cfg = lc.settings
    if not cfg.deepseek_api_key:
        raise lc.LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")

    max_attempts = max(1, int(retries if retries is not None else lc.MAX_RETRIES))
    url = lc._chat_url()
    payload = lc._payload(
        messages,
        temperature,
        json_mode,
        reasoning_effort=(
            reasoning_effort
            if reasoning_effort is not None
            else str(getattr(cfg, "deepseek_chat_reasoning_effort", "low") or "low")
        ),
        max_tokens=max_tokens,
        stream=True,
    )
    timeout = httpx.Timeout(cfg.deepseek_timeout)
    if background:
        allowed, reason = await llm_budget.areserve_call(cfg, "text")
        if not allowed:
            raise lc.LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")

    prompt_chars = sum(len(str(msg.get("content") or "")) for msg in messages)

    async with use_async_http_client(
        "deepseek", client_cls=httpx.AsyncClient, timeout=timeout
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, max_attempts + 1):
            session = DeepSeekStreamSession(prompt_chars=prompt_chars, background=background)
            try:
                async with client.stream(
                    "POST", url, json=payload, headers=lc._headers(), **req_kwargs
                ) as response:
                    if response.status_code in lc.RETRY_STATUS:
                        if attempt < max_attempts:
                            await asyncio.sleep(lc._backoff(attempt))
                            continue
                        raise lc._status_error(response.status_code)
                    if response.status_code >= 400:
                        raise lc._status_error(response.status_code)

                    async for raw_line in response.aiter_lines():
                        line = (raw_line or "").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if not data_str:
                            continue
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            session.usage_data = chunk["usage"]
                        piece = _extract_sse_piece(chunk)
                        if piece:
                            session.note_piece(piece)
                            yield piece
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if not session.emitted and attempt < max_attempts:
                    await asyncio.sleep(lc._backoff(attempt))
                    continue
                raise lc.LLMUnavailable(
                    f"DeepSeek сеть (stream): {type(exc).__name__}", provider="deepseek"
                ) from exc
            finally:
                if session.emitted and not session.recorded:
                    session.recorded = True
                    await _record_stream_usage(lc, session.build_usage_payload(), background=background)

            if not session.emitted:
                raise lc.LLMUnavailable("DeepSeek вернул пустой поток", provider="deepseek")
            return

    raise lc.LLMUnavailable("DeepSeek недоступен", provider="deepseek")


async def _record_stream_usage(lc: Any, usage_payload: dict[str, Any], *, background: bool) -> None:
    alias_name = "_arecord_usage" if background else "_arecord_live_usage"
    alias_fn = getattr(lc, alias_name, None)
    if callable(alias_fn) and getattr(alias_fn, "__module__", "") != lc.__name__:
        await alias_fn(usage_payload, "text")
        return
    if callable(getattr(lc, "_arecord_usage_async", None)):
        await lc._arecord_usage_async(usage_payload, "text", live=not background)
    elif callable(alias_fn):
        await alias_fn(usage_payload, "text")


async def stream_deepseek_chat(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый ответ LLM с уважением общего async Redis circuit-breaker."""
    from .. import llm_client as lc

    chain = lc.provider_chain()
    if not chain:
        raise lc.LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary = chain[0]
    reasons: list[str] = []

    for name in chain:
        if not lc._configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        wait = await abreaker_remaining(name)
        if wait > 0:
            reasons.append(f"{name}: пауза {wait:.0f} c")
            continue
        try:
            first_chunk = True
            async for piece in deepseek_chat_stream(
                messages,
                temperature=temperature,
                json_mode=json_mode,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            ):
                if first_chunk:
                    lc._current_provider.set(name)
                    first_chunk = False
                yield piece
        except lc.LLMUnavailable as exc:
            await anote_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            raise
        await anote_success(name, used_fallback=(name != primary))
        return

    message = "; ".join(reasons) if reasons else "провайдеры не настроены"
    raise lc.LLMUnavailable(f"все LLM-провайдеры недоступны: {message}")


chat_stream = stream_deepseek_chat

__all__ = [
    "DeepSeekStreamSession",
    "abreaker_remaining",
    "anote_failure",
    "anote_success",
    "chat_stream",
    "deepseek_chat_stream",
    "stream_deepseek_chat",
]
