"""Единый LLM-клиент backend: DeepSeek (OpenAI-совместимый API, Фаза F.1)."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import random
import threading
import time
from typing import Any

import httpx

from . import llm_budget
from .config import settings
from .http_clients import use_async_http_client, use_sync_http_client
from .services.llm_streaming import (
    abreaker_remaining, anote_failure as _anote_failure, anote_success as _anote_success,
    chat_stream, deepseek_chat_stream,
)

logger = logging.getLogger(__name__)
RETRY_STATUS, HARD_STATUS = {429, 500, 502, 503, 504}, {401, 402, 403}
MAX_RETRIES, BACKOFF_BASE, SLOW_COOLDOWN_CAP = 3, 2.0, 30.0
PROVIDERS, DISABLED_VALUES = {"deepseek"}, {"", "none", "off", "disabled", "no"}

_current_provider: contextvars.ContextVar[str | None] = contextvars.ContextVar("llm_current_provider", default=None)
_state_lock = threading.Lock()
_breaker_until: dict[str, float] = {}
_stats: dict[str, Any] = {"last_provider": None, "successes": 0, "fallbacks": 0}


class LLMUnavailable(RuntimeError):
    """Провайдер недоступен: сеть, таймаут, квота или исчерпаны повторы."""

    def __init__(self, message: str, *, provider: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.provider, self.status = provider, status


def provider() -> str:
    value = (settings.llm_provider or "deepseek").strip().lower()
    return "stub" if value == "stub" else (value if value in PROVIDERS else "deepseek")


def fallback_provider() -> str | None:
    return None

def provider_chain() -> list[str]:
    return [] if (primary := provider()) == "stub" else [primary]

def _configured(name: str | None) -> bool:
    return bool(settings.deepseek_api_key) if name == "deepseek" else False

def deepseek_enabled() -> bool:
    return "deepseek" in provider_chain() and _configured("deepseek")

def _chat_url() -> str:
    return f"{settings.deepseek_base_url.rstrip('/')}/chat/completions"

def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.deepseek_api_key}", "Content-Type": "application/json"}

def _backoff(attempt: int) -> float:
    return BACKOFF_BASE**attempt + random.uniform(0, 0.5)


def _payload(
    messages: list[dict[str, Any]], temperature: float, json_mode: bool,
    *, reasoning_effort: str | None = None, max_tokens: int | None = None, stream: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": settings.deepseek_model, "messages": messages, "temperature": temperature, "stream": bool(stream)}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if reasoning_effort:
        payload["reasoning_effort"] = str(reasoning_effort)
    return payload


def _extract_content_from_data(data: dict[str, Any]) -> str:
    choices = (data or {}).get("choices") or []
    if not choices:
        raise LLMUnavailable("DeepSeek вернул пустой список choices", provider="deepseek")
    content = (choices[0].get("message") or {}).get("content")
    if isinstance(content, list):
        content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    text = str(content or "").strip()
    if not text:
        raise LLMUnavailable("DeepSeek вернул пустой ответ", provider="deepseek")
    return text


def _parse_json_response(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed = response.json()
    except ValueError as exc:
        raise LLMUnavailable("DeepSeek вернул некорректный JSON", provider="deepseek") from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise LLMUnavailable("DeepSeek вернул неожиданный формат JSON", provider="deepseek")
    return parsed


def _record_usage_sync(data: dict[str, Any], kind: str = "text", *, live: bool = False) -> None:
    try:
        fn = llm_budget.record_live_usage if live else llm_budget.record_usage
        fn(settings, (data or {}).get("usage") or {}, kind=kind)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: не удалось учесть usage: %s", exc)

async def _arecord_usage_async(data: dict[str, Any], kind: str = "text", *, live: bool = False) -> None:
    try:
        fn = llm_budget.arecord_live_usage if live else llm_budget.arecord_usage
        await fn(settings, (data or {}).get("usage") or {}, kind=kind)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: не удалось учесть async usage: %s", exc)

async def _arecord_usage(data: dict[str, Any], kind: str = "text") -> None:
    await _arecord_usage_async(data, kind, live=False)

async def _arecord_live_usage(data: dict[str, Any], kind: str = "text") -> None:
    await _arecord_usage_async(data, kind, live=True)

def _breaker_redis():
    url = str(getattr(settings, "redis_url", "") or "").strip()
    if not url.startswith(("redis://", "rediss://")):
        return None
    try:
        from .redis_client import get_sync_redis

        return get_sync_redis(url, decode_responses=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM breaker: Redis недоступен: %s", exc)
        return None


def _breaker_key(name: str) -> str:
    return f"llm_cb:{name}:until"


def _status_error(status_code: int) -> LLMUnavailable:
    return LLMUnavailable(f"DeepSeek HTTP {status_code}", provider="deepseek", status=status_code)


async def deepseek_chat(
    messages: list[dict[str, Any]], *, temperature: float = 0.0, json_mode: bool = False,
    retries: int = MAX_RETRIES, background: bool = False,
    max_tokens: int | None = None, reasoning_effort: str | None = None,
) -> str:
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")
    effort = reasoning_effort if reasoning_effort is not None else str(getattr(settings, "deepseek_chat_reasoning_effort", "low") or "low")
    payload = _payload(messages, temperature, json_mode, reasoning_effort=effort, max_tokens=max_tokens)
    timeout = httpx.Timeout(settings.deepseek_timeout)
    if background:
        allowed, reason = await llm_budget.areserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")
    url = _chat_url()
    async with use_async_http_client("deepseek", client_cls=httpx.AsyncClient, timeout=timeout) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, max(1, retries) + 1):
            try:
                response = await client.post(url, json=payload, headers=_headers(), **req_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(f"DeepSeek сеть: {type(exc).__name__}", provider="deepseek") from exc
            if response.status_code in RETRY_STATUS and attempt < retries:
                await asyncio.sleep(_backoff(attempt))
                continue
            if response.status_code >= 400:
                raise _status_error(response.status_code)
            data = _parse_json_response(response)
            await _arecord_usage_async(data, "text", live=not background)
            return _extract_content_from_data(data)
    raise LLMUnavailable("DeepSeek недоступен", provider="deepseek")


def _sync_post_with_retry(
    payload: dict[str, Any], retries: int, *, usage: str, live: bool, err_prefix: str = "DeepSeek",
) -> str:
    timeout, url = httpx.Timeout(settings.deepseek_timeout), _chat_url()
    with use_sync_http_client("deepseek_sync", client_cls=httpx.Client, timeout=timeout) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, max(1, retries) + 1):
            try:
                response = client.post(url, json=payload, headers=_headers(), **req_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(f"{err_prefix} сеть: {type(exc).__name__}", provider="deepseek") from exc
            if response.status_code in RETRY_STATUS and attempt < retries:
                time.sleep(_backoff(attempt))
                continue
            if response.status_code >= 400:
                raise _status_error(response.status_code)
            data = _parse_json_response(response)
            _record_usage_sync(data, usage, live=live)
            return _extract_content_from_data(data)
    raise LLMUnavailable(f"{err_prefix} недоступен", provider="deepseek")


def deepseek_chat_sync(
    messages: list[dict[str, Any]], *, temperature: float = 0.0, json_mode: bool = False,
    retries: int = MAX_RETRIES, background: bool = True,
    reasoning_effort: str | None = None, max_tokens: int | None = None,
) -> str:
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")
    effort = reasoning_effort if reasoning_effort is not None else str(getattr(settings, "deepseek_autoheal_reasoning_effort", "none") or "none")
    limit = int(max_tokens) if max_tokens is not None else int(getattr(settings, "llm_max_output_tokens", 400) or 400)
    if background:
        allowed, reason = llm_budget.reserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")
    payload = _payload(messages, temperature, json_mode, reasoning_effort=effort, max_tokens=limit)
    return _sync_post_with_retry(payload, retries, usage="text", live=not background)


def deepseek_vision_sync(
    system_prompt: str, user_text: str, images_b64: list[str], *, retries: int = 1
) -> str:
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")
    if not images_b64:
        raise LLMUnavailable("Vision: нет изображения", provider="deepseek")
    wait = breaker_remaining("deepseek")
    if wait > 0:
        raise LLMUnavailable(f"DeepSeek в паузе ещё {wait:.0f} c (circuit-breaker)", provider="deepseek")
    allowed, reason = llm_budget.reserve_call(settings, "vision")
    if not allowed:
        raise LLMUnavailable(f"дневной лимит Vision исчерпан: {reason}", provider="deepseek")
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}] + [
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{enc}", "detail": "auto"}}
        for enc in images_b64
    ]
    payload = _payload(
        [{"role": "system", "content": system_prompt}, {"role": "user", "content": content}], 0.0, True,
        reasoning_effort=str(getattr(settings, "deepseek_autoheal_reasoning_effort", "none") or "none"),
        max_tokens=int(getattr(settings, "vision_max_output_tokens", 800) or 800),
    )
    try:
        text = _sync_post_with_retry(payload, retries, usage="vision", live=False, err_prefix="DeepSeek Vision")
    except LLMUnavailable as exc:
        _note_failure("deepseek", exc.status)
        raise
    _note_success("deepseek", used_fallback=False)
    return text


def _cooldown_seconds(status: int | None) -> float:
    window = float(getattr(settings, "llm_cooldown_seconds", 300.0) or 0.0)
    return 0.0 if window <= 0 else (window if status in HARD_STATUS else min(window, SLOW_COOLDOWN_CAP))


def _local_breaker_rem(name: str) -> float:
    with _state_lock:
        until = _breaker_until.get(name, 0.0)
    return max(0.0, until - time.monotonic())


def _update_local_breaker_from_raw(name: str, raw: Any, local_rem: float) -> float:
    if raw in (None, ""):
        return local_rem
    remote_rem = max(0.0, float(raw) - time.time())
    if remote_rem > local_rem:
        with _state_lock:
            _breaker_until[name] = time.monotonic() + remote_rem
    return max(local_rem, remote_rem)


def breaker_remaining(name: str | None) -> float:
    if not name:
        return 0.0
    local_rem = _local_breaker_rem(name)
    client = _breaker_redis()
    if client is not None:
        try:
            return _update_local_breaker_from_raw(name, client.get(_breaker_key(name)), local_rem)
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой чтения из Redis: %s", exc)
    return local_rem


def _set_local_failure(name: str, seconds: float) -> None:
    with _state_lock:
        _breaker_until[name] = time.monotonic() + seconds


def _note_failure(name: str, status: int | None) -> None:
    seconds = _cooldown_seconds(status)
    if seconds <= 0:
        return
    _set_local_failure(name, seconds)
    if (client := _breaker_redis()) is not None:
        try:
            client.set(_breaker_key(name), f"{time.time() + seconds:.3f}", ex=max(1, int(math.ceil(seconds))))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой записи в Redis: %s", exc)
    logger.warning("LLM %s недоступен (status=%s): пауза %.0f c (общий Redis breaker)", name, status if status is not None else "network", seconds)


def _set_local_success(name: str, *, used_fallback: bool) -> None:
    with _state_lock:
        _breaker_until.pop(name, None)
        _stats["last_provider"] = name
        _stats["successes"] += 1
        if used_fallback:
            _stats["fallbacks"] += 1
    _current_provider.set(name)


def _note_success(name: str, *, used_fallback: bool) -> None:
    _set_local_success(name, used_fallback=used_fallback)
    if (client := _breaker_redis()) is not None:
        try:
            client.delete(_breaker_key(name))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой сброса в Redis: %s", exc)


def provider_used() -> str | None:
    return _current_provider.get()


def llm_status() -> dict[str, Any]:
    primary, fallback = provider(), fallback_provider()
    with _state_lock:
        last, fallbacks_total = _stats["last_provider"], _stats["fallbacks"]
    return {
        "primary": {"provider": primary, "configured": _configured(primary), "cooldown": round(breaker_remaining(primary), 1)},
        "fallback": {"provider": fallback, "configured": _configured(fallback), "cooldown": round(breaker_remaining(fallback), 1)},
        "last_provider": last,
        "fallbacks_total": fallbacks_total,
    }


def reset_runtime_state() -> None:
    with _state_lock:
        _breaker_until.clear()
        _stats.update({"last_provider": None, "successes": 0, "fallbacks": 0})
    if (client := _breaker_redis()) is not None:
        try:
            client.delete(_breaker_key("deepseek"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой очистки в Redis: %s", exc)
    _current_provider.set(None)


async def _call_async(name: str, messages: list[dict[str, Any]], **kw: Any) -> str:
    return await deepseek_chat(messages, **kw)


def _call_sync(
    name: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    json_mode: bool,
    max_tokens: int | None = None,
) -> str:
    return deepseek_chat_sync(
        messages,
        temperature=temperature,
        json_mode=json_mode,
        max_tokens=max_tokens,
    )


async def chat(
    messages: list[dict[str, str]], *, temperature: float = 0.0, json_mode: bool = False,
    max_tokens: int | None = None, reasoning_effort: str | None = None,
) -> str:
    chain = provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary, reasons = chain[0], []
    kw: dict[str, Any] = {"temperature": temperature, "json_mode": json_mode}
    if max_tokens is not None:
        kw["max_tokens"] = max_tokens
    if reasoning_effort is not None:
        kw["reasoning_effort"] = reasoning_effort
    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        if (wait := await abreaker_remaining(name)) > 0:
            reasons.append(f"{name}: пауза {wait:.0f} c")
            continue
        try:
            text = await _call_async(name, messages, **kw)
        except LLMUnavailable as exc:
            await _anote_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            continue
        await _anote_success(name, used_fallback=name != primary)
        return text
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {'; '.join(reasons) if reasons else 'провайдеры не настроены'}")


def chat_sync(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    providers: list[str] | None = None,
    max_tokens: int | None = None,
) -> str:
    chain = [n for n in providers if n in PROVIDERS] if providers is not None else provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary, reasons = chain[0], []
    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        if (wait := breaker_remaining(name)) > 0:
            reasons.append(f"{name}: пауза {wait:.0f} c")
            continue
        try:
            if max_tokens is not None:
                text = _call_sync(
                    name,
                    messages,
                    temperature=temperature,
                    json_mode=json_mode,
                    max_tokens=max_tokens,
                )
            else:
                text = _call_sync(name, messages, temperature=temperature, json_mode=json_mode)
        except LLMUnavailable as exc:
            _note_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            continue
        _note_success(name, used_fallback=name != primary)
        return text
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {'; '.join(reasons) if reasons else 'провайдеры не настроены'}")


__all__ = [
    "BACKOFF_BASE", "DISABLED_VALUES", "HARD_STATUS", "LLMUnavailable", "MAX_RETRIES",
    "PROVIDERS", "RETRY_STATUS", "SLOW_COOLDOWN_CAP", "abreaker_remaining", "breaker_remaining",
    "chat", "chat_stream", "chat_sync", "deepseek_chat", "deepseek_chat_stream",
    "deepseek_chat_sync", "deepseek_enabled", "deepseek_vision_sync", "fallback_provider",
    "llm_status", "provider", "provider_chain", "provider_used", "reset_runtime_state",
]
