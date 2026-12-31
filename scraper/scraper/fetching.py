"""HTTP-клиент (один на прогон), robots.txt и загрузка страниц с retry/backoff."""
from __future__ import annotations

import codecs
import random
import re
import ssl
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx
from bs4 import BeautifulSoup

from . import tls_ca
from .logging_setup import get_logger
from .settings import Settings
from .site_filter import url_denied, url_priority
from .ssrf import (
    DnsResolutionError,
    SsrfError,
    assert_public_url,
    install_ssrf_pinning,
    normalize_fetch_url,
    url_is_forbidden,
)

logger = get_logger("fetching")

# Пакет E: объединённый CA-бандл (certifi + Минцифры РФ) для stdlib/urllib/requests.
tls_ca.configure_ca_env()

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_PAGE_BYTES = 5 * 1024 * 1024

_HEADER_CHARSET_RE = re.compile(r"charset\s*=\s*\"?'?([a-zA-Z0-9_\-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([a-zA-Z0-9_\-]+)", re.IGNORECASE
)
_META_CHARSET_HEAD_BYTES = 16384
_CHARSET_ALIASES = {
    "win-1251": "cp1251",
    "windows1251": "cp1251",
    "cp-1251": "cp1251",
    "utf8": "utf-8",
}


@dataclass(slots=True)
class FetchedPage:
    url: str
    final_url: str
    status: int
    headers: dict[str, Any]
    content_type: str
    html: str
    soup: BeautifulSoup | None
    title: str = ""


def decode_html(content: bytes, content_type: str = "") -> str:
    """Декодирует HTML: BOM → charset из HTTP-заголовка → <meta charset> → utf-8/cp1251.

    Нужен для сайтов вроде mai-sten.online: там кодировка windows-1251 может быть
    указана как в заголовке, так и только в `<meta>`, а httpx по умолчанию считает
    всё UTF-8 и портит кириллицу.
    """
    if not content:
        return ""

    if content.startswith(codecs.BOM_UTF8):
        return content.decode("utf-8-sig", "replace")
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16", "replace")

    declared = ""
    match = _HEADER_CHARSET_RE.search(content_type or "")
    if match:
        declared = match.group(1)
    if not declared:
        match = _META_CHARSET_RE.search(content[:_META_CHARSET_HEAD_BYTES])
        if match:
            declared = match.group(1).decode("ascii", "ignore")

    if declared:
        codec = _CHARSET_ALIASES.get(declared.strip().lower(), declared.strip().lower())
        try:
            return content.decode(codec, "replace")
        except LookupError:
            logger.debug("Неизвестная кодировка %r — определяю автоматически", declared)

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        pass

    # Русскоязычные сайты без объявленной кодировки почти всегда windows-1251.
    return content.decode("cp1251", "replace")


def make_client(
    settings: Settings,
    verify: bool | None = None,
    *,
    follow_redirects: bool = False,
    tls_policy: str = "strict",
) -> httpx.Client:
    """Один клиент на прогон источника: keep-alive, пул соединений.

    Пакет D: по умолчанию `follow_redirects=False` — редиректы обрабатываются
    вручную (`fetch_page`/`download_attachment`), чтобы каждый хоп проходил
    SSRF-проверку (`ssrf.assert_public_url`).

    Пакет E: при включённой проверке TLS (`verify is None` + `settings.verify_ssl`
    или `verify=True`) передаём объединённый CA-бандл `certifi + Минцифры РФ`
    (`tls_ca.verify_value`) — `mai.ru` валидируется без `verify=False`.
    """
    client = httpx.Client(
        headers={
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
            "Accept-Language": "ru,en;q=0.8",
        },
        timeout=settings.http_timeout,
        follow_redirects=follow_redirects,
        trust_env=False,
        verify=tls_ca.verify_value(
            verify,
            settings_verify=bool(settings.verify_ssl),
            tls_policy=tls_policy,
        ),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
    )
    return install_ssrf_pinning(
        client, allow_local=bool(getattr(settings, "allow_local_domains", False))
    )


ROBOTS_MAX_REDIRECTS = 3
ROBOTS_TTL_SECONDS = 3600.0


