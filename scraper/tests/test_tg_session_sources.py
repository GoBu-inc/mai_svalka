"""Фаза 12: выбор источника сессии Telegram (`file` ↔ `TG_SESSION_STRING`).

Баг: `_make_session()` брала `TG_SESSION_STRING` из `.env` безусловно, поэтому
устаревшая строка ломала `sync-tg-mai` (`TelegramAuthError`), хотя `tg-login`
сохранял рабочий файл `/app/.state/tg_user.session`.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from scraper.settings import get_settings
from scraper.tg import telethon as tg


class _Client:
    """Минимальный клиент Telethon для проверки перебора источников."""

    def __init__(self, *, authorized: bool = True, error: Exception | None = None) -> None:
        self.authorized = authorized
        self.error = error
        self.connected = False
        self.disconnects = 0

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False
        self.disconnects += 1

    async def is_user_authorized(self) -> bool:
        if self.error is not None:
            raise self.error
        return self.authorized


class SimpleSettings:
    """Минимальный settings для внедрённого клиента (лимитер без пауз)."""

    tg_delay_min = 0.0
    tg_delay_max = 0.0


def _settings(tmp_path: Any, **kwargs: Any):
    base = replace(
        get_settings(),
        tg_session_file=str(tmp_path / "tg_user.session"),
        tg_session_string="",
        tg_session_prefer="file",
    )
    return replace(base, **kwargs)


def _make_file(tmp_path: Any) -> None:
    (tmp_path / "tg_user.session").write_bytes(b"")


def test_session_sources_defaults_to_file_first(tmp_path: Any) -> None:
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="session-value")
    assert tg.session_sources(settings) == ["file", "string"]
    assert tg.session_sources(replace(settings, tg_session_prefer="string")) == [
        "string",
        "file",
    ]


def test_session_sources_only_available(tmp_path: Any) -> None:
    with_string = _settings(tmp_path, tg_session_string="session-value")
    assert tg.session_sources(with_string) == ["string"]
    assert tg.session_sources(_settings(tmp_path)) == []
    _make_file(tmp_path)
    assert tg.session_sources(_settings(tmp_path)) == ["file"]


def test_make_session_picks_requested_source(tmp_path: Any) -> None:
    from telethon.sessions import StringSession, SQLiteSession

    _make_file(tmp_path)
    valid = StringSession.save(StringSession())
    settings = _settings(tmp_path, tg_session_string=valid)
    assert isinstance(tg._make_session(settings, "file"), SQLiteSession)
    assert isinstance(tg._make_session(settings, "string"), StringSession)


def test_make_session_rejects_broken_string(tmp_path: Any) -> None:
    settings = _settings(tmp_path, tg_session_string="not-a-session")
    with pytest.raises(tg.TelegramConfigError) as exc:
        tg._make_session(settings, "string")
    assert "TG_SESSION_STRING" in str(exc.value)


def test_make_session_without_sources_reports_login_command(tmp_path: Any) -> None:
    with pytest.raises(tg.TelegramConfigError) as exc:
        tg._make_session(_settings(tmp_path))
    assert "tg-login" in str(exc.value)


def test_gateway_falls_back_to_string_when_file_is_stale(tmp_path: Any, monkeypatch) -> None:
    """Файл не авторизован → берём `TG_SESSION_STRING` (и наоборот)."""
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="fresh")
    clients = {"file": _Client(authorized=False), "string": _Client(authorized=True)}
    monkeypatch.setattr(tg, "build_client", lambda _s, source=None: clients[source])

    async def run() -> Any:
        async with tg.TelegramGateway(settings) as gateway:
            return gateway.session_source, gateway.client

    source, client = asyncio.run(run())
    assert source == "string"
    assert client is clients["string"]
    assert clients["file"].disconnects == 1
    marker = (tmp_path / "tg_session_source.txt").read_text(encoding="utf-8")
    assert marker.startswith("string ")


def test_gateway_uses_file_without_touching_stale_string(tmp_path: Any, monkeypatch) -> None:
    """Строка в `.env` устарела, но файл рабочий — строка даже не подключается."""
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="stale")
    clients = {"file": _Client(authorized=True), "string": _Client(authorized=False)}
    monkeypatch.setattr(tg, "build_client", lambda _s, source=None: clients[source])

    async def run() -> Any:
        async with tg.TelegramGateway(settings) as gateway:
            return gateway.session_source, gateway.client

    source, client = asyncio.run(run())
    assert source == "file"
    assert client is clients["file"]
    assert clients["string"].disconnects == 0


def test_gateway_treats_unregistered_key_as_unusable(tmp_path: Any, monkeypatch) -> None:
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="revoked")
    clients = {
        "file": _Client(error=RuntimeError("AuthKeyUnregistered")),
        "string": _Client(authorized=True),
    }
    monkeypatch.setattr(tg, "build_client", lambda _s, source=None: clients[source])

    async def run() -> Any:
        async with tg.TelegramGateway(settings) as gateway:
            return gateway.session_source

    assert asyncio.run(run()) == "string"


def test_gateway_raises_when_no_source_authorized(tmp_path: Any, monkeypatch) -> None:
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="stale")
    clients = {"file": _Client(authorized=False), "string": _Client(authorized=False)}
    monkeypatch.setattr(tg, "build_client", lambda _s, source=None: clients[source])

    async def run() -> None:
        async with tg.TelegramGateway(settings):
            return None

    with pytest.raises(tg.TelegramAuthError) as exc:
        asyncio.run(run())
    message = str(exc.value)
    assert "file:not_authorized" in message and "string:not_authorized" in message
    assert "tg-login" in message


def test_injected_client_keeps_old_behaviour() -> None:
    """Тесты/диагностика передают клиент напрямую — перебор источников не нужен."""
    client = _Client(authorized=True)
    gateway = tg.TelegramGateway(SimpleSettings(), client=client)  # type: ignore[arg-type]

    async def run() -> str | None:
        async with gateway:
            return gateway.session_source

    assert asyncio.run(run()) is None
    assert client.disconnects == 1  # `__aexit__` штатно отключил клиента


def test_gateway_falls_back_from_broken_string(tmp_path: Any, monkeypatch) -> None:
    """Повреждённая строка в `.env` (ValueError) не мешает собрать по файлу."""
    _make_file(tmp_path)
    settings = _settings(tmp_path, tg_session_string="broken")
    file_client = _Client(authorized=True)

    def fake_build(_settings, source=None):
        if source == "string":
            return tg._make_session(_settings, "string")  # ValueError/ConfigError
        return file_client

    monkeypatch.setattr(tg, "build_client", fake_build)

    async def run() -> Any:
        async with tg.TelegramGateway(settings) as gateway:
            return gateway.session_source

    assert asyncio.run(run()) == "file"
