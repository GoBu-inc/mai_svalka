"""Потоковое скачивание вложений без загрузки файла в ОЗУ целиком.

Жёсткие правила:
- `client.stream(...)`, чтение чанками по 64 КБ;
- спавн в память ≤1 МБ, дальше — временный файл на диске (SpooledTemporaryFile);
- проверка Content-Length ДО чтения и обрыв потока при превышении лимита;
- sha256 и md5 считаются инкрементально на лету.
"""
from __future__ import annotations

import hashlib
import ssl
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Iterator
from urllib.parse import urljoin

import httpx

from .. import tls_ca
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url, normalize_fetch_url, url_is_forbidden
from ..tg import staging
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


MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _is_ssl_or_connect_error(exc: BaseException) -> bool:
    if isinstance(exc, (ssl.SSLError, httpx.ConnectError)):
        return True
    cause = getattr(exc, "__cause__", None)
    return isinstance(cause, ssl.SSLError)


def _open_stream(
    client: httpx.Client,
    url: str,
    settings: Settings,
    *,
    allow_http_fallback: bool | None = None,
) -> httpx.Response:
    """Потоковый GET с ручным следованием редиректам и SSRF-проверкой каждого хопа."""
    allow_local = bool(getattr(settings, "allow_local_domains", False))
    fallback_enabled = (
        bool(allow_http_fallback)
        if allow_http_fallback is not None
        else bool(
            getattr(client, "_mai_allow_http_fallback", False)
            or getattr(settings, "allow_http_fallback", False)
        )
    )
    trusted_domains = getattr(settings, "trusted_mai_tls_domains", None)
    current = normalize_fetch_url(str(url)) or str(url)
    for _hop in range(MAX_REDIRECTS + 1):
        current = str(assert_public_url(current, allow_local=allow_local) or current)
        try:
            request = client.build_request("GET", current)
            response = client.send(request, stream=True, follow_redirects=False)
        except (httpx.HTTPError, ssl.SSLError) as exc:
            if (
                fallback_enabled
                and current.lower().startswith("https://")
                and _is_ssl_or_connect_error(exc)
                and tls_ca.is_trusted_mai_tls_domain(current, trusted_domains)
            ):
                http_url = "http://" + current[len("https://") :]
                current = str(assert_public_url(http_url, allow_local=allow_local) or http_url)
                request = client.build_request("GET", current)
                response = client.send(request, stream=True, follow_redirects=False)
            else:
                raise
        if response.status_code not in REDIRECT_STATUSES:
            return response
        location = response.headers.get("location")
        try:
            response.close()
        except Exception:  # noqa: BLE001 — закрытие хопа не критично
            pass
        if not location:
            raise UnsupportedAttachment(f"HTTP {response.status_code}")
        joined = urljoin(current, location)
        next_url = normalize_fetch_url(joined) or joined
        if url_is_forbidden(next_url) and not allow_local:
            raise SsrfError(f"redirect to forbidden host: {next_url[:120]}")
        current = next_url
    raise SsrfError(f"too many redirects: {str(url)[:120]}")


@contextmanager
def download_attachment(
    client: httpx.Client,
    url: str,
    settings: Settings,
    *,
    allow_http_fallback: bool | None = None,
) -> Iterator[DownloadedFile]:
    filename = filename_from_url(url)
    ext = any_extension(url)
    is_image = ext in IMAGE_EXTENSIONS
    if ext not in FILE_EXTENSIONS and not is_image:
        raise UnsupportedAttachment(f"unsupported extension: {ext or filename}")

    response = _open_stream(
        client, url, settings, allow_http_fallback=allow_http_fallback
    )
    try:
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
        tmp_dir = str(staging.spool_dir(settings))
        with tempfile.SpooledTemporaryFile(
            max_size=SPOOL_MAX_MEMORY, suffix=ext or ".bin", dir=tmp_dir
        ) as tmp:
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
    finally:
        try:
            response.close()
        except Exception:  # noqa: BLE001
            pass
