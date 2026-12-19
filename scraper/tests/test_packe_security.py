"""Пакет E: SSRF-редиректы scraper (защита от HTTP 302 на приватный IP).

`fetch_page` следует редиректам вручную и проверяет КАЖДЫЙ хоп через
`ssrf.assert_public_url`; редирект на localhost/приватный адрес/docker-хост
должен отклоняться (`SsrfError` → `fetch_page` возвращает None, запрос не уходит).
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from scraper.fetching import fetch_page
from scraper.ssrf import SsrfError, assert_public_url, is_forbidden_host, url_is_forbidden


def _settings(**overrides):
    base = dict(
        user_agent="test-agent-e",
        http_timeout=5.0,
        verify_ssl=True,
        allow_local_domains=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8000/",
        "http://db:5432/",
        "http://redis:6379/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://2130706433/",
        "http://localhost/",
        "http://service.local/",
        "http://service.internal/",
        "http://10.1.2.3/",
        "http://192.168.1.1/",
        "file:///etc/passwd",
        "gopher://127.0.0.1/",
    ],
)
def test_private_targets_are_forbidden(url: str) -> None:
    assert url_is_forbidden(url), url
    with pytest.raises(SsrfError):
        assert_public_url(url)


def test_public_hosts_pass() -> None:
    for host in ("mai.ru", "github.com", "8.8.8.8", "institutes.mai.ru"):
        assert not is_forbidden_host(host), host
    assert_public_url("https://mai.ru/education/")


def _stub_example_ru_dns(monkeypatch) -> None:
    from scraper import ssrf

    orig_resolve = ssrf.resolve_public_ips
    monkeypatch.setattr(
        ssrf,
        "resolve_public_ips",
        lambda host, port=None: ("93.184.215.14",)
        if str(host).lower() == "example.ru"
        else orig_resolve(host, port),
    )


@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:8000/internal",
        "http://db:5432/",
        "http://169.254.169.254/latest/meta-data/",
        "http://2130706433/",
        "http://[::1]/",
    ],
)
def test_redirect_to_private_ip_blocked(location: str, monkeypatch) -> None:
    _stub_example_ru_dns(monkeypatch)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url).startswith("https://example.ru/"):
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, content=b"<html>secret</html>", headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        page = fetch_page(client, "https://example.ru/start", _settings(), retries=1)
    assert page is None, f"редирект на {location} не должен выполняться"
    assert seen == ["https://example.ru/start"], f"запрос ушёл по запрещённому адресу: {seen}"


def test_redirect_to_public_page_allowed(monkeypatch) -> None:
    _stub_example_ru_dns(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url) == "https://example.ru/old":
            return httpx.Response(301, headers={"location": "https://example.ru/new"})
        return httpx.Response(
            200,
            content="<html><head><title>Новая</title></head><body>ok</body></html>".encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        page = fetch_page(client, "https://example.ru/old", _settings(), retries=1)
    assert page is not None and page.status == 200 and page.title == "Новая"
    assert calls == ["https://example.ru/old", "https://example.ru/new"]
