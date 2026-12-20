"""Скользящее окно анти-абьюза для студенческих загрузок (web + Telegram-бот).

Слой 1 из пяти. Отличие от `services/rate_limit.py`: там **фиксированные**
часовые/суточные окна для `/search/ai` и старого `POST /materials`, здесь —
честное **скользящее** окно (Redis ZSET, score = время попытки), поэтому
«5 загрузок за 10 минут» нельзя обойти на границе часа.

Ключи Redis: `rl:ugc:<namespace>:w:<ident>` (окно) и `:d:<ident>` (сутки).
`ident` — уже обезличенный идентификатор: `user:<sha256 cookie>`,
`tg:<sha256 tg_user_id>`, `ip:<addr>`. Redis недоступен → память процесса
(429 всё равно отдаётся, 500 нет).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from ..config import settings
from ..redis_client import get_async_redis

DAY_SECONDS = 86_400


@dataclass(frozen=True)
class LimitDecision:
    """Результат проверки: пускать ли загрузку и сколько ждать."""

    allowed: bool
    retry_after: int = 0
    reason: str = ""


def _now() -> float:
    return time.time()


class SlidingWindowLimiter:
    """Счётчик попыток в скользящем окне + суточная квота."""

    def __init__(
        self,
        *,
        per_window: int,
        window_seconds: int,
        per_day: int,
        redis_url: str | None = None,
        client: object | None = None,
        namespace: str = "upload",
    ) -> None:
        self.per_window = max(1, int(per_window))
        self.window_seconds = max(60, int(window_seconds))
        self.per_day = max(1, int(per_day))
        self.namespace = str(namespace or "upload").strip() or "upload"
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        self._memory: dict[str, list[float]] = {}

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

    # --- память процесса (fallback) -----------------------------------------
    def _memory_state(self, key: str, now: float, window: int) -> tuple[int, float]:
        stamps = [ts for ts in self._memory.get(key, []) if ts > now - window]
        self._memory[key] = stamps
        return len(stamps), (stamps[0] if stamps else 0.0)

    def _memory_bump(self, key: str, now: float) -> None:
        self._memory.setdefault(key, []).append(now)


    # --- Redis ---------------------------------------------------------------
    async def _redis_state(self, key: str, now: float, window: int) -> tuple[int, float]:
        client = self._redis()
        pipe = client.pipeline()
        pipe.zremrangebyscore(key, 0, now - window)
        pipe.zrange(key, 0, 0, withscores=True)
        pipe.zcard(key)
        # Три команды в пайплайне → три результата (раньше распаковка в 2 падала
        # ValueError и окно всегда читалось из пустой памяти процесса → лимит не
        # срабатывал при живом Redis).
        _removed, oldest_rows, count = await pipe.execute()
        oldest = float(oldest_rows[0][1]) if oldest_rows else 0.0
        return int(count or 0), oldest

    async def _state(self, key: str, now: float, window: int) -> tuple[int, float]:
        try:
            return await self._redis_state(key, now, window)
        except Exception:  # noqa: BLE001 — Redis упал: работаем по памяти процесса
            return self._memory_state(key, now, window)

    async def _bump(self, key: str, now: float, ttl: int) -> None:
        try:
            client = self._redis()
            pipe = client.pipeline()
            pipe.zadd(key, {f"{now:.6f}:{uuid.uuid4().hex[:8]}": now})
            pipe.expire(key, ttl)
            await pipe.execute()
        except Exception:  # noqa: BLE001
            self._memory_bump(key, now)

    # --- публичный API -------------------------------------------------------
    async def check(self, idents: list[str] | tuple[str, ...]) -> LimitDecision:
        """Проверить и учесть загрузку сразу по всем идентификаторам.

        Счётчик увеличивается ТОЛЬКО для допущенной загрузки: иначе отклонённый
        спам «сжигал» бы квоту и блокировал честного студента.
        """
        clean = [str(ident) for ident in idents if ident]
        if not clean:
            return LimitDecision(True)

        now = _now()
        for ident in clean:
            day_count, day_oldest = await self._state(
                self._day_key(ident), now, DAY_SECONDS
            )
            if day_count >= self.per_day:
                retry = DAY_SECONDS - int(now - day_oldest) if day_oldest else DAY_SECONDS
                return LimitDecision(False, max(1, retry), "day")

            win_count, win_oldest = await self._state(
                self._window_key(ident), now, self.window_seconds
            )
            if win_count >= self.per_window:
                retry = (
                    self.window_seconds - int(now - win_oldest)
                    if win_oldest
                    else self.window_seconds
                )
                return LimitDecision(False, max(1, retry), "window")

        for ident in clean:
            await self._bump(self._window_key(ident), now, self.window_seconds)
            await self._bump(self._day_key(ident), now, DAY_SECONDS)
        return LimitDecision(True)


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
    "LimitDecision",
    "SlidingWindowLimiter",
    "rate_limit_message",
    "ugc_rate_limiter",
]
