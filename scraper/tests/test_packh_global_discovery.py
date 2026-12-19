"""Пакет H: глобальный поиск источников (TG + Web + GitLab + Я.Диск + ретро).

Все тесты офлайн: Telethon/HTTP подменяются фейками, LLM/сеть/БД не используются
(`propose_candidate` вызывается в `dry_run=True`). Изолированный state-каталог
(`SCRAPER_STATE_DIR=/tmp/pytest-state`) задаётся при запуске pytest.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from scraper import discovery, locks, tg_discovery, web_discovery
from scraper import retro_discover


class FloodWaitError(Exception):
    """Фейковый `telethon.errors.FloodWaitError` (определяется по имени класса)."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"flood {seconds}")
        self.seconds = seconds


class _FakeDoc:
    def __init__(self, file_name: str) -> None:
        self.document_id = abs(hash(file_name)) % 10**8
        self.attributes = [SimpleNamespace(file_name=file_name)]


class _FakeMessage:
    def __init__(self, text: str = "", document: str = "") -> None:
        self.message = text
        self.document = _FakeDoc(document) if document else None


class _FakeEntity:
    def __init__(
        self,
        username: str,
        title: str | None,
        about: str = "",
        *,
        broadcast: bool = True,
        megagroup: bool = False,
        bot: bool = False,
        subscribers: int = 500,
        messages: list[_FakeMessage] | None = None,
    ) -> None:
        self.username = username
        self.title = title
        self.broadcast = broadcast
        self.megagroup = megagroup
        self.bot = bot
        self.participants_count = subscribers
        self._about = about
        self._messages = list(messages or [])


class FakeTelegramClient:
    """Мини-клиент Telethon: `contacts.SearchRequest`, `GetFullChannel`, `get_messages`."""

    def __init__(self, results: dict[str, list[_FakeEntity]], *, flood_after: int | None = None):
        self.results = results
        self.flood_after = flood_after
        self.calls: list[str] = []
        self.search_queries: list[str] = []

    def is_connected(self) -> bool:
        return True

    async def connect(self) -> None:
        return None

    async def is_user_authorized(self) -> bool:
        return True

    async def disconnect(self) -> None:
        return None

    async def get_messages(self, entity, limit: int = 8):
        return list(getattr(entity, "_messages", []))[: max(1, int(limit or 8))]

    async def __call__(self, request):
        name = type(request).__name__
        self.calls.append(name)
        if name == "SearchRequest":
            self.search_queries.append(str(getattr(request, "q", "")))
            if self.flood_after is not None and len(self.search_queries) > self.flood_after:
                raise FloodWaitError(420)
            return SimpleNamespace(chats=list(self.results.get(str(request.q), [])))
        if name == "GetFullChannelRequest":
            channel = getattr(request, "channel", None)
            return SimpleNamespace(
                full_chat=SimpleNamespace(about=str(getattr(channel, "_about", "") or ""))
            )
        return SimpleNamespace()


def _tg_settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        tg_session_file=str(tmp_path / "tg_user.session"),
        tg_delay_min=0.0,
        tg_delay_max=0.0,
        tg_auth_problems=lambda: [],
    )


def _gateway(settings, client):
    from scraper.tg.limiter import TgRateLimiter
    from scraper.tg.telethon import TelegramGateway

    return TelegramGateway(settings, client=client, limiter=TgRateLimiter(0.0, 0.0))


def _web_settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        user_agent="MaiSvalkaTest/1.0",
        http_timeout=15.0,
        verify_ssl=True,
        allow_local_domains=False,
        web_discovery_max_queries=5,
        web_discovery_gitlab_enabled=False,
        tg_github_token="",
    )


# --- 1. TG discovery: фильтр мусора, FloodWait, telegram.lock ----------------


