"""Ограничение частоты запросов к Telegram и корректная обработка FloodWait.

Правила антибана:
* между любыми запросами/скачиваниями — пауза `TG_DELAY_MIN..TG_DELAY_MAX` (2–5 c);
* `FloodWaitError` — строго `await asyncio.sleep(e.seconds + 5)` (без «умножений»);
* прочие временные ошибки — экспоненциальный backoff, максимум 3 попытки.

Модуль НЕ импортирует Telethon: тип ошибки определяется по имени класса, поэтому
тесты используют локальный фейковый `FloodWaitError`.
"""
from __future__ import annotations

import asyncio
import random
from typing import Awaitable, Callable, TypeVar

from ..logging_setup import get_logger

logger = get_logger("tg.limiter")

T = TypeVar("T")

FLOOD_WAIT_NAMES = frozenset({"FloodWaitError", "FloodPremiumWaitError", "SlowModeWaitError"})
TRANSIENT_NAMES = frozenset(
    {
        "ServerError",
        "TimedOutError",
        "RpcCallFailError",
        "RpcMcgetFailError",
        "InternalServerError",
        "TemporarySessionExpiredError",
        "SecurityError",
        "InvalidChecksumError",
        "InvalidBufferError",
        "IncompleteReadError",
        "ConnectionError",
        "TimeoutError",
    }
)
TRANSIENT_BASES = (ConnectionError, TimeoutError, OSError)


def flood_wait_seconds(exc: BaseException) -> int | None:
    """Секунды ожидания, если исключение — FloodWait (иначе None)."""
    if type(exc).__name__ not in FLOOD_WAIT_NAMES:
        return None
    try:
        return max(0, int(getattr(exc, "seconds", 0) or 0))
    except (TypeError, ValueError):
        return 0


def is_transient(exc: BaseException) -> bool:
    return type(exc).__name__ in TRANSIENT_NAMES or isinstance(exc, TRANSIENT_BASES)


class TgRateLimiter:
    """Гарантирует паузу min_delay..max_delay между запросами к Telegram."""

    def __init__(
        self,
        min_delay: float = 2.0,
        max_delay: float = 5.0,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.min_delay = max(0.0, min_delay)
        self.max_delay = max(self.min_delay, max_delay)
        self._sleep = sleep
        self._rng = rng
        self._first = True

    async def wait(self) -> float:
        """Пауза перед следующим запросом. Возвращает фактическую задержку."""
        if self._first:
            # Первый запрос не ждём: пауза нужна МЕЖДУ запросами.
            self._first = False
            return 0.0
        delay = self._rng(self.min_delay, self.max_delay)
        await self._sleep(delay)
        return delay


async def call_with_floodwait(
    factory: Callable[[], Awaitable[T]],
    *,
    limiter: TgRateLimiter | None = None,
    retries: int = 3,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: Callable[[float, float], float] = random.uniform,
    on_reconnect: Callable[[], Awaitable[None]] | None = None,
    label: str = "tg-call",
) -> T:
    """Выполняет корутину-фабрику с паузами, FloodWait-ожиданием, reconnect и backoff.

    `factory` — вызываемый объект без аргументов, возвращающий awaitable:
    так запрос можно безопасно повторить.
    """
    last_error: BaseException | None = None

    for attempt in range(1, max(1, retries) + 1):
        if limiter is not None:
            await limiter.wait()
        try:
            return await factory()
        except BaseException as exc:  # noqa: BLE001 — классифицируем ниже и пробрасываем
            last_error = exc
            seconds = flood_wait_seconds(exc)
            if seconds is not None:
                # Требование ТЗ: строго e.seconds + 5, без множителей.
                logger.warning("%s: FloodWait %ss — ждём %.0fs", label, seconds, seconds + 5)
                await sleep(seconds + 5)
                continue
            if is_transient(exc) and attempt < retries:
                backoff = 2**attempt + rng(0.0, 1.0)
                logger.warning(
                    "%s: временная ошибка %s (попытка %s/%s), backoff %.1fs",
                    label,
                    type(exc).__name__,
                    attempt,
                    retries,
                    backoff,
                )
                if on_reconnect is not None:
                    try:
                        await on_reconnect()
                    except Exception as rec_exc:  # noqa: BLE001
                        logger.warning("%s: reconnect не удался: %s", label, rec_exc)
                else:
                    await sleep(backoff)
                continue
            raise
    assert last_error is not None
    raise last_error


__all__ = [
    "TgRateLimiter",
    "call_with_floodwait",
    "flood_wait_seconds",
    "is_transient",
]
