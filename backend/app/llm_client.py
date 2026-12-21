"""Единый LLM-клиент backend: DeepSeek (OpenAI-совместимый API).

Фаза 19 / W1-01b: провайдер только `deepseek` (модель `deepseek-flash`).

* живые ответы (`deepseek_chat`): `reasoning_effort=low` (`DEEPSEEK_CHAT_REASONING_EFFORT`);
* фон (`deepseek_chat_sync`, `deepseek_vision_sync`): `reasoning_effort=none`,
  `max_tokens<=LLM_MAX_OUTPUT_TOKENS`, дневной стоп-кран `app/llm_budget.py`;
* circuit-breaker после `401/402/403` — пауза `LLM_COOLDOWN_SECONDS`, транзиентные ≤30 с;
* ключ API не попадает ни в логи, ни в тексты исключений.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import math
import random
import threading
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .config import settings
from . import llm_budget
from .http_clients import use_async_http_client, use_sync_http_client

logger = logging.getLogger(__name__)

# Статусы, при которых имеет смысл повторить запрос у того же провайдера.
RETRY_STATUS = {429, 500, 502, 503, 504}
# «Жёсткие» ошибки: ключ битый/просроченный или кончились средства — ждать бессмысленно.
HARD_STATUS = {401, 402, 403}
MAX_RETRIES = 3
BACKOFF_BASE = 2.0
# Потолок паузы для транзиентных ошибок (429/5xx/таймаут).
SLOW_COOLDOWN_CAP = 30.0

PROVIDERS = {"deepseek"}
DISABLED_VALUES = {"", "none", "off", "disabled", "no"}

# Провайдер, ответивший в текущем вызове. У каждой задачи своё значение, поэтому
# параллельные `/search/ai` не перетирают друг другу поле `llm_provider`.
_current_provider: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "llm_current_provider", default=None
)

_state_lock = threading.Lock()
_breaker_until: dict[str, float] = {}
_stats: dict[str, Any] = {"last_provider": None, "successes": 0, "fallbacks": 0}


class LLMUnavailable(RuntimeError):
    """Провайдер недоступен: сеть, таймаут, квота или исчерпаны повторы."""

    def __init__(
        self, message: str, *, provider: str | None = None, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status


def provider() -> str:
    """Основной провайдер: `deepseek` | `stub` (неизвестные/legacy значения → `deepseek`)."""
    value = (settings.llm_provider or "deepseek").strip().lower()
    if value == "stub":
        return "stub"
    return value if value in PROVIDERS else "deepseek"


def fallback_provider() -> str | None:
    """Резервный провайдер отключён."""
    return None


def provider_chain() -> list[str]:
    """Цепочка вызовов: только DeepSeek (или пусто для `stub`)."""
    primary = provider()
    return [] if primary == "stub" else [primary]


def _configured(name: str | None) -> bool:
    """Задан ли ключ у провайдера (значения ключей нигде не логируются)."""
    if name == "deepseek":
        return bool(settings.deepseek_api_key)
    return False


def deepseek_enabled() -> bool:
    """DeepSeek участвует в цепочке и ключ задан (совместимость со старым API)."""
    return "deepseek" in provider_chain() and _configured("deepseek")


def _chat_url() -> str:
    return f"{settings.deepseek_base_url.rstrip('/')}/chat/completions"


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.deepseek_api_key}",
        "Content-Type": "application/json",
    }


def _payload(
    messages: list[dict[str, Any]],
    temperature: float,
    json_mode: bool,
    *,
    reasoning_effort: str | None = None,
    max_tokens: int | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": settings.deepseek_model,
        "messages": messages,
        "temperature": temperature,
        "stream": bool(stream),
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if reasoning_effort:
        payload["reasoning_effort"] = str(reasoning_effort)
    return payload


def _backoff(attempt: int) -> float:
    return BACKOFF_BASE**attempt + random.uniform(0, 0.5)


def _extract_content_from_data(data: dict[str, Any]) -> str:
    choices = (data or {}).get("choices") or []
    if not choices:
        raise LLMUnavailable("DeepSeek вернул пустой список choices", provider="deepseek")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    text = str(content or "").strip()
    if not text:
        raise LLMUnavailable("DeepSeek вернул пустой ответ", provider="deepseek")
    return text


def _extract_content(response: httpx.Response) -> str:
    return _extract_content_from_data(response.json() or {})


def _record_usage(data: dict[str, Any], usage: str = "text") -> None:
    try:
        llm_budget.record_usage(settings, (data or {}).get("usage") or {}, kind=usage)
    except Exception as exc:  # noqa: BLE001 — учёт не должен ломать ответ
        logger.debug("LLM-бюджет: не удалось учесть usage: %s", exc)


def _record_live_usage(data: dict[str, Any], kind: str = "text") -> None:
    try:
        llm_budget.record_live_usage(settings, (data or {}).get("usage") or {}, kind=kind)
    except Exception as exc:  # noqa: BLE001 — учёт не должен ломать живой ответ
        logger.debug("LLM-бюджет: не удалось учесть live usage: %s", exc)


def _breaker_redis():
    url = str(getattr(settings, "redis_url", "") or "").strip()
    if not url.startswith("redis://") and not url.startswith("rediss://"):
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
    return LLMUnavailable(
        f"DeepSeek HTTP {status_code}", provider="deepseek", status=status_code
    )



async def deepseek_chat(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    retries: int = MAX_RETRIES,
    background: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> str:
    """Вызов DeepSeek (async). Живые ответы студентам: reasoning_effort=low (если не переопределён)."""
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")

    url = _chat_url()
    payload = _payload(
        messages,
        temperature,
        json_mode,
        reasoning_effort=(
            reasoning_effort
            if reasoning_effort is not None
            else str(getattr(settings, "deepseek_chat_reasoning_effort", "low") or "low")
        ),
        max_tokens=max_tokens,
    )
    timeout = httpx.Timeout(settings.deepseek_timeout)
    if background:
        allowed, reason = llm_budget.reserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")

    async with use_async_http_client(
        "deepseek",
        client_cls=httpx.AsyncClient,
        timeout=timeout,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, retries + 1):
            try:
                response = await client.post(url, json=payload, headers=_headers(), **req_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(f"DeepSeek сеть: {type(exc).__name__}", provider="deepseek") from exc

            if response.status_code in RETRY_STATUS:
                if attempt < retries:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise _status_error(response.status_code)

            if response.status_code >= 400:
                raise _status_error(response.status_code)

            data = response.json() or {}
            if background:
                _record_usage(data, "text")
            else:
                _record_live_usage(data, "text")
            return _extract_content_from_data(data)

    raise LLMUnavailable("DeepSeek недоступен", provider="deepseek")


async def deepseek_chat_stream(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    retries: int = MAX_RETRIES,
    background: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый вызов DeepSeek (SSE `stream=True`, `include_usage=True`)."""
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")

    url = _chat_url()
    payload = _payload(
        messages,
        temperature,
        json_mode,
        reasoning_effort=(
            reasoning_effort
            if reasoning_effort is not None
            else str(getattr(settings, "deepseek_chat_reasoning_effort", "low") or "low")
        ),
        max_tokens=max_tokens,
        stream=True,
    )
    timeout = httpx.Timeout(settings.deepseek_timeout)
    if background:
        allowed, reason = llm_budget.reserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")

    async with use_async_http_client(
        "deepseek",
        client_cls=httpx.AsyncClient,
        timeout=timeout,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, max(1, retries) + 1):
            emitted = False
            usage_data: dict[str, Any] | None = None
            try:
                async with client.stream(
                    "POST", url, json=payload, headers=_headers(), **req_kwargs
                ) as response:
                    if response.status_code in RETRY_STATUS:
                        if attempt < retries:
                            await asyncio.sleep(_backoff(attempt))
                            continue
                        raise _status_error(response.status_code)
                    if response.status_code >= 400:
                        raise _status_error(response.status_code)

                    async for raw_line in response.aiter_lines():
                        line = (raw_line or "").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if not data_str or data_str == "[DONE]":
                            if data_str == "[DONE]":
                                break
                            continue
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            usage_data = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        content = delta.get("content")
                        if isinstance(content, list):
                            piece = "".join(
                                str(part.get("text", ""))
                                for part in content
                                if isinstance(part, dict)
                            )
                        else:
                            piece = str(content or "")
                        if piece:
                            emitted = True
                            yield piece
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if not emitted and attempt < retries:
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(
                    f"DeepSeek сеть (stream): {type(exc).__name__}", provider="deepseek"
                ) from exc

            if background:
                _record_usage({"usage": usage_data or {}}, "text")
            else:
                _record_live_usage({"usage": usage_data or {}}, "text")

            if not emitted:
                raise LLMUnavailable("DeepSeek вернул пустой поток", provider="deepseek")
            return

    raise LLMUnavailable("DeepSeek недоступен", provider="deepseek")