def test_tg_blacklist_and_strict_filter() -> None:
    assert tg_discovery.blacklist_hit("Анонки МАИ") == "анонк"
    assert tg_discovery.blacklist_hit("Курсовые на заказ — МАИ")
    assert tg_discovery.blacklist_hit("Подслушано МАИ")
    assert tg_discovery.blacklist_hit("Барахолка МАИ")
    # Учебная «лабораторная работа» не считается «работой/вакансиями».
    assert tg_discovery.blacklist_hit("МАИ: лабораторные работы и конспекты") == ""
    ok, reason = tg_discovery.strict_tg_channel_filter(
        title="МАИ — конспекты и лабы",
        username="mai_notes_labs",
        about="Конспекты лекций, лабораторные и билеты МАИ (М8О)",
        post_texts=["Лекция 3. Конспект по матану, МАИ, М8О"],
        document_names=["Лекция_3.pdf"],
    )
    assert ok and reason == "ok"
    ok, reason = tg_discovery.strict_tg_channel_filter(
        title="МАИ", username="mai_courses_bot", about="лабы"
    )
    assert not ok and reason == "bot_or_service"
    ok, reason = tg_discovery.strict_tg_channel_filter(
        title="МАИ анонки", username="mai_anons", about="анонки мероприятий"
    )
    assert not ok and reason.startswith("blacklist:")
    ok, _reason = tg_discovery.strict_tg_channel_filter(
        title="МАИ новости", username="mai_news", about="новости института"
    )
    assert not ok


def test_tg_discovery_filters_noise_and_proposes_educational(monkeypatch, tmp_path) -> None:
    real_candidate = _FakeEntity(
        "packh_notes_labs",
        "МАИ — конспекты и лабы",
        "Конспекты лекций, лабораторные и билеты МАИ (М8О)",
        messages=[
            _FakeMessage("Лекция 3. Конспект по матану МАИ М8О", "Лекция_3.pdf"),
            _FakeMessage("Лабы 2, билеты к экзамену", "Лабы_2.pdf"),
        ],
    )
    entities = [
        _FakeEntity("packh_mai_anons", "Анонки МАИ", "анонки мероприятий МАИ"),
        _FakeEntity(
            "packh_kursovye", "Курсовые на заказ МАИ", "курсовые на заказ, дипломы на заказ"
        ),
        real_candidate,
        _FakeEntity("packh_mai_bot", "МАИ бот", "МАИ лабы", bot=True),
        _FakeEntity("mai_helper_bot", "МАИ помощник", "МАИ лабы", bot=False),
        _FakeEntity("", None, "личный аккаунт МАИ", broadcast=False),
        _FakeEntity("packh_known_labs", "МАИ лабы 2", "МАИ лабораторные", megagroup=True),
        _FakeEntity("packh_blocked_labs", "МАИ лабы 3", "МАИ лабораторные"),
    ]
    client = FakeTelegramClient({"МАИ конспекты": entities})
    settings = _tg_settings(tmp_path)
    monkeypatch.setattr(
        tg_discovery,
        "_skip_sets",
        lambda: ({"@packh_known_labs"}, {"@packh_blocked_labs"}),
    )
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(float(delay))

    report = tg_discovery.run_tg_discovery(
        settings,
        dry_run=True,
        queries=["МАИ конспекты"],
        max_queries=1,
        gateway=_gateway(settings, client),
        sleep=fake_sleep,
        previews_limit=10,
    )
    assert report["status"] == "ok"
    assert report["queries"] == 1
    proposed_ids = [item["identifier"] for item in report["proposed"]]
    assert proposed_ids == ["@packh_notes_labs"]
    for denied in (
        "@packh_mai_anons",
        "@packh_kursovye",
        "@mai_helper_bot",
        "@packh_mai_bot",
        "@packh_known_labs",
        "@packh_blocked_labs",
    ):
        assert denied not in proposed_ids
    # Паузы между сетевыми шагами — 3–5 секунд (антибан).
    assert delays and all(3.0 <= delay <= 5.0 for delay in delays)
    assert "SearchRequest" in client.calls
    preview = report["proposed"][0]["preview_meta"]
    assert preview.get("files", 0) >= 1
    assert preview.get("description")


