"""Лимитер платного ИИ-поиска (`/search/ai`) — P0-5 аудита 11.12.2026.

Зачем: `/search/ai` ходит в платный DeepSeek, а rate limit отсутствовал —
любой анонимный клиент мог бесконечно тратить баланс (плюс в dev-режиме
React StrictMode каждый вопрос уходил дважды).

Лимиты (значения по умолчанию, переопределяются через `.env`):
* `AI_RATE_PER_TOKEN_HOUR` (10) — на анонимный cookie-токен;
* `AI_RATE_PER_IP_HOUR` (60) — на IP;
* `AI_RATE_PER_DAY` (300) — глобальный суточный предохранитель.

Redis недоступен → работает in-memory fallback: 429 всё равно отдаётся, 500 нет.
"""
from __future__ import annotations

import hashlib
import ipaddress
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import redis.asyncio as redis

from ..config import settings

#: Сколько секунд живёт «часовое» окно (совпадает с TTL ключа в Redis).
HOUR_SECONDS = 3600
DAY_SECONDS = 86_400


@dataclass(frozen=True)
class LimitDecision:
    """Результат проверки лимитов."""

    allowed: bool
    retry_after: int = 0
    reason: str = ""


def _token_key(raw: str) -> str:
    """Короткий стабильный ключ из cookie-токена (сам токен в Redis не пишем)."""
    return hashlib.sha256(str(raw).encode()).hexdigest()[:16]


class RateLimiter:
    """Счётчики в Redis с TTL по окнам; при сбое Redis — память процесса."""

    def __init__(
        self,
        *,
        per_token: int,
        per_ip: int,
        per_day: int,
        redis_url: str | None = None,
        client: object | None = None,
        namespace: str = "ai",
    ) -> None:
        self.per_token = max(1, int(per_token))
        self.per_ip = max(1, int(per_ip))
        self.per_day = max(1, int(per_day))
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        # Пространство имён ключей: `rl:<namespace>:...`. Нужно, чтобы лимиты
        # `/search/ai` и `POST /materials` не вычитали друг друга из одного счётчика.
        self.namespace = str(namespace or "ai").strip() or "ai"
        self._memory: dict[str, tuple[float, int]] = {}

    def _redis(self):
        """Ленивый клиент: соединение не открывается на импорте модуля."""
        if self._client is None:
            self._client = redis.from_url(self._redis_url, decode_responses=True)
        return self._client

    # --- in-memory fallback -------------------------------------------------
    def _memory_peek(self, key: str) -> int:
        now = time.time()
        expires, count = self._memory.get(key, (0.0, 0))
        return count if expires >= now else 0

    def _memory_bump(self, key: str, ttl: int) -> None:
        now = time.time()
        expires, count = self._memory.get(key, (now + ttl, 0))
        if expires < now:
            expires, count = now + ttl, 0
        self._memory[key] = (expires, count + 1)

    async def _peek(self, key: str) -> int:
        """Текущее значение счётчика БЕЗ инкремента (H-5)."""
        try:
            client = self._redis()
            value = await client.get(key)
            return int(value or 0)
        except Exception:  # noqa: BLE001 — Redis упал: работаем по памяти процесса
            return self._memory_peek(key)

    async def _bump(self, key: str, ttl: int) -> None:
        """Инкремент счётчика — вызывается ТОЛЬКО для допущенного запроса (H-5)."""
        try:
            client = self._redis()
            pipe = client.pipeline()
            pipe.incr(key)
            pipe.expire(key, ttl, nx=True)
            await pipe.execute()
        except Exception:  # noqa: BLE001
            self._memory_bump(key, ttl)

    async def check(self, *, token: str | None, ip: str | None) -> LimitDecision:
        """Проверить и учесть попытку запроса к платному эндпоинту.

        Аудит Фазы 10 (H-5): сначала ЧИТАЕМ счётчики (`GET`), и только если
        запрос допущен — инкрементируем (суточный/часовой/токенный). Раньше
        каждый отказ тоже сжигал глобальную суточную квоту, и один шумный клиент
        «выключал» ИИ для всех.
        """
        now = time.time()
        hour_bucket = int(now // HOUR_SECONDS)
        day_bucket = datetime.now(timezone.utc).strftime("%Y%m%d")
        retry_after = HOUR_SECONDS - int(now % HOUR_SECONDS)

        prefix = f"rl:{self.namespace}"
        day_key = f"{prefix}:day:{day_bucket}"
        ip_key = f"{prefix}:ip:{ip}:{hour_bucket}" if ip else None
        token_key = f"{prefix}:tok:{_token_key(token)}:{hour_bucket}" if token else None

        day_count = await self._peek(day_key)
        if day_count >= self.per_day:
            return LimitDecision(False, DAY_SECONDS - int(now % DAY_SECONDS), "global_day")

        if ip_key and await self._peek(ip_key) >= self.per_ip:
            return LimitDecision(False, retry_after, "ip_hour")

        if token_key and await self._peek(token_key) >= self.per_token:
            return LimitDecision(False, retry_after, "token_hour")

        # Допущен — теперь учитываем запрос во всех окнах.
        await self._bump(day_key, DAY_SECONDS)
        if ip_key:
            await self._bump(ip_key, HOUR_SECONDS)
        if token_key:
            await self._bump(token_key, HOUR_SECONDS)
        return LimitDecision(True)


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

    Аудит Фазы 10: заголовок подделывается кем угодно, если принимать его вслепую
    (обход per-IP лимитов). Теперь XFF читается, только когда TCP-пир входит в
    `TRUSTED_PROXIES` (по умолчанию — localhost + внутренние docker-сети).
    """
    peer = request.client.host if request.client else None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and _is_trusted_proxy(peer):
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return peer


__all__ = [
    "DAY_SECONDS",
    "HOUR_SECONDS",
    "LimitDecision",
    "RateLimiter",
    "ai_rate_limiter",
    "client_ip",
    "upload_rate_limiter",
]