class RobotsCache:
    """Кэш robots.txt по домену с TTL и fail-closed на превышении редиректов."""

    def __init__(
        self,
        client: httpx.Client,
        user_agent: str,
        *,
        allow_local: bool = False,
        ttl_seconds: float = ROBOTS_TTL_SECONDS,
    ) -> None:
        self._client = client
        self._user_agent = user_agent
        self._allow_local = bool(allow_local)
        self._ttl = max(1.0, float(ttl_seconds))
        self._cache: dict[str, tuple[urllib.robotparser.RobotFileParser, float]] = {}

    def allowed(self, url: str, *, raise_nxdomain: bool = False) -> bool:
        url = normalize_fetch_url(url) or url
        try:
            assert_public_url(url, allow_local=self._allow_local)
        except DnsResolutionError as exc:
            if raise_nxdomain and exc.is_nxdomain:
                raise
            logger.warning("SSRF-отклонение в RobotsCache для %s: %s", url, exc)
            return False
        except SsrfError as exc:
            logger.warning("SSRF-отклонение в RobotsCache для %s: %s", url, exc)
            return False
        parts = urlsplit(url)
        host = parts.netloc.lower()
        now = time.monotonic()
        cached = self._cache.get(host)
        parser = cached[0] if (cached is not None and cached[1] > now) else None
        if parser is None:
            parser = urllib.robotparser.RobotFileParser()
            robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
            try:
                current = robots_url
                lines: list[str] = []
                redirect_exceeded = False
                for hop in range(ROBOTS_MAX_REDIRECTS + 1):
                    current = normalize_fetch_url(current) or current
                    assert_public_url(current, allow_local=self._allow_local)
                    response = self._client.get(
                        current, timeout=10, follow_redirects=False
                    )
                    if response.status_code in REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        try:
                            response.close()
                        except Exception:  # noqa: BLE001
                            pass
                        if not location:
                            break
                        if hop >= ROBOTS_MAX_REDIRECTS:
                            redirect_exceeded = True
                            break
                        joined = urljoin(current, location)
                        current = normalize_fetch_url(joined) or joined
                        continue
                    lines = (
                        response.text.splitlines() if response.status_code == 200 else []
                    )
                    break
                if redirect_exceeded:
                    logger.warning(
                        "robots.txt для %s превысил лимит редиректов (%s) — fail-closed",
                        host,
                        ROBOTS_MAX_REDIRECTS,
                    )
                    parser.parse(["User-agent: *", "Disallow: /"])
                    self._cache[host] = (parser, now + self._ttl)
                    return False
                parser.parse(lines)
            except DnsResolutionError as exc:
                if raise_nxdomain and exc.is_nxdomain:
                    raise
                logger.warning("SSRF-отклонение robots.txt для %s: %s", host, exc)
                parser.parse(["User-agent: *", "Disallow: /"])
                self._cache[host] = (parser, now + self._ttl)
                return False
            except SsrfError as exc:
                logger.warning("SSRF-отклонение robots.txt для %s: %s", host, exc)
                parser.parse(["User-agent: *", "Disallow: /"])
                self._cache[host] = (parser, now + self._ttl)
                return False
            except Exception as exc:  # noqa: BLE001 — robots недоступен => не блокируем
                logger.debug("robots.txt недоступен для %s: %s", host, exc)
                parser.parse([])
            self._cache[host] = (parser, now + self._ttl)
        try:
            return parser.can_fetch(self._user_agent, url)
        except Exception:  # noqa: BLE001
            return True


MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class _PageTooLarge(Exception):
    pass


@dataclass(slots=True)
class _StreamedResponse:
    status_code: int
    url: str
    headers: dict[str, str]
    content: bytes