def test_tg_discovery_floodwait_sets_cooldown_and_skips_until(monkeypatch, tmp_path) -> None:
    entity = _FakeEntity(
        "packh_notes_labs",
        "МАИ — конспекты и лабы",
        "Конспекты и билеты МАИ",
        messages=[_FakeMessage("Лекции МАИ", "Лекция.pdf")],
    )
    client = FakeTelegramClient(
        {"МАИ конспекты": [entity], "МАИ лабы": [entity], "МАИ билеты": [entity]},
        flood_after=1,
    )
    settings = _tg_settings(tmp_path)
    monkeypatch.setattr(tg_discovery, "_skip_sets", lambda: (set(), set()))

    async def fake_sleep(_delay: float) -> None:
        return None

    moment = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    report = tg_discovery.run_tg_discovery(
        settings,
        dry_run=True,
        queries=["МАИ конспекты", "МАИ лабы", "МАИ билеты"],
        max_queries=3,
        gateway=_gateway(settings, client),
        sleep=fake_sleep,
        pause_range=(0.0, 0.0),
        now=moment,
    )
    assert report["status"] == "floodwait"
    assert report["reason"] == "floodwait_420s"
    assert report["cooldown_until"]
    state = tg_discovery._read_state(settings)
    cooldown = datetime.fromisoformat(state["tg_discovery_cooldown_until"])
    assert cooldown == moment + timedelta(seconds=420 + tg_discovery.FLOOD_COOLDOWN_EXTRA)
    calls_before = len(client.search_queries)
    again = tg_discovery.run_tg_discovery(
        settings,
        dry_run=True,
        queries=["МАИ конспекты", "МАИ лабы", "МАИ билеты"],
        max_queries=3,
        gateway=_gateway(settings, client),
        sleep=fake_sleep,
        pause_range=(0.0, 0.0),
        now=moment + timedelta(seconds=60),
    )
    assert again["status"] == "skipped" and again["reason"] == "cooldown"
    assert len(client.search_queries) == calls_before, "до конца cooldown запросы не шлём"


def test_tg_discovery_respects_telegram_lock(tmp_path) -> None:
    settings = _tg_settings(tmp_path)
    client = FakeTelegramClient({"МАИ конспекты": []})
    lock = locks.telegram_lock(tmp_path / "telegram.lock")
    assert lock.acquire(timeout=0.0)
    try:
        report = tg_discovery.run_tg_discovery(
            settings,
            dry_run=True,
            queries=["МАИ конспекты"],
            max_queries=1,
            gateway=_gateway(settings, client),
        )
    finally:
        lock.release()
    assert report["status"] == "skipped"
    assert report["reason"] == "telegram_lock_busy"
    assert client.search_queries == []


# --- 2. Веб-discovery: DuckDuckGo, фильтры, SSRF, маршрутизация типов -------


def _resp(url: str, *, text: str = "", status: int = 200, json_body=None, headers=None):
    merged = {"content-type": "text/html; charset=utf-8"}
    if headers:
        merged.update(headers)
    if json_body is not None:
        return httpx.Response(status, json=json_body, request=httpx.Request("GET", url))
    return httpx.Response(status, text=text, headers=merged, request=httpx.Request("GET", url))


class FakeHttpClient:
    """HTTP-фейк для веб-поиска/проверок (`get` по URL + params)."""

    def __init__(self, routes: dict[str, httpx.Response], ddg: dict[str, str] | None = None):
        self.routes = dict(routes)
        self.ddg = dict(ddg or {})
        self.requests: list[str] = []

    def get(self, url, params=None, headers=None, timeout=None, **kwargs):
        from scraper.tg.cloud import yandex as yandex_cloud

        key = str(url)
        params = params or {}
        self.requests.append(key)
        if key == web_discovery.DDG_HTML_ENDPOINT:
            query = str(params.get("q") or "")
            if query in self.ddg:
                return _resp(key, text=self.ddg[query])
            return _resp(key, status=429, text="anomaly")
        if key == web_discovery.GITLAB_PROJECTS_API:
            return _resp(key, json_body=[])
        if key == yandex_cloud.API_RESOURCES:
            path = str(params.get("path") or "")
            return self.routes.get(f"yandex:resources:{path}") or _resp(key, status=404, text="")
        if key == yandex_cloud.API_DOWNLOAD:
            return self.routes.get("yandex:download") or _resp(key, status=404, text="")
        if key in self.routes:
            return self.routes[key]
        return _resp(key, status=404, text="not found")

    def close(self) -> None:
        return None


