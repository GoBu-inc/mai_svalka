"""Фото-конспект Telegram: склейка страниц в один PDF и маркировка (без сети/БД)."""
import asyncio
import io
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from scraper.settings import get_settings
from scraper.tg import harvester as harvester_mod
from scraper.tg.harvester import TgPost, _process_photo_unit, _publish_file
from scraper.tg.merge import page_count, photos_to_pdf
from scraper.tg.types import KIND_PHOTO


def _jpeg(color=(200, 30, 30), size=(800, 1000)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


class FakeGateway:
    async def download_photo(self, message, dest, **_kwargs) -> int:
        data = _jpeg()
        Path(dest).write_bytes(data)
        return len(data)

    async def download_document(self, message, dest, **_kwargs) -> int:
        return await self.download_photo(message, dest, **_kwargs)


class FakeRepo:
    def __init__(self) -> None:
        self.queue: list[dict] = []
        self.ingested: list[tuple[int, int | None, str]] = []

    def find_existing_file(self, sha256, md5):
        return None

    def find_queue_by_sha(self, sha256):
        return None

    def insert_queue_item(self, payload):
        self.queue.append(payload)
        return len(self.queue)

    def mark_item_ingested(self, item_id, material_id, note):
        self.ingested.append((item_id, material_id, note))


def _settings(tmp_path):
    return replace(
        get_settings(),
        tg_staging_dir=str(tmp_path),
        image_hash_path=str(tmp_path / "hashes.json"),
        image_min_bytes=1024,
        tg_photo_min_side=200,
        tg_max_photo_pages=40,
        tg_delay_min=0.0,
        tg_delay_max=0.0,
    )


def _post(message_id: int, *, text: str = "") -> TgPost:
    return TgPost(
        message_id=message_id,
        kind=KIND_PHOTO,
        text=text,
        sender_id=1,
        date=datetime(2026, 12, 13, 10, 0),
        raw_view=SimpleNamespace(),
    )


def _ctx():
    return SimpleNamespace(
        group_index=None,
        subject_index=None,
        teacher_index=None,
        subject_institute_map={},
        institute_map={},
        subject_map={},
    )


def _patch(monkeypatch, repo: FakeRepo):
    for name in ("find_existing_file", "find_queue_by_sha", "insert_queue_item", "mark_item_ingested"):
        monkeypatch.setattr(harvester_mod.repository, name, getattr(repo, name))
    monkeypatch.setattr(harvester_mod, "wait_for_worker_slot", lambda *a, **k: 0)
    captured: dict = {}

    def fake_ingest(settings, **kwargs):
        captured.update(kwargs)
        return {"material_id": 4242}

    monkeypatch.setattr(harvester_mod, "ingest_file", fake_ingest)
    return captured


def test_photo_series_becomes_one_multipage_pdf(monkeypatch, tmp_path):
    repo = FakeRepo()
    captured = _patch(monkeypatch, repo)
    settings = _settings(tmp_path)
    posts = [_post(11), _post(12)]

    outcome = asyncio.run(
        _process_photo_unit(
            _ctx(),
            settings,
            FakeGateway(),
            handle="mai_konspekty_pmi",
            chat_id=-1003012967605,
            posts=posts,
            context_text="Конспект по электротехнике",
            source_id=1,
            stats=harvester_mod.SyncStats(),
            phash=None,
        )
    )

    assert outcome == "ingested"
    assert len(repo.queue) == 1
    item = repo.queue[0]
    assert "[Фото, 2 стр.]" in item["title"]
    assert item["mime_type"] == "application/pdf"
    assert item["payload_json"]["material_kind"] == "photo"
    assert item["payload_json"]["page_count"] == 2
    assert "photo-material" in captured["tags"]
    assert captured["is_anonymous_source"] is True
    pdf = captured["fileobj"].getvalue()
    assert pdf.startswith(b"%PDF")
    assert page_count(pdf) == 2


def test_scan_pdf_is_published_with_scan_marker(monkeypatch, tmp_path):
    repo = FakeRepo()
    captured = _patch(monkeypatch, repo)
    settings = _settings(tmp_path)
    pdf = photos_to_pdf([_jpeg(), _jpeg(color=(10, 200, 10)), _jpeg(color=(10, 10, 200))])

    outcome = _publish_file(
        _ctx(),
        settings,
        handle="exam_chat",
        chat_id=-1003505936948,
        post=_post(21, text="Билеты по физике"),
        context_text="Экзаменационные билеты",
        data=pdf,
        filename="scan.pdf",
        mime="application/pdf",
        source_id=1,
        stats=harvester_mod.SyncStats(),
        photo_kind="scan",
        page_count=3,
    )

    assert outcome == "ingested"
    item = repo.queue[0]
    assert "[Скан, 3 стр.]" in item["title"]
    assert "scan-material" in captured["tags"]
    assert item["payload_json"]["material_kind"] == "scan"


def test_empty_series_is_skipped(monkeypatch, tmp_path):
    repo = FakeRepo()
    _patch(monkeypatch, repo)
    settings = _settings(tmp_path)

    outcome = asyncio.run(
        _process_photo_unit(
            _ctx(),
            settings,
            FakeGateway(),
            handle="chat",
            chat_id=-1,
            posts=[],
            context_text="",
            source_id=1,
            stats=harvester_mod.SyncStats(),
            phash=None,
        )
    )
    assert outcome == "skipped"
    assert repo.queue == []
