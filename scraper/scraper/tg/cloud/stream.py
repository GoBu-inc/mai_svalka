"""Потоковое скачивание публичных файлов из облаков.

Жёсткие правила (те же, что у веб-краулера, но со своим allowlist):
* только HTTPS и только известные хосты (проверяется и итоговый URL после редиректов);
* `Content-Length` проверяется ДО чтения, поток обрывается при превышении лимита;
* HTML вместо файла — ошибка (`HtmlInsteadOfFile`), а не «файл» в библиотеке;
* sha256/md5 считаются инкрементально, файл пишется на диск (не в ОЗУ).
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from ..filters import file_ext, sanitize_filename
from ...ssrf import url_is_forbidden
from .base import DownloadedCloud

CHUNK_SIZE = 64 * 1024

ALLOWED_HOSTS = frozenset(
    {
        "cloud-api.yandex.net",
        "downloader.disk.yandex.net",
        "downloader.disk.yandex.ru",
        "downloader.disk.yandex.com",
        "downloader.disk.yandex.by",
        "downloader.disk.yandex.kz",
        "downloader.disk.yandex.ua",
        "disk.yandex.ru",
        "disk.yandex.com",
        "disk.yandex.by",
        "disk.yandex.kz",
        "disk.yandex.ua",
        "yadi.sk",
        "drive.google.com",
        "drive.usercontent.google.com",
        "api.github.com",
        "codeload.github.com",
        "github.com",
        "raw.githubusercontent.com",
        "gist.github.com",
        "objects.githubusercontent.com",
        "gist.githubusercontent.com",
    }
)
ALLOWED_SUFFIXES = ("yandex.net", "yandex.ru", "googleusercontent.com", "githubusercontent.com")

_DISPOSITION_STAR = re.compile(r"filename\*\s*=\s*[^']*''([^;\r\n]+)", re.IGNORECASE)
_DISPOSITION_PLAIN = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)


class CloudError(Exception):
    """Базовая ошибка облачного скачивания."""


class CloudFileTooLarge(CloudError):
    pass


class CloudHostNotAllowed(CloudError):
    pass


class HtmlInsteadOfFile(CloudError):
    """Вместо файла пришла HTML-страница (форма подтверждения / ошибка)."""

    def __init__(self, url: str, body: str = "") -> None:
        super().__init__(f"HTML instead of file: {url}")
        self.url = url
        self.body = body


def host_allowed(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ALLOWED_HOSTS:
        return True
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_SUFFIXES)


def _require_allowed(url: str) -> None:
    if not url.lower().startswith("https://"):
        raise CloudHostNotAllowed(f"only https allowed: {url[:120]}")
    if not host_allowed(url):
        raise CloudHostNotAllowed(f"host not allowed: {urlsplit(url).hostname}")
    # Пакет D: SSRF-защита (localhost/приватные IP/служебные хосты).
    if url_is_forbidden(url):
        raise CloudHostNotAllowed(f"forbidden host: {urlsplit(url).hostname}")


def filename_from_disposition(value: str | None) -> str:
    if not value:
        return ""
    match = _DISPOSITION_STAR.search(value)
    if match:
        return unquote(match.group(1).strip())
    match = _DISPOSITION_PLAIN.search(value)
    if match:
        return unquote(match.group(1).strip())
    return ""


def _guess_filename(url: str, hint: str, disposition: str | None) -> str:
    for candidate in (
        filename_from_disposition(disposition),
        hint,
        unquote(urlsplit(url).path.rsplit("/", 1)[-1]),
    ):
        if candidate and "." in candidate:
            return sanitize_filename(candidate)
    return ""


def _cleanup(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def download(
    client: httpx.Client,
    url: str,
    dest_dir: Path,
    *,
    max_bytes: int,
    allowed_ext: tuple[str, ...] | list[str],
    headers: dict[str, str] | None = None,
    filename_hint: str = "",
) -> DownloadedCloud:
    """Скачивает файл во `dest_dir` и возвращает метаданные (путь, хэши, имя)."""
    _require_allowed(url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / f"cloud-{uuid.uuid4().hex}.part"

    try:
        with client.stream("GET", url, headers=headers or None) as response:
            if response.status_code >= 400:
                raise CloudError(f"HTTP {response.status_code}: {url[:120]}")
            _require_allowed(str(response.url))

            mime = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            disposition = response.headers.get("content-disposition")
            filename = _guess_filename(str(response.url), filename_hint, disposition)

            if mime == "text/html":
                body = response.read().decode("utf-8", "ignore")[:4000]
                raise HtmlInsteadOfFile(str(response.url), body)

            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and max_bytes > 0 and int(declared) > max_bytes:
                raise CloudFileTooLarge(f"content-length {declared} > {max_bytes}")

            sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
            with open(tmp_path, "wb") as handle:
                for chunk in response.iter_bytes(CHUNK_SIZE):
                    size += len(chunk)
                    if max_bytes > 0 and size > max_bytes:
                        raise CloudFileTooLarge(f"stream exceeded {max_bytes} bytes")
                    sha256.update(chunk)
                    md5.update(chunk)
                    handle.write(chunk)
    except BaseException:
        _cleanup(tmp_path)
        raise

    ext = file_ext(filename)
    allowed = tuple(item.lower() for item in allowed_ext or ())
    if not ext or ext not in allowed:
        _cleanup(tmp_path)
        raise CloudError(f"extension not allowed: {ext or filename or url[:120]}")

    final_path = dest_dir / f"{sha256.hexdigest()[:16]}-{filename}"
    try:
        tmp_path.replace(final_path)
    except OSError:
        _cleanup(tmp_path)
        raise

    return DownloadedCloud(
        url=url,
        filename=filename,
        path=str(final_path),
        size=size,
        sha256=sha256.hexdigest(),
        md5=md5.hexdigest(),
        mime=mime or "application/octet-stream",
    )


__all__ = [
    "ALLOWED_HOSTS",
    "CloudError",
    "CloudFileTooLarge",
    "CloudHostNotAllowed",
    "HtmlInsteadOfFile",
    "download",
    "filename_from_disposition",
    "host_allowed",
]
