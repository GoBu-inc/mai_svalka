"""Потоковое скачивание публичных файлов из облаков.

Жёсткие правила (те же, что у веб-краулера, но со своим allowlist):
* только HTTPS и только известные хосты (проверяется каждый хоп редиректа);
* ручной цикл редиректов (`follow_redirects=False`, до 5 хопов) с проверкой
  `_require_allowed` и `ssrf.assert_public_url` ДО отправки каждого запроса;
* `Content-Length` проверяется ДО чтения, поток обрывается при превышении лимита;
* HTML вместо файла — ошибка (`HtmlInsteadOfFile`), а не «файл» в библиотеке;
* sha256/md5 считаются инкрементально, файл пишется на диск (не в ОЗУ).
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from ..filters import file_ext, sanitize_filename
from ...ssrf import SsrfError, assert_public_url
from .base import DownloadedCloud

CHUNK_SIZE = 64 * 1024
MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_HTML_PREVIEW_BYTES = 65_536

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
        "disk.yandex.com.tr",
        "yadi.sk",
        "drive.google.com",
        "drive.usercontent.google.com",
        "api.github.com",
        "codeload.github.com",
        "github.com",
        "raw.githubusercontent.com",
        "gist.github.com",
        "objects.githubusercontent.com",
        "media.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "gist.githubusercontent.com",
    }
)
# W0-05 (P1-27): убраны широкие `yandex.ru` и `yandex.net` — только облачные поддомены.
ALLOWED_SUFFIXES = (
    "disk.yandex.ru",
    "disk.yandex.com",
    "disk.yandex.by",
    "disk.yandex.kz",
    "disk.yandex.ua",
    "disk.yandex.net",
    "storage.yandex.net",
    "googleusercontent.com",
    "githubusercontent.com",
)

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
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError as exc:
        raise CloudHostNotAllowed(f"invalid url: {str(url)[:120]}") from exc
    if (parts.scheme or "").lower() != "https":
        raise CloudHostNotAllowed(f"only https allowed: {str(url)[:120]}")
    if (
        parts.username is not None
        or parts.password is not None
        or "@" in (parts.netloc or "")
        or "\\" in (parts.netloc or "")
    ):
        raise CloudHostNotAllowed(f"forbidden url authority: {str(url)[:120]}")
    if not host_allowed(url):
        raise CloudHostNotAllowed(f"host not allowed: {parts.hostname}")
    # W0-05 (P1-27): полная SSRF-защита (статика + DNS-резолв + IP-pinning).
    try:
        assert_public_url(url)
    except SsrfError as exc:
        raise CloudHostNotAllowed(f"forbidden host: {exc}") from exc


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


def _strip_auth_headers(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() != "authorization"}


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
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / f"cloud-{uuid.uuid4().hex}.part"
    current_url = str(url or "").strip()
    current_headers = dict(headers or {})

    try:
        downloaded_filename = ""
        downloaded_mime = ""
        sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
        for hop in range(MAX_REDIRECTS + 1):
            _require_allowed(current_url)
            current_host = (urlsplit(current_url).hostname or "").lower()
            with client.stream(
                "GET",
                current_url,
                headers=current_headers or None,
                follow_redirects=False,
            ) as response:
                if response.status_code in REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise CloudError(f"HTTP {response.status_code}: {current_url[:120]}")
                    if hop >= MAX_REDIRECTS:
                        raise CloudError(f"too many redirects: {str(url)[:120]}")
                    next_url = urljoin(current_url, str(location))
                    next_host = (urlsplit(next_url).hostname or "").lower()
                    if next_host != current_host and current_headers:
                        current_headers = _strip_auth_headers(current_headers)
                    current_url = next_url
                    continue
                if response.status_code >= 400:
                    raise CloudError(f"HTTP {response.status_code}: {current_url[:120]}")

                mime = (
                    (response.headers.get("content-type") or "")
                    .split(";")[0]
                    .strip()
                    .lower()
                )
                disposition = response.headers.get("content-disposition")
                downloaded_filename = _guess_filename(
                    current_url, filename_hint, disposition
                )
                downloaded_mime = mime

                if mime == "text/html":
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes(8192):
                        remaining = MAX_HTML_PREVIEW_BYTES - total
                        if remaining <= 0:
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total += remaining
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    body = b"".join(chunks).decode("utf-8", "ignore")[:4000]
                    raise HtmlInsteadOfFile(current_url, body)

                ext = file_ext(downloaded_filename)
                allowed = tuple(item.lower() for item in allowed_ext or ())
                if not ext or ext not in allowed:
                    raise CloudError(
                        f"extension not allowed: {ext or downloaded_filename or current_url[:120]}"
                    )

                declared = response.headers.get("content-length")
                if (
                    declared
                    and declared.isdigit()
                    and max_bytes > 0
                    and int(declared) > max_bytes
                ):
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
                break
        else:
            raise CloudError(f"too many redirects: {str(url)[:120]}")
    except BaseException:
        _cleanup(tmp_path)
        raise

    filename = downloaded_filename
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
        mime=downloaded_mime or "application/octet-stream",
    )


__all__ = [
    "ALLOWED_HOSTS",
    "ALLOWED_SUFFIXES",
    "CloudError",
    "CloudFileTooLarge",
    "CloudHostNotAllowed",
    "HtmlInsteadOfFile",
    "MAX_REDIRECTS",
    "download",
    "filename_from_disposition",
    "host_allowed",
]
