"""Дневной финансовый стоп-кран и учёт расходов DeepSeek (scraper, W1-01a, W1-05 / B-3.2).

Чистая stdlib-логика (МСК, ключи Redis, Lua-скрипты `RESERVE_CALL_LUA` /
`INCR_METRICS_LUA`, TTL, стоимость, `fcntl.flock` для JSON-фолбэка) вынесена в
`mai_common.llm_budget_core`; здесь оставлен минимальный RESP2-клиент поверх
stdlib `socket` (включая `_redis_auth_args`) без зависимости от `redis-py`.
"""
from __future__ import annotations

import importlib.util
import socket
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
    budget_key as _redis_key,
    cycle_deltas,
    empty_state as _empty_state,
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

from ..logging_setup import get_logger

logger = get_logger("ai.budget")


def _redis_url(settings: Any) -> str:
    url = str(getattr(settings, "redis_url", "") or "").strip()
    return url if url.startswith("redis://") or url.startswith("rediss://") else ""


def _parse_redis_url(url: str) -> tuple[str, int]:
    raw = url if "://" in url else "redis://" + url
    parts = urlsplit(raw)
    return parts.hostname or "redis", int(parts.port or 6379)


def _redis_auth_args(url: str) -> tuple[str, ...]:
    """`AUTH`-аргументы из URL (`redis://:pass@redis:6379/0` → `("AUTH", "pass")`)."""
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


def _incr_many(settings: Any, day: str, deltas: dict[str, float]) -> None:
    if not deltas:
        return
    url = _redis_url(settings)
    if url:
        try:
            ttl = ttl_until_msk_midnight()
            keys: list[str] = []
            args: list[str] = [str(ttl)]
            for metric, amount in deltas.items():
                keys.append(_redis_key(day, metric))
                if metric in _FLOAT_METRICS:
                    args.extend(["1", f"{float(amount):.8f}"])
                else:
                    args.extend(["0", str(int(amount))])
            _redis_command(url, "EVAL", INCR_METRICS_LUA, str(len(keys)), *keys, *args)
            return
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("LLM-бюджет: сбой Redis при записи, fallback на файл: %s", exc)
    err = incr_metrics_in_file(settings, day, deltas)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)


def snapshot(settings: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Снимок суточных счётчиков (фон + live)."""
    day = msk_day(now)
    state = _empty_state(day)
    url = _redis_url(settings)
    if url:
        try:
            keys = [_redis_key(day, metric) for metric in _ALL_METRICS]
            raw_values = _redis_command(url, "MGET", *keys)
            if isinstance(raw_values, list):
                for metric, raw in zip(_ALL_METRICS, raw_values):
                    value = float(raw) if raw not in (None, "") else 0.0
                    state[metric] = round(value, 8) if metric in _FLOAT_METRICS else int(value)
                return state
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("LLM-бюджет: сбой Redis при чтении, fallback на файл: %s", exc)
    with budget_file_lock(settings):
        return _read_file(settings, day)


def budget_block_reason(settings: Any, kind: str = "text", *, snap: dict[str, Any] | None = None) -> str:
    """Пустая строка — можно звать LLM; иначе причина блокировки."""
    state = snap or snapshot(settings)
    return evaluate_budget_block(settings, state, kind)


def check_budget(settings: Any, kind: str = "text", *, now: datetime | None = None) -> tuple[bool, str]:
    state = snapshot(settings, now=now)
    reason = budget_block_reason(settings, kind, snap=state)
    return (False, reason) if reason else (True, "")


def _log_blocked(kind: str, reason: str) -> None:
    logger.warning(
        "LLM-стоп-кран: фоновый %s-вызов DeepSeek пропущен — %s. "
        "Лимиты возобновятся в 00:00 МСК.",
        "Vision" if kind == "vision" else "текстовый",
        reason,
    )


def reserve_call(settings: Any, kind: str = "text") -> tuple[bool, str]:
    """Атомарно проверяет лимиты и увеличивает счётчик вызовов (Lua / flock)."""
    day = msk_day()
    metric = "vision_calls" if kind == "vision" else "text_calls"
    max_calls = int(
        getattr(settings, "vision_max_calls_per_day" if kind == "vision" else "llm_max_calls_per_day", 0)
        or 0
    )
    max_yuan = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    url = _redis_url(settings)
    if url:
        try:
            ttl = ttl_until_msk_midnight()
            res = _redis_command(
                url,
                "EVAL",
                RESERVE_CALL_LUA,
                "2",
                _redis_key(day, metric),
                _redis_key(day, "yuan"),
                str(max_calls),
                f"{max_yuan:.8f}",
                str(ttl),
            )
            if isinstance(res, list) and len(res) >= 4:
                if int(res[0]) == 1:
                    return True, ""
                reason = format_reserve_block_reason(
                    settings,
                    kind,
                    str(res[1]),
                    int(float(res[2] or 0)),
                    float(res[3] or 0.0),
                )
                _log_blocked(kind, reason)
                return False, reason
            raise RuntimeError(f"unexpected EVAL reply: {res!r}")
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("LLM-бюджет: сбой Redis в reserve_call, fallback на файл: %s", exc)

    allowed, reason, err = reserve_call_in_file(settings, day, kind)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось записать %s: %s", _file_path(settings), err)
    if not allowed:
        _log_blocked(kind, reason)
    return allowed, reason


def record_usage(
    settings: Any,
    usage: dict[str, Any] | None,
    *,
    kind: str = "text",
) -> dict[str, Any]:
    """Учитывает токены и расчётную стоимость после ответа DeepSeek за 1 атомарный RTT."""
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
    deltas = cycle_deltas(before, after)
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
        f"LLM-бюджет [{label}]: за прогон text={deltas['text_calls']} vision={deltas['vision_calls']} "
        f"prompt={deltas['prompt_tokens']} cache_hit={deltas['prompt_cache_hit_tokens']} "
        f"completion={deltas['completion_tokens']} {_fmt_yuan(float(deltas['yuan']))} | "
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
            keys = [_redis_key(day, metric) for metric in _ALL_METRICS]
            _redis_command(url, "DEL", *keys)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("LLM-бюджет: сбой Redis в reset_state_for_tests: %s", exc)
    err = reset_budget_file(settings, day)
    if err is not None:
        logger.debug("LLM-бюджет: не удалось сбросить %s: %s", _file_path(settings), err)


__all__ = [
    "MSK",
    "budget_block_reason",
    "check_budget",
    "format_cycle_summary",
    "log_cycle_summary",
    "msk_day",
    "record_usage",
    "reserve_call",
    "reset_state_for_tests",
    "snapshot",
    "usage_cost_yuan",
]