def deepseek_chat_sync(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    retries: int = MAX_RETRIES,
    background: bool = True,
    reasoning_effort: str | None = None,
    max_tokens: int | None = None,
) -> str:
    """Фоновый вызов DeepSeek (Celery worker): thinking off + дневной стоп-кран."""
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")

    effort = (
        reasoning_effort
        if reasoning_effort is not None
        else str(getattr(settings, "deepseek_autoheal_reasoning_effort", "none") or "none")
    )
    limit = (
        int(max_tokens)
        if max_tokens is not None
        else int(getattr(settings, "llm_max_output_tokens", 400) or 400)
    )
    if background:
        allowed, reason = llm_budget.reserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")
    url = _chat_url()
    payload = _payload(
        messages,
        temperature,
        json_mode,
        reasoning_effort=effort,
        max_tokens=limit,
    )
    timeout = httpx.Timeout(settings.deepseek_timeout)

    with use_sync_http_client(
        "deepseek_sync",
        client_cls=httpx.Client,
        timeout=timeout,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, retries + 1):
            try:
                response = client.post(url, json=payload, headers=_headers(), **req_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(f"DeepSeek сеть: {type(exc).__name__}", provider="deepseek") from exc

            if response.status_code in RETRY_STATUS:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                raise _status_error(response.status_code)

            if response.status_code >= 400:
                raise _status_error(response.status_code)

            data = response.json() or {}
            if background:
                _record_usage(data, "text")
            else:
                _record_live_usage(data, "text")
            return _extract_content_from_data(data)

    raise LLMUnavailable("DeepSeek недоступен")


def deepseek_vision_sync(
    system_prompt: str,
    user_text: str,
    images_b64: list[str],
    *,
    retries: int = 1,
) -> str:
    """Экономный DeepSeek Vision (фон): image_url base64 JPEG, detail=auto, thinking off.

    Участвует в общем Redis circuit-breaker (`llm_cb:deepseek:until`): при
    активной паузе не тратит квоту и не ходит в сеть, при 401/402/403 или
    исчерпании повторов взводит паузу для всех сервисов.
    """
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")
    if not images_b64:
        raise LLMUnavailable("Vision: нет изображения", provider="deepseek")
    wait = breaker_remaining("deepseek")
    if wait > 0:
        raise LLMUnavailable(
            f"DeepSeek в паузе ещё {wait:.0f} c (circuit-breaker)", provider="deepseek"
        )
    allowed, reason = llm_budget.reserve_call(settings, "vision")
    if not allowed:
        raise LLMUnavailable(f"дневной лимит Vision исчерпан: {reason}", provider="deepseek")

    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    for encoded in images_b64:
        content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{encoded}",
                    "detail": "auto",
                },
            }
        )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": content},
    ]
    payload = _payload(
        messages,
        0.0,
        True,
        reasoning_effort=str(
            getattr(settings, "deepseek_autoheal_reasoning_effort", "none") or "none"
        ),
        max_tokens=int(getattr(settings, "llm_max_output_tokens", 400) or 400),
    )
    url = _chat_url()
    timeout = httpx.Timeout(settings.deepseek_timeout)
    with use_sync_http_client(
        "deepseek_sync",
        client_cls=httpx.Client,
        timeout=timeout,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        for attempt in range(1, max(1, retries) + 1):
            try:
                response = client.post(url, json=payload, headers=_headers(), **req_kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                _note_failure("deepseek", None)
                raise LLMUnavailable(
                    f"DeepSeek Vision сеть: {type(exc).__name__}", provider="deepseek"
                ) from exc
            if response.status_code in RETRY_STATUS:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                _note_failure("deepseek", response.status_code)
                raise _status_error(response.status_code)
            if response.status_code >= 400:
                _note_failure("deepseek", response.status_code)
                raise _status_error(response.status_code)
            data = response.json() or {}
            _record_usage(data, "vision")
            text = _extract_content_from_data(data)
            _note_success("deepseek", used_fallback=False)
            return text
    _note_failure("deepseek", None)
    raise LLMUnavailable("DeepSeek Vision недоступен", provider="deepseek")


# --- circuit-breaker и статус -------------------------------------------------


def _cooldown_seconds(status: int | None) -> float:
    window = float(getattr(settings, "llm_cooldown_seconds", 300.0) or 0.0)
    if window <= 0:
        return 0.0
    if status in HARD_STATUS:
        return window
    return min(window, SLOW_COOLDOWN_CAP)


def breaker_remaining(name: str | None) -> float:
    """Сколько секунд провайдер ещё пропускается (0 — доступен).

    Проверяет как локальный in-memory кэш, так и общий ключ Redis
    `llm_cb:{name}:until` (единая пауза для `backend`, `worker`, `worker-bulk` и `vision`).
    """
    if not name:
        return 0.0
    now_mono = time.monotonic()
    with _state_lock:
        until = _breaker_until.get(name, 0.0)
    local_rem = max(0.0, until - now_mono)
    remote_rem = 0.0
    client = _breaker_redis()
    if client is not None:
        try:
            raw = client.get(_breaker_key(name))
            if raw not in (None, ""):
                remote_until = float(raw)
                remote_rem = max(0.0, remote_until - time.time())
                if remote_rem > local_rem:
                    with _state_lock:
                        _breaker_until[name] = time.monotonic() + remote_rem
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой чтения из Redis: %s", exc)
    return max(local_rem, remote_rem)


def _note_failure(name: str, status: int | None) -> None:
    seconds = _cooldown_seconds(status)
    if seconds <= 0:
        return
    with _state_lock:
        _breaker_until[name] = time.monotonic() + seconds
    client = _breaker_redis()
    if client is not None:
        try:
            client.set(
                _breaker_key(name),
                f"{time.time() + seconds:.3f}",
                ex=max(1, int(math.ceil(seconds))),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой записи в Redis: %s", exc)
    logger.warning(
        "LLM %s недоступен (status=%s): пауза %.0f c (общий Redis breaker)",
        name,
        status if status is not None else "network",
        seconds,
    )


def _note_success(name: str, *, used_fallback: bool) -> None:
    with _state_lock:
        _breaker_until.pop(name, None)
        _stats["last_provider"] = name
        _stats["successes"] += 1
        if used_fallback:
            _stats["fallbacks"] += 1
    client = _breaker_redis()
    if client is not None:
        try:
            client.delete(_breaker_key(name))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой сброса в Redis: %s", exc)
    _current_provider.set(name)


def provider_used() -> str | None:
    """Провайдер, ответивший в ТЕКУЩЕМ вызове (contextvars — без гонки)."""
    return _current_provider.get()


def llm_status() -> dict[str, Any]:
    """Статус провайдеров для `/health/ready`: только имена и булевы, без секретов."""
    primary = provider()
    fallback = fallback_provider()
    with _state_lock:
        last = _stats["last_provider"]
        fallbacks_total = _stats["fallbacks"]
    return {
        "primary": {
            "provider": primary,
            "configured": _configured(primary),
            "cooldown": round(breaker_remaining(primary), 1),
        },
        "fallback": {
            "provider": fallback,
            "configured": _configured(fallback),
            "cooldown": round(breaker_remaining(fallback), 1),
        },
        "last_provider": last,
        "fallbacks_total": fallbacks_total,
    }


def reset_runtime_state() -> None:
    """Сброс breaker/статистики (тесты и ручная диагностика)."""
    with _state_lock:
        _breaker_until.clear()
        _stats["last_provider"] = None
        _stats["successes"] = 0
        _stats["fallbacks"] = 0
    client = _breaker_redis()
    if client is not None:
        try:
            client.delete(_breaker_key("deepseek"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM breaker: сбой очистки в Redis: %s", exc)
    _current_provider.set(None)


async def _call_async(
    name: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    json_mode: bool,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> str:
    return await deepseek_chat(
        messages,
        temperature=temperature,
        json_mode=json_mode,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )


def _call_sync(
    name: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    json_mode: bool,
) -> str:
    return deepseek_chat_sync(messages, temperature=temperature, json_mode=json_mode)


async def chat(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> str:
    """Ответ LLM: основной провайдер, при сбое — резерв (см. `provider_chain`)."""
    chain = provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary = chain[0]
    reasons: list[str] = []

    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            logger.debug("LLM %s пропущен: ключ не задан", name)
            continue
        wait = breaker_remaining(name)
        if wait > 0:
            reasons.append(f"{name}: пауза {wait:.0f} c")
            logger.debug("LLM %s в паузе ещё %.0f c — пропускаю", name, wait)
            continue
        try:
            call_kwargs: dict[str, Any] = {
                "temperature": temperature,
                "json_mode": json_mode,
            }
            if max_tokens is not None:
                call_kwargs["max_tokens"] = max_tokens
            if reasoning_effort is not None:
                call_kwargs["reasoning_effort"] = reasoning_effort
            text = await _call_async(name, messages, **call_kwargs)
        except LLMUnavailable as exc:
            _note_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            if name != chain[-1]:
                logger.warning("LLM %s недоступен (%s) → пробую резерв", name, exc)
            continue
        _note_success(name, used_fallback=name != primary)
        if name != primary:
            logger.warning(
                "LLM: ответил резервный провайдер %s (основной %s недоступен)", name, primary
            )
        else:
            logger.debug("LLM: ответил провайдер %s", name)
        return text

    message = "; ".join(reasons) if reasons else "провайдеры не настроены"
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {message}")


async def chat_stream(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый ответ LLM с уважением общего Redis circuit-breaker."""
    chain = provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary = chain[0]
    reasons: list[str] = []

    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        wait = breaker_remaining(name)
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
                    _current_provider.set(name)
                    first_chunk = False
                yield piece
        except LLMUnavailable as exc:
            _note_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            raise
        _note_success(name, used_fallback=name != primary)
        return

    message = "; ".join(reasons) if reasons else "провайдеры не настроены"
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {message}")


def chat_sync(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    providers: list[str] | None = None,
) -> str:
    """Синхронный вариант `chat` для Celery worker: DeepSeek + дневной стоп-кран.

    `providers` — явный список провайдеров (override цепочки); допустим только `deepseek`.
    """
    if providers is not None:
        chain = [name for name in providers if name in PROVIDERS]
    else:
        chain = provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary = chain[0]
    reasons: list[str] = []

    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        wait = breaker_remaining(name)
        if wait > 0:
            reasons.append(f"{name}: пауза {wait:.0f} c")
            continue
        try:
            text = _call_sync(name, messages, temperature=temperature, json_mode=json_mode)
        except LLMUnavailable as exc:
            _note_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            if name != chain[-1]:
                logger.warning("LLM %s недоступен (%s) → пробую резерв", name, exc)
            continue
        _note_success(name, used_fallback=name != primary)
        if name != primary:
            logger.warning(
                "LLM: ответил резервный провайдер %s (основной %s недоступен)", name, primary
            )
        return text

    message = "; ".join(reasons) if reasons else "провайдеры не настроены"
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {message}")


async def chat_stream(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str]:
    """Потоковый ответ LLM с уважением общего Redis circuit-breaker."""
    chain = provider_chain()
    if not chain:
        raise LLMUnavailable("LLM отключён: LLM_PROVIDER=stub или провайдер не задан")
    primary = chain[0]
    reasons: list[str] = []

    for name in chain:
        if not _configured(name):
            reasons.append(f"{name}: ключ не задан")
            continue
        wait = breaker_remaining(name)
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
                    _current_provider.set(name)
                    first_chunk = False
                yield piece
        except LLMUnavailable as exc:
            _note_failure(name, exc.status)
            reasons.append(f"{name}: {exc}")
            raise
        _note_success(name, used_fallback=name != primary)
        return

    message = "; ".join(reasons) if reasons else "провайдеры не настроены"
    raise LLMUnavailable(f"все LLM-провайдеры недоступны: {message}")
