"""FileReferenceExpiredError: ретрай с освежением сообщения и проактивный refresh (Фаза 20)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from scraper.tg import harvester
from scraper.tg.harvester import (
    FILE_REFERENCE_TTL_MINUTES,
    TgPost,
    needs_reference_refresh,
    refresh_post_views,
)
from scraper.tg.telethon import (
    TelegramGateway,
    is_file_reference_expired,
)
from scraper.tg.types import KIND_PHOTO, TgMessage


class FileReferenceExpiredError(Exception):
    """Фейковый аналог telethon.errors.rpcerrorlist.FileReferenceExpiredError."""


class FakeClient:
    """Клиент Telethon: первая загрузка падает по file_reference, затем успех."""

    def __init__(self) -> None:
        self.download_calls: list[str] = []
        self.get_messages_calls: list[object] = []
        self.always_expired = False

    async def download_media(self, raw, file=None):  # noqa: A002
        self.download_calls.append(str(getattr(raw, "ref", "")))
        if self.always_expired or getattr(raw, "expired", False):
            raise FileReferenceExpiredError("The file reference has expired")
        Path(file).write_bytes(b"fresh-photo-bytes")
        return str(file)

    async def get_messages(self, entity, ids=None):
        self.get_messages_calls.append(ids)
        wanted = ids if isinstance(ids, list) else [ids]
        return [SimpleNamespace(id=int(i), expired=False, ref=f"fresh-{int(i)}") for i in wanted]


def _gateway(client: FakeClient) -> TelegramGateway:
    settings = SimpleNamespace(tg_delay_min=0.0, tg_delay_max=0.0)
    return TelegramGateway(settings, client=client)


def _view(message_id: int = 101) -> TgMessage:
    return TgMessage(
        chat_id=-1003505936948,
        chat_title="экзамены",
        message_id=message_id,
        kind=KIND_PHOTO,
        raw=SimpleNamespace(id=message_id, expired=True, ref="old"),
    )


def test_file_reference_error_detected_by_name():
    assert is_file_reference_expired(FileReferenceExpiredError("expired"))
    assert not is_file_reference_expired(ValueError("other"))


def test_download_retries_with_refreshed_album(tmp_path):
    client = FakeClient()
    gateway = _gateway(client)
    view = _view(101)
    dest = tmp_path / "page.jpg"
    entity = SimpleNamespace(id=1)

    size = asyncio.run(
        gateway.download_photo(view, dest, entity=entity, album_ids=[101, 102])
    )

    assert size == len(b"fresh-photo-bytes")
    assert client.download_calls == ["old", "fresh-101"], "вторая попытка — со свежим сообщением"
    assert client.get_messages_calls == [[101, 102]], "альбом освежается целиком"
    assert view.raw.ref == "fresh-101"
    assert dest.read_bytes() == b"fresh-photo-bytes"


def test_download_gives_up_after_retries(tmp_path):
    client = FakeClient()
    client.always_expired = True
    gateway = _gateway(client)
    entity = SimpleNamespace(id=1)

    with pytest.raises(FileReferenceExpiredError):
        asyncio.run(
            gateway.download_photo(_view(555), tmp_path / "x.jpg", entity=entity)
        )
    assert len(client.download_calls) == 3, "1 попытка + 2 освежения"
    assert client.get_messages_calls == [555, 555]


def test_proactive_refresh_threshold_is_45_minutes():
    assert FILE_REFERENCE_TTL_MINUTES == 45
    assert needs_reference_refresh(None) is False
    assert needs_reference_refresh(1000.0, now=1000.0 + 44 * 60) is False
    assert needs_reference_refresh(1000.0, now=1000.0 + 45 * 60) is True


def test_refresh_post_views_updates_raw_messages():
    posts = [
        TgPost(message_id=11, raw_view=SimpleNamespace(raw=SimpleNamespace(id=11, ref="old"))),
        TgPost(message_id=12, raw_view=SimpleNamespace(raw=SimpleNamespace(id=12, ref="old"))),
    ]

    class FakeGateway:
        async def refresh_messages(self, entity, ids):
            return [SimpleNamespace(id=i, ref=f"fresh-{i}") for i in ids]

    updated = asyncio.run(refresh_post_views(FakeGateway(), object(), posts))
    assert updated == 2
    assert [post.raw_view.raw.ref for post in posts] == ["fresh-11", "fresh-12"]

    # Без метода refresh_messages (старые моки) — тихо 0, без исключений.
    assert asyncio.run(refresh_post_views(SimpleNamespace(), object(), posts)) == 0
    assert harvester.refresh_post_views is refresh_post_views