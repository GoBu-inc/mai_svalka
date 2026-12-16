"""Троттлинг текстового поиска в Telegram-боте (Фаза 24, аудит P1-4).

Раньше любое текстовое сообщение в боте уходило в `GET /search` без ограничений:
один пользователь мог спамить backend'ом и Telegram-API. Теперь на `chat_id`
держится скользящее окно «не чаще N запросов в минуту»; при превышении бот
отвечает понятной подсказкой вместо похода в backend.

Модуль без aiogram/torch — проверяется отдельным процессом
(`backend/tests/test_hardening_b1.py`).
"""
from __future__ import annotations

import time
from collections.abc import Callable


class ChatThrottle:
    """Скользящее окно запросов на ключ (обычно `chat_id`) в памяти процесса."""

    def __init__(
        self,
        *,
        per_minute: int,
        window_seconds: int = 60,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.per_minute = max(1, int(per_minute))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
        self._hits: dict[str, list[float]] = {}

    def check(self, key: int | str) -> tuple[bool, int]:
        """(разрешено, через сколько секунд повторить).

        Допущенный запрос сразу учитывается в окне; отказ окно не сдвигает.
        """
        now = self._clock()
        bucket = str(key)
        hits = [ts for ts in self._hits.get(bucket, []) if now - ts < self.window_seconds]
        if len(hits) >= self.per_minute:
            self._hits[bucket] = hits
            retry_after = max(1, int(self.window_seconds - (now - hits[0])) + 1)
            return False, retry_after
        hits.append(now)
        self._hits[bucket] = hits
        return True, 0

    def reset(self, key: int | str | None = None) -> None:
        """Сбросить окно (для тестов/`/start`)."""
        if key is None:
            self._hits.clear()
        else:
            self._hits.pop(str(key), None)


__all__ = ["ChatThrottle"]