def test_parse_ddg_html_decodes_uddg_redirects() -> None:
    html = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fmai-notes.example%2Fstudy'
        '%3Fa%3D1&amp;rut=x">Конспекты МАИ</a>'
        '<a class="result-link" href="https://disk.yandex.ru/d/AbCdEf123">Папка МАИ</a>'
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fvk.com%2Fmai">vk</a>'
    )
    results = web_discovery.parse_ddg_html(html)
    assert [item["url"] for item in results] == [
        "https://mai-notes.example/study?a=1",
        "https://disk.yandex.ru/d/AbCdEf123",
        "https://vk.com/mai",
    ]
    assert results[0]["title"] == "Конспекты МАИ"


def test_ddg_rate_limited_is_soft() -> None:
    class _Client:
        def __init__(self, status: int, text: str) -> None:
            self.status = status
            self.text = text

        def get(self, *args, **kwargs):
            return _resp(str(args[0] if args else "x"), status=self.status, text=self.text)

    results, status = web_discovery.search_duckduckgo(
        _Client(429, ""), "конспекты МАИ"
    )
    assert results == [] and status == "rate_limited"
    results, status = web_discovery.search_duckduckgo(
        _Client(200, "<html>Unfortunately, bots use DuckDuckGo too. anomaly</html>"),
        "конспекты МАИ",
    )
    assert results == [] and status == "rate_limited"


def test_web_blocklist_ssrf_and_classification() -> None:
    for blocked in (
        "https://author24.ru/ready/mai",
        "https://www.studwork.org/x",
        "https://vk.com/mai",
        "https://zen.yandex.ru/media/mai",
        "https://studfile.net/preview/1",
        "https://ria.ru/2026/01/01/mai.html",
        "http://127.0.0.1/admin",
        "http://localhost:8000/x",
        "http://10.0.0.5/secret",
        "http://169.254.169.254/latest/meta-data",
        "https://example.com/login",
    ):
        ok, _reason = web_discovery.strict_web_filter(blocked)
        assert not ok, blocked
    for allowed in (
        "https://mai.ru/study/materials",
        "https://disk.yandex.ru/d/AbCdEf123",
        "https://t.me/mai_notes",
        "https://gitlab.com/student/mai-labs",
    ):
        ok, reason = web_discovery.strict_web_filter(allowed)
        assert ok, f"{allowed}: {reason}"
    assert web_discovery.is_blocked_web_domain("m.vk.com")
    assert web_discovery.is_blocked_web_domain("author24.ru")
    assert not web_discovery.is_blocked_web_domain("mai.ru")
    # Маршрутизация `source_type` строго по схеме БД `discovered_sources`.
    assert discovery.classify_discovery_url("https://t.me/Mai_Labs") == ("telegram", "@mai_labs")
    assert discovery.classify_discovery_url("https://t.me/+secret") == ("", "")
    assert discovery.classify_discovery_url("https://disk.yandex.ru/d/AbCdEf123")[0] == "cloud_folder"
    assert discovery.classify_discovery_url("https://yadi.sk/d/AbCdEf123")[0] == "cloud_folder"
    assert discovery.classify_discovery_url("https://github.com/Owner/Repo") == ("github", "owner/repo")
    kind, identifier = discovery.classify_discovery_url("https://mai-notes.example/study/")
    assert kind == "website" and identifier == "https://mai-notes.example/study"


def _stub_mai_notes_dns(monkeypatch) -> None:
    from scraper import ssrf

    orig_resolve = ssrf.resolve_public_ips
    monkeypatch.setattr(
        ssrf,
        "resolve_public_ips",
        lambda host, port=None: ("93.184.215.14",)
        if str(host).lower() == "mai-notes.example"
        else orig_resolve(host, port),
    )


