"""Потоковое скачивание вложений без загрузки файла в ОЗУ целиком.

Жёсткие правила:
- `client.stream(...)`, чтение чанками по 64 КБ;
- спавн в память ≤1 МБ, дальше — временный файл на диске (SpooledTemporaryFile);
- проверка Content-Length ДО чтения и обрыв потока при превышении лимита;
- sha256 и md5 считаются инкрементально на лету.
"""
from __future__ import annotations

import hashlib
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Iterator

import httpx

from ..settings import Settings
from .urls import FILE_EXTENSIONS, IMAGE_EXTENSIONS, any_extension, filename_from_url

ALLOWED_MIME = {
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/zip",
    "application/x-zip-compressed",
    "application/octet-stream",
    "text/plain",
    "text/markdown",
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/bmp",
    "image/tiff",
}

CHUNK_SIZE = 64 * 1024
SPOOL_MAX_MEMORY = 1024 * 1024


class AttachmentError(Exception):
    """Базовое исключение для вложений."""


class FileTooLarge(AttachmentError):
    pass


class UnsupportedAttachment(AttachmentError):
    pass


@dataclass(slots=True)
class DownloadedFile:
    url: str
    filename: str
    size: int
    sha256: str
    md5: str
    mime: str
    tmp: BinaryIO


@contextmanager
def download_attachment(
    client: httpx.Client, url: str, settings: Settings
) -> Iterator[DownloadedFile]:
    filename = filename_from_url(url)
    ext = any_extension(url)
    is_image = ext in IMAGE_EXTENSIONS
    if ext not in FILE_EXTENSIONS and not is_image:
        raise UnsupportedAttachment(f"unsupported extension: {ext or filename}")

    with client.stream("GET", url) as response:
        if response.status_code >= 400:
            raise UnsupportedAttachment(f"HTTP {response.status_code}")

        mime = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if mime == "text/html":
            raise UnsupportedAttachment("HTML вместо файла")
        if mime and mime not in ALLOWED_MIME and not mime.startswith(("application/", "text/")):
            # `image/*` пускаем только для разрешённых расширений изображений.
            if not (is_image and mime.startswith("image/")):
                raise UnsupportedAttachment(f"unsupported mime: {mime}")

        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > settings.max_file_bytes:
            raise FileTooLarge(f"content-length {declared} > {settings.max_file_bytes}")

        sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX_MEMORY, suffix=ext or ".bin") as tmp:
            for chunk in response.iter_bytes(CHUNK_SIZE):
                size += len(chunk)
                if size > settings.max_file_bytes:
                    raise FileTooLarge(f"stream exceeded {settings.max_file_bytes} bytes")
                sha256.update(chunk)
                md5.update(chunk)
                tmp.write(chunk)
            tmp.seek(0)
            yield DownloadedFile(
                url=url,
                filename=filename,
                size=size,
                sha256=sha256.hexdigest(),
                md5=md5.hexdigest(),
                mime=mime or "application/octet-stream",
                tmp=tmp,
            )
