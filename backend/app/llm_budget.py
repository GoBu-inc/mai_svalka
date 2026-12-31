"""Дневной финансовый стоп-кран DeepSeek для backend/worker-bulk (W1-01a, W1-05, F.1).

Sync-функции для Celery workers и async-функции (`asnapshot`, `areserve_call`,
`arecord_usage`, `arecord_live_usage`, `abudget_block_reason`) для FastAPI
без блокирующих вызовов Redis/flock на event loop (`CORE-203`).
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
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
    ALL_METRICS as _ALL_METRICS,
    DEFAULT_PRICE_CACHE_HIT_PER_M,
    DEFAULT_PRICE_INPUT_PER_M,
    DEFAULT_PRICE_OUTPUT_PER_M,
    FLOAT_METRICS as _FLOAT_METRICS,
    INCR_METRICS_LUA,
    LIVE_METRICS as _LIVE_METRICS,
    METRICS as _METRICS,
    MSK,
    RESERVE_CALL_LUA,
    apply_metric_delta,
    budget_file_lock,
    budget_file_path as _file_path,
    budget_key as _key,
    cycle_deltas,
    empty_state as _empty,
    evaluate_budget_block,
    format_reserve_block_reason,
    incr_metrics_in_file,
    msk_day,
    msk_now,
    price_config,
    read_budget_file as _read_file,
    reserve_call_in_file,
    reset_budget_file,
    ttl_until_msk_midnight,
    usage_cost_yuan,
    write_budget_file,
)

logger = logging.getLogger(__name__)


def _has_redis_url(settings: Any) -> str:
    url = str(getattr(settings, "redis_url", "") or "").strip()
    if url.startswith("redis://") or url.startswith("rediss://"):
        return url
    return ""


def _redis_client(settings: Any):
    url = _has_redis_url(settings)
    if not url:
        return None
    try:
        from .redis_client import get_sync_redis

        return get_sync_redis(url, decode_responses=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: Redis недоступен: %s", exc)
        return None


def _async_redis_client(settings: Any):
    url = _has_redis_url(settings)
    if not url:
        return None
    try:
        from .redis_client import get_async_redis

        return get_async_redis(url, decode_responses=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLM-бюджет: async Redis недоступен: %s", exc)
        return None


def _decode_str(value: Any) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _read_file_locked(settings: Any, day: str) -> dict[str, Any]:
    with budget_file_lock(settings):
        return _read_file(settings, day)


def _clamp_usage(normalized: dict[str, Any]) -> dict[str, Any]:
    clamped: dict[str, Any] = {
        "prompt_tokens": max(0, int(normalized.get("prompt_tokens") or 0)),
        "prompt_cache_hit_tokens": max(0, int(normalized.get("prompt_cache_hit_tokens") or 0)),
        "completion_tokens": max(0, int(normalized.get("completion_tokens") or 0)),
        "yuan": max(0.0, float(normalized.get("yuan") or 0.0)),
    }
    if "vision_yuan" in normalized:
        clamped["vision_yuan"] = max(0.0, float(normalized.get("vision_yuan") or 0.0))
    return clamped


def _build_incr_args(day: str, deltas: dict[str, float]) -> tuple[list[str], list[str | int]]:
    ttl = ttl_until_msk_midnight()
    keys: list[str] = []
    args: list[str | int] = [ttl]
    for metric, amount in deltas.items():
        keys.append(_key(day, metric))
        if metric in _FLOAT_METRICS:
            args.extend([1, f"{max(0.0, float(amount)):.8f}"])
        else:
            args.extend([0, max(0, int(amount))])
    return keys, args


def snapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    day = msk_day(now)
    state = _empty(day)
    client = _redis_client(settings)
    if client is not None:
        try:
            keys = [_key(day, metric) for metric in _ALL_METRICS]
            raw_values = client.mget(keys)
            for metric, raw in zip(_ALL_METRICS, raw_values):
                value = float(raw) if raw not in (None, "") else 0.0
                state[metric] = round(value, 8) if metric in _FLOAT_METRICS else int(value)
            return state
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой чтения из Redis, fallback на файл: %s", exc)
    return _read_file_locked(settings, day)


async def asnapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    day = msk_day(now)
    state = _empty(day)
    client = _async_redis_client(settings)
    if client is not None:
        try:
            keys = [_key(day, metric) for metric in _ALL_METRICS]
            raw_values = await client.mget(keys)
            for metric, raw in zip(_ALL_METRICS, raw_values):
                value = float(raw) if raw not in (None, "") else 0.0
                state[metric] = round(value, 8) if metric in _FLOAT_METRICS else int(value)
            return state
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой чтения из async Redis, fallback на файл: %s", exc)
    return await asyncio.to_thread(_read_file_locked, settings, day)


def _incr_many(settings: Any, day: str, deltas: dict[str, float]) -> None:
    if not deltas:
        return
    client = _redis_client(settings)
    if client is not None:
        try:
            keys, args = _build_incr_args(day, deltas)
            client.eval(INCR_METRICS_LUA, len(keys), *keys, *args)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой записи в Redis, fallback на файл: %s", exc)
    err = incr_metrics_in_file(settings, day, deltas)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)


async def _aincr_many(settings: Any, day: str, deltas: dict[str, float]) -> None:
    if not deltas:
        return
    client = _async_redis_client(settings)
    if client is not None:
        try:
            keys, args = _build_incr_args(day, deltas)
            await client.eval(INCR_METRICS_LUA, len(keys), *keys, *args)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой записи в async Redis, fallback на файл: %s", exc)
    err = await asyncio.to_thread(incr_metrics_in_file, settings, day, deltas)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)


def budget_block_reason(settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None) -> str:
    state = snap or snapshot(settings)
    return evaluate_budget_block(settings, state, kind)


async def abudget_block_reason(
    settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None
) -> str:
    state = snap or await asnapshot(settings)
    return evaluate_budget_block(settings, state, kind)


def check_budget(settings: Any, kind: str = "text", *, now: datetime | None = None) -> tuple[bool, str]:
    reason = budget_block_reason(settings, kind, snap=snapshot(settings, now=now))
    return (False, reason) if reason else (True, "")


def _log_blocked(settings: Any, kind: str, reason: str) -> None:
    logger.warning(
        "LLM-стоп-кран (backend/%s): фоновый %s-вызов DeepSeek пропущен — %s. "
        "Лимиты возобновятся в 00:00 МСК.",
        getattr(settings, "worker_llm_provider", "deepseek"),
        "Vision" if kind == "vision" else "текстовый",
        reason,
    )


def reserve_call(settings: Any, kind: str = "text") -> tuple[bool, str]:
    """Атомарно проверяет лимиты и резервирует 1 фоновый вызов (Lua / flock)."""
    day = msk_day()
    metric = "vision_calls" if kind == "vision" else "text_calls"
    max_calls = int(
        getattr(settings, "vision_max_calls_per_day" if kind == "vision" else "llm_max_calls_per_day", 0)
        or 0
    )
    max_yuan = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    client = _redis_client(settings)
    if client is not None:
        try:
            ttl = ttl_until_msk_midnight()
            res = client.eval(
                RESERVE_CALL_LUA,
                2,
                _key(day, metric),
                _key(day, "yuan"),
                max_calls,
                f"{max_yuan:.8f}",
                ttl,
            )
            if int(res[0]) == 1:
                return True, ""
            reason = format_reserve_block_reason(
                settings,
                kind,
                _decode_str(res[1]),
                int(float(res[2] or 0)),
                float(_decode_str(res[3]) or 0.0),
            )
            _log_blocked(settings, kind, reason)
            return False, reason
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой Redis в reserve_call, fallback на файл: %s", exc)

    allowed, reason, err = reserve_call_in_file(settings, day, kind)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)
    if not allowed:
        _log_blocked(settings, kind, reason)
    return allowed, reason


async def areserve_call(settings: Any, kind: str = "text") -> tuple[bool, str]:
    """Async-версия `reserve_call` без блокировки event loop."""
    day = msk_day()
    metric = "vision_calls" if kind == "vision" else "text_calls"
    max_calls = int(
        getattr(settings, "vision_max_calls_per_day" if kind == "vision" else "llm_max_calls_per_day", 0)
        or 0
    )
    max_yuan = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    client = _async_redis_client(settings)
    if client is not None:
        try:
            ttl = ttl_until_msk_midnight()
            res = await client.eval(
                RESERVE_CALL_LUA,
                2,
                _key(day, metric),
                _key(day, "yuan"),
                max_calls,
                f"{max_yuan:.8f}",
                ttl,
            )
            if int(res[0]) == 1:
                return True, ""
            reason = format_reserve_block_reason(
                settings,
                kind,
                _decode_str(res[1]),
                int(float(res[2] or 0)),
                float(_decode_str(res[3]) or 0.0),
            )
            _log_blocked(settings, kind, reason)
            return False, reason
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM-бюджет: сбой async Redis в reserve_call, fallback на файл: %s", exc)

    allowed, reason, err = await asyncio.to_thread(reserve_call_in_file, settings, day, kind)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)
    if not allowed:
        _log_blocked(settings, kind, reason)
    return allowed, reason


def record_usage(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, Any]:
    normalized = _clamp_usage(usage_cost_yuan(settings, usage, kind=kind))
    _incr_many(settings, msk_day(), normalized)
    return {"kind": kind, **normalized}


async def arecord_usage(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, Any]:
    normalized = _clamp_usage(usage_cost_yuan(settings, usage, kind=kind))
    await _aincr_many(settings, msk_day(), normalized)
    return {"kind": kind, **normalized}


def record_live_usage(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, Any]:
    normalized = _clamp_usage(usage_cost_yuan(settings, usage, kind=kind))
    deltas: dict[str, float] = {
        "live_calls": 1,
        "live_prompt_tokens": normalized["prompt_tokens"],
        "live_prompt_cache_hit_tokens": normalized["prompt_cache_hit_tokens"],
        "live_completion_tokens": normalized["completion_tokens"],
        "live_yuan": float(normalized["yuan"]),
    }
    if "vision_yuan" in normalized:
        deltas["vision_yuan"] = float(normalized["vision_yuan"])
    _incr_many(settings, msk_day(), deltas)
    return {"kind": f"live_{kind}", **normalized}


async def arecord_live_usage(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, Any]:
    normalized = _clamp_usage(usage_cost_yuan(settings, usage, kind=kind))
    deltas: dict[str, float] = {
        "live_calls": 1,
        "live_prompt_tokens": normalized["prompt_tokens"],
        "live_prompt_cache_hit_tokens": normalized["prompt_cache_hit_tokens"],
        "live_completion_tokens": normalized["completion_tokens"],
        "live_yuan": float(normalized["yuan"]),
    }
    if "vision_yuan" in normalized:
        deltas["vision_yuan"] = float(normalized["vision_yuan"])
    await _aincr_many(settings, msk_day(), deltas)
    return {"kind": f"live_{kind}", **normalized}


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
            keys = [_key(day, metric) for metric in _ALL_METRICS]
            client.delete(*keys)
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM-бюджет: сбой reset_state_for_tests в Redis: %s", exc)
    err = reset_budget_file(settings, day)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось сбросить %s: %s", _file_path(settings), err)


__all__ = [
    "MSK",
    "abudget_block_reason",
    "arecord_live_usage",
    "arecord_usage",
    "areserve_call",
    "asnapshot",
    "budget_block_reason",
    "check_budget",
    "format_cycle_summary",
    "msk_day",
    "record_live_usage",
    "record_usage",
    "reserve_call",
    "reset_state_for_tests",
    "snapshot",
    "usage_cost_yuan",
]
