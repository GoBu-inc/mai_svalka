"""Пакет H (часть 2): глобальный поиск источников — Retro + Scheduler integration."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from scraper import discovery, retro_discover, tg_discovery, web_discovery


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
