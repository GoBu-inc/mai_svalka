"""Лимитеры запросов на атомарных Redis Lua-скриптах (P0-5, W1-05 / P1-36, B-3.1).

Все проверки лимитов и условный инкремент (только если запрос допущен —
инвариант H-5) выполняются за **1 атомарный RTT** в Redis через `EVAL`:
параллельный всплеск не пробивает порог сверх лимита, а отказ не расходует
глобальную суточную и соседние квоты.

При недоступности Redis включается ограниченный по размеру in-memory fallback
(`OrderedDict` с удалением просроченных записей и LRU-вытеснением по `max_entries`).
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..config import settings
from ..redis_client import get_async_redis

logger = logging.getLogger(__name__)

#: Сколько секунд живёт «часовое» окно (совпадает с TTL ключа в Redis).
HOUR_SECONDS = 3600
DAY_SECONDS = 86_400
DEFAULT_MAX_MEMORY_ENTRIES = 10_000

#: Атомарная проверка всех окон + условный INCR/EXPIRE только при допуске.
#: KEYS = [k1, k2, ...]
#: ARGV = четвёрки (limit, ttl, reason, default_retry) для каждого KEYS[i].
#: Возврат: {1, '', 0} при допуске или {0, reason, retry_after} при отказе.
_RATE_LIMIT_LUA = """
local n = #KEYS
for i = 1, n do
  local base = (i - 1) * 4
  local limit = tonumber(ARGV[base + 1])
  local reason = ARGV[base + 3]
  local default_retry = tonumber(ARGV[base + 4])
  local cur = tonumber(redis.call('GET', KEYS[i]) or '0')
  if cur >= limit then
    local ttl = tonumber(redis.call('TTL', KEYS[i]))
    if not ttl or ttl <= 0 then
      ttl = default_retry
    end
    return {0, reason, ttl}
  end
end
for i = 1, n do
  local base = (i - 1) * 4
  local ttl = tonumber(ARGV[base + 2])
  local val = redis.call('INCR', KEYS[i])
  if val == 1 or tonumber(redis.call('TTL', KEYS[i])) == -1 then
    redis.call('EXPIRE', KEYS[i], ttl)
  end
