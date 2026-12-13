"""Фаза 9B: `tg-list-chats` — безопасный список групп/каналов аккаунта.

Проверяется без сети и без Telethon: диалоги — `SimpleNamespace`, как в остальных
тестах пакета `tg`. Личные переписки (User) не должны попадать ни в строки, ни в
JSON — это защита от утечки контактов в отчёт.
"""
from types import SimpleNamespace

import asyncio

import pytest

from scraper.tg.limiter import TgRateLimiter
from scraper.tg.telethon import TelegramConfigError, TelegramGateway, TelegramReadOnlyError
from scraper.tg.types import TgDialog, dialog_view, entity_kind, normalized_entity_id
from scraper.__main__ import DIALOG_TYPE_ORDER, _render_dialog_table


class Chat:
    """Фейковый `telethon.tl.types.Chat`: имя класса важно для нормализации id."""


def _channel(**kw):
    base = {
        "id": 1234567890,
        "title": "МАИ · учебные материалы",
        "username": "mai_study",
        "broadcast": True,
        "megagroup": False,
        "participants_count": 4200,
    }
    base.update(kw)
    return SimpleNamespace(
        is_user=False,
        is_group=False,
        entity=SimpleNamespace(**base),
        name=base["title"],
    )


def _megagroup(**kw):
    base = {
        "id": 987654321,
        "title": "М8О-202 · чат группы",
        "username": "",
        "broadcast": False,
        "megagroup": True,
        "participants_count": 31,
    }
    base.update(kw)
    return SimpleNamespace(
        is_user=False,
        is_group=True,
        entity=SimpleNamespace(**base),
        name=base["title"],
    )


def _chat(**kw):
    base = {
        "id": 55555,
        "title": "Старая группа И8",
        "username": "",
        "broadcast": False,
        "megagroup": False,
    }
    base.update(kw)
    # Имя класса = как у Telethon: обычная группа (`Chat`) даёт id без префикса -100.
    entity = Chat()
    for key, value in base.items():
        setattr(entity, key, value)
    return SimpleNamespace(is_user=False, is_group=True, entity=entity)


def _user(**kw):
    base = {
        "id": 777,
        "first_name": "Иван",
        "last_name": "Иванов",
        "username": "ivan_private",
        "phone": "79990000000",
        "broadcast": False,
        "megagroup": False,
    }
    base.update(kw)
    return SimpleNamespace(is_user=True, is_group=False, entity=SimpleNamespace(**base))


def test_dialog_kind_and_negative_id() -> None:
    channel = dialog_view(_channel())
    megagroup = dialog_view(_megagroup())
    chat = dialog_view(_chat())
    assert channel is not None and channel.kind == "channel"
    assert megagroup is not None and megagroup.kind == "megagroup"
    assert chat is not None and chat.kind == "group"
    # Каналы/супергруппы → -100…, обычные группы → -id, как в tg.collector.
    assert channel.chat_id == -100_000_000_0000 - 1234567890
    assert megagroup.chat_id == -100_000_000_0000 - 987654321
    assert chat.chat_id == -55555
    assert channel.handle == "@mai_study"
    assert megagroup.handle == ""


def test_private_user_dialogs_are_excluded() -> None:
    assert dialog_view(_user()) is None
    assert entity_kind(SimpleNamespace(broadcast=False, megagroup=False)) == ""


def test_render_table_contains_no_private_data() -> None:
    rows = [dialog_view(_channel()), dialog_view(_megagroup()), dialog_view(_chat())]
    rows = [row for row in rows if row is not None]
    rows.sort(key=lambda row: (DIALOG_TYPE_ORDER.get(row.kind, 9), -row.participants, row.title))
    table = _render_dialog_table(rows)
    assert "Название" in table and "@username" in table
    assert "@mai_study" in table
    assert "Иванов" not in table and "79990000000" not in table and "ivan_private" not in table
    assert table.index("channel") < table.index("megagroup")


def test_tg_dialog_handle() -> None:
    assert TgDialog(chat_id=-1, title="X", kind="channel", username="x").handle == "@x"
    assert TgDialog(chat_id=-1, title="X", kind="group").handle == ""
    assert normalized_entity_id(SimpleNamespace(id=0)) == 0


class _FakeClient:
    """Клиент, который не знает numeric id (`access_hash` вне кэша), как Telethon."""

    def __init__(self, dialogs: list) -> None:
        self._dialogs = dialogs
        self.dialog_calls = 0

    async def get_entity(self, ref: str):
        raise ValueError(f"Cannot find any entity corresponding to {ref!r}")

    async def get_dialogs(self, limit=None):  # noqa: ARG002 — сигнатура Telethon
        self.dialog_calls += 1
        return self._dialogs


def test_numeric_chat_id_resolves_through_dialogs() -> None:
    """Приватный чат по `-100…`: резолв через `get_dialogs` (read-only, без вступления)."""
    dialogs = [_channel(), _megagroup()]
    client = _FakeClient(dialogs)
    gateway = TelegramGateway(
        SimpleNamespace(), client=client, limiter=TgRateLimiter(0.0, 0.0)
    )
    target = normalized_entity_id(dialogs[1].entity)
    entity = asyncio.run(gateway.resolve_chat(str(target)))
    assert entity is dialogs[1].entity
    assert client.dialog_calls == 1

    # Нечисловая ссылка не должна превращаться в «поиск по всем диалогам».
    with pytest.raises(ValueError):
        asyncio.run(gateway.resolve_chat("@no_such_channel"))
    assert client.dialog_calls == 1


def test_invite_links_are_rejected_without_network() -> None:
    gateway = TelegramGateway(
        SimpleNamespace(), client=_FakeClient([]), limiter=TgRateLimiter(0.0, 0.0)
    )
    with pytest.raises(TelegramReadOnlyError):
        asyncio.run(gateway.resolve_chat("t.me/+AbCdEfGh"))
    with pytest.raises(TelegramConfigError):
        asyncio.run(gateway.resolve_chat("   "))
