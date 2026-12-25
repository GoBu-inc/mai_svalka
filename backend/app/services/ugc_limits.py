"""Скользящее окно анти-абьюза для студенческих загрузок (web + Telegram-бот).

Слой 1 из пяти. Атомарный Redis Lua-скрипт (W1-05 / P1-36, B-3.1) выполняет
очистку устаревших меток (`ZREMRANGEBYSCORE`), проверку всех квот (`ZCARD`) и
условное добавление (`ZADD` + `EXPIRE`) за **1 атомарный RTT**.

Ключи Redis: `rl:ugc:<namespace>:w:<ident>` (окно) и `:d:<ident>` (сутки).
Redis недоступен → ограниченный по размеру in-memory fallback (`OrderedDict`,
`max_entries=10_000` с вытеснением просроченных/старейших окон).
"""
from __future__ import annotations

import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass

from ..config import settings
from ..redis_client import get_async_redis

logger = logging.getLogger(__name__)

DAY_SECONDS = 86_400
DEFAULT_MAX_MEMORY_ENTRIES = 10_000

#: KEYS = [day_1, win_1, day_2, win_2, ...]
#: ARGV = [now_str, day_seconds, window_seconds, member, per_day_1, per_win_1, ...]
#: Возврат: {1, '', 0} при допуске или {0, 'day'|'window', retry_after} при отказе.
_SLIDING_WINDOW_LUA = """
local now = tonumber(ARGV[1])
local day_sec = tonumber(ARGV[2])
local win_sec = tonumber(ARGV[3])
local member = ARGV[4]

local pair_idx = 0
for i = 1, #KEYS, 2 do
  pair_idx = pair_idx + 1
  local day_key = KEYS[i]
  local win_key = KEYS[i + 1]
  local base = 4 + (pair_idx - 1) * 2
  local per_day = tonumber(ARGV[base + 1])
  local per_win = tonumber(ARGV[base + 2])

  redis.call('ZREMRANGEBYSCORE', day_key, '-inf', now - day_sec)
  local day_count = redis.call('ZCARD', day_key)
  if day_count >= per_day then
    local oldest = redis.call('ZRANGE', day_key, 0, 0, 'WITHSCORES')
    local retry = day_sec
    if #oldest >= 2 then
      retry = math.floor(day_sec - (now - tonumber(oldest[2])))
    end
    if retry < 1 then retry = 1 end
    return {0, 'day', retry}
  end

  redis.call('ZREMRANGEBYSCORE', win_key, '-inf', now - win_sec)
  local win_count = redis.call('ZCARD', win_key)
  if win_count >= per_win then
    local oldest = redis.call('ZRANGE', win_key, 0, 0, 'WITHSCORES')
    local retry = win_sec
    if #oldest >= 2 then
      retry = math.floor(win_sec - (now - tonumber(oldest[2])))
    end
    if retry < 1 then retry = 1 end
    return {0, 'window', retry}
  end
end

for i = 1, #KEYS, 2 do
  local day_key = KEYS[i]
  local win_key = KEYS[i + 1]
  redis.call('ZADD', day_key, now, member)
  redis.call('EXPIRE', day_key, day_sec)
  redis.call('ZADD', win_key, now, member)
  redis.call('EXPIRE', win_key, win_sec)
end
return {1, '', 0}
"""


@dataclass(frozen=True)
class LimitDecision:
    """Результат проверки: пускать ли загрузку и сколько ждать."""

    allowed: bool
    retry_after: int = 0
    reason: str = ""


def _now() -> float:
    return time.time()


