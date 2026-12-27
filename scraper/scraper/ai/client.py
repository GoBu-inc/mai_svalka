"""Единый JSON-клиент DeepSeek для scraper (OpenAI-совместимый API).

Фаза 19 / W1-01b: провайдер только `deepseek` (модель
`DEEPSEEK_MODEL=deepseek-flash`, base URL `https://api.deepseek.com`), `stub` —
офлайн-режим для тестов. Для фоновых задач всегда передаётся
`reasoning_effort=none` (Thinking Mode выключен), `max_tokens=LLM_MAX_OUTPUT_TOKENS`
(по умолчанию 400) и строгий `response_format={"type":"json_object"}`.

Перед каждым вызовом проверяется дневной стоп-кран (`ai/budget.py`): при
достижении `LLM_MAX_CALLS_PER_DAY` / `VISION_MAX_CALLS_PER_DAY` /
`LLM_MAX_DAILY_YUAN` вызов пропускается с WARNING (без обращения к сети).
После ответа учитываются `prompt_tokens`, `prompt_cache_hit_tokens`,
`completion_tokens` и расчётная стоимость в юанях.

Ключ API не попадает ни в логи, ни в тексты исключений.
"""
from __future__ import annotations

import atexit
import json
import random
import threading
import time
import uuid
from typing import Any

import httpx

from ..logging_setup import get_logger
from ..settings import Settings
from . import budget

logger = get_logger("ai.client")

_DEFAULT_HTTPX_CLIENT = httpx.Client
_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: httpx.Client | None = None


def _shared_client() -> httpx.Client:
    """Потокобезопасный пул `httpx.Client` для DeepSeek API."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = httpx.Client(
                timeout=60.0,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
        return _SHARED_CLIENT


def _close_shared_client() -> None:
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
            try:
                _SHARED_CLIENT.close()
            except Exception:  # noqa: BLE001
                pass
            _SHARED_CLIENT = None


atexit.register(_close_shared_client)

# «Жёсткие» ошибки: ключ битый/просроченный или кончились средства.
HARD_STATUS = {401, 402, 403}
# Потолок паузы для транзиентных ошибок (429/5xx/таймаут).
SLOW_COOLDOWN_CAP = 30.0

_breaker_lock = threading.Lock()
_breaker_until: dict[str, float] = {}


class LLMError(RuntimeError):
    """Провайдер недоступен: сеть, таймаут, квота или неверный ключ."""

    def __init__(
        self, message: str, *, provider: str | None = None, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status


class LLMBudgetExceeded(LLMError):
    """Дневной стоп-кран: вызов не сделан, лимит исчерпан."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"дневной лимит LLM исчерпан: {reason}", provider="deepseek")
        self.reason = reason


def truncate_llm_input(text: str | None, limit: int | None = None) -> str:
    """Обрезает входной текст до `LLM_MAX_INPUT_CHARS` (без разрыва середины)."""
    raw = str(text or "")
    cap = int(limit) if limit is not None else 0
    if cap <= 0:
        return raw
    return raw[:cap]


def _configured(settings: Settings, name: str | None) -> bool:
    if name == "deepseek":
        return bool(settings.deepseek_api_key)
    return False


def _chain(settings: Settings) -> list[str]:
    """Цепочка провайдеров: только DeepSeek (или пусто для `stub`)."""
    primary = str(getattr(settings, "llm_provider", "") or "").strip().lower()
    if primary == "gigachat":
        primary = "deepseek"
    if primary == "deepseek":
        return ["deepseek"]
    return []


def _cooldown_seconds(settings: Settings, status: int | None) -> float:
    window = float(getattr(settings, "llm_cooldown_seconds", 300.0) or 0.0)
    if window <= 0:
        return 0.0
    return window if status in HARD_STATUS else min(window, SLOW_COOLDOWN_CAP)


def breaker_remaining(name: str | None) -> float:
    """Сколько секунд провайдер ещё пропускается (0 — доступен)."""
    if not name:
        return 0.0
    with _breaker_lock:
        until = _breaker_until.get(name, 0.0)
    return max(0.0, until - time.monotonic())


def _note_failure(settings: Settings, name: str, status: int | None) -> None:
    seconds = _cooldown_seconds(settings, status)
    if seconds <= 0:
        return
    with _breaker_lock:
        _breaker_until[name] = time.monotonic() + seconds
    logger.warning(
        "LLM %s недоступен (status=%s): пауза %.0f c",
        name,
        status if status is not None else "network",
        seconds,
    )


