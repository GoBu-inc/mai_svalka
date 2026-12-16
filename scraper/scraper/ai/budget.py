"""Дневной финансовый стоп-кран и учёт расходов DeepSeek (scraper/worker-bulk).

Счётчики ведутся за календарные сутки по МСК:
* Redis (общий для scraper и backend/worker-bulk): ключи
  `llm_budget:{YYYY-MM-DD}:{metric}` с TTL до конца суток МСК;
* запасной вариант — JSON-файл `LLM_BUDGET_STATE` (`/app/.state/llm_budget.json`),
  если Redis недоступен или `REDIS_URL` не задан.

Лимиты (`.env`):
* `LLM_MAX_CALLS_PER_DAY=400` — текстовые/JSON-вызовы фона;
* `VISION_MAX_CALLS_PER_DAY=100` — Vision-вызовы фона;
* `LLM_MAX_DAILY_YUAN=3.0` — расчётная стоимость в юанях за сутки.

Модуль лёгкий: только stdlib (redis — минимальный RESP2 поверх socket), без ML.
"""
from __future__ import annotations

import json
import socket
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..logging_setup import get_logger

logger = get_logger("ai.budget")

MSK = timezone(timedelta(hours=3))

#: Цены по умолчанию, юаней за 1 млн токенов (переопределяются в `.env`).
DEFAULT_PRICE_CACHE_HIT_PER_M = 0.1
DEFAULT_PRICE_INPUT_PER_M = 1.0
DEFAULT_PRICE_OUTPUT_PER_M = 4.0

_METRICS = (
    "text_calls",
    "vision_calls",
    "prompt_tokens",
    "prompt_cache_hit_tokens",
    "completion_tokens",
    "yuan",
)
_file_lock = threading.Lock()


def msk_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(MSK)
    if now.tzinfo is None:
        return now.replace(tzinfo=MSK)
    return now.astimezone(MSK)


def msk_day(now: datetime | None = None) -> str:
    return msk_now(now).strftime("%Y-%m-%d")


def ttl_until_msk_midnight(now: datetime | None = None) -> int:
    moment = msk_now(now)
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((tomorrow - moment).total_seconds()) + 60)


def _redis_key(day: str, metric: str) -> str:
    return f"llm_budget:{day}:{metric}"


def _redis_url(settings: Any) -> str:
    url = str(getattr(settings, "redis_url", "") or "").strip()
    return url if url.startswith("redis://") or url.startswith("rediss://") else ""


def _parse_redis_url(url: str) -> tuple[str, int]:
    raw = url if "://" in url else "redis://" + url
    parts = urlsplit(raw)
    return parts.hostname or "redis", int(parts.port or 6379)


def _redis_auth_args(url: str) -> tuple[str, ...]:
    """`AUTH`-аргументы из URL (`redis://:pass@redis:6379/0` → `("AUTH", "pass")`).

    Прод-стек требует пароль Redis (`--requirepass`), иначе минимальный RESP2
    клиент получает `NOAUTH` и бюджет уходит в локальный файл вместо Redis.
    """
    raw = str(url or "").strip()
    if not raw:
        return ()
    if "://" not in raw:
        raw = "redis://" + raw
    parts = urlsplit(raw)
    password = parts.password or ""
    if not password:
        return ()
    username = parts.username or ""
    return ("AUTH", username, password) if username else ("AUTH", password)


def _encode(*args: str) -> bytes:
    parts = [f"*{len(args)}\r\n".encode("ascii")]
    for arg in args:
        payload = str(arg).encode("utf-8")
        parts.append(f"${len(payload)}\r\n".encode("ascii"))
        parts.append(payload + b"\r\n")
    return b"".join(parts)


def _read_reply(stream: Any) -> Any:
    line = stream.readline()
    if not line:
        return None
    prefix, _, _rest = line.partition(b"\r\n")
    if prefix.startswith(b"-"):
        raise RuntimeError(prefix[1:].decode("utf-8", "replace"))
    if prefix.startswith(b"+") or prefix.startswith(b":"):
        return prefix[1:].decode("utf-8", "replace")
    if prefix.startswith(b"$"):
        length = int(prefix[1:])
        if length < 0:
            return None
        data = stream.read(length)
        stream.read(2)
        return data.decode("utf-8", "replace")
    if prefix.startswith(b"*"):
        count = int(prefix[1:])
        if count < 0:
            return None
        return [_read_reply(stream) for _ in range(count)]
    return None


def _redis_command(url: str, *args: str, timeout: float = 1.0) -> Any:
    host, port = _parse_redis_url(url)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        stream = sock.makefile("rb")
        try:
            auth = _redis_auth_args(url)
            if auth:
                sock.sendall(_encode(*auth))
                _read_reply(stream)
            sock.sendall(_encode(*args))
            return _read_reply(stream)
        finally:
            stream.close()


def _file_path(settings: Any) -> Path:
    raw = str(getattr(settings, "llm_budget_state", "") or "/app/.state/llm_budget.json")
    return Path(raw)


