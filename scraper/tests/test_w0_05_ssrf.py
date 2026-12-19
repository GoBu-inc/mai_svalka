"""Пакет W0-05 (P1-27): SSRF-харденинг scraper (DNS, IP-pinning, ручные редиректы).

Все проверки офлайн (мок DNS и HTTP, spy-бэкенд для `connect_tcp`/`start_tls`),
без внешних запросов и без записи в живую БД.
"""
from __future__ import annotations

import socket
import ssl
from pathlib import Path

import httpcore
import httpx
import pytest

from scraper import ssrf
from scraper.adapters.github_mai import GithubApi
from scraper.fetching import RobotsCache
from scraper.tg.cloud import stream


def _fake_addrinfo(ips: list[str]):
    """Собирает результат в формате `socket.getaddrinfo`."""
    rows = []
    for ip in ips:
        if ":" in ip:
            rows.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0)))
        else:
            rows.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)))
    return rows


def _stub_public_dns(monkeypatch, mapping: dict[str, list[str]] | None = None) -> None:
    default_ips = ["93.184.215.14"]

    def _getaddrinfo(host, port, *args, **kwargs):
        key = str(host or "").strip().rstrip(".").lower()
        ips = (mapping or {}).get(key, default_ips)
        return _fake_addrinfo(ips)

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)


# --- 1. Статическая блокировка всех векторов IP/хостов ------------------------


@pytest.mark.parametrize(
    "target",
    [
        "127.0.0.1",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0x7f.0.0.1",
        "0177.0.0.1",
        "0.0.0.0",
        "10.1",
        "169.254.169.254",
        "100.64.0.1",
        "198.18.0.5",
        "::1",
        "::ffff:127.0.0.1",
        "2002:7f00:0001::",
        "fe80::1",
        "fe80::1%eth0",
        "db",
        "postgres",
        "minio",
        "proxy",
        "gateway",
        "caddy",
        "127.0.0.1.nip.io",
        "169.254.169.254.nip.io",
        "localtest.me",
        "foo.sslip.io",
        "bar.lvh.me",
    ],
)
def test_static_host_and_ip_vectors_blocked(target: str) -> None:
    assert ssrf.is_forbidden_host_static(target) is True, target
    assert ssrf.is_forbidden_host(target) is True, target


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.1/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://0.0.0.0/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://198.18.0.5/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[2002:7f00:0001::]/",
        "http://[fe80::1]/",
        "http://[fe80::1%25eth0]/",
        "http://db:5432/",
        "http://minio:9000/",
        "http://proxy/",
        "http://gateway/",
        "http://127.0.0.1.nip.io/",
        "http://169.254.169.254.nip.io/",
        "http://localtest.me/",
        "https://mai.ru@127.0.0.1/",
        "https://mai.ru\\@127.0.0.1/",
        "file:///etc/passwd",
        "http://example.com/a\rb",
    ],
)
def test_url_vectors_blocked(url: str) -> None:
    assert ssrf.url_is_forbidden(url, resolve_dns=False) is True, url
    with pytest.raises(ssrf.SsrfError):
        ssrf.assert_public_url(url)


def test_is_forbidden_ip_recursive_unpack() -> None:
    assert ssrf.is_forbidden_ip("::ffff:127.0.0.1") is True
    assert ssrf.is_forbidden_ip("2002:7f00:0001::") is True
    assert ssrf.is_forbidden_ip("fe80::1%eth0") is True
    assert ssrf.is_forbidden_ip("100.64.0.1") is True
    assert ssrf.is_forbidden_ip("198.18.0.5") is True
    # Teredo, кодирующий клиентский адрес 127.0.0.1 (инвертировано ~0x7f000001 = 0x80fffffe)
    assert ssrf.is_forbidden_ip("2001:0000:4136:e378:8000:63bf:80ff:fffe") is True
    assert ssrf.is_forbidden_ip("93.184.215.14") is False
    assert ssrf.is_forbidden_ip("8.8.8.8") is False


# --- 2. DNS-резолв, round-robin и fail-closed ---------------------------------