def _read_streamed_response(
    response: httpx.Response, *, max_bytes: int
) -> _StreamedResponse:
    resp_headers = dict(response.headers)
    if response.status_code in (304, 404, 410) or response.status_code >= 400:
        return _StreamedResponse(
            response.status_code, str(response.url), resp_headers, b""
        )
    raw_length = response.headers.get("content-length")
    if raw_length:
        try:
            if int(raw_length) > max_bytes:
                raise _PageTooLarge()
        except ValueError:
            pass
    content_type = (
        response.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    if content_type and "html" not in content_type and "xml" not in content_type:
        return _StreamedResponse(
            response.status_code, str(response.url), resp_headers, b""
        )
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes(65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise _PageTooLarge()
        chunks.append(chunk)
    return _StreamedResponse(
        response.status_code, str(response.url), resp_headers, b"".join(chunks)
    )


def _get_with_manual_redirects(
    client: httpx.Client,
    url: str,
    settings: Settings,
    headers: dict[str, str] | None = None,
    *,
    max_bytes: int = MAX_PAGE_BYTES,
) -> _StreamedResponse:
    """Потоковый GET с ручным следованием редиректам и контролем `MAX_PAGE_BYTES`."""
    allow_local = bool(getattr(settings, "allow_local_domains", False))
    current = normalize_fetch_url(str(url)) or str(url)
    use_stream = hasattr(client, "stream")
    for _hop in range(MAX_REDIRECTS + 1):
        assert_public_url(current, allow_local=allow_local)
        if use_stream:
            with client.stream(
                "GET", current, headers=headers or None, follow_redirects=False
            ) as response:
                if response.status_code in REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        return _StreamedResponse(
                            response.status_code,
                            str(response.url),
                            dict(response.headers),
                            b"",
                        )
                    joined = urljoin(current, location)
                    next_url = normalize_fetch_url(joined) or joined
                    if url_is_forbidden(next_url) and not allow_local:
                        raise SsrfError(f"redirect to forbidden host: {next_url[:120]}")
                    current = next_url
                    continue
                return _read_streamed_response(response, max_bytes=max_bytes)

        response = client.get(current, headers=headers or None, follow_redirects=False)
        if response.status_code in REDIRECT_STATUSES:
            location = response.headers.get("location")
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
            if not location:
                return _StreamedResponse(
                    response.status_code,
                    str(getattr(response, "url", current)),
                    dict(response.headers),
                    b"",
                )
            joined = urljoin(current, location)
            next_url = normalize_fetch_url(joined) or joined
            if url_is_forbidden(next_url) and not allow_local:
                raise SsrfError(f"redirect to forbidden host: {next_url[:120]}")
            current = next_url
            continue
        body = bytes(getattr(response, "content", b"") or b"")
        if len(body) > max_bytes:
            raise _PageTooLarge()
        return _StreamedResponse(
            response.status_code,
            str(getattr(response, "url", current)),
            dict(response.headers),
            body,
        )
    raise SsrfError(f"too many redirects: {str(url)[:120]}")


def _is_ssl_or_connect_error(exc: BaseException) -> bool:
    if isinstance(exc, (ssl.SSLError, httpx.ConnectError)):
        return True
    cause = getattr(exc, "__cause__", None)
    return isinstance(cause, ssl.SSLError)


def fetch_page(
    client: httpx.Client,
    url: str,
    settings: Settings,
    *,
    retries: int = 3,
    etag: str | None = None,
    last_modified: str | None = None,
    raise_nxdomain: bool = False,
    allow_http_fallback: bool = False,
) -> FetchedPage | None:
    """Скачивает страницу. 404/410 возвращаются как страница со статусом и пустым html."""
    url = normalize_fetch_url(url) or url
    last_error: str | None = None
    conditional: dict[str, str] = {}
    if etag:
        conditional["If-None-Match"] = str(etag)
    if last_modified:
        conditional["If-Modified-Since"] = str(last_modified)
    trusted_domains = getattr(settings, "trusted_mai_tls_domains", None)

    for attempt in range(1, retries + 1):
        try:
            response = _get_with_manual_redirects(client, url, settings, conditional)
        except _PageTooLarge:
            logger.warning("Страница %s больше %s байт — пропуск", url, MAX_PAGE_BYTES)
            return None
        except DnsResolutionError as exc:
            logger.warning(
                "DNS-ошибка%s для %s: %s",
                " (NXDOMAIN)" if exc.is_nxdomain else "",
                url,
                exc,
            )
            if raise_nxdomain and exc.is_nxdomain:
                raise
            return None
        except SsrfError as exc:
            logger.warning("SSRF-отклонение %s: %s", url, exc)
            return None
        except (httpx.HTTPError, ssl.SSLError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if (
                allow_http_fallback
                and url.lower().startswith("https://")
                and _is_ssl_or_connect_error(exc)
                and tls_ca.is_trusted_mai_tls_domain(url, trusted_domains)
            ):
                http_url = "http://" + url[len("https://") :]
                logger.info("TLS/ConnectError на %s — fallback на %s", url, http_url)
                try:
                    response = _get_with_manual_redirects(
                        client, http_url, settings, conditional
                    )
                    url = http_url
                except DnsResolutionError as fb_dns:
                    if raise_nxdomain and fb_dns.is_nxdomain:
                        raise
                    return None
                except (SsrfError, _PageTooLarge, httpx.HTTPError, ssl.SSLError) as fb_exc:
                    last_error = f"{type(fb_exc).__name__}: {fb_exc}"
                    if attempt < retries:
                        time.sleep(2**attempt + random.uniform(0, 1))
                        continue
                    logger.warning("Не удалось скачать %s (http fallback): %s", url, last_error)
                    return None
            else:
                if attempt < retries:
                    time.sleep(2**attempt + random.uniform(0, 1))
                    continue
                logger.warning("Не удалось скачать %s: %s", url, last_error)
                return None

        if response.status_code == 304:
            return FetchedPage(
                url=url,
                final_url=str(response.url),
                status=304,
                headers=dict(response.headers),
                content_type="",
                html="",
                soup=None,
            )

        if response.status_code in RETRY_STATUS and attempt < retries:
            last_error = f"HTTP {response.status_code}"
            time.sleep(2**attempt + random.uniform(0, 1))
            continue

        if response.status_code in (404, 410):
            return FetchedPage(
                url=url,
                final_url=str(response.url),
                status=response.status_code,
                headers=dict(response.headers),
                content_type="",
                html="",
                soup=None,
            )

        if response.status_code >= 400:
            logger.warning("HTTP %s для %s", response.status_code, url)
            return None

        if len(response.content) > MAX_PAGE_BYTES:
            logger.warning("Страница %s больше %s байт — пропуск", url, MAX_PAGE_BYTES)
            return None

        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type and "html" not in content_type and "xml" not in content_type:
            return None

        # Декодируем сами: charset может быть только в <meta> (windows-1251).
        text = decode_html(response.content, response.headers.get("content-type", ""))
        # sitemap/XML парсим XML-парсером, HTML — lxml (без предупреждений).
        soup = BeautifulSoup(text, "xml" if "xml" in content_type else "lxml")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        return FetchedPage(
            url=url,
            final_url=str(response.url),
            status=response.status_code,
            headers=dict(response.headers),
            content_type=content_type,
            html=text,
            soup=soup,
            title=title[:300],
        )

    logger.warning("Исчерпаны попытки для %s (%s)", url, last_error)
    return None


def parse_sitemap_locations(xml_text: str) -> list[str]:
    """`<loc>` из `sitemap.xml` (обычный sitemap или `sitemapindex`)."""
    text_value = str(xml_text or "").strip()
    if not text_value:
        return []
    try:
        root = ET.fromstring(text_value.encode("utf-8", "ignore"))
    except ET.ParseError:
        return []
    locations: list[str] = []
    for element in root.iter():
        tag = str(element.tag or "")
        if tag.rsplit("}", 1)[-1].lower() == "loc" and element.text:
            value = element.text.strip()
            if value:
                locations.append(value)
    return locations


def fetch_sitemap_urls(
    client: httpx.Client,
    base_url: str,
    settings: Settings,
    *,
    limit: int = 200,
    max_nested: int = 3,
) -> list[str]:
    """`sitemap.xml` сайта → URL страниц (в пределах домена, без мусорных разделов)."""
    try:
        parts = urlsplit(str(base_url or ""))
    except ValueError:
        return []
    host = (parts.hostname or "").lower()
    if not host:
        return []
    root = f"{parts.scheme or 'https'}://{parts.netloc}"
    candidates = [f"{root}/sitemap.xml"]
    path = (parts.path or "").strip("/")
    if path:
        candidates.append(f"{root}/{path}/sitemap.xml")

    seen: set[str] = set()
    pages: list[str] = []
    nested_queue: list[str] = []

    def _collect(sitemap_url: str, *, allow_nested: bool) -> None:
        page = fetch_page(client, sitemap_url, settings, retries=1)
        if page is None or page.status != 200 or not page.html:
            return
        for location in parse_sitemap_locations(page.html):
            host_value = (urlsplit(location).hostname or "").lower()
            if host_value and host_value != host and not host_value.endswith("." + host):
                continue
            if location.lower().endswith(".xml") and allow_nested:
                if len(nested_queue) < max_nested and location not in nested_queue:
                    nested_queue.append(location)
                continue
            if location in seen or url_denied(location):
                continue
            seen.add(location)
            pages.append(location)

    for candidate in candidates:
        if pages:
            break
        _collect(candidate, allow_nested=True)
    while nested_queue and not pages:
        next_url = nested_queue.pop(0)
        _collect(next_url, allow_nested=False)
        if pages:
            break
    pages.sort(key=lambda item: (-url_priority(item), item))
    return pages[: max(1, int(limit))]