def _empty_state(day: str) -> dict[str, Any]:
    state: dict[str, Any] = {"date": day}
    for metric in _METRICS:
        state[metric] = 0.0 if metric == "yuan" else 0
    return state


def _read_file(settings: Any, day: str) -> dict[str, Any]:
    path = _file_path(settings)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_state(day)
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return _empty_state(day)
    state = _empty_state(day)
    for metric in _METRICS:
        try:
            state[metric] = (
                float(data.get(metric) or 0.0)
                if metric == "yuan"
                else int(data.get(metric) or 0)
            )
        except (TypeError, ValueError):
            pass
    return state


def _write_file(settings: Any, state: dict[str, Any]) -> None:
    path = _file_path(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:  # noqa: BLE001 — бюджет не должен ронять сбор
        logger.debug("LLM-бюджет: не удалось записать %s: %s", path, exc)


def _incr_metric(settings: Any, day: str, metric: str, amount: float = 1.0) -> None:
    url = _redis_url(settings)
    if url:
        try:
            key = _redis_key(day, metric)
            if metric == "yuan":
                _redis_command(url, "INCRBYFLOAT", key, f"{float(amount):.8f}")
            else:
                _redis_command(url, "INCRBY", key, str(int(amount)))
            _redis_command(url, "EXPIRE", key, str(ttl_until_msk_midnight()))
            return
        except (OSError, RuntimeError, ValueError):
            pass
    with _file_lock:
        state = _read_file(settings, day)
        if metric == "yuan":
            state["yuan"] = round(float(state.get("yuan") or 0.0) + float(amount), 8)
        else:
            state[metric] = int(state.get(metric) or 0) + int(amount)
        state["date"] = day
        _write_file(settings, state)


def snapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Снимок суточных счётчиков (text/vision/tokens/¥)."""
    day = msk_day(now)
    state = _empty_state(day)
    url = _redis_url(settings)
    if url:
        try:
            for metric in _METRICS:
                raw = _redis_command(url, "GET", _redis_key(day, metric))
                value = float(raw) if raw not in (None, "") else 0.0
                state[metric] = round(value, 8) if metric == "yuan" else int(value)
            return state
        except (OSError, RuntimeError, ValueError):
            pass
    return _read_file(settings, day)


def price_config(settings: Any) -> tuple[float, float, float]:
    """(cache_hit, input_miss, output) юаней за 1M токенов."""
    hit = float(
        getattr(settings, "deepseek_price_cache_hit_per_m", DEFAULT_PRICE_CACHE_HIT_PER_M) or 0.0
    )
    inp = float(
        getattr(settings, "deepseek_price_input_per_m", DEFAULT_PRICE_INPUT_PER_M) or 0.0
    )
    out = float(
        getattr(settings, "deepseek_price_output_per_m", DEFAULT_PRICE_OUTPUT_PER_M) or 0.0
    )
    return hit, inp, out


def usage_cost_yuan(settings: Any, usage: dict[str, Any] | None) -> dict[str, int | float]:
    """Нормализует usage DeepSeek и считает стоимость в юанях."""
    data = dict(usage or {})
    prompt_tokens = int(data.get("prompt_tokens") or 0)
    completion_tokens = int(data.get("completion_tokens") or 0)
    cache_hit = int(data.get("prompt_cache_hit_tokens") or 0)
    if not cache_hit:
        details = data.get("prompt_tokens_details") or {}
        if isinstance(details, dict):
            cache_hit = int(details.get("cached_tokens") or 0)
    cache_hit = max(0, min(cache_hit, prompt_tokens))
    miss = max(0, prompt_tokens - cache_hit)
    hit_price, input_price, output_price = price_config(settings)
    yuan = (cache_hit * hit_price + miss * input_price + completion_tokens * output_price) / 1_000_000.0
    return {
        "prompt_tokens": prompt_tokens,
        "prompt_cache_hit_tokens": cache_hit,
        "completion_tokens": completion_tokens,
        "yuan": round(yuan, 8),
    }


def budget_block_reason(settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None) -> str:
    """Пустая строка — можно звать LLM; иначе причина блокировки."""
    state = snap or snapshot(settings)
    text_limit = int(getattr(settings, "llm_max_calls_per_day", 400) or 0)
    vision_limit = int(getattr(settings, "vision_max_calls_per_day", 100) or 0)
    yuan_limit = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    if kind == "vision":
        if vision_limit > 0 and int(state.get("vision_calls") or 0) >= vision_limit:
            return (
                f"VISION_MAX_CALLS_PER_DAY={vision_limit} "
                f"(сделано {int(state.get('vision_calls') or 0)})"
            )
    elif text_limit > 0 and int(state.get("text_calls") or 0) >= text_limit:
        return (
            f"LLM_MAX_CALLS_PER_DAY={text_limit} "
            f"(сделано {int(state.get('text_calls') or 0)})"
        )
    if yuan_limit > 0 and float(state.get("yuan") or 0.0) >= yuan_limit:
        return (
            f"LLM_MAX_DAILY_YUAN={yuan_limit:.2f}¥ "
            f"(потрачено {float(state.get('yuan') or 0.0):.4f}¥)"
        )
    return ""


def check_budget(settings: Any, kind: str = "text", *, now: datetime | None = None) -> tuple[bool, str]:
    state = snapshot(settings, now=now)
    reason = budget_block_reason(settings, kind, snap=state)
    return (False, reason) if reason else (True, "")


def reserve_call(settings: Any, kind: str = "text") -> tuple[bool, str]:
    """Проверяет лимиты и увеличивает счётчик вызовов (до HTTP-запроса)."""
    allowed, reason = check_budget(settings, kind)
    if not allowed:
        logger.warning(
            "LLM-стоп-кран: фоновый %s-вызов DeepSeek пропущен — %s. "
            "Лимиты возобновятся в 00:00 МСК.",
            "Vision" if kind == "vision" else "текстовый",
            reason,
        )
        return False, reason
    metric = "vision_calls" if kind == "vision" else "text_calls"
    _incr_metric(settings, msk_day(), metric, 1)
    return True, ""


def record_usage(
    settings: Any,
    usage: dict[str, Any] | None,
    *,
    kind: str = "text",
) -> dict[str, Any]:
    """Учитывает токены и расчётную стоимость после ответа DeepSeek."""
    normalized = usage_cost_yuan(settings, usage)
    day = msk_day()
    _incr_metric(settings, day, "prompt_tokens", normalized["prompt_tokens"])
    _incr_metric(settings, day, "prompt_cache_hit_tokens", normalized["prompt_cache_hit_tokens"])
    _incr_metric(settings, day, "completion_tokens", normalized["completion_tokens"])
    _incr_metric(settings, day, "yuan", float(normalized["yuan"]))
    return {"kind": kind, **normalized}


def _fmt_yuan(value: float) -> str:
    return f"{float(value or 0.0):.4f}¥"


def format_cycle_summary(
    settings: Any,
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    label: str = "autoheal",
) -> str:
    """Одна сводная строка: за прогон и за сегодня."""
    d_text = int(after.get("text_calls") or 0) - int(before.get("text_calls") or 0)
    d_vision = int(after.get("vision_calls") or 0) - int(before.get("vision_calls") or 0)
    d_prompt = int(after.get("prompt_tokens") or 0) - int(before.get("prompt_tokens") or 0)
    d_cache = int(after.get("prompt_cache_hit_tokens") or 0) - int(
        before.get("prompt_cache_hit_tokens") or 0
    )
    d_completion = int(after.get("completion_tokens") or 0) - int(
        before.get("completion_tokens") or 0
    )
    d_yuan = float(after.get("yuan") or 0.0) - float(before.get("yuan") or 0.0)
    text_limit = int(getattr(settings, "llm_max_calls_per_day", 400) or 0)
    vision_limit = int(getattr(settings, "vision_max_calls_per_day", 100) or 0)
    yuan_limit = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    prompt_total = int(after.get("prompt_tokens") or 0)
    cache_pct = (
        round(100.0 * int(after.get("prompt_cache_hit_tokens") or 0) / max(1, prompt_total))
        if prompt_total
        else 0
    )
    return (
        f"LLM-бюджет [{label}]: за прогон text={d_text} vision={d_vision} "
        f"prompt={d_prompt} cache_hit={d_cache} completion={d_completion} {_fmt_yuan(d_yuan)} | "
        f"за сегодня text={int(after.get('text_calls') or 0)}/{text_limit} "
        f"vision={int(after.get('vision_calls') or 0)}/{vision_limit} "
        f"prompt={prompt_total} cache_hit={int(after.get('prompt_cache_hit_tokens') or 0)} "
        f"({cache_pct}%) completion={int(after.get('completion_tokens') or 0)} "
        f"{_fmt_yuan(float(after.get('yuan') or 0.0))}/{yuan_limit:.2f}¥"
    )


def log_cycle_summary(
    settings: Any,
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    label: str = "autoheal",
) -> str:
    line = format_cycle_summary(settings, before, after, label=label)
    logger.info(line)
    return line


def reset_state_for_tests(settings: Any) -> None:
    """Обнулить суточные счётчики (только тесты/ручная диагностика)."""
    day = msk_day()
    url = _redis_url(settings)
    if url:
        try:
            for metric in _METRICS:
                _redis_command(url, "DEL", _redis_key(day, metric))
        except (OSError, RuntimeError, ValueError):
            pass
    with _file_lock:
        _write_file(settings, _empty_state(day))


__all__ = [
    "MSK",
    "budget_block_reason",
    "check_budget",
    "format_cycle_summary",
    "log_cycle_summary",
    "msk_day",
    "record_usage",
    "reset_state_for_tests",
    "reserve_call",
    "snapshot",
    "usage_cost_yuan",
]