def test_dns_round_robin_with_private_ip_blocked(monkeypatch) -> None:
    for mixed in (
        ["93.184.215.14", "127.0.0.1"],
        ["93.184.215.14", "169.254.169.254"],
        ["93.184.215.14", "::ffff:127.0.0.1"],
    ):
        monkeypatch.setattr(
            socket, "getaddrinfo", lambda *a, _ips=mixed, **kw: _fake_addrinfo(_ips)
        )
        with pytest.raises(ssrf.SsrfError):
            ssrf.resolve_public_ips("mixed.example.com", 443)
        assert ssrf.is_forbidden_host("mixed.example.com") is True


def test_dns_failure_is_fail_closed(monkeypatch) -> None:
    def _fail(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _fail)
    with pytest.raises(ssrf.SsrfError):
        ssrf.resolve_public_ips("broken.example.com", 443)
    assert ssrf.is_forbidden_host("broken.example.com") is True

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [])
    with pytest.raises(ssrf.SsrfError):
        ssrf.resolve_public_ips("empty.example.com", 443)


# --- 3. Защита от DNS rebinding (IP-pinning + сохранение TLS SNI) -------------


class _SpyStream(httpcore.NetworkStream):
    def __init__(self) -> None:
        self.sni_hostnames: list[str | None] = []

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return b""

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        return None

    def close(self) -> None:
        return None

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        self.sni_hostnames.append(server_hostname)
        return self

    def get_extra_info(self, info: str):
        return None


class _SpySyncBackend(httpcore.NetworkBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.last_stream: _SpyStream | None = None

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.NetworkStream:
        self.calls.append((host, int(port)))
        self.last_stream = _SpyStream()
        return self.last_stream

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options=None
    ) -> httpcore.NetworkStream:
        raise AssertionError("unix socket must not be called")

    def sleep(self, seconds: float) -> None:
        return None


def test_ip_pinning_prevents_dns_rebinding_and_preserves_sni(monkeypatch) -> None:
    ssrf.clear_pinned_ips()
    dns_state = {"ips": ["93.184.215.14"]}
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo(dns_state["ips"])
    )

    transport = httpx.HTTPTransport()
    spy = _SpySyncBackend()
    transport._pool._network_backend = spy
    ssrf.install_ssrf_pinning(transport)

    # 1) Первая проверка фиксирует публичный IP в ContextVar.
    ssrf.assert_public_url("https://rebind.test/secret")
    # 2) Атакующий меняет DNS на 127.0.0.1 ДО момента connect_tcp.
    dns_state["ips"] = ["127.0.0.1"]
    stream_obj = transport._pool._network_backend.connect_tcp("rebind.test", 443)
    assert spy.calls == [("93.184.215.14", 443)], spy.calls
    assert isinstance(stream_obj, _SpyStream)

    # Проверка сохранения server_hostname (SNI) в httpcore.HTTPConnection._connect.
    from httpcore._sync.connection import HTTPConnection

    conn = HTTPConnection(
        origin=httpcore.Origin(b"https", b"rebind.test", 443),
        ssl_context=ssl.create_default_context(),
        network_backend=transport._pool._network_backend,
    )
    req = httpcore.Request(
        b"GET",
        httpcore.URL(scheme=b"https", host=b"rebind.test", port=443, target=b"/"),
    )
    tls_stream = conn._connect(req)
    assert spy.calls[-1] == ("93.184.215.14", 443)
    assert tls_stream.sni_hostnames == ["rebind.test"]

    # 3) Без пина при DNS → 127.0.0.1 соединение блокируется ДО открытия сокета.
    ssrf.clear_pinned_ips()
    calls_before = len(spy.calls)
    with pytest.raises(ssrf.SsrfError):
        transport._pool._network_backend.connect_tcp("rebind.test", 443)
    assert len(spy.calls) == calls_before, "connect_tcp не должен вызываться для 127.0.0.1"


# --- 4. Защита от blind SSRF через HTTP 302 -----------------------------------