class SlidingWindowLimiter:
    """Счётчик попыток в скользящем окне + суточная квота (атомарный Lua + LRU fallback)."""

    def __init__(
        self,
        *,
        per_window: int,
        window_seconds: int,
        per_day: int,
        redis_url: str | None = None,
        client: object | None = None,
        namespace: str = "upload",
        max_entries: int = DEFAULT_MAX_MEMORY_ENTRIES,
        nat_ip_multiplier: int | None = None,
    ) -> None:
        self.per_window = max(1, int(per_window))
        self.window_seconds = max(60, int(window_seconds))
        self.per_day = max(1, int(per_day))
        self.namespace = str(namespace or "upload").strip() or "upload"
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        self.max_entries = max(1, int(max_entries))
        self._nat_ip_multiplier = nat_ip_multiplier
        self._memory: OrderedDict[str, list[float]] = OrderedDict()

    def _effective_multiplier(self) -> int:
        raw = (
            self._nat_ip_multiplier
            if self._nat_ip_multiplier is not None
            else getattr(settings, "nat_ip_limit_multiplier", 8)
        )
        try:
            value = int(raw or 8)
        except (TypeError, ValueError):
            value = 8
        return max(1, min(20, value))

    # --- инфраструктура ------------------------------------------------------
    def _redis(self):
        """Общий loop-aware пул Redis (либо инжектированный клиент для тестов)."""
        if self._client is not None:
            return self._client
        return get_async_redis(self._redis_url, decode_responses=True)

    def _window_key(self, ident: str) -> str:
        return f"rl:ugc:{self.namespace}:w:{ident}"

    def _day_key(self, ident: str) -> str:
        return f"rl:ugc:{self.namespace}:d:{ident}"

    # --- память процесса (fallback с TTL/LRU вытеснением) --------------------
    def _evict_memory(self, now: float) -> None:
        if len(self._memory) < self.max_entries:
            return
        cutoff = now - DAY_SECONDS
        expired = [
            key for key, stamps in self._memory.items() if not stamps or stamps[-1] <= cutoff
        ]
        for key in expired:
            self._memory.pop(key, None)
        while len(self._memory) >= self.max_entries:
            self._memory.popitem(last=False)

    def _memory_state(self, key: str, now: float, window: int) -> tuple[int, float]:
        raw = self._memory.get(key)
        if not raw:
            return 0, 0.0
        stamps = [ts for ts in raw if ts > now - window]
        if stamps:
            self._memory[key] = stamps
            self._memory.move_to_end(key)
            return len(stamps), stamps[0]
        self._memory.pop(key, None)
        return 0, 0.0

    def _memory_bump(self, key: str, now: float) -> None:
        if key in self._memory:
            self._memory[key].append(now)
            self._memory.move_to_end(key)
            return
        self._evict_memory(now)
        self._memory[key] = [now]

    def _memory_check(
        self,
        specs: list[tuple[str, int, int]],
        now: float,
    ) -> LimitDecision:
        for ident, per_day, per_window in specs:
            day_count, day_oldest = self._memory_state(self._day_key(ident), now, DAY_SECONDS)
            if day_count >= per_day:
                retry = DAY_SECONDS - int(now - day_oldest) if day_oldest else DAY_SECONDS
                return LimitDecision(False, max(1, retry), "day")

            win_count, win_oldest = self._memory_state(
                self._window_key(ident), now, self.window_seconds
            )
            if win_count >= per_window:
                retry = (
                    self.window_seconds - int(now - win_oldest)
                    if win_oldest
                    else self.window_seconds
                )
                return LimitDecision(False, max(1, retry), "window")

        for ident, _per_day, _per_window in specs:
            self._memory_bump(self._day_key(ident), now)
            self._memory_bump(self._window_key(ident), now)
        return LimitDecision(True)

    # --- публичный API -------------------------------------------------------
    async def check(
        self,
        idents: list[str] | tuple[str, ...],
        *,
        ip: str | None = None,
        verified_tg: bool = False,
    ) -> LimitDecision:
        """Атомарно проверить и учесть загрузку сразу по всем идентификаторам.

        При `verified_tg=True` per-IP квота выносится в отдельный ключ `tgip:{ip}`
        с множителем `NAT_IP_LIMIT_MULTIPLIER` (×8), а персональные окна
        (`user:*` / `tg:*` / `report:*`) сохраняют строгие базовые лимиты.
        Счётчик увеличивается ТОЛЬКО для допущенной операции.
        """
        multiplier = self._effective_multiplier() if verified_tg else 1
        specs: list[tuple[str, int, int]] = []
        seen_idents: set[str] = set()

        for raw in idents:
            ident = str(raw or "").strip()
            if not ident:
                continue
            if verified_tg and ident.startswith("ip:"):
                scaled_ident = f"tgip:{ident[3:]}"
                if scaled_ident not in seen_idents:
                    seen_idents.add(scaled_ident)
                    specs.append(
                        (scaled_ident, self.per_day * multiplier, self.per_window * multiplier)
                    )
            else:
                if ident not in seen_idents:
                    seen_idents.add(ident)
                    specs.append((ident, self.per_day, self.per_window))

        ip_clean = str(ip or "").strip()
        if ip_clean:
            ip_ident = f"tgip:{ip_clean}" if verified_tg else f"ip:{ip_clean}"
            if ip_ident not in seen_idents:
                seen_idents.add(ip_ident)
                specs.append(
                    (
                        ip_ident,
                        self.per_day * (multiplier if verified_tg else 1),
                        self.per_window * (multiplier if verified_tg else 1),
                    )
                )

        if not specs:
            return LimitDecision(True)

        now = _now()
        keys: list[str] = []
        member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
        args: list[str | int] = [
            f"{now:.6f}",
            DAY_SECONDS,
            self.window_seconds,
            member,
        ]
        for ident, per_day, per_window in specs:
            keys.append(self._day_key(ident))
            keys.append(self._window_key(ident))
            args.extend([per_day, per_window])

        try:
            client = self._redis()
            raw = await client.eval(_SLIDING_WINDOW_LUA, len(keys), *keys, *args)
            if int(raw[0]) == 1:
                return LimitDecision(True)
            reason = raw[1].decode("utf-8", "replace") if isinstance(raw[1], bytes) else str(raw[1])
            return LimitDecision(False, max(1, int(raw[2] or 1)), reason)
        except Exception as exc:  # noqa: BLE001 — Redis упал: работаем по памяти процесса
            logger.debug("SlidingWindowLimiter[%s]: fallback на память (%s)", self.namespace, exc)
            return self._memory_check(specs, now)


def rate_limit_message(decision: LimitDecision) -> str:
    """Понятный русский текст для 429: сколько именно подождать."""
    minutes = max(1, (decision.retry_after + 59) // 60)
    if decision.reason == "day":
        return (
            "Дневной лимит загрузок исчерпан: "
            f"{settings.ugc_rate_per_day} в сутки. "
            f"Попробуйте снова через {minutes} мин."
        )
    return (
        f"Слишком много загрузок: не более {settings.ugc_rate_per_window} "
        f"за {settings.ugc_window_minutes} минут. "
        f"Попробуйте через {minutes} мин."
    )


#: Общий лимитер процесса: web-загрузки и Telegram-бот.
ugc_rate_limiter = SlidingWindowLimiter(
    per_window=settings.ugc_rate_per_window,
    window_seconds=max(1, settings.ugc_window_minutes) * 60,
    per_day=settings.ugc_rate_per_day,
    namespace="upload",
)


__all__ = [
    "DAY_SECONDS",
    "DEFAULT_MAX_MEMORY_ENTRIES",
    "LimitDecision",
    "SlidingWindowLimiter",
    "rate_limit_message",
    "ugc_rate_limiter",
]
