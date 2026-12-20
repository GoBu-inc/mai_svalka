"""Троттлинг текстового поиска в Telegram-боте (Фаза 24, аудит P1-4, W1-05 / P3-04).

На `chat_id` держится скользящее окно «не чаще N запросов в минуту» в памяти
процесса с жёстким лимитом `max_entries` и очисткой просроченных окон /
LRU-вытеснением, чтобы память процесса `bot` не росла неограниченно.

Модуль без aiogram/torch — проверяется отдельным процессом
(`backend/tests/test_hardening_b1.py`, `backend/tests/test_w1_05_limits_tokens_and_prod.py`).
"""
from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable

DEFAULT_MAX_ENTRIES = 10_000


class ChatThrottle:
    """Скользящее окно запросов на ключ (обычно `chat_id`) с ограничением памяти."""

    def __init__(
        self,
        *,
        per_minute: int,
        window_seconds: int = 60,
        clock: Callable[[], float] | None = None,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.per_minute = max(1, int(per_minute))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
        self.max_entries = max(1, int(max_entries))
        self._hits: OrderedDict[str, list[float]] = OrderedDict()

    def _evict(self, now: float) -> None:
        if len(self._hits) < self.max_entries:
            return
        cutoff = now - self.window_seconds
        expired = [
            bucket
            for bucket, stamps in self._hits.items()
            if not stamps or stamps[-1] <= cutoff
        ]
        for bucket in expired:
            self._hits.pop(bucket, None)
        while len(self._hits) >= self.max_entries:
            self._hits.popitem(last=False)

    def check(self, key: int | str) -> tuple[bool, int]:
        """(разрешено, через сколько секунд повторить).

        Допущенный запрос сразу учитывается в окне; отказ окно не сдвигает.
        """
        now = self._clock()
        bucket = str(key)
        existing = self._hits.get(bucket)
        hits = [ts for ts in (existing or []) if now - ts < self.window_seconds]
        if len(hits) >= self.per_minute:
            self._hits[bucket] = hits
            self._hits.move_to_end(bucket)
            retry_after = max(1, int(self.window_seconds - (now - hits[0])) + 1)
            return False, retry_after
        if existing is None:
            self._evict(now)
        hits.append(now)
        self._hits[bucket] = hits
        self._hits.move_to_end(bucket)
        return True, 0

    def reset(self, key: int | str | None = None) -> None:
        """Сбросить окно (для тестов/`/start`)."""
        if key is None:
            self._hits.clear()
        else:
            self._hits.pop(str(key), None)


__all__ = ["ChatThrottle", "DEFAULT_MAX_ENTRIES"]
