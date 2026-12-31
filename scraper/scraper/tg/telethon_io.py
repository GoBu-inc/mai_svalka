"""Асинхронный RW-Lock и watchdog прогресса байтов для Telethon I/O."""
from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

DOWNLOAD_FILE_TIMEOUT = 45.0
DOWNLOAD_LARGE_FILE_TIMEOUT = 120.0
LARGE_FILE_THRESHOLD_BYTES = 30 * 1024 * 1024
ZERO_BYTE_WATCHDOG_SECONDS = 20.0
DOWNLOAD_CONCURRENCY = 3


class _AsyncRWLock:
    """Асинхронный RW-Lock на базе `asyncio.Event` с синхронными `release_*_sync()`.

    Отмена (`CancelledError`) внутри `acquire_write()` или `finally` не может
    оставить читателей в вечном ожидании или заклинить счётчики.
    """

    def __init__(self) -> None:
        self._can_read: asyncio.Event | None = None
        self._can_write: asyncio.Event | None = None
        self._readers = 0
        self._writers_waiting = 0
        self._writer_active = False

    def _sync_events(self) -> None:
        if self._can_read is not None:
            if not self._writer_active and self._writers_waiting == 0:
                self._can_read.set()
            else:
                self._can_read.clear()
        if self._can_write is not None:
            if not self._writer_active and self._readers == 0:
                self._can_write.set()
            else:
                self._can_write.clear()

    def _ensure_events(self) -> tuple[asyncio.Event, asyncio.Event]:
        if self._can_read is None:
            self._can_read = asyncio.Event()
        if self._can_write is None:
            self._can_write = asyncio.Event()
        self._sync_events()
        return self._can_read, self._can_write

    @property
    def readers(self) -> int:
        return self._readers

    @property
    def writer_active(self) -> bool:
        return self._writer_active

    async def acquire_read(self) -> None:
        can_read, _can_write = self._ensure_events()
        while self._writer_active or self._writers_waiting > 0:
            self._sync_events()
            await can_read.wait()
        self._readers += 1
        self._sync_events()

    def release_read_sync(self) -> None:
        self._readers = max(0, self._readers - 1)
        self._sync_events()

    async def release_read(self) -> None:
        self.release_read_sync()

    async def acquire_write(self) -> None:
        _can_read, can_write = self._ensure_events()
        self._writers_waiting += 1
        self._sync_events()
        try:
            while self._writer_active or self._readers > 0:
                self._sync_events()
                await can_write.wait()
            self._writer_active = True
        finally:
            self._writers_waiting = max(0, self._writers_waiting - 1)
            self._sync_events()

    def release_write_sync(self) -> None:
        self._writer_active = False
        self._sync_events()

    async def release_write(self) -> None:
        self.release_write_sync()

    @asynccontextmanager
    async def read_lock(self) -> AsyncIterator[None]:
        await self.acquire_read()
        try:
            yield
        finally:
            self.release_read_sync()

    @asynccontextmanager
    async def write_lock(self) -> AsyncIterator[None]:
        await self.acquire_write()
        try:
            yield
        finally:
            self.release_write_sync()


def compute_download_timeout(message: Any) -> float:
    """45 с для обычных файлов, до 120 с для файлов > 30 МБ."""
    raw = getattr(message, "raw", message)
    size = 0
    for candidate in (
        getattr(message, "document_size", 0),
        getattr(getattr(message, "document", None), "size", 0),
        getattr(getattr(raw, "document", None), "size", 0),
        getattr(raw, "size", 0),
    ):
        try:
            val = int(candidate or 0)
        except (TypeError, ValueError):
            val = 0
        if val > size:
            size = val
    if size > LARGE_FILE_THRESHOLD_BYTES:
        return DOWNLOAD_LARGE_FILE_TIMEOUT
    return DOWNLOAD_FILE_TIMEOUT


def is_retryable_download_error(exc: BaseException) -> bool:
    """Сетевой сбой / таймаут / обрыв чтения Telethon, пригодный для `tg_media_retries`."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError)):
        return True
    name = type(exc).__name__
    if name in {
        "TimeoutError",
        "TimedOutError",
        "IncompleteReadError",
        "InvalidBufferError",
        "ConnectionError",
        "ServerError",
    }:
        return True
    msg = str(exc or "").lower()
    return any(tok in msg for tok in ("timeout", "timed out", "watchdog", "0 байт", "0 bytes", "incomplete", "таймаут", "не отдал файл за"))


def _accepts_progress_callback(fn: Any) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    if "progress_callback" in sig.parameters:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


async def download_media_with_watchdog(
    client: Any,
    raw: Any,
    dest: Path,
    *,
    total_timeout: float = DOWNLOAD_FILE_TIMEOUT,
    zero_byte_timeout: float = ZERO_BYTE_WATCHDOG_SECONDS,
) -> Any:
    """Скачивает медиа с жёстким общим таймаутом и watchdog'ом нулевого прогресса.

    * Если за `zero_byte_timeout` (20 с) получено `0` байт (или нет нового прогресса
      при том, что прогресс вообще начался/остановился) — немедленный abort (`TimeoutError`).
    * Общий предел загрузки — `total_timeout` (45 с, до 120 с для >30 МБ).
    """
    started = time.monotonic()
    last_progress = started
    bytes_received = 0
    progress_seen = False

    def _on_progress(received: int, _total: int = 0) -> None:
        nonlocal last_progress, bytes_received, progress_seen
        try:
            val = int(received or 0)
        except (TypeError, ValueError):
            val = 0
        if val > bytes_received:
            bytes_received = val
            last_progress = time.monotonic()
            progress_seen = True

    dl_fn = client.download_media
    if _accepts_progress_callback(dl_fn):
        coro = dl_fn(raw, file=str(dest), progress_callback=_on_progress)
    else:
        coro = dl_fn(raw, file=str(dest))

    dl_task = asyncio.create_task(coro)
    poll_step = max(0.02, min(0.25, float(zero_byte_timeout) / 4.0, float(total_timeout) / 4.0))
    try:
        while not dl_task.done():
            now = time.monotonic()
            if (now - started) >= float(total_timeout):
                dl_task.cancel()
                try:
                    await dl_task
                except BaseException:
                    pass
                raise asyncio.TimeoutError(
                    f"download timeout after {float(total_timeout):.1f}s"
                )
            stalled_for = now - last_progress
            if stalled_for >= float(zero_byte_timeout):
                dl_task.cancel()
                try:
                    await dl_task
                except BaseException:
                    pass
                if not progress_seen or bytes_received == 0:
                    raise asyncio.TimeoutError(
                        f"zero-byte watchdog abort: 0 bytes for {float(zero_byte_timeout):.1f}s"
                    )
                raise asyncio.TimeoutError(
                    f"progress watchdog abort: stalled for {float(zero_byte_timeout):.1f}s"
                )
            try:
                await asyncio.wait_for(asyncio.shield(dl_task), timeout=poll_step)
            except asyncio.TimeoutError:
                continue
        return await dl_task
    except BaseException:
        if not dl_task.done():
            dl_task.cancel()
            try:
                await dl_task
            except BaseException:
                pass
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


__all__ = [
    "DOWNLOAD_CONCURRENCY",
    "DOWNLOAD_FILE_TIMEOUT",
    "DOWNLOAD_LARGE_FILE_TIMEOUT",
    "LARGE_FILE_THRESHOLD_BYTES",
    "ZERO_BYTE_WATCHDOG_SECONDS",
    "_AsyncRWLock",
    "compute_download_timeout",
    "download_media_with_watchdog",
    "is_retryable_download_error",
]