def test_run_web_discovery_routes_types(monkeypatch, tmp_path) -> None:
    _stub_mai_notes_dns(monkeypatch)
    site_url = "https://mai-notes.example/study"
    cloud_url = "https://disk.yandex.ru/d/PackhFake"
    ddg_html = (
        f'<a class="result__a" href="//duckduckgo.com/l/?uddg='
        f'{site_url.replace(":", "%3A").replace("/", "%2F")}">Конспекты МАИ</a>'
        '<a class="result__a" href="https://t.me/packh_notes_labs">Канал МАИ</a>'
        f'<a class="result__a" href="{cloud_url}">Папка МАИ</a>'
        '<a class="result__a" href="https://author24.ru/ready/mai">Курсовая</a>'
    )
    tg_html = (
        '<html><head><meta property="og:title" content="МАИ — конспекты">'
        '<meta property="og:description" content="Конспекты лекций, лабы, билеты МАИ">'
        '</head><body><div class="tgme_channel_info">'
        '<div class="tgme_channel_info_header_title">МАИ — конспекты</div>'
        '<div class="tgme_channel_info_description">Конспекты лекций, лабы, билеты МАИ</div>'
        '</div><div class="tgme_widget_message">Лекция 1. Конспект по матану МАИ М8О'
        '<div class="tgme_widget_message_document_title">Лекция_1.pdf</div></div>'
        '<div class="tgme_widget_message"><div class="tgme_widget_message_document_title">'
        'Лабы_2.pdf</div> МАИ лабораторные</div></body></html>'
    )
    routes = {
        site_url: _resp(
            site_url,
            text=(
                "<html><head><title>Конспекты МАИ — лабораторные</title></head><body>"
                "МАИ: конспекты лекций и лабораторные работы М8О</body></html>"
            ),
        ),
        "https://t.me/s/packh_notes_labs": _resp(
            "https://t.me/s/packh_notes_labs", text=tg_html
        ),
        cloud_url: _resp(
            cloud_url,
            text=(
                "<html><head><title>МАИ конспекты — Яндекс.Диск</title></head>"
                "<body>Публичная папка</body></html>"
            ),
        ),
        "yandex:resources:": _resp(
            "https://cloud-api.yandex.net/v1/disk/public/resources",
            json_body={
                "name": "МАИ конспекты",
                "type": "dir",
                "_embedded": {
                    "items": [
                        {
                            "type": "file",
                            "name": "Лекция 1.pdf",
                            "path": "disk:/МАИ конспекты/Лекция 1.pdf",
                            "size": 1024,
                            "md5": "abc",
                            "mime_type": "application/pdf",
                        }
                    ]
                },
            },
        ),
        "yandex:download": _resp(
            "https://cloud-api.yandex.net/v1/disk/public/resources/download",
            json_body={"href": "https://downloader.disk.yandex.ru/fake/lec1.pdf"},
        ),
    }
    client = FakeHttpClient(routes, ddg={"конспекты МАИ": ddg_html})
    calls: list[tuple[str, str, dict]] = []
    original = discovery.propose_candidate

    def recording(kind, identifier, **kwargs):
        calls.append((kind, identifier, kwargs))
        return original(kind, identifier, **kwargs)

    monkeypatch.setattr(discovery, "propose_candidate", recording)
    report = web_discovery.run_web_discovery(
        _web_settings(tmp_path),
        dry_run=True,
        queries=["конспекты МАИ"],
        max_queries=1,
        gitlab=False,
        client=client,
        sleep=lambda _delay: None,
        pause_range=(0.0, 0.0),
        max_verify=10,
    )
    assert report["status"] == "ok"
    assert report["queries"] == 1
    kinds = {(kind, identifier) for kind, identifier, _kw in calls}
    assert ("telegram", "@packh_notes_labs") in kinds
    assert ("website", "https://mai-notes.example/study") in kinds
    assert any(kind == "cloud_folder" for kind, _identifier, _kw in calls)
    assert all("author24" not in str(identifier) for _k, identifier, _kw in calls)
    tg_kwargs = next(kw for kind, _i, kw in calls if kind == "telegram")
    assert tg_kwargs["preview_meta"].get("files", 0) >= 1
    assert tg_kwargs["preview_meta"].get("description")
    cloud_kwargs = next(kw for kind, _i, kw in calls if kind == "cloud_folder")
    assert cloud_kwargs["preview_meta"].get("files", 0) >= 1