def reset_breaker() -> None:
    """Сброс breaker'а (тесты и ручная диагностика)."""
    with _breaker_lock:
        _breaker_until.clear()


def llm_health(settings: Settings) -> dict[str, Any]:
    """Статус провайдеров для `/health`: только имена и булевы, без секретов."""
    chain = _chain(settings)
    primary = chain[0] if chain else str(getattr(settings, "llm_provider", "") or "")
    return {
        "primary": {
            "provider": primary,
            "configured": _configured(settings, primary),
            "cooldown": round(breaker_remaining(primary), 1),
        },
        "fallback": {
            "provider": None,
            "configured": False,
            "cooldown": 0.0,
        },
        "model": str(getattr(settings, "deepseek_model", "") or ""),
    }


def find_json_object(text: str) -> str | None:
    """Извлекает первый сбалансированный JSON-объект из ответа модели."""
    if not text:
        return None
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def parse_llm_json(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").replace("```json", "").replace("```", "").strip()
    for candidate in (cleaned, find_json_object(cleaned)):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            continue
    return None


class DeepSeekJSON:
    """Тонкая обёртка над DeepSeek API (без torch/локальных моделей)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._last_call = 0.0
        self._provider_logged = False
        # Провайдер, который реально ответил в последнем вызове (для логов/health).
        self.provider_used: str | None = None
        # True — последний complete_json вернул валидный ответ модели,
        # False — stub/ошибка/стоп-кран (вызывающий код не должен сохранять стаб).
        self.last_call_ok: bool | None = None
        # W5-01 (P2-29): True при транзиентной ошибке сети/5xx/429/стоп-кране.
        self.last_call_transient: bool = False
        self.last_usage: dict[str, Any] = {}
        self.last_error: str = ""

    @property
    def chain(self) -> list[str]:
        return _chain(self.settings)

    @property
    def available(self) -> bool:
        """Есть ли провайдер с ключом (stub → False, сеть не трогаем)."""
        return any(_configured(self.settings, name) for name in self.chain)

    def _throttle(self) -> None:
        rps = max(float(getattr(self.settings, "llm_rps", 0.5) or 0.5), 0.01)
        min_interval = 1.0 / rps
        elapsed = time.monotonic() - self._last_call
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_call = time.monotonic()

    def _call(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        self._throttle()
        chain = self.chain
        if not chain:
            self.last_error = "llm_provider=stub или провайдер не задан"
            raise LLMError("LLM отключён: llm_provider=stub или провайдер не задан")
        name = chain[0]
        if not _configured(self.settings, name):
            self.last_error = "DEEPSEEK_API_KEY не задан"
            raise LLMError("DEEPSEEK_API_KEY не задан", provider="deepseek")
        wait = breaker_remaining(name)
        if wait > 0:
            self.last_error = f"пауза {wait:.0f} c"
            raise LLMError(f"DeepSeek в паузе ещё {wait:.0f} c", provider="deepseek")
        try:
            text = self._call_deepseek(
                system,
                user,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
        except LLMBudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — сеть/квоты/неожиданная ошибка
            error = (
                exc
                if isinstance(exc, LLMError)
                else LLMError(f"deepseek {type(exc).__name__}", provider="deepseek")
            )
            self.last_error = str(error)
            _note_failure(self.settings, name, error.status)
            raise error from exc
        self.provider_used = name
        self._log_provider(name)
        return text

    def _log_provider(self, name: str) -> None:
        if not self._provider_logged:
            self._provider_logged = True
            logger.info(
                "LLM-провайдер: %s (модель %s), thinking: %s",
                name,
                self.settings.deepseek_model,
                getattr(self.settings, "deepseek_autoheal_reasoning_effort", "none"),
            )

    @staticmethod
    def _ensure_json_word(system: str, user: str) -> str:
        """DeepSeek JSON-режим требует слово `json` в промпте (иначе HTTP 400)."""
        if "json" in f"{system}\n{user}".lower():
            return user
        return f"{user}\n\nВерни ответ строго в формате JSON-объекта."

    def build_payload(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """Payload OpenAI-совместимого Chat Completions (вынесен для тестов)."""
        effort = (
            reasoning_effort
            if reasoning_effort is not None
            else getattr(self.settings, "deepseek_autoheal_reasoning_effort", "none")
        )
        limit = (
            int(max_tokens)
            if max_tokens is not None
            else int(getattr(self.settings, "llm_max_output_tokens", 400) or 400)
        )
        payload: dict[str, Any] = {
            "model": self.settings.deepseek_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": self._ensure_json_word(system, user)},
            ],
            "temperature": 0.0,
            "max_tokens": limit,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        if effort:
            payload["reasoning_effort"] = str(effort)
        return payload

    def _call_deepseek(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        """OpenAI-совместимый вызов DeepSeek: JSON-режим, thinking выключен."""
        if not self.settings.deepseek_api_key:
            raise LLMError("DEEPSEEK_API_KEY не задан", provider="deepseek")
        allowed, reason = budget.reserve_call(self.settings, "text")
        if not allowed:
            raise LLMBudgetExceeded(reason)
        url = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        payload = self.build_payload(
            system,
            user,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        # Заголовок Authorization (ключ) не попадает ни в логи, ни в тексты ошибок.
        headers = {
            "Authorization": f"Bearer {self.settings.deepseek_api_key}",
            "Content-Type": "application/json",
        }
        data: dict[str, Any] = {}
        try:
            if httpx.Client is _DEFAULT_HTTPX_CLIENT:
                response = _shared_client().post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.settings.llm_timeout,
                )
            else:
                with httpx.Client(timeout=self.settings.llm_timeout) as client:
                    response = client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json() or {}
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else None
            raise LLMError(f"DeepSeek HTTP {status}", provider="deepseek", status=status) from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMError(
                f"DeepSeek сеть: {type(exc).__name__}", provider="deepseek"
            ) from exc
        usage = data.get("usage") or {}
        try:
            recorded = budget.record_usage(self.settings, usage, kind="text")
            self.last_usage = {"usage": usage, **recorded}
        except Exception as exc:  # noqa: BLE001 — учёт не должен ломать ответ
            logger.debug("LLM-бюджет: не удалось учесть usage: %s", exc)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError("DeepSeek: пустой список choices", provider="deepseek")
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            text = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        else:
            text = str(content or "")
        text = text.strip()
        if not text:
            raise LLMError("DeepSeek вернул пустой ответ", provider="deepseek")
        return text

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        stub: dict[str, Any] | None = None,
        retries: int = 3,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """Возвращает dict. При недоступности LLM/стоп-кране/провале — stub или {}."""
        self.last_call_ok = False
        self.last_call_transient = False
        if not self.available:
            return dict(stub or {})

        prompt = user
        for attempt in range(1, retries + 1):
            try:
                raw = self._call(
                    system,
                    prompt,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            except LLMBudgetExceeded as exc:
                logger.warning("LLM пропущен стоп-краном: %s", exc.reason)
                self.last_error = str(exc)
                self.last_call_transient = True
                return dict(stub or {})
            except Exception as exc:  # noqa: BLE001 — сеть/квоты/HTTP 429 и 5xx
                status = getattr(exc, "status", None)
                is_transient = (
                    status is None
                    or int(status) in (429, 500, 502, 503, 504)
                )
                logger.warning("LLM ошибка (попытка %s/%s): %s", attempt, retries, exc)
                if attempt < retries:
                    time.sleep(2**attempt + random.uniform(0, 1))
                    continue
                self.last_call_transient = is_transient
                self.last_error = str(exc)
                return dict(stub or {})

            data = parse_llm_json(raw)
            if data is not None:
                self.last_call_ok = True
                return data

            logger.warning(
                "LLM вернул невалидный JSON (попытка %s/%s): %r",
                attempt,
                retries,
                (raw or "")[:400],
            )
            prompt = (
                f"{user}\n\nТвой предыдущий ответ был невалидным JSON. "
                "Верни ТОЛЬКО валидный JSON-объект по схеме, без текста вокруг."
            )

        return dict(stub or {})

    @staticmethod
    def nonce() -> str:
        return uuid.uuid4().hex[:8]


__all__ = [
    "DeepSeekJSON",
    "LLMBudgetExceeded",
    "LLMError",
    "breaker_remaining",
    "find_json_object",
    "llm_health",
    "parse_llm_json",
    "reset_breaker",
    "truncate_llm_input",
]
