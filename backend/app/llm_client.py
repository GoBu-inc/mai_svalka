"""Единый LLM-клиент backend: DeepSeek (OpenAI-совместимый API), GigaChat отключён.

Фаза 19: провайдер только `deepseek` (модель `deepseek-flash`). GigaChat удалён из
цепочки/фолбэка; legacy-функции существуют только как заглушки без сети.

* живые ответы (`deepseek_chat`): `reasoning_effort=low` (`DEEPSEEK_CHAT_REASONING_EFFORT`);
* фон (`deepseek_chat_sync`, `deepseek_vision_sync`): `reasoning_effort=none`,
  `max_tokens<=LLM_MAX_OUTPUT_TOKENS`, дневной стоп-кран `app/llm_budget.py`;
* circuit-breaker после `401/402/403` — пауза `LLM_COOLDOWN_SECONDS`, транзиентные ≤30 с;
* ключ API не попадает ни в логи, ни в тексты исключений.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import random
import threading
import time
import weakref
from typing import Any

import httpx

from .config import settings
from . import llm_budget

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

# Клиенты GigaChat по каждому host (async-клиент привязан к своему event loop).
_giga_sync_clients: dict[str, Any] = {}
_giga_async_clients: dict[str, Any] = {}
_giga_async_loop: Any = None
# «Липкий» выбор рабочего host: если официальный endpoint отдаёт 401/403,
# запоминаем резервный и больше не тратим запрос на проверку.
_giga_preferred_host: str | None = None
_giga_clients_lock = threading.Lock()
_giga_sync_lock = threading.Lock()
# Семафор на каждый event loop: переиспользование одного семафора между loop'ами
# даёт RuntimeError «bound to a different loop».
_giga_gates: "weakref.WeakKeyDictionary[Any, asyncio.Semaphore]" = weakref.WeakKeyDictionary()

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
    """Основной провайдер: `deepseek` | `stub` (legacy `gigachat` → deepseek)."""
    value = (settings.llm_provider or "deepseek").strip().lower()
    if value == "gigachat":
        return "deepseek"
    return value if value in PROVIDERS | {"stub"} else "deepseek"


def fallback_provider() -> str | None:
    """Резерв выключен всегда: GigaChat убран из цепочки по умолчанию и принудительно."""
    return None


def provider_chain() -> list[str]:
    """Цепочка вызовов: только DeepSeek (без GigaChat-фолбэка)."""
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
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": settings.deepseek_model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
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
) -> str:
    """Вызов DeepSeek (async). Живые ответы студентам: reasoning_effort=low."""
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")

    url = _chat_url()
    payload = _payload(
        messages,
        temperature,
        json_mode,
        reasoning_effort=str(getattr(settings, "deepseek_chat_reasoning_effort", "low") or "low"),
    )
    timeout = httpx.Timeout(settings.deepseek_timeout)
    if background:
        allowed, reason = llm_budget.reserve_call(settings, "text")
        if not allowed:
            raise LLMUnavailable(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")

    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(1, retries + 1):
            try:
                response = await client.post(url, json=payload, headers=_headers())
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
            return _extract_content_from_data(data)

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

    with httpx.Client(timeout=timeout) as client:
        for attempt in range(1, retries + 1):
            try:
                response = client.post(url, json=payload, headers=_headers())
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
            return _extract_content_from_data(data)

    raise LLMUnavailable("DeepSeek недоступен")


def deepseek_vision_sync(
    system_prompt: str,
    user_text: str,
    images_b64: list[str],
    *,
    retries: int = 1,
) -> str:
    """Экономный DeepSeek Vision (фон): image_url base64 JPEG, detail=auto, thinking off."""
    if not settings.deepseek_api_key:
        raise LLMUnavailable("DEEPSEEK_API_KEY не задан", provider="deepseek")
    if not images_b64:
        raise LLMUnavailable("Vision: нет изображения", provider="deepseek")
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
    with httpx.Client(timeout=timeout) as client:
        for attempt in range(1, max(1, retries) + 1):
            try:
                response = client.post(url, json=payload, headers=_headers())
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                raise LLMUnavailable(
                    f"DeepSeek Vision сеть: {type(exc).__name__}", provider="deepseek"
                ) from exc
            if response.status_code in RETRY_STATUS:
                if attempt < retries:
                    time.sleep(_backoff(attempt))
                    continue
                raise _status_error(response.status_code)
            if response.status_code >= 400:
                raise _status_error(response.status_code)
            data = response.json() or {}
            _record_usage(data, "vision")
            return _extract_content_from_data(data)
    raise LLMUnavailable("DeepSeek Vision недоступен")


# --- GigaChat (ОТКЛЮЧЁН) ----------------------------------------------------
# Фаза 19: провайдер и его SDK не вызываются. Функции оставлены заглушками,
# чтобы старые импорты не падали с ImportError, но сеть не трогается никогда.
# OAuth-токен SDK запрашивает сам на `AUTH_URL = https://ngw.devices.sberbank.ru:9443/api/v2/oauth`
# и кэширует внутри инстанса до истечения (~30 мин), поэтому клиент создаётся один раз.


def _giga_kwargs(base_url: str) -> dict[str, Any]:
    return {
        "base_url": base_url,
        "credentials": settings.gigachat_credentials,
        "scope": settings.gigachat_scope,
        "model": settings.gigachat_model,
        "timeout": settings.gigachat_timeout,
        "verify_ssl_certs": settings.gigachat_verify_ssl,
    }


def _giga_hosts() -> list[str]:
    """Host-ы GigaChat по приоритету: рабочий (или основной) → резервный."""
    primary = settings.gigachat_base_url
    hosts = [_giga_preferred_host or primary]
    secondary = (getattr(settings, "gigachat_fallback_base_url", None) or "").strip()
    if secondary and secondary not in hosts:
        hosts.append(secondary)
    return hosts


def _remember_host(host: str) -> None:
    global _giga_preferred_host
    if _giga_preferred_host != host:
        _giga_preferred_host = host
        logger.info("GigaChat: рабочий host — %s", host)


def _new_giga_client(base_url: str):
    raise LLMUnavailable("GigaChat отключён (Фаза 19): провайдер удалён из стека")


def _get_giga_sync(base_url: str):
    """Синхронный инстанс SDK на host (Celery worker, скрипты)."""
    client = _giga_sync_clients.get(base_url)
    if client is None:
        with _giga_clients_lock:
            client = _giga_sync_clients.get(base_url)
            if client is None:
                client = _new_giga_client(base_url)
                _giga_sync_clients[base_url] = client
                logger.info(
                    "GigaChat: sync-клиент создан (host=%s, model=%s)",
                    base_url,
                    settings.gigachat_model,
                )
    return client


def _get_giga_async(base_url: str):
    """Async-инстанс SDK на host — отдельный и привязанный к текущему event loop.

    `httpx.AsyncClient` внутри SDK нельзя переиспользовать в другом loop
    («Event loop is closed» / «bound to a different loop»), поэтому при смене loop
    кэш пересоздаётся. В проде (uvicorn) loop один → клиент один, OAuth-токен
    переиспользуется. Синхронный и асинхронный инстансы не смешиваются.
    """
    global _giga_async_loop
    loop = asyncio.get_running_loop()
    with _giga_clients_lock:
        if _giga_async_loop is not loop:
            _giga_async_clients.clear()
            _giga_async_loop = loop
        client = _giga_async_clients.get(base_url)
        if client is None:
            client = _new_giga_client(base_url)
            _giga_async_clients[base_url] = client
            logger.info(
                "GigaChat: async-клиент создан для event loop %s (host=%s, model=%s)",
                id(loop),
                base_url,
                settings.gigachat_model,
            )
    return client


def _giga_gate() -> asyncio.Semaphore:
    """Лимит «1 запрос в GigaChat» (физлицо Сбера): семафор на каждый event loop."""
    loop = asyncio.get_running_loop()
    gate = _giga_gates.get(loop)
    if gate is None:
        gate = asyncio.Semaphore(1)
        _giga_gates[loop] = gate
    return gate


def _giga_content(response) -> str:
    if hasattr(response, "choices") and response.choices:
        content = response.choices[0].message.content
    else:
        content = response.messages[0].content
    if isinstance(content, str):
        return content
    # gigachat SDK 0.2.x отдаёт pydantic-объекты ChatContentPart, а не dict.
    parts: list[str] = []
    for item in content or []:
        if isinstance(item, dict):
            parts.append(str(item.get("text", "")))
        else:
            parts.append(str(getattr(item, "text", "") or ""))
    return "".join(parts)


def _giga_payload(messages: list[dict[str, str]], temperature: float) -> dict[str, Any]:
    return {"messages": messages, "temperature": temperature}


def _giga_error(exc: Exception) -> LLMUnavailable:
    """Ошибка SDK/сети → `LLMUnavailable` со статусом (если он есть)."""
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return LLMUnavailable(f"GigaChat HTTP {status}", provider="gigachat", status=status)
    return LLMUnavailable(f"GigaChat {type(exc).__name__}", provider="gigachat")


async def gigachat_chat(messages: list[dict[str, str]], *, temperature: float = 0.0) -> str:
    """GigaChat отключён (Фаза 19): никаких сетевых обращений."""
    raise LLMUnavailable("GigaChat отключён (Фаза 19)", provider="gigachat")


def gigachat_chat_sync(messages: list[dict[str, str]], *, temperature: float = 0.0) -> str:
    """GigaChat отключён (Фаза 19): никаких сетевых обращений."""
    raise LLMUnavailable("GigaChat отключён (Фаза 19)", provider="gigachat")


# --- circuit-breaker и статус -------------------------------------------------


def _cooldown_seconds(status: int | None) -> float:
    window = float(getattr(settings, "llm_cooldown_seconds", 300.0) or 0.0)
    if window <= 0:
        return 0.0
    if status in HARD_STATUS:
        return window
    return min(window, SLOW_COOLDOWN_CAP)


def breaker_remaining(name: str | None) -> float:
    """Сколько секунд провайдер ещё пропускается (0 — доступен)."""
    if not name:
        return 0.0
    with _state_lock:
        until = _breaker_until.get(name, 0.0)
    return max(0.0, until - time.monotonic())


def _note_failure(name: str, status: int | None) -> None:
    seconds = _cooldown_seconds(status)
    if seconds <= 0:
        return
    with _state_lock:
        _breaker_until[name] = time.monotonic() + seconds
    logger.warning(
        "LLM %s недоступен (status=%s): пауза %.0f c, следующие запросы сразу идут в резерв",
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
    """Сброс клиентов/breaker/статистики (тесты и ручная диагностика)."""
    global _giga_async_loop, _giga_preferred_host
    with _state_lock:
        _breaker_until.clear()
        _stats["last_provider"] = None
        _stats["successes"] = 0
        _stats["fallbacks"] = 0
    _current_provider.set(None)
    with _giga_clients_lock:
        _giga_sync_clients.clear()
        _giga_async_clients.clear()
        _giga_async_loop = None
        _giga_preferred_host = None
    _giga_gates.clear()


def _with_json_hint(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """GigaChat не понимает `response_format` — гарантируем слово JSON в промпте."""
    if any("json" in str(item.get("content", "")).lower() for item in messages):
        return messages
    patched = [dict(item) for item in messages]
    if patched:
        patched[-1]["content"] = (
            f"{patched[-1].get('content', '')}\n\nВерни ответ строго в формате JSON-объекта."
        )
    return patched


async def _call_async(
    name: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    json_mode: bool,
) -> str:
    return await deepseek_chat(messages, temperature=temperature, json_mode=json_mode)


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
            text = await _call_async(
                name, messages, temperature=temperature, json_mode=json_mode
            )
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


def chat_sync(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    json_mode: bool = False,
    providers: list[str] | None = None,
) -> str:
    """Синхронный вариант `chat` для Celery worker: DeepSeek + дневной стоп-кран.

    `providers` — явный список провайдеров (override цепочки); GigaChat отключён,
    допустим только `deepseek`.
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