def test_run_web_discovery_stops_on_rate_limit(monkeypatch, tmp_path) -> None:
    client = FakeHttpClient({}, ddg={})  # любой DDG-запрос → 429 anomaly
    report = web_discovery.run_web_discovery(
        _web_settings(tmp_path),
        dry_run=True,
        queries=["конспекты МАИ", "лабораторные работы МАИ"],
        max_queries=2,
        gitlab=False,
        client=client,
        sleep=lambda _delay: None,
        pause_range=(0.0, 0.0),
    )
    assert report["status"] == "rate_limited"
    assert report["reason"] == "duckduckgo_rate_limited"
    assert report["proposed_count"] == 0
    # Мягкий выход: второй поисковый запрос уже не отправляется.
    ddg_requests = [u for u in client.requests if u == web_discovery.DDG_HTML_ENDPOINT]
    assert len(ddg_requests) == 1


# --- 3. Ретро-проход: извлечение/дедупликация ссылок и строгие фильтры ------


def test_retro_extract_links_and_dedupe() -> None:
    urls = retro_discover.extract_urls_from_text(
        "см. https://t.me/packh_notes_labs и https://disk.yandex.ru/d/AbC123. "
        "Ещё https://vk.com/mai"
    )
    assert [url for url, _ctx in urls] == [
        "https://t.me/packh_notes_labs",
        "https://disk.yandex.ru/d/AbC123",
        "https://vk.com/mai",
    ]
    findings = retro_discover.collect_links(
        [
            ("material:1", "Конспекты МАИ: https://t.me/packh_notes_labs"),
            (
                "chunk:2",
                "То же https://t.me/packh_notes_labs и https://disk.yandex.ru/d/AbC123 "
                "— МАИ лабы, билеты",
            ),
        ]
    )
    assert "@packh_notes_labs" in findings
    assert "https://disk.yandex.ru/d/abc123" in findings
    assert len(findings) == 2, "дедупликация по нормализованному identifier"
    tg = findings["@packh_notes_labs"]
    assert tg["kind"] == "telegram"
    assert len(tg["sources"]) == 2
    assert "маи" in discovery.marker_hits(tg["context"])
    assert findings["https://disk.yandex.ru/d/abc123"]["kind"] == "cloud_folder"


def test_retro_accept_finding_strict_filters(monkeypatch) -> None:
    _stub_mai_notes_dns(monkeypatch)
    ok, reason = retro_discover._accept_finding(
        {
            "kind": "website",
            "url": "https://mai-notes.example/study",
            "identifier": "https://mai-notes.example/study",
            "context": "Конспекты лекций МАИ и лабораторные работы",
        }
    )
    assert ok, reason
    bad, reason = retro_discover._accept_finding(
        {
            "kind": "website",
            "url": "https://author24.ru/x",
            "identifier": "https://author24.ru/x",
            "context": "МАИ конспекты",
        }
    )
    assert not bad and "blocked_domain" in reason
    no_mai, reason = retro_discover._accept_finding(
        {
            "kind": "website",
            "url": "https://example.com/x",
            "identifier": "https://example.com/x",
            "context": "просто сайт без маркеров",
        }
    )
    assert not no_mai and "no_mai" in reason
    tg_ok, _reason = retro_discover._accept_finding(
        {
            "kind": "telegram",
            "url": "https://t.me/packh_notes_labs",
            "identifier": "@packh_notes_labs",
            "context": "Канал МАИ: конспекты и лабы",
        }
    )
    assert tg_ok
    tg_bad, _reason = retro_discover._accept_finding(
        {
            "kind": "telegram",
            "url": "https://t.me/mai_anons",
            "identifier": "@mai_anons",
            "context": "Анонки МАИ и мемы",
        }
    )
    assert not tg_bad
    gh_ok, _reason = retro_discover._accept_finding(
        {
            "kind": "github",
            "url": "https://github.com/owner/mai-labs",
            "identifier": "owner/mai-labs",
            "context": "МАИ лабораторные работы",
        }
    )
    assert gh_ok
    cloud_ok, _reason = retro_discover._accept_finding(
        {
            "kind": "cloud_folder",
            "url": "https://disk.yandex.ru/d/PackhFake",
            "identifier": "https://disk.yandex.ru/d/packhfake",
            "context": "МАИ конспекты и билеты в папке",
        }
    )
    assert cloud_ok