@pytest.mark.parametrize(
    "evil_location",
    [
        "http://127.0.0.1:9100/health",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_stream_download_blocks_302_to_internal(
    monkeypatch, tmp_path: Path, evil_location: str
) -> None:
    _stub_public_dns(monkeypatch)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "downloader.disk.yandex.ru" in str(request.url):
            return httpx.Response(302, headers={"location": evil_location})
        return httpx.Response(200, content=b"%PDF-1.4 secret")

    # Даже если клиент создан с follow_redirects=True, stream.py обязан
    # передавать follow_redirects=False и проверять хоп ДО запроса.
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        with pytest.raises(stream.CloudHostNotAllowed):
            stream.download(
                client,
                "https://downloader.disk.yandex.ru/disk/test.pdf",
                tmp_path,
                max_bytes=1024 * 1024,
                allowed_ext=(".pdf",),
            )
    assert seen == ["https://downloader.disk.yandex.ru/disk/test.pdf"], seen


@pytest.mark.parametrize(
    "evil_location",
    [
        "http://127.0.0.1:9100/health",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_github_api_blocks_302_to_internal(monkeypatch, evil_location: str) -> None:
    _stub_public_dns(monkeypatch)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "api.github.com" in str(request.url):
            return httpx.Response(302, headers={"location": evil_location})
        return httpx.Response(200, json={"secret": True})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        api = GithubApi(client, token="ghp_test_token")
        assert api.get_json("https://api.github.com/repos/owner/repo") is None
        status, data, _etag = api.get_json_conditional(
            "https://api.github.com/repos/owner/repo"
        )
        assert status == 0 and data is None
    assert all("127.0.0.1" not in u and "169.254.169.254" not in u for u in seen), seen


def test_github_api_strips_authorization_on_cdn_redirect(monkeypatch) -> None:
    _stub_public_dns(monkeypatch)
    seen_headers: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append((str(request.url), request.headers.get("authorization")))
        if "api.github.com" in str(request.url):
            return httpx.Response(
                302,
                headers={
                    "location": "https://objects.githubusercontent.com/bucket/archive.json"
                },
            )
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        api = GithubApi(client, token="ghp_secret_unit_test")
        result = api.get_json("https://api.github.com/repos/owner/repo")
    assert result == {"ok": True}
    assert len(seen_headers) == 2
    assert seen_headers[0][1] == "Bearer ghp_secret_unit_test"
    assert seen_headers[1][0].startswith("https://objects.githubusercontent.com/")
    assert seen_headers[1][1] is None, "Authorization не должен уходить на CDN"


@pytest.mark.parametrize(
    "evil_location",
    [
        "http://127.0.0.1:9100/health",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_robots_cache_blocks_302_to_internal(monkeypatch, evil_location: str) -> None:
    _stub_public_dns(monkeypatch)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url).endswith("/robots.txt"):
            return httpx.Response(302, headers={"location": evil_location})
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        robots = RobotsCache(client, "MaiBot/1.0")
        assert robots.allowed("https://example.com/study/") is False
    assert seen == ["https://example.com/robots.txt"], seen


# --- 5. Сужение ALLOWED_SUFFIXES в stream.py ---------------------------------


def test_stream_allowed_suffixes_narrowed(monkeypatch) -> None:
    _stub_public_dns(monkeypatch)
    for bad in (
        "https://evil.yandex.ru/file.pdf",
        "https://evil.yandex.net/file.pdf",
        "https://yandex.ru/file.pdf",
    ):
        assert stream.host_allowed(bad) is False, bad
        with pytest.raises(stream.CloudHostNotAllowed):
            stream._require_allowed(bad)
    for good in (
        "https://disk.yandex.ru/d/AbCdEf",
        "https://downloader.disk.yandex.ru/disk/file.pdf",
        "https://downloader.disk.yandex.net/disk/file.pdf",
        "https://s123vla.storage.yandex.net/rdisk/file.pdf",
        "https://objects.githubusercontent.com/file.zip",
    ):
        assert stream.host_allowed(good) is True, good
        stream._require_allowed(good)
