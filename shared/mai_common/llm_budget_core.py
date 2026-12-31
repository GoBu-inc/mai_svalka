"""Общая stdlib-логика дневного стоп-крана DeepSeek (W1-01a, W1-05 / B-3.2).

Содержит расчёт суток МСК (`UTC+3`), ключей Redis `llm_budget:{YYYY-MM-DD}:{metric}`,
TTL до полуночи МСК, расчёт стоимости токенов в юанях, единые атомарные
Redis Lua-скрипты (`RESERVE_CALL_LUA`, `INCR_METRICS_LUA`), метрики живого
`/search/ai` (`live_*`), кросс-процессную файловую блокировку `fcntl.flock`
для JSON-фолбэка и проверку порогов лимитов.

Сетевой транспорт Redis остаётся в сервисах (`backend/app/llm_budget.py` и
`scraper/scraper/ai/budget.py`). Внутри модуля — только чистый stdlib.
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover — Windows без POSIX flock
    fcntl = None  # type: ignore[assignment]

MSK = timezone(timedelta(hours=3))

#: Цены по умолчанию, юаней за 1 млн токенов (переопределяются в `.env`).
DEFAULT_PRICE_CACHE_HIT_PER_M = 0.1
DEFAULT_PRICE_INPUT_PER_M = 1.0
DEFAULT_PRICE_OUTPUT_PER_M = 4.0

#: Фоновые счётчики (под дневным стоп-краном).
METRICS: tuple[str, ...] = (
    "text_calls",
    "vision_calls",
    "prompt_tokens",
    "prompt_cache_hit_tokens",
    "completion_tokens",
    "yuan",
    "vision_yuan",
)

#: Счётчики живого `/search/ai` (учитываются отдельно, стоп-краном фона НЕ блокируются).
LIVE_METRICS: tuple[str, ...] = (
    "live_calls",
    "live_prompt_tokens",
    "live_prompt_cache_hit_tokens",
    "live_completion_tokens",
    "live_yuan",
)

ALL_METRICS: tuple[str, ...] = METRICS + LIVE_METRICS
FLOAT_METRICS: frozenset[str] = frozenset({"yuan", "vision_yuan", "live_yuan"})

#: Атомарная проверка и резервирование фонового вызова в Redis.
#: KEYS = [calls_key, yuan_key]
#: ARGV = [max_calls, max_yuan, ttl]
#: Возврат: {1, '', new_calls, tostring(cur_yuan)} при допуске
#: или {0, 'calls'|'yuan', cur_calls, tostring(cur_yuan)} при отказе.
#: Важно: cur_yuan возвращается строкой (tostring), т.к. Redis Lua усекает float к int.
RESERVE_CALL_LUA = """
local calls_key = KEYS[1]
local yuan_key = KEYS[2]
local max_calls = tonumber(ARGV[1]) or 0
local max_yuan = tonumber(ARGV[2]) or 0
local ttl = tonumber(ARGV[3]) or 86400

local cur_calls = tonumber(redis.call('GET', calls_key) or '0')
local cur_yuan = tonumber(redis.call('GET', yuan_key) or '0')

if max_calls > 0 and cur_calls >= max_calls then
  return {0, 'calls', cur_calls, tostring(cur_yuan)}
end
if max_yuan > 0 and cur_yuan >= max_yuan then
  return {0, 'yuan', cur_calls, tostring(cur_yuan)}
end

local new_calls = redis.call('INCR', calls_key)
if new_calls == 1 or tonumber(redis.call('TTL', calls_key)) == -1 then
  redis.call('EXPIRE', calls_key, ttl)
end
if redis.call('EXISTS', yuan_key) == 1 and tonumber(redis.call('TTL', yuan_key)) == -1 then
  redis.call('EXPIRE', yuan_key, ttl)
