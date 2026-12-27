"""Пакет H (часть 1): глобальный поиск источников — TG + Web discovery."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from scraper import discovery, locks, tg_discovery, web_discovery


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
        self.username, self.title, self._about = username, title, about
        self.broadcast, self.megagroup, self.bot = broadcast, megagroup, bot
        self.participants_count = subscribers
        self._messages = list(messages or [])


class FakeTelegramClient:
    """Мини-клиент Telethon: `contacts.SearchRequest`, `GetFullChannel`, `get_messages`."""

    def __init__(self, results: dict[str, list[_FakeEntity]], *, flood_after: int | None = None):
        self.results, self.flood_after = results, flood_after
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
            return SimpleNamespace(full_chat=SimpleNamespace(about=str(getattr(channel, "_about", "") or "")))
        return SimpleNamespace()


def _tg_settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        tg_session_file=str(tmp_path / "tg_user.session"),
        tg_delay_min=0.0, tg_delay_max=0.0, tg_auth_problems=lambda: [],
    )


def _gateway(settings, client):
    from scraper.tg.limiter import TgRateLimiter
    from scraper.tg.telethon import TelegramGateway

    return TelegramGateway(settings, client=client, limiter=TgRateLimiter(0.0, 0.0))


def _web_settings(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        user_agent="MaiSvalkaTest/1.0", http_timeout=15.0, verify_ssl=True,
        allow_local_domains=False, web_discovery_max_queries=5,
        web_discovery_gitlab_enabled=False, tg_github_token="",
    )


# --- 1. TG discovery: фильтр мусора, FloodWait, telegram.lock ----------------


def test_tg_blacklist_and_strict_filter() -> None:
    assert tg_discovery.blacklist_hit("Анонки МАИ") == "анонк"
    assert tg_discovery.blacklist_hit("Курсовые на заказ — МАИ")
    assert tg_discovery.blacklist_hit("Подслушано МАИ")
    assert tg_discovery.blacklist_hit("Барахолка МАИ")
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
        _FakeEntity("packh_kursovye", "Курсовые на заказ МАИ", "курсовые на заказ, дипломы на заказ"),
        real_candidate,
        _FakeEntity("packh_mai_bot", "МАИ бот", "МАИ лабы", bot=True),
        _FakeEntity("mai_helper_bot", "МАИ помощник", "МАИ лабы", bot=False),
        _FakeEntity("", None, "личный аккаунт МАИ", broadcast=False),
        _FakeEntity("packh_known_labs", "МАИ лабы 2", "МАИ лабораторные", megagroup=True),
        _FakeEntity("packh_blocked_labs", "МАИ лабы 3", "МАИ лабораторные"),
    ]
    client = FakeTelegramClient({"МАИ конспекты": entities})
    settings = _tg_settings(tmp_path)
    monkeypatch.setattr(tg_discovery, "_skip_sets", lambda: ({"@packh_known_labs"}, {"@packh_blocked_labs"}))
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(float(delay))

    report = tg_discovery.run_tg_discovery(
        settings, dry_run=True, queries=["МАИ конспекты"], max_queries=1,
        gateway=_gateway(settings, client), sleep=fake_sleep, previews_limit=10,
    )
    assert report["status"] == "ok" and report["queries"] == 1
    proposed_ids = [item["identifier"] for item in report["proposed"]]
    assert proposed_ids == ["@packh_notes_labs"]
    for denied in ("@packh_mai_anons", "@packh_kursovye", "@mai_helper_bot", "@packh_mai_bot", "@packh_known_labs", "@packh_blocked_labs"):
        assert denied not in proposed_ids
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
        {"МАИ конспекты": [entity], "МАИ лабы": [entity], "МАИ билеты": [entity]}, flood_after=1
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
    merged = {"content-type": "text/html; charset=utf-8", **(headers or {})}
    if json_body is not None:
        return httpx.Response(status, json=json_body, request=httpx.Request("GET", url))
    return httpx.Response(status, text=text, headers=merged, request=httpx.Request("GET", url))


class FakeHttpClient:
    """HTTP-фейк для веб-поиска/проверок (`get` по URL + params)."""

    def __init__(self, routes: dict[str, httpx.Response], ddg: dict[str, str] | None = None):
        self.routes, self.ddg, self.requests = dict(routes), dict(ddg or {}), []

    def get(self, url, params=None, headers=None, timeout=None, **kwargs):
        from scraper.tg.cloud import yandex as yandex_cloud

        key, params = str(url), params or {}
        self.requests.append(key)
        if key == web_discovery.DDG_HTML_ENDPOINT:
            query = str(params.get("q") or "")
            return _resp(key, text=self.ddg[query]) if query in self.ddg else _resp(key, status=429, text="anomaly")
        if key == web_discovery.GITLAB_PROJECTS_API:
            return _resp(key, json_body=[])
        if key == yandex_cloud.API_RESOURCES:
            return self.routes.get(f"yandex:resources:{params.get('path') or ''}") or _resp(key, status=404, text="")
        if key == yandex_cloud.API_DOWNLOAD:
            return self.routes.get("yandex:download") or _resp(key, status=404, text="")
        return self.routes.get(key) or _resp(key, status=404, text="not found")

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
            self.status, self.text = status, text

        def get(self, *args, **kwargs):
            return _resp(str(args[0] if args else "x"), status=self.status, text=self.text)

    results, status = web_discovery.search_duckduckgo(_Client(429, ""), "конспекты МАИ")
    assert results == [] and status == "rate_limited"
    results, status = web_discovery.search_duckduckgo(
        _Client(200, "<html>Unfortunately, bots use DuckDuckGo too. anomaly</html>"), "конспекты МАИ"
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
        lambda host, port=None: ("93.184.215.14",) if str(host).lower() == "mai-notes.example" else orig_resolve(host, port),
    )


def test_run_web_discovery_routes_types(monkeypatch, tmp_path) -> None:
    _stub_mai_notes_dns(monkeypatch)
    site_url = "https://mai-notes.example/study"
    cloud_url = "https://disk.yandex.ru/d/PackhFake"
    ddg_html = (
        f'<a class="result__a" href="//duckduckgo.com/l/?uddg={site_url.replace(":", "%3A").replace("/", "%2F")}">Конспекты МАИ</a>'
        '<a class="result__a" href="https://t.me/packh_notes_labs">Канал МАИ</a>'
        f'<a class="result__a" href="{cloud_url}">Папка МАИ</a>'
        '<a class="result__a" href="https://author24.ru/ready/mai">Курсовая</a>'
    )
    tg_html = (
        '<html><head><meta property="og:title" content="МАИ — конспекты">'
        '<meta property="og:description" content="Конспекты лекций, лабы, билеты МАИ"></head><body>'
        '<div class="tgme_channel_info"><div class="tgme_channel_info_header_title">МАИ — конспекты</div>'
        '<div class="tgme_channel_info_description">Конспекты лекций, лабы, билеты МАИ</div></div>'
        '<div class="tgme_widget_message">Лекция 1. Конспект по матану МАИ М8О'
        '<div class="tgme_widget_message_document_title">Лекция_1.pdf</div></div>'
        '<div class="tgme_widget_message"><div class="tgme_widget_message_document_title">Лабы_2.pdf</div> МАИ лабораторные</div>'
        '</body></html>'
    )
    routes = {
        site_url: _resp(site_url, text="<html><head><title>Конспекты МАИ — лабораторные</title></head><body>МАИ: конспекты лекций и лабораторные работы М8О</body></html>"),
        "https://t.me/s/packh_notes_labs": _resp("https://t.me/s/packh_notes_labs", text=tg_html),
        cloud_url: _resp(cloud_url, text="<html><head><title>МАИ конспекты — Яндекс.Диск</title></head><body>Публичная папка</body></html>"),
        "yandex:resources:": _resp(
            "https://cloud-api.yandex.net/v1/disk/public/resources",
            json_body={
                "name": "МАИ конспекты", "type": "dir",
                "_embedded": {"items": [{"type": "file", "name": "Лекция 1.pdf", "path": "disk:/МАИ конспекты/Лекция 1.pdf", "size": 1024, "md5": "abc", "mime_type": "application/pdf"}]},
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
        _web_settings(tmp_path), dry_run=True, queries=["конспекты МАИ"], max_queries=1,
        gitlab=False, client=client, sleep=lambda _delay: None, pause_range=(0.0, 0.0), max_verify=10,
    )
    assert report["status"] == "ok" and report["queries"] == 1
    kinds = {(kind, identifier) for kind, identifier, _kw in calls}
    assert ("telegram", "@packh_notes_labs") in kinds
    assert ("website", "https://mai-notes.example/study") in kinds
    assert any(kind == "cloud_folder" for kind, _identifier, _kw in calls)
    assert all("author24" not in str(identifier) for _k, identifier, _kw in calls)
    tg_kwargs = next(kw for kind, _i, kw in calls if kind == "telegram")
    assert tg_kwargs["preview_meta"].get("files", 0) >= 1 and tg_kwargs["preview_meta"].get("description")
    cloud_kwargs = next(kw for kind, _i, kw in calls if kind == "cloud_folder")
    assert cloud_kwargs["preview_meta"].get("files", 0) >= 1


def test_run_web_discovery_stops_on_rate_limit(monkeypatch, tmp_path) -> None:
    client = FakeHttpClient({}, ddg={})
    report = web_discovery.run_web_discovery(
        _web_settings(tmp_path), dry_run=True, queries=["конспекты МАИ", "лабораторные работы МАИ"],
        max_queries=2, gitlab=False, client=client, sleep=lambda _delay: None, pause_range=(0.0, 0.0),
    )
    assert report["status"] == "rate_limited"
    assert report["reason"] == "duckduckgo_rate_limited"
    assert report["proposed_count"] == 0
    assert len([u for u in client.requests if u == web_discovery.DDG_HTML_ENDPOINT]) == 1