# --- 4. Роутинг адаптера Я.Диска в планировщике -----------------------------


def test_crawler_routes_yandex_disk_adapter(monkeypatch) -> None:
    from scraper import crawler
    from scraper.adapters import yandex_disk

    called: dict[str, object] = {}

    def fake_run(settings, source, trigger="schedule"):
        called["source"] = source
        called["trigger"] = trigger
        return "yandex-ok"

    monkeypatch.setattr(yandex_disk, "run_yandex_source", fake_run)
    result = crawler.run_source(
        SimpleNamespace(),
        {
            "id": 1,
            "name": "Я.Диск: тест",
            "base_url": "https://disk.yandex.ru/d/PackhFake",
            "source_type": "edu_archive",
            "adapter_name": "yandex_disk",
        },
        trigger="manual",
    )
    assert result == "yandex-ok"
    assert called["source"]["adapter_name"] == "yandex_disk"
    assert called["trigger"] == "manual"


# --- 5. Планировщик: интервалы 24 ч и cooldown FloodWait ---------------------


def test_scheduler_gates_tg_and_web_discovery(monkeypatch, tmp_path) -> None:
    from scraper import scheduler

    state = tmp_path / "scheduler_state.json"
    settings = SimpleNamespace(
        tg_discovery_enabled=True,
        tg_discovery_interval_hours=24,
        tg_discovery_max_queries=5,
        web_discovery_enabled=True,
        web_discovery_interval_hours=24,
        web_discovery_max_queries=5,
        scheduler_state=str(state),
    )
    calls: list[str] = []

    monkeypatch.setattr(
        tg_discovery,
        "run_tg_discovery",
        lambda _s: calls.append("tg") or {"status": "ok", "queries": 1, "proposed_count": 0},
    )
    monkeypatch.setattr(
        web_discovery,
        "run_web_discovery",
        lambda _s: calls.append("web") or {"status": "ok", "queries": 1, "proposed_count": 0},
    )
    now = datetime.now().astimezone()
    first = scheduler.maybe_run_tg_discovery(settings, now=now)
    assert first is not None and calls == ["tg"]
    assert scheduler.maybe_run_tg_discovery(settings, now=now + timedelta(hours=2)) is None
    assert scheduler.maybe_run_tg_discovery(settings, now=now + timedelta(hours=25)) is not None
    web_first = scheduler.maybe_run_web_discovery(settings, now=now)
    assert web_first is not None and "web" in calls
    persisted = scheduler.read_state(state)
    assert persisted.get("last_tg_discovery_at")
    assert persisted.get("last_web_discovery_at")
    assert persisted.get("last_tg_discovery_status") == "ok"
    assert persisted.get("last_web_discovery_status") == "ok"
    # Cooldown после FloodWait блокирует повтор до истечения.
    scheduler.write_state(
        state,
        {
            **persisted,
            "last_tg_discovery_at": None,
            "tg_discovery_cooldown_until": (now + timedelta(hours=1)).isoformat(),
        },
    )
    assert scheduler.maybe_run_tg_discovery(settings, now=now) is None
    assert scheduler.maybe_run_tg_discovery(settings, now=now + timedelta(hours=2)) is not None






