"""Дневной финансовый стоп-кран DeepSeek для backend/worker-bulk (Фаза 19, W1-01a).

Чистая stdlib-логика (МСК, ключи Redis, TTL, стоимость, пороги лимитов)
вынесена в `mai_common.llm_budget_core`; здесь оставлен транспорт `redis.Redis`.
"""
from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.llm_budget_core import (  # noqa: E402, F401
    DEFAULT_PRICE_CACHE_HIT_PER_M,
    DEFAULT_PRICE_INPUT_PER_M,
    DEFAULT_PRICE_OUTPUT_PER_M,
    METRICS as _METRICS,
    MSK,
    apply_metric_delta,
    budget_file_path as _file_path,
    budget_key as _key,
    cycle_deltas,
    empty_state as _empty,
    evaluate_budget_block,
    msk_day,
    msk_now,
    price_config,
    read_budget_file as _read_file,
    ttl_until_msk_midnight,
    usage_cost_yuan,
    write_budget_file,
)

logger = logging.getLogger(__name__)
_file_lock = threading.Lock()


def _redis_client(settings: Any):
    url = str(getattr(settings, "redis_url", "") or "").strip()
    if not url.startswith("redis://") and not url.startswith("rediss://"):
        return None
    try:
        from .redis_client import get_sync_redis

        return get_sync_redis(url, decode_responses=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: Redis недоступен: %s", exc)
        return None


def _write_file(settings: Any, state: dict[str, Any]) -> None:
    err = write_budget_file(settings, state)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)


def snapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    day = msk_day(now)
    state = _empty(day)
    client = _redis_client(settings)
    if client is not None:
        try:
            keys = [_key(day, metric) for metric in _METRICS]
            raw_values = client.mget(keys)
            for metric, raw in zip(_METRICS, raw_values):
                value = float(raw) if raw not in (None, "") else 0.0
                state[metric] = round(value, 8) if metric == "yuan" else int(value)
            return state
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM-бюджет: сбой чтения из Redis, fallback на файл: %s", exc)
    return _read_file(settings, day)


def _incr(settings: Any, day: str, metric: str, amount: float = 1.0) -> None:
    _incr_many(settings, day, {metric: amount})


def _incr_many(settings: Any, day: str, deltas: dict[str, float]) -> None:
    if not deltas:
        return
    client = _redis_client(settings)
    if client is not None:
        try:
            ttl = ttl_until_msk_midnight()
            pipe = client.pipeline(transaction=True)
            for metric, amount in deltas.items():
                key = _key(day, metric)
                if metric == "yuan":
                    pipe.incrbyfloat(key, float(amount))
                else:
                    pipe.incrby(key, int(amount))
                pipe.expire(key, ttl)
            pipe.execute()
            return
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM-бюджет: сбой записи в Redis, fallback на файл: %s", exc)
    with _file_lock:
        state = _read_file(settings, day)
        for metric, amount in deltas.items():
            apply_metric_delta(state, day, metric, amount)
        _write_file(settings, state)


def budget_block_reason(settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None) -> str:
    state = snap or snapshot(settings)
    return evaluate_budget_block(settings, state, kind)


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
    _incr_many(
        settings,
        day,
        {
            "prompt_tokens": normalized["prompt_tokens"],
            "prompt_cache_hit_tokens": normalized["prompt_cache_hit_tokens"],
            "completion_tokens": normalized["completion_tokens"],
            "yuan": float(normalized["yuan"]),
        },
    )
    return {"kind": kind, **normalized}


def format_cycle_summary(
    settings: Any, before: dict[str, Any], after: dict[str, Any], *, label: str = "worker"
) -> str:
    deltas = cycle_deltas(before, after)
    return (
        f"LLM-бюджет [{label}]: за прогон text={deltas['text_calls']} vision={deltas['vision_calls']} "
        f"cache_hit={deltas['prompt_cache_hit_tokens']} {deltas['yuan']:.4f}¥ | за сегодня "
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
            keys = [_key(day, metric) for metric in _METRICS]
            client.delete(*keys)
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM-бюджет: сбой reset_state_for_tests в Redis: %s", exc)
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
