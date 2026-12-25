"""Потоковый приём загрузок через `SpooledTemporaryFile` (W5-03 / B-6.3).

Позволяет принимать файлы 50–300 МБ без удержания полного `bytes` в RAM:
первые `2 МиБ` живут в памяти, всё сверх этого автоматически сбрасывается во
временный файл ОС. SHA-256, MD5 и первые 8 КиБ (magic bytes) считаются на лету.
"""
from __future__ import annotations

import asyncio
import hashlib
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import BinaryIO

from fastapi import UploadFile

SPOOL_MAX_MEMORY_BYTES = 2 * 1024 * 1024  # 2 MiB
UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB
HEAD_CAPTURE_BYTES = 8 * 1024  # 8 KiB


@dataclass
class SpooledUpload:
    """Потоково принятый файл на базе `SpooledTemporaryFile`."""

    filename: str
    content_type: str
    spool: tempfile.SpooledTemporaryFile[bytes]
    size: int
    sha256: str
    md5: str
    head_bytes: bytes = b""
    _closed: bool = field(default=False, init=False, repr=False)

    def read_head(self, length: int = HEAD_CAPTURE_BYTES) -> bytes:
        """Читает первые `length` байт и возвращает курсор в начало."""
        if length <= len(self.head_bytes):
            return self.head_bytes[:length]
        pos = self.spool.tell()
        try:
            self.spool.seek(0)
            return self.spool.read(max(0, int(length)))
        finally:
            self.spool.seek(pos)

    def read_all_bytes(self) -> bytes:
        """Читает весь файл (применять только для мелких изображений/текста)."""
        pos = self.spool.tell()
        try:
            self.spool.seek(0)
            return self.spool.read()
        finally:
            self.spool.seek(pos)

    def as_fileobj(self) -> BinaryIO:
        self.spool.seek(0)
        return self.spool

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.spool.close()
            except Exception:  # noqa: BLE001 — штатное закрытие
                pass

    def __enter__(self) -> SpooledUpload:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def _write_chunk_sync(
    spool: tempfile.SpooledTemporaryFile[bytes], chunk: bytes
) -> None:
    spool.write(chunk)


async def spool_upload_file(
    file: UploadFile,
    *,
    limit_bytes: int,
    max_mem_bytes: int = SPOOL_MAX_MEMORY_BYTES,
    chunk_bytes: int = UPLOAD_CHUNK_BYTES,
    on_limit_error: Callable[[int, str], Exception] | None = None,
) -> SpooledUpload:
    """Потоково читает `UploadFile` чанками с расчётом SHA-256/MD5 на лету."""
    filename = file.filename or "file.bin"
    content_type = file.content_type or "application/octet-stream"
    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=max(64 * 1024, int(max_mem_bytes))
    )
    sha256_h = hashlib.sha256()
    md5_h = hashlib.md5()
    head_buf = bytearray()
    total_size = 0
    try:
        while True:
            chunk = await file.read(chunk_bytes)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > limit_bytes:
                if on_limit_error is not None:
                    raise on_limit_error(limit_bytes, filename)
                from fastapi import HTTPException

                raise HTTPException(
                    status_code=413,
                    detail=f"Файл {filename} больше {max(1, limit_bytes // (1024 * 1024))} МБ",
                )
            sha256_h.update(chunk)
            md5_h.update(chunk)
            if len(head_buf) < HEAD_CAPTURE_BYTES:
                need = HEAD_CAPTURE_BYTES - len(head_buf)
                head_buf.extend(chunk[:need])
            await asyncio.to_thread(_write_chunk_sync, spool, chunk)
        await asyncio.to_thread(spool.seek, 0)
        return SpooledUpload(
            filename=filename,
            content_type=content_type,
            spool=spool,
            size=total_size,
            sha256=sha256_h.hexdigest(),
            md5=md5_h.hexdigest(),
            head_bytes=bytes(head_buf),
        )
    except Exception:
        try:
            spool.close()
        except Exception:  # noqa: BLE001
            pass
        raise


def close_spools(items: list[SpooledUpload | None]) -> None:
    """Гарантированно закрывает список временных потоковых файлов."""
    for item in items:
        if item is not None:
            item.close()


__all__ = [
    "HEAD_CAPTURE_BYTES",
    "SPOOL_MAX_MEMORY_BYTES",
    "UPLOAD_CHUNK_BYTES",
    "SpooledUpload",
    "close_spools",
    "spool_upload_file",
]
