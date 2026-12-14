"""Гейт запуска Telegram-сборщика: без ключей — wait-mode, а не падение."""
from dataclasses import replace

from scraper.settings import get_settings
from scraper.tg.collector import wait_mode

#: H-2: в контейнере реально лежит `/app/.state/tg_user.session`, поэтому тесты
#: явно указывают несуществующий файл — иначе `tg_session_ready` истинно.
MISSING_SESSION = "/tmp/does-not-exist-tg-gate.session"


def test_disabled_by_default_reports_problems():
    settings = replace(
        get_settings(),
        tg_enabled=False,
        tg_api_id=0,
        tg_api_hash="",
        tg_session_string="",
        tg_session_file=MISSING_SESSION,
        tg_admin_chat_id=0,
    )
    assert settings.tg_ready is False

    problems = settings.tg_config_problems()
    assert any("TG_COLLECTOR_ENABLED" in item for item in problems)
    assert any("TG_API_ID" in item for item in problems)
    assert any("TG_SESSION_STRING" in item for item in problems)
    assert any("TG_ADMIN_CHAT_ID" in item for item in problems)


def test_ready_only_when_all_keys_present():
    base = replace(get_settings(), tg_session_file=MISSING_SESSION)
    assert replace(base, tg_enabled=True, tg_api_id=1, tg_api_hash="h", tg_session_string="s").tg_ready
    assert not replace(base, tg_enabled=True, tg_api_id=0, tg_api_hash="h", tg_session_string="s").tg_ready
    assert not replace(base, tg_enabled=True, tg_api_id=1, tg_api_hash="", tg_session_string="s").tg_ready
    assert not replace(base, tg_enabled=True, tg_api_id=1, tg_api_hash="h", tg_session_string="").tg_ready
    assert not replace(base, tg_enabled=False, tg_api_id=1, tg_api_hash="h", tg_session_string="s").tg_ready


def test_wait_mode_returns_instead_of_hanging():
    settings = replace(get_settings(), tg_enabled=False, tg_api_id=0, tg_api_hash="", tg_session_string="")
    assert wait_mode(settings, interval=0.01, max_wait=0.02) == 0


def test_defaults_are_safe():
    settings = get_settings()
    assert settings.tg_max_file_mb == 100
    assert settings.tg_delay_min >= 2.0
    assert settings.tg_delay_max >= settings.tg_delay_min
    assert settings.tg_auto_approve_confidence == 0.80
    assert settings.tg_reject_below == 0.45
    assert settings.tg_album_wait >= 2.0
    assert settings.tg_max_album_pages <= 12
    assert settings.tg_staging_max_mb > 0


def test_proxy_falls_back_to_all_proxy(monkeypatch):
    from scraper.settings import get_settings as fresh_settings

    monkeypatch.setenv("TG_PROXY", "socks5://proxy.local:1080")
    fresh_settings.cache_clear()
    try:
        assert fresh_settings().tg_proxy == "socks5://proxy.local:1080"
    finally:
        fresh_settings.cache_clear()

    monkeypatch.delenv("TG_PROXY", raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5://fallback.local:1080")
    fresh_settings.cache_clear()
    try:
        assert fresh_settings().tg_proxy == "socks5://fallback.local:1080"
    finally:
        fresh_settings.cache_clear()
