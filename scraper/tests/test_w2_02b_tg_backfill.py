"""Unit-тесты W2-02b: read-only Telegram-добор оригиналов (`backfill_originals.py`)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

from scraper import locks
from scraper.settings import get_settings
from scraper.tg import backfill_originals
from scraper.tg.telethon import TelegramConfigError


class FloodWaitError(Exception):
    def __init__(self, seconds: int) -> None:
        super().__init__(f"FloodWait {seconds}s")
        self.seconds = seconds


class _FakeGateway:
    def __init__(self, *, messages: dict[int, object], download_bytes: bytes = b"%PDF-1.4\nok", fail_exc: Exception | None = None):
        self._messages = messages
        self._download_bytes = download_bytes
        self._fail_exc = fail_exc
        self.downloaded_calls = 0

    async def __aenter__(self):
        if self._fail_exc is not None:
            raise self._fail_exc
        return self

    async def __aexit__(self, *_exc):
        return None

    async def resolve_chat_paced(self, chat_ref: str):
        return SimpleNamespace(ref=chat_ref)

    async def fetch_message_paced(self, entity, message_id: int):
        val = self._messages.get(message_id)
        if isinstance(val, Exception):
            raise val
        return val

    async def download_media_paced(self, raw_message, dest: Path) -> int:
        self.downloaded_calls += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self._download_bytes)
        return len(self._download_bytes)


def _cand(mid: int, doc_id: int = 1001, msg_id: int = 50, ext: str = "pdf") -> dict:
    return {
        "material_id": mid,
        "file_id": mid * 10,
        "type": "lecture",
        "title": "Тест",
        "size": 100,
        "orig_filename": f"file_{mid}.{ext}",
        "orig_ext": ext,
        "tg_chat_id": -1001234567890,
        "tg_message_id": msg_id,
        "tg_document_id": doc_id,
        "chat_ref": "-1001234567890",
        "is_false_pdf": False,
    }


def test_skip_on_document_id_mismatch(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(backfill_originals.repository, "count_processing_materials", lambda: 0)
    gw = _FakeGateway(
        messages={50: SimpleNamespace(document=SimpleNamespace(id=9999, size=100))}
    )
    post_calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        post_calls.append(str(request.url))
        return httpx.Response(200, json={"status": "upgraded"})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        report = asyncio.run(
            backfill_originals.run_tg_backfill_async(
                get_settings(),
                candidates=[_cand(101, doc_id=1001, msg_id=50)],
                apply=True,
                checkpoint_path=tmp_path / "ckpt.json",
                gateway_factory=lambda: gw,
                http_client=client,
            )
        )
    finally:
        client.close()

    assert report["counts"].get("tg_document_id_mismatch") == 1, report
    assert gw.downloaded_calls == 0
    assert post_calls == []


def test_respects_telegram_lock_busy(tmp_path: Path, monkeypatch) -> None:
    lock_file = tmp_path / "telegram.lock"
    holder = locks.FileLock(lock_file, reentrant=False)
    assert holder.acquire() is True
    try:
        def _busy_gw():
            probe = locks.telegram_lock(lock_file, timeout=0.0)
            if not probe.acquire():
                raise TelegramConfigError(f"Telegram-сессия занята другим процессом (lock {lock_file})")
            probe.release()
            return _FakeGateway(messages={})

        report = asyncio.run(
            backfill_originals.run_tg_backfill_async(
                get_settings(),
                candidates=[_cand(102)],
                apply=True,
                checkpoint_path=tmp_path / "ckpt.json",
                gateway_factory=_busy_gw,
            )
        )
        assert report["stopped_reason"] == "lock_busy", report
    finally:
        holder.release()


def test_floodwait_over_120_stops_and_saves_checkpoint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(backfill_originals.repository, "count_processing_materials", lambda: 0)
    ckpt = tmp_path / "ckpt.json"
    gw = _FakeGateway(
        messages={
            50: SimpleNamespace(document=SimpleNamespace(id=1001, size=50)),
            51: FloodWaitError(300),
        }
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "upgraded", "ext": "pdf"})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        report = asyncio.run(
            backfill_originals.run_tg_backfill_async(
                get_settings(),
                candidates=[_cand(201, doc_id=1001, msg_id=50), _cand(202, doc_id=1002, msg_id=51)],
                apply=True,
                checkpoint_path=ckpt,
                gateway_factory=lambda: gw,
                http_client=client,
            )
        )
    finally:
        client.close()

    assert report["counts"].get("upgraded") == 1, report
    assert report["stopped_reason"] == "flood_wait_300s", report
    saved = json.loads(ckpt.read_text(encoding="utf-8"))
    assert "201" in saved["processed"] and "202" not in saved["processed"]


def test_short_floodwait_sleeps_and_retries() -> None:
    slept: list[float] = []
    attempts = {"n": 0}

    async def _fake_sleep(sec: float) -> None:
        slept.append(sec)

    async def _flaky():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise FloodWaitError(10)
        return "ok"

    res = asyncio.run(
        backfill_originals._call_with_flood_limit(_flaky, max_wait=120, sleep_fn=_fake_sleep)
    )
    assert res == "ok" and slept == [15]


def test_successful_upgrade_posts_to_internal_endpoint_and_no_ml(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(backfill_originals.repository, "count_processing_materials", lambda: 0)
    gw = _FakeGateway(
        messages={50: SimpleNamespace(document=SimpleNamespace(id=1001, size=20))},
        download_bytes=b"%PDF-1.4\ntest-body",
    )
    seen_req: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_req.append((str(request.url), request.headers.get("X-Ingest-Token", "")))
        return httpx.Response(200, json={"status": "upgraded", "ext": "pdf", "preview_pages": 1})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        report = asyncio.run(
            backfill_originals.run_tg_backfill_async(
                get_settings(),
                candidates=[_cand(301, doc_id=1001, msg_id=50)],
                apply=True,
                checkpoint_path=tmp_path / "ckpt.json",
                gateway_factory=lambda: gw,
                http_client=client,
            )
        )
    finally:
        client.close()

    assert report["counts"].get("upgraded") == 1, report
    assert report["upgraded_by_ext"].get("pdf") == 1
    assert len(seen_req) == 1
    assert seen_req[0][0].endswith("/internal/materials/301/upgrade-original"), seen_req[0][0]
    assert seen_req[0][1] == get_settings().ingest_token

    for forbidden in ("fitz", "pymupdf", "torch"):
        assert forbidden not in sys.modules, f"{forbidden} не должен импортироваться в scraper"
