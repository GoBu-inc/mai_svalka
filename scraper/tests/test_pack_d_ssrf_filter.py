"""Пакет D: SSRF-защита и URL-фильтр универсального краулера."""
from collections import deque
from types import SimpleNamespace

import httpx
import pytest

from scraper import crawler, ssrf
from scraper.extract.attachments import UnsupportedAttachment, download_attachment
from scraper.fetching import fetch_page
from scraper.site_filter import url_denied, url_priority


def _settings(**overrides):
    base = dict(
        user_agent="test-agent",
        http_timeout=5.0,
        verify_ssl=True,
        allow_local_domains=False,
        max_file_bytes=1024 * 1024,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "127.0.0.1",
        "10.0.0.5",
        "172.16.5.4",
        "192.168.1.10",
        "169.254.169.254",
        "::1",
        "db",
        "redis",
        "minio",
        "backend",
        "foo.local",
        "service.internal",
        "2130706433",
    ],
)
def test_ssrf_forbidden_hosts(host: str) -> None:
    assert ssrf.is_forbidden_host(host) is True


@pytest.mark.parametrize("host", ["example.com", "mai.ru", "files.mai.ru", "8.8.8.8"])
def test_ssrf_public_hosts_allowed(host: str) -> None:
    assert ssrf.is_forbidden_host(host) is False


def _stub_example_ru_dns(monkeypatch) -> None:
    orig_resolve = ssrf.resolve_public_ips
    monkeypatch.setattr(
        ssrf,
        "resolve_public_ips",
        lambda host, port=None: ("93.184.215.14",)
        if str(host).lower() == "example.ru"
        else orig_resolve(host, port),
    )


def test_fetch_page_blocks_localhost_and_redirect_to_localhost(monkeypatch) -> None:
    _stub_example_ru_dns(monkeypatch)
    settings = _settings()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"<html></html>", headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        assert fetch_page(client, "http://127.0.0.1/secret", settings, retries=1) is None
    assert calls == [], "запрос на localhost не должен уходить в сеть"

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://backend:8000/internal"})

    with httpx.Client(
        transport=httpx.MockTransport(redirect_handler), follow_redirects=False
    ) as client:
        assert fetch_page(client, "https://example.ru/study", settings, retries=1) is None


def test_download_attachment_blocks_redirect_to_internal(monkeypatch) -> None:
    _stub_example_ru_dns(monkeypatch)
    settings = _settings()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1/file.pdf"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises((ssrf.SsrfError, UnsupportedAttachment)):
            with download_attachment(client, "https://example.ru/a.pdf", settings):
                pass


@pytest.mark.parametrize(
    "url",
    [
        "https://mai.ru/news/2026/",
        "https://mai.ru/priem/faq",
        "https://mai.ru/admission/list",
        "https://mai.ru/events/open-day",
        "https://mai.ru/press/release",
        "https://mai.ru/vacancies/teacher",
        "https://mai.ru/login",
        "https://mai.ru/auth/callback",
        "https://mai.ru/search?q=lab",
        "https://mai.ru/tag/matan",
    ],
)
def test_url_denied_matches_noise_sections(url: str) -> None:
    assert url_denied(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://mai.ru/study/programs",
        "https://mai.ru/method/metodichka.pdf",
        "https://mai.ru/labs/1",
        "https://mai.ru/materials/",
        "https://mai.ru/files/doc",
        "https://mai.ru/kaf/304/",
        "https://mai.ru/edu/",
        "https://mai.ru/ucheb/plan",
    ],
)
def test_url_priority_boosts_edu_sections(url: str) -> None:
    assert url_denied(url) is False
    assert url_priority(url) == 2


def test_enqueue_frontier_puts_edu_first() -> None:
    frontier: deque[tuple[str, int]] = deque()
    crawler.enqueue_frontier(frontier, "https://mai.ru/about", 1)
    crawler.enqueue_frontier(frontier, "https://mai.ru/labs/1", 1)
    assert [item[0] for item in frontier] == [
        "https://mai.ru/labs/1",
        "https://mai.ru/about",
    ]