end
return {1, '', 0}
"""


@dataclass(frozen=True)
class LimitDecision:
    """Результат проверки лимитов."""

    allowed: bool
    retry_after: int = 0
    reason: str = ""


def _token_key(raw: str) -> str:
    """Короткий стабильный ключ из cookie-токена (сам токен в Redis не пишем)."""
    return hashlib.sha256(str(raw).encode()).hexdigest()[:16]


def _evict_memory(
    store: OrderedDict[str, tuple[float, int]], now: float, max_entries: int
) -> None:
    """Удаляет просроченные и самые старые ключи при достижении `max_entries`."""
    if len(store) < max_entries:
        return
    expired = [key for key, (expires, _count) in store.items() if expires < now]
    for key in expired:
        store.pop(key, None)
    while len(store) >= max_entries:
        store.popitem(last=False)


async def _eval_lua(
    client: Any, script: str, keys: list[str], args: list[str | int]
) -> Any:
    """Выполняет Lua-скрипт через async redis-py (1 RTT, атомарно)."""
    return await client.eval(script, len(keys), *keys, *args)


def _decode_lua_decision(raw: Any) -> LimitDecision:
    allowed = int(raw[0]) == 1
    if allowed:
        return LimitDecision(True)
    reason_raw = raw[1]
    if isinstance(reason_raw, bytes):
        reason_raw = reason_raw.decode("utf-8", "replace")
    retry_after = max(1, int(raw[2] or 1))
    return LimitDecision(False, retry_after, str(reason_raw))


class RateLimiter:
    """Атомарные счётчики в Redis (Lua) с ограниченным in-memory fallback."""

    def __init__(
        self,
        *,
        per_token: int,
        per_ip: int,
        per_day: int,
        redis_url: str | None = None,
        client: object | None = None,
        namespace: str = "ai",
        max_entries: int = DEFAULT_MAX_MEMORY_ENTRIES,
    ) -> None:
        self.per_token = max(1, int(per_token))
        self.per_ip = max(1, int(per_ip))
        self.per_day = max(1, int(per_day))
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        # Пространство имён ключей: `rl:<namespace>:...`. Нужно, чтобы лимиты
        # разных эндпоинтов не вычитали друг друга из одного счётчика.
        self.namespace = str(namespace or "ai").strip() or "ai"
        self.max_entries = max(1, int(max_entries))
        self._memory: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def _redis(self):
        """Общий loop-aware пул Redis (либо инжектированный клиент для тестов)."""
        if self._client is not None:
            return self._client
        return get_async_redis(self._redis_url, decode_responses=True)

    # --- in-memory fallback (с TTL/LRU вытеснением) -------------------------
    def _memory_peek(self, key: str, now: float) -> int:
        entry = self._memory.get(key)
        if entry is None:
            return 0
        expires, count = entry
        if expires < now:
            self._memory.pop(key, None)
            return 0
        self._memory.move_to_end(key)
        return count

    def _memory_bump(self, key: str, ttl: int, now: float) -> None:
        entry = self._memory.get(key)
        if entry is not None and entry[0] >= now:
            self._memory[key] = (entry[0], entry[1] + 1)
            self._memory.move_to_end(key)
            return
        _evict_memory(self._memory, now, self.max_entries)
        self._memory[key] = (now + ttl, 1)

    def _memory_check(
        self,
        specs: list[tuple[str, int, int, str, int]],
        now: float,
    ) -> LimitDecision:
        for key, limit, _ttl, reason, default_retry in specs:
            if self._memory_peek(key, now) >= limit:
                return LimitDecision(False, max(1, default_retry), reason)
        for key, _limit, ttl, _reason, _default_retry in specs:
            self._memory_bump(key, ttl, now)
        return LimitDecision(True)

    async def check(self, *, token: str | None, ip: str | None) -> LimitDecision:
        """Атомарно проверить и учесть запрос (отказ не сжигает квоты)."""
        now = time.time()
        hour_bucket = int(now // HOUR_SECONDS)
        day_bucket = datetime.now(timezone.utc).strftime("%Y%m%d")
        hour_retry = max(1, HOUR_SECONDS - int(now % HOUR_SECONDS))
        day_retry = max(1, DAY_SECONDS - int(now % DAY_SECONDS))

        prefix = f"rl:{self.namespace}"
        specs: list[tuple[str, int, int, str, int]] = [
            (f"{prefix}:day:{day_bucket}", self.per_day, DAY_SECONDS, "global_day", day_retry),
        ]
        if ip:
            specs.append(
                (f"{prefix}:ip:{ip}:{hour_bucket}", self.per_ip, HOUR_SECONDS, "ip_hour", hour_retry)
            )
        if token:
            specs.append(
                (
                    f"{prefix}:tok:{_token_key(token)}:{hour_bucket}",
                    self.per_token,
                    HOUR_SECONDS,
                    "token_hour",
                    hour_retry,
                )
            )

        keys = [spec[0] for spec in specs]
        args: list[str | int] = []
        for _key, limit, ttl, reason, default_retry in specs:
            args.extend([limit, ttl, reason, default_retry])

        try:
            client = self._redis()
            raw = await _eval_lua(client, _RATE_LIMIT_LUA, keys, args)
            return _decode_lua_decision(raw)
        except Exception as exc:  # noqa: BLE001 — Redis упал: работаем по памяти процесса
            logger.debug("RateLimiter[%s]: fallback на память (%s)", self.namespace, exc)
            return self._memory_check(specs, now)


#: Общий экземпляр на процесс: используется роутером `/search/ai`.
ai_rate_limiter = RateLimiter(
    per_token=settings.ai_rate_per_token_hour,
    per_ip=settings.ai_rate_per_ip_hour,
    per_day=settings.ai_rate_per_day,
    namespace="ai",
)

#: Лимитер анонимной загрузки (`POST /materials`), аудит 12.12.2026 (P2-9).
upload_rate_limiter = RateLimiter(
    per_token=settings.upload_rate_per_token_hour,
    per_ip=settings.upload_rate_per_ip_hour,
    per_day=settings.upload_rate_per_day,
    namespace="upload",
)

#: Форум (Фаза 24, Пакет B1, аудит P1-4): 5/час на cookie, 30/час на IP, 100/сутки.
forum_rate_limiter = RateLimiter(
    per_token=settings.forum_rate_per_token_hour,
    per_ip=settings.forum_rate_per_ip_hour,
    per_day=settings.forum_rate_per_day,
    namespace="forum",
)

#: Отзывы о преподавателях (Пакет F2): 5/час на пользователя, 20/час на IP, 100/сутки.
review_rate_limiter = RateLimiter(
    per_token=settings.review_rate_per_token_hour,
    per_ip=settings.review_rate_per_ip_hour,
    per_day=settings.review_rate_per_day,
    namespace="review",
)

#: Голосование за материалы (`POST /materials/{id}/vote`, W1-05 / P2-11).
vote_rate_limiter = RateLimiter(
    per_token=settings.vote_rate_per_token_hour,
    per_ip=settings.vote_rate_per_ip_hour,
    per_day=settings.vote_rate_per_day,
    namespace="vote",
)


class MinuteRateLimiter:
    """Атомарный поминутный лимитер по IP (поиск/автодополнение) — аудит P1-4 / B-3.1."""

    def __init__(
        self,
        *,
        per_ip_per_minute: int,
        redis_url: str | None = None,
        client: object | None = None,
        namespace: str = "search",
        max_entries: int = DEFAULT_MAX_MEMORY_ENTRIES,
    ) -> None:
        self.per_ip_per_minute = max(1, int(per_ip_per_minute))
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        self.namespace = str(namespace or "search").strip() or "search"
        self.max_entries = max(1, int(max_entries))
        self._memory: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def _redis(self):
        if self._client is not None:
            return self._client
        return get_async_redis(self._redis_url, decode_responses=True)

    def _memory_check(self, key: str, now: float, retry_after: int) -> LimitDecision:
        entry = self._memory.get(key)
        if entry is not None:
            expires, count = entry
            if expires < now:
                self._memory.pop(key, None)
            else:
                if count >= self.per_ip_per_minute:
                    self._memory.move_to_end(key)
                    return LimitDecision(False, max(1, retry_after), "ip_minute")
                self._memory[key] = (expires, count + 1)
                self._memory.move_to_end(key)
                return LimitDecision(True)
        _evict_memory(self._memory, now, self.max_entries)
        self._memory[key] = (now + 60, 1)
        return LimitDecision(True)

    async def check(self, *, ip: str | None) -> LimitDecision:
        """Атомарно проверить поминутный лимит для IP (без IP — не ограничиваем)."""
        if not ip:
            return LimitDecision(True)
        now = time.time()
        bucket = int(now // 60)
        key = f"rl:{self.namespace}:ipm:{ip}:{bucket}"
        retry_after = max(1, 60 - int(now % 60))
        try:
            client = self._redis()
            raw = await _eval_lua(
                client,
                _RATE_LIMIT_LUA,
                [key],
                [self.per_ip_per_minute, 60, "ip_minute", retry_after],
            )
            return _decode_lua_decision(raw)
        except Exception as exc:  # noqa: BLE001 — Redis упал: память процесса
            logger.debug("MinuteRateLimiter[%s]: fallback на память (%s)", self.namespace, exc)
            return self._memory_check(key, now, retry_after)


#: `GET /search` — мягкий лимит 120/мин на IP (аудит P1-4).
search_rate_limiter = MinuteRateLimiter(
    per_ip_per_minute=settings.search_rate_per_ip_minute,
    namespace="search",
)

#: `GET /autocomplete` — тот же мягкий предохранитель (аудит P1-4).
autocomplete_rate_limiter = MinuteRateLimiter(
    per_ip_per_minute=settings.autocomplete_rate_per_ip_minute,
    namespace="autocomplete",
)


def _is_trusted_proxy(host: str | None) -> bool:
    """Пришёл ли запрос с доверенного прокси (`TRUSTED_PROXIES`, IP/CIDR)."""
    value = str(host or "").strip()
    if not value:
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    for raw in str(settings.trusted_proxies or "").split(","):
        entry = raw.strip()
        if not entry:
            continue
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request) -> str | None:
    """IP клиента. `X-Forwarded-For` доверяем только от доверенных прокси (H-5).

    Берём ПРАВЫЙ (последний) адрес цепочки XFF, который НЕ входит в
    `TRUSTED_PROXIES`. Если все адреса в XFF принадлежат `TRUSTED_PROXIES` —
    возвращаем `peer`, а не клиентский `parts[0]` (W1-05 / P2-17: защита от
    подделки внутреннего адреса в левой части XFF). Псевдо-IP бота
    `198.18.0.0/15` не входит в `TRUSTED_PROXIES`, поэтому возвращается штатно.
    """
    peer = request.client.host if request.client else None
    if not _is_trusted_proxy(peer):
        return peer
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return peer
    parts = [item.strip() for item in str(forwarded).split(",") if item.strip()]
    for candidate in reversed(parts):
        if not _is_trusted_proxy(candidate):
            return candidate
    return peer


__all__ = [
    "DAY_SECONDS",
    "DEFAULT_MAX_MEMORY_ENTRIES",
    "HOUR_SECONDS",
    "LimitDecision",
    "MinuteRateLimiter",
    "RateLimiter",
    "ai_rate_limiter",
    "autocomplete_rate_limiter",
    "client_ip",
    "forum_rate_limiter",
    "review_rate_limiter",
    "search_rate_limiter",
    "upload_rate_limiter",
    "vote_rate_limiter",
]
