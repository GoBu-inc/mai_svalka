"""Дедупликация Telegram: (chat_id, message_id) и sha256 между чатами (без сети/БД)."""
import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from scraper.ai.classifier import SubjectMatcher
from scraper.settings import get_settings
from scraper.tg import pipeline as pipeline_mod
from scraper.tg.pipeline import TgPipeline
from scraper.tg.types import KIND_DOCUMENT, TgDocument, TgMessage

PDF_A = b"%PDF-1.4 same-conspect-bytes"


class FakeDownloader:
    """Пишет фиксированные байты вместо обращения к Telegram."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    async def download_document(self, message, dest, **_kwargs) -> int:
        Path(dest).write_bytes(self.payload)
        return len(self.payload)

    async def download_photo(self, message, dest, **_kwargs) -> int:
        return await self.download_document(message, dest, **_kwargs)


class FakeRepo:
    def __init__(self) -> None:
        self.seen: set[tuple[int, int]] = set()
        self.queue: dict[str, dict] = {}
        self.messages: list[dict] = []
        self.ingested: list[tuple[int, int | None, str]] = []
        self._next_id = 1

    def tg_message_seen(self, chat_id: int, message_id: int) -> bool:
        return (int(chat_id), int(message_id)) in self.seen

    def record_tg_message(self, payload: dict) -> int | None:
        key = (int(payload["chat_id"]), int(payload["message_id"]))
        if key in self.seen:
            return None
        self.seen.add(key)
        self.messages.append(payload)
        return len(self.messages)

    def find_existing_file(self, sha256: str, md5: str) -> int | None:
        return None

    def find_queue_by_sha(self, sha256: str) -> dict | None:
        return dict(self.queue[sha256]) if sha256 in self.queue else None

    def insert_queue_item(self, payload: dict) -> int | None:
        sha = payload.get("file_sha256")
        if sha in self.queue:
            return None
        item_id = self._next_id
        self._next_id += 1
        self.queue[sha] = {"id": item_id, **payload}
        return item_id

    def mark_item_ingested(self, item_id: int, material_id: int | None, note: str) -> None:
        self.ingested.append((item_id, material_id, note))


@pytest.fixture
def repo(monkeypatch) -> FakeRepo:
    fake = FakeRepo()
    for name in (
        "tg_message_seen",
        "record_tg_message",
        "find_existing_file",
        "find_queue_by_sha",
        "insert_queue_item",
        "mark_item_ingested",
    ):
        monkeypatch.setattr(pipeline_mod.repository, name, getattr(fake, name))
    return fake


def _message(chat_id: int, message_id: int) -> TgMessage:
    return TgMessage(
        chat_id=chat_id,
        chat_title="МАИ",
        message_id=message_id,
        kind=KIND_DOCUMENT,
        document=TgDocument(name="konspekt.pdf", size=len(PDF_A), mime="application/pdf"),
        text="Конспект по матану",
    )


def _pipeline(
    tmp_path: Path, *, confidence: float = 0.9, subject_id: int | None = None
) -> TgPipeline:
    settings = replace(
        get_settings(),
        tg_staging_dir=str(tmp_path),
        tg_cloud_enabled=False,
        tg_max_file_mb=30,
        tg_auto_approve_confidence=0.8,
        tg_reject_below=0.45,
    )
    pipe = TgPipeline(
        settings,
        {"id": 1, "name": "МАИ чат", "chat_ref": "@mai", "default_subject_id": None},
        downloader=FakeDownloader(PDF_A),
        matcher=SubjectMatcher([]),
        subject_map={},
        institute_map={},
        subject_institute_map={},
        staging_base=tmp_path,
    )

    async def fake_classify(head, candidate):
        return {
            "is_educational": True,
            "confidence": confidence,
            "db_type": "other",
            "canonical_subject": "Математический анализ",
            "clean_title": "Конспект",
            "subject_id": subject_id,
            "institute_id": None,
            "material_type": "конспект",
        }

    async def fake_ingest(item_id, candidate, classification, relative):
        await asyncio.to_thread(pipeline_mod.repository.mark_item_ingested, item_id, 777, "test ingest")
        return 777

    pipe._classify = fake_classify  # type: ignore[assignment]
    pipe._ingest = fake_ingest  # type: ignore[assignment]
    return pipe


def test_same_message_is_processed_once(repo, tmp_path):
    pipe = _pipeline(tmp_path)

    first = asyncio.run(pipe.handle(_message(-1001, 10)))
    second = asyncio.run(pipe.handle(_message(-1001, 10)))

    assert first.status in ("queued", "ingested")
    assert second.status == "duplicate"
    assert len(repo.queue) == 1
    assert len(repo.messages) == 1, "сообщение должно попасть в журнал ровно один раз"


def test_same_file_in_three_chats_is_queued_once(repo, tmp_path):
    pipe = _pipeline(tmp_path)

    results = [
        asyncio.run(pipe.handle(_message(-1001, 11))),
        asyncio.run(pipe.handle(_message(-1002, 22))),
        asyncio.run(pipe.handle(_message(-1003, 33))),
    ]

    assert results[0].status in ("queued", "ingested")
    assert results[1].status == "duplicate"
    assert results[2].status == "duplicate"
    assert len(repo.queue) == 1, "один файл — одна строка очереди (дедуп по sha256)"


def test_low_confidence_is_rejected_without_admin_card(repo, tmp_path):
    pipe = _pipeline(tmp_path, confidence=0.2)

    result = asyncio.run(pipe.handle(_message(-1001, 44)))

    assert result.status == "rejected"
    item = next(iter(repo.queue.values()))
    assert item["moderation_status"] == "rejected"


def test_confident_and_subject_known_goes_straight_to_library(repo, tmp_path):
    pipe = _pipeline(tmp_path, confidence=0.95, subject_id=5)

    result = asyncio.run(pipe.handle(_message(-1001, 55)))

    assert result.status == "ingested"
    assert result.material_id == 777
    item = next(iter(repo.queue.values()))
    assert item["moderation_status"] == "approved"
    assert item["payload_json"]["staging_path"]
    assert item["ai_classification"]["subject_id"] == 5
    assert repo.ingested and repo.ingested[0][1] == 777


def test_pending_item_keeps_file_in_staging(repo, tmp_path):
    pipe = _pipeline(tmp_path, confidence=0.6)

    result = asyncio.run(pipe.handle(_message(-1001, 66)))

    assert result.status == "queued"
    item = next(iter(repo.queue.values()))
    relative = item["payload_json"]["staging_path"]
    assert (tmp_path / relative).is_file(), "файл нужен боту для карточки"


def test_video_message_is_skipped_before_download(repo, tmp_path):
    pipe = _pipeline(tmp_path)
    message = TgMessage(
        chat_id=-1001,
        chat_title="МАИ",
        message_id=77,
        kind="other",
        skip_reason="media skipped: video",
        text="лекция",
    )

    result = asyncio.run(pipe.handle(message))

    assert result.status == "skipped"
    assert "video" in result.reason
    assert repo.queue == {}