end
return {1, '', new_calls, tostring(cur_yuan)}
"""

#: Атомарный инкремент произвольного набора метрик с гарантированным TTL за 1 RTT.
#: KEYS = [k1, k2, ...]
#: ARGV = [ttl, is_float_1, delta_1, is_float_2, delta_2, ...]
INCR_METRICS_LUA = """
local ttl = tonumber(ARGV[1]) or 86400
for i = 1, #KEYS do
  local base = 1 + (i - 1) * 2
  local is_float = tonumber(ARGV[base + 1]) == 1
  local raw_delta = ARGV[base + 2]
  if is_float then
    redis.call('INCRBYFLOAT', KEYS[i], raw_delta)
  else
    redis.call('INCRBY', KEYS[i], tonumber(raw_delta) or 0)
  end
  redis.call('EXPIRE', KEYS[i], ttl)
end
return 1
"""

_proc_lock = threading.Lock()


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
    """Пустой снимок суточных счётчиков бюджета (фон + live)."""
    state: dict[str, Any] = {"date": day}
    for metric in ALL_METRICS:
        state[metric] = 0.0 if metric in FLOAT_METRICS else 0
    return state


def budget_file_path(settings: Any) -> Path:
    """Путь к локальному JSON-файлу фолбэка бюджета."""
    raw = str(getattr(settings, "llm_budget_state", "") or "/app/.state/llm_budget.json")
    return Path(raw)


@contextmanager
def budget_file_lock(settings: Any) -> Iterator[None]:
    """Межпоточная и межпроцессная (`fcntl.flock`) блокировка для `llm_budget.json`."""
    path = budget_file_path(settings)
    lock_path = path.with_name(path.name + ".lock")
    with _proc_lock:
        lock_file = None
        if fcntl is not None:
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                lock_file = open(lock_path, "a+", encoding="utf-8")
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            except OSError:
                if lock_file is not None:
                    try:
                        lock_file.close()
                    except OSError:
                        pass
                    lock_file = None
        try:
            yield
        finally:
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    lock_file.close()
                except OSError:
                    pass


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
    for metric in ALL_METRICS:
        try:
            state[metric] = (
                float(data.get(metric) or 0.0)
                if metric in FLOAT_METRICS
                else int(data.get(metric) or 0)
            )
        except (TypeError, ValueError):
            pass
    return state


def write_budget_file(settings: Any, state: dict[str, Any]) -> OSError | None:
    """Атомарно записывает JSON-состояние бюджета (уникальный tmp + `os.replace`)."""
    path = budget_file_path(settings)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return exc
    return None


def apply_metric_delta(state: dict[str, Any], day: str, metric: str, amount: float) -> dict[str, Any]:
    """Применяет дельту к снимку счётчиков бюджета."""
    if metric in FLOAT_METRICS:
        state[metric] = round(float(state.get(metric) or 0.0) + float(amount), 8)
    else:
        state[metric] = int(state.get(metric) or 0) + int(amount)
    state["date"] = day
    return state


def format_reserve_block_reason(
    settings: Any, kind: str, reason_code: str, cur_calls: int, cur_yuan: float
) -> str:
    """Форматирует причину блокировки в том же виде, что и `evaluate_budget_block`."""
    if reason_code == "calls":
        if kind == "vision":
            limit = int(getattr(settings, "vision_max_calls_per_day", 100) or 0)
            return f"VISION_MAX_CALLS_PER_DAY={limit} (сделано {int(cur_calls)})"
        limit = int(getattr(settings, "llm_max_calls_per_day", 400) or 0)
        return f"LLM_MAX_CALLS_PER_DAY={limit} (сделано {int(cur_calls)})"
    yuan_limit = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    return f"LLM_MAX_DAILY_YUAN={yuan_limit:.2f}¥ (потрачено {float(cur_yuan):.4f}¥)"


def reserve_call_in_file(
    settings: Any, day: str, kind: str = "text"
) -> tuple[bool, str, OSError | None]:
    """Атомарная проверка лимита и инкремент счётчика в JSON-файле под `flock`."""
    with budget_file_lock(settings):
        state = read_budget_file(settings, day)
        reason = evaluate_budget_block(settings, state, kind)
        if reason:
            return False, reason, None
        metric = "vision_calls" if kind == "vision" else "text_calls"
        apply_metric_delta(state, day, metric, 1)
        err = write_budget_file(settings, state)
        return True, "", err


def incr_metrics_in_file(
    settings: Any, day: str, deltas: dict[str, float], *, kind: str = "text"
) -> OSError | None:
    """Атомарное обновление нескольких счётчиков в JSON-файле под `flock`."""
    if not deltas:
        return None
    eff = dict(deltas)
    if kind == "vision" and "yuan" in eff and "vision_yuan" not in eff:
        eff["vision_yuan"] = float(eff["yuan"])
    with budget_file_lock(settings):
        state = read_budget_file(settings, day)
        for metric, amount in eff.items():
            apply_metric_delta(state, day, metric, amount)
        return write_budget_file(settings, state)


def reset_budget_file(settings: Any, day: str) -> OSError | None:
    """Атомарный сброс JSON-состояния бюджета под `flock`."""
    with budget_file_lock(settings):
        return write_budget_file(settings, empty_state(day))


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


def usage_cost_yuan(
    settings: Any, usage: dict[str, Any] | None, *, kind: str = "text"
) -> dict[str, int | float]:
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
    rounded_yuan = round(yuan, 8)
    result: dict[str, int | float] = {
        "prompt_tokens": prompt_tokens,
        "prompt_cache_hit_tokens": cache_hit,
        "completion_tokens": completion_tokens,
        "yuan": rounded_yuan,
    }
    if kind == "vision":
        result["vision_yuan"] = rounded_yuan
    return result


def evaluate_budget_block(settings: Any, state: dict[str, Any], kind: str = "text") -> str:
    """Пустая строка — вызов разрешён; иначе текст причины сработавшего стоп-крана."""
    text_limit = int(getattr(settings, "llm_max_calls_per_day", 400) or 0)
    vision_limit = int(getattr(settings, "vision_max_calls_per_day", 100) or 0)
    yuan_limit = float(getattr(settings, "llm_max_daily_yuan", 3.0) or 0.0)
    if kind == "vision":
        if vision_limit > 0 and int(state.get("vision_calls") or 0) >= vision_limit:
            return format_reserve_block_reason(
                settings, kind, "calls", int(state.get("vision_calls") or 0), float(state.get("yuan") or 0.0)
            )
    elif text_limit > 0 and int(state.get("text_calls") or 0) >= text_limit:
        return format_reserve_block_reason(
            settings, kind, "calls", int(state.get("text_calls") or 0), float(state.get("yuan") or 0.0)
        )
    if yuan_limit > 0 and float(state.get("yuan") or 0.0) >= yuan_limit:
        return format_reserve_block_reason(
            settings, kind, "yuan", 0, float(state.get("yuan") or 0.0)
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
        "vision_yuan": float(after.get("vision_yuan") or 0.0) - float(before.get("vision_yuan") or 0.0),
    }


__all__ = [
    "ALL_METRICS",
    "DEFAULT_PRICE_CACHE_HIT_PER_M",
    "DEFAULT_PRICE_INPUT_PER_M",
    "DEFAULT_PRICE_OUTPUT_PER_M",
    "FLOAT_METRICS",
    "INCR_METRICS_LUA",
    "LIVE_METRICS",
    "METRICS",
    "MSK",
    "RESERVE_CALL_LUA",
    "apply_metric_delta",
    "budget_file_lock",
    "budget_file_path",
    "budget_key",
    "cycle_deltas",
    "empty_state",
    "evaluate_budget_block",
    "format_reserve_block_reason",
    "incr_metrics_in_file",
    "msk_day",
    "msk_now",
    "price_config",
    "read_budget_file",
    "reserve_call_in_file",
    "reset_budget_file",
    "ttl_until_msk_midnight",
    "usage_cost_yuan",
    "write_budget_file",
]
