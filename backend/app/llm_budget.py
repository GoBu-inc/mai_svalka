"""Дневной финансовый стоп-кран DeepSeek для backend/worker-bulk (Фаза 19).

Счётчики общие со scraper: Redis-ключи `llm_budget:{YYYY-MM-DD}:{metric}`
с TTL до конца суток по МСК; запасной вариант — JSON-файл
`LLM_BUDGET_STATE` (`/app/.state/llm_budget.json`).

Фон (`worker-bulk`, извлечение метаданных, авто-нейминг) проверяет лимиты
`LLM_MAX_CALLS_PER_DAY`, `VISION_MAX_CALLS_PER_DAY`, `LLM_MAX_DAILY_YUAN` и
пропускает вызовы с WARNING. Живые запросы пользователей (`/search/ai`)
этот модуль не блокирует — у них свои лимиты `AI_RATE_*`.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))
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


def _key(day: str, metric: str) -> str:
    return f"llm_budget:{day}:{metric}"


def _redis_client(settings: Any):
    url = str(getattr(settings, "redis_url", "") or "").strip()
    if not url.startswith("redis://") and not url.startswith("rediss://"):
        return None
    try:
        import redis  # синхронный клиент уже в зависимостях backend

        client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=1.0)
        client.ping()
        return client
    except Exception:  # noqa: BLE001 — Redis недоступен → файл
        return None


def _empty(day: str) -> dict[str, Any]:
    state: dict[str, Any] = {"date": day}
    for metric in _METRICS:
        state[metric] = 0.0 if metric == "yuan" else 0
    return state


def _file_path(settings: Any) -> Path:
    raw = str(getattr(settings, "llm_budget_state", "") or "/app/.state/llm_budget.json")
    return Path(raw)


def _read_file(settings: Any, day: str) -> dict[str, Any]:
    try:
        data = json.loads(_file_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty(day)
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return _empty(day)
    state = _empty(day)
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
    except OSError as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: не удалось записать %s: %s", path, exc)


def snapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    day = msk_day(now)
    state = _empty(day)
    client = _redis_client(settings)
    if client is not None:
        try:
            for metric in _METRICS:
                raw = client.get(_key(day, metric))
                value = float(raw) if raw not in (None, "") else 0.0
                state[metric] = round(value, 8) if metric == "yuan" else int(value)
            client.close()
            return state
        except Exception:  # noqa: BLE001
            pass
    return _read_file(settings, day)


def _incr(settings: Any, day: str, metric: str, amount: float = 1.0) -> None:
    client = _redis_client(settings)
    if client is not None:
        try:
            if metric == "yuan":
                client.incrbyfloat(_key(day, metric), float(amount))
            else:
                client.incrby(_key(day, metric), int(amount))
            client.expire(_key(day, metric), ttl_until_msk_midnight())
            client.close()
            return
        except Exception:  # noqa: BLE001
            pass
    with _file_lock:
        state = _read_file(settings, day)
        if metric == "yuan":
            state["yuan"] = round(float(state.get("yuan") or 0.0) + float(amount), 8)
        else:
            state[metric] = int(state.get(metric) or 0) + int(amount)
        state["date"] = day
        _write_file(settings, state)


def price_config(settings: Any) -> tuple[float, float, float]:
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


def budget_block_reason(settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None) -> str:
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
    reason = budget_block_reason(settings, kind, snap=snapshot(settings, now=now))
    return (False, reason) if reason else (True, "")


def reserve_call(settings: Any, kind: str = "text") -> tuple[bool, str]:
    allowed, reason = check_budget(settings, kind)
    if not allowed:
        logger.warning(
            "LLM-стоп-кран (backend/%s): фоновый %s-вызов DeepSeek пропущен — %s. "
            "Лимиты возобновятся в 00:00 МСК.",
            getattr(settings, "worker_llm_provider", "deepseek"),
            "Vision" if kind == "vision" else "текстовый",
            reason,
        )
        return False, reason
    metric = "vision_calls" if kind == "vision" else "text_calls"
    _incr(settings, msk_day(), metric, 1)
    return True, ""


def record_usage(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, Any]:
    normalized = usage_cost_yuan(settings, usage)
    day = msk_day()
    _incr(settings, day, "prompt_tokens", normalized["prompt_tokens"])
    _incr(settings, day, "prompt_cache_hit_tokens", normalized["prompt_cache_hit_tokens"])
    _incr(settings, day, "completion_tokens", normalized["completion_tokens"])
    _incr(settings, day, "yuan", float(normalized["yuan"]))
    return {"kind": kind, **normalized}


def format_cycle_summary(
    settings: Any, before: dict[str, Any], after: dict[str, Any], *, label: str = "worker"
) -> str:
    d_text = int(after.get("text_calls") or 0) - int(before.get("text_calls") or 0)
    d_vision = int(after.get("vision_calls") or 0) - int(before.get("vision_calls") or 0)
    d_cache = int(after.get("prompt_cache_hit_tokens") or 0) - int(
        before.get("prompt_cache_hit_tokens") or 0
    )
    d_yuan = float(after.get("yuan") or 0.0) - float(before.get("yuan") or 0.0)
    return (
        f"LLM-бюджет [{label}]: за прогон text={d_text} vision={d_vision} "
        f"cache_hit={d_cache} {d_yuan:.4f}¥ | за сегодня "
        f"text={int(after.get('text_calls') or 0)}/{int(getattr(settings, 'llm_max_calls_per_day', 400) or 0)} "
        f"vision={int(after.get('vision_calls') or 0)}/{int(getattr(settings, 'vision_max_calls_per_day', 100) or 0)} "
        f"prompt={int(after.get('prompt_tokens') or 0)} "
        f"cache_hit={int(after.get('prompt_cache_hit_tokens') or 0)} "
        f"completion={int(after.get('completion_tokens') or 0)} "
        f"{float(after.get('yuan') or 0.0):.4f}¥/{float(getattr(settings, 'llm_max_daily_yuan', 3.0) or 0.0):.2f}¥"
    )


def reset_state_for_tests(settings: Any) -> None:
    day = msk_day()
    client = _redis_client(settings)
    if client is not None:
        try:
            for metric in _METRICS:
                client.delete(_key(day, metric))
            client.close()
        except Exception:  # noqa: BLE001
            pass
    with _file_lock:
        _write_file(settings, _empty(day))


__all__ = [
    "MSK",
    "budget_block_reason",
    "check_budget",
    "format_cycle_summary",
    "msk_day",
    "record_usage",
    "reset_state_for_tests",
    "reserve_call",
    "snapshot",
    "usage_cost_yuan",
]
