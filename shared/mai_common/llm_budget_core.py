"""Общая stdlib-логика дневного стоп-крана DeepSeek (W1-01a).

Содержит расчёт суток МСК (`UTC+3`), ключей Redis `llm_budget:{YYYY-MM-DD}:{metric}`,
TTL до полуночи МСК, расчёт стоимости токенов в юанях, работу с JSON-фолбэком
и проверку порогов лимитов. Сетевой транспорт Redis остаётся в сервисах
(`backend/app/llm_budget.py` и `scraper/scraper/ai/budget.py`).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MSK = timezone(timedelta(hours=3))

#: Цены по умолчанию, юаней за 1 млн токенов (переопределяются в `.env`).
DEFAULT_PRICE_CACHE_HIT_PER_M = 0.1
DEFAULT_PRICE_INPUT_PER_M = 1.0
DEFAULT_PRICE_OUTPUT_PER_M = 4.0

METRICS: tuple[str, ...] = (
    "text_calls",
    "vision_calls",
    "prompt_tokens",
    "prompt_cache_hit_tokens",
    "completion_tokens",
    "yuan",
)


def msk_now(now: datetime | None = None) -> datetime:
    """Текущее время в часовом поясе МСК (`UTC+3`)."""
    if now is None:
        return datetime.now(MSK)
    if now.tzinfo is None:
        return now.replace(tzinfo=MSK)
    return now.astimezone(MSK)


def msk_day(now: datetime | None = None) -> str:
    """Календарная дата по МСК в формате `YYYY-MM-DD`."""
    return msk_now(now).strftime("%Y-%m-%d")


def ttl_until_msk_midnight(now: datetime | None = None) -> int:
    """TTL в секундах до полуночи МСК (+60 сек буфер, минимум 60 сек)."""
    moment = msk_now(now)
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((tomorrow - moment).total_seconds()) + 60)


def budget_key(day: str, metric: str) -> str:
    """Общий ключ счётчика бюджета в Redis."""
    return f"llm_budget:{day}:{metric}"


def empty_state(day: str) -> dict[str, Any]:
    """Пустой снимок суточных счётчиков бюджета."""
    state: dict[str, Any] = {"date": day}
    for metric in METRICS:
        state[metric] = 0.0 if metric == "yuan" else 0
    return state


def budget_file_path(settings: Any) -> Path:
    """Путь к локальному JSON-файлу фолбэка бюджета."""
    raw = str(getattr(settings, "llm_budget_state", "") or "/app/.state/llm_budget.json")
    return Path(raw)


def read_budget_file(settings: Any, day: str) -> dict[str, Any]:
    """Читает JSON-состояние бюджета за указанные сутки МСК."""
    path = budget_file_path(settings)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_state(day)
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return empty_state(day)
    state = empty_state(day)
    for metric in METRICS:
        try:
            state[metric] = (
                float(data.get(metric) or 0.0)
                if metric == "yuan"
                else int(data.get(metric) or 0)
            )
        except (TypeError, ValueError):
            pass
    return state


def write_budget_file(settings: Any, state: dict[str, Any]) -> OSError | None:
    """Атомарно записывает JSON-состояние бюджета; возвращает ошибку либо `None`."""
    path = budget_file_path(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        return exc
    return None


def apply_metric_delta(state: dict[str, Any], day: str, metric: str, amount: float) -> dict[str, Any]:
    """Применяет дельту к снимку счётчиков бюджета."""
    if metric == "yuan":
        state["yuan"] = round(float(state.get("yuan") or 0.0) + float(amount), 8)
    else:
        state[metric] = int(state.get(metric) or 0) + int(amount)
    state["date"] = day
    return state


def price_config(settings: Any) -> tuple[float, float, float]:
    """`(cache_hit, input_miss, output)` в юанях за 1 млн токенов."""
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
    """Нормализует `usage` DeepSeek и считает стоимость в юанях."""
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
    yuan = (
        cache_hit * hit_price + miss * input_price + completion_tokens * output_price
    ) / 1_000_000.0
    return {
        "prompt_tokens": prompt_tokens,
        "prompt_cache_hit_tokens": cache_hit,
        "completion_tokens": completion_tokens,
        "yuan": round(yuan, 8),
    }


def evaluate_budget_block(settings: Any, state: dict[str, Any], kind: str = "text") -> str:
    """Пустая строка — вызов разрешён; иначе текст причины сработавшего стоп-крана."""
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


def cycle_deltas(before: dict[str, Any], after: dict[str, Any]) -> dict[str, int | float]:
    """Разность счётчиков бюджета между снимками `before` и `after`."""
    return {
        "text_calls": int(after.get("text_calls") or 0) - int(before.get("text_calls") or 0),
        "vision_calls": int(after.get("vision_calls") or 0) - int(before.get("vision_calls") or 0),
        "prompt_tokens": int(after.get("prompt_tokens") or 0) - int(before.get("prompt_tokens") or 0),
        "prompt_cache_hit_tokens": int(after.get("prompt_cache_hit_tokens") or 0)
        - int(before.get("prompt_cache_hit_tokens") or 0),
        "completion_tokens": int(after.get("completion_tokens") or 0)
        - int(before.get("completion_tokens") or 0),
        "yuan": float(after.get("yuan") or 0.0) - float(before.get("yuan") or 0.0),
    }


__all__ = [
    "DEFAULT_PRICE_CACHE_HIT_PER_M",
    "DEFAULT_PRICE_INPUT_PER_M",
    "DEFAULT_PRICE_OUTPUT_PER_M",
    "METRICS",
    "MSK",
    "apply_metric_delta",
    "budget_file_path",
    "budget_key",
    "cycle_deltas",
    "empty_state",
    "evaluate_budget_block",
    "msk_day",
    "msk_now",
    "price_config",
    "read_budget_file",
    "ttl_until_msk_midnight",
    "usage_cost_yuan",
    "write_budget_file",
]
