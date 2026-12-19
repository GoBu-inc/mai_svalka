"""Пакет D: условные запросы (ETag/304), sitemap.xml и очистка HTML."""
from types import SimpleNamespace

import httpx

from scraper.extract.html_to_markdown import extract_text
from scraper.fetching import fetch_page, fetch_sitemap_urls, parse_sitemap_locations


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


def test_fetch_page_sends_conditional_headers_and_returns_304(monkeypatch) -> None:
    from scraper import ssrf

    orig_resolve = ssrf.resolve_public_ips
    monkeypatch.setattr(
        ssrf,
        "resolve_public_ips",
        lambda host, port=None: ("93.184.215.14",)
        if str(host).lower() == "example.ru"
        else orig_resolve(host, port),
    )
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update({key.lower(): value for key, value in request.headers.items()})
        return httpx.Response(304, headers={"etag": 'W/"v2"'})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        page = fetch_page(
            client,
            "https://example.ru/method/",
            _settings(),
            retries=1,
            etag='W/"v1"',
            last_modified="Wed, 01 Jan 2026 00:00:00 GMT",
        )
    assert page is not None and page.status == 304 and page.html == ""
    assert seen["if-none-match"] == 'W/"v1"'
    assert seen["if-modified-since"].startswith("Wed, 01 Jan 2026")


def test_sitemap_parsing_and_bfs_fallback() -> None:
    xml_text = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
        "<url><loc>https://mai.ru/study/matan</loc></url>"
        "<url><loc>https://mai.ru/news/2026</loc></url>"
        "</urlset>"
    )
    assert parse_sitemap_locations(xml_text) == [
        "https://mai.ru/study/matan",
        "https://mai.ru/news/2026",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/sitemap.xml"):
            return httpx.Response(
                200, content=xml_text.encode("utf-8"), headers={"content-type": "application/xml"}
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        urls = fetch_sitemap_urls(client, "https://mai.ru/", _settings())
    assert urls == ["https://mai.ru/study/matan"], "news отсекается фильтром, учебный — первым"


def test_sitemap_filters_foreign_domain_and_respects_limit() -> None:
    xml_text = (
        "<urlset>"
        "<url><loc>https://evil.example/study/x</loc></url>"
        "<url><loc>https://mai.ru/labs/2</loc></url>"
        "<url><loc>https://mai.ru/labs/1</loc></url>"
        "<url><loc>https://mai.ru/about</loc></url>"
        "</urlset>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=xml_text.encode("utf-8"), headers={"content-type": "application/xml"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        urls = fetch_sitemap_urls(client, "https://mai.ru/", _settings(), limit=2)
    assert len(urls) == 2
    assert all("evil.example" not in item for item in urls)
    assert urls[0].startswith("https://mai.ru/labs/")


def test_extract_text_strips_navigation() -> None:
    html = (
        "<html><head><title>Методичка</title></head><body>"
        "<nav>Меню сайта</nav><header>Шапка</header>"
        "<main><h1>Лабораторная 1</h1><p>Описание работы по матанализу.</p></main>"
        "<footer>Подвал</footer><script>alert(1)</script></body></html>"
    )
    title, markdown = extract_text(html)
    assert title == "Методичка"
    assert "Лабораторная 1" in markdown
    assert "Меню сайта" not in markdown
    assert "Подвал" not in markdown
    assert "alert" not in markdown
