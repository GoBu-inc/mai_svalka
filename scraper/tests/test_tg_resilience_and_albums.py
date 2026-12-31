"""Тесты Milestone 4A (§4.2): Telethon RW-Lock, watchdog, tg_media_retries, альбомы и GDrive."""
from __future__ import annotations

import asyncio
import sys
import types
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from scraper.extract.page_grouping import group_photo_series
from scraper.settings import get_settings
from scraper.tg import harvester, harvester_albums, harvester_retries, harvester_sync, telethon as telethon_mod, telethon_io
from scraper.tg.cloud import detect as cloud_detect, gdrive
from scraper.tg.harvester import TgPost
from scraper.tg.types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, TgDocument, TgMessage


def _settings(tmp_path: Path, **kwargs):
    base = replace(
        get_settings(),
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="s",
        tg_session_file=str(tmp_path / "none.session"),
        tg_chats_file=str(tmp_path / "tg_chats.txt"),
        tg_staging_dir=str(tmp_path / "staging"),
        image_hash_path=str(tmp_path / "hashes.json"),
        tg_delay_min=0.0,
        tg_delay_max=0.0,
        tg_lock_wait_seconds=1,
        scheduler_state=str(tmp_path / "scheduler_state.json"),
    )
    return replace(base, **kwargs)


def test_build_client_sets_receive_updates_false(monkeypatch, tmp_path: Path) -> None:
    from telethon.sessions import StringSession

    valid_str = StringSession.save(StringSession())
    captured: dict = {}

    class _FakeTelegramClient:
        def __init__(self, session, api_id, api_hash, **kwargs):
            captured["api_id"] = api_id
            captured["api_hash"] = api_hash
            captured["kwargs"] = kwargs

    fake_telethon = types.ModuleType("telethon")
    fake_telethon.TelegramClient = _FakeTelegramClient
    monkeypatch.setitem(sys.modules, "telethon", fake_telethon)

    settings = _settings(tmp_path, tg_session_string=valid_str)
    telethon_mod.build_client(settings, source="string")
    assert captured["kwargs"].get("receive_updates") is False


def test_async_rw_lock_reconnect_waits_for_active_readers() -> None:
    events: list[str] = []
    client_calls: list[str] = []

    class _FakeClient:
        async def disconnect(self):
            client_calls.append("disconnect")
            events.append("disconnect")

        async def connect(self):
            client_calls.append("connect")
            events.append("connect")

        async def is_user_authorized(self):
            return True

    gw = telethon_mod.TelegramGateway(
        SimpleNamespace(tg_delay_min=0.0, tg_delay_max=0.0, tg_lock_wait_seconds=1),
        client=_FakeClient(),
    )
    assert isinstance(gw._media_sem, asyncio.Semaphore)
    assert isinstance(gw._rw_lock, telethon_io._AsyncRWLock)

    async def _run() -> None:
        reader_entered = asyncio.Event()

        async def _active_reader() -> None:
            async with gw._rw_lock.read_lock():
                events.append("reader_start")
                reader_entered.set()
                await asyncio.sleep(0.08)
                events.append("reader_end")

        reader_task = asyncio.create_task(_active_reader())
        await reader_entered.wait()
        reconnect_task = asyncio.create_task(gw._reconnect())
        await asyncio.gather(reader_task, reconnect_task)

    asyncio.run(_run())
    assert events.index("reader_end") < events.index("disconnect")
    assert client_calls == ["disconnect", "connect"]


def test_zero_byte_watchdog_and_timeout_thresholds(tmp_path: Path) -> None:
    assert telethon_io.DOWNLOAD_FILE_TIMEOUT == 45.0
    assert telethon_io.DOWNLOAD_LARGE_FILE_TIMEOUT == 120.0
    assert telethon_io.ZERO_BYTE_WATCHDOG_SECONDS == 20.0

    small_msg = SimpleNamespace(document_size=1024 * 1024)
    large_msg = SimpleNamespace(document_size=35 * 1024 * 1024)
    assert telethon_io.compute_download_timeout(small_msg) == 45.0
    assert telethon_io.compute_download_timeout(large_msg) == 120.0

    class _StalledClient:
        async def download_media(self, _raw, file: str, progress_callback=None):
            Path(file).write_bytes(b"")
            await asyncio.sleep(5.0)
            return file

    dest = tmp_path / "stalled.pdf"
    with pytest.raises(asyncio.TimeoutError) as exc:
        asyncio.run(
            telethon_io.download_media_with_watchdog(
                _StalledClient(),
                object(),
                dest,
                total_timeout=2.0,
                zero_byte_timeout=0.12,
            )
        )
    assert "zero-byte watchdog" in str(exc.value)
    assert not dest.exists()

    class _ProgressClient:
        async def download_media(self, _raw, file: str, progress_callback=None):
            for idx in range(1, 5):
                await asyncio.sleep(0.05)
                if progress_callback:
                    progress_callback(idx * 100, 400)
            Path(file).write_bytes(b"x" * 400)
            return file

    ok_dest = tmp_path / "ok.pdf"
    res = asyncio.run(
        telethon_io.download_media_with_watchdog(
            _ProgressClient(),
            object(),
            ok_dest,
            total_timeout=2.0,
            zero_byte_timeout=0.12,
        )
    )
    assert res == str(ok_dest) and ok_dest.stat().st_size == 400


def test_sync_opens_gateway_once_and_enqueues_media_retries_on_timeout(
    monkeypatch, tmp_path: Path
) -> None:
    chats = tmp_path / "tg_chats.txt"
    chats.write_text("@chan_a\n@chan_b\n", encoding="utf-8")
    cfg = tmp_path / "tg_channels.yaml"
    cfg.write_text("approved: []\n", encoding="utf-8")
    ckpt = tmp_path / "tg_sync_checkpoint.json"

    gw_opens = {"count": 0}
    enqueued: list[tuple] = []

    class _MultiChanGateway:
        def __init__(self, _s):
            pass

        async def __aenter__(self):
            gw_opens["count"] += 1
            return self

        async def __aexit__(self, *_a):
            return False

        async def resolve_chat(self, ref: str):
            cid = -100100 if "chan_a" in ref else -100200
            return SimpleNamespace(id=abs(cid) - 100_0000000000 if cid < -100 else 100, broadcast=True, megagroup=False, forum=False, title=ref, username=ref.lstrip("@"))

        async def fetch_history(self, entity, **_kw):
            cid = -1000000000000 - int(entity.id)
            return [
                TgMessage(
                    chat_id=cid,
                    chat_title=entity.title,
                    chat_username=entity.username,
                    message_id=11,
                    text="Лекция 1 по физике",
                    kind=KIND_DOCUMENT,
                    document=TgDocument(name="lec1.pdf", size=12000, mime="application/pdf", document_id=700 + abs(entity.id)),
                    raw=SimpleNamespace(id=11),
                ),
                TgMessage(
                    chat_id=cid,
                    chat_title=entity.title,
                    chat_username=entity.username,
                    message_id=12,
                    text="Короткий флуд",
                    kind="text",
                    raw=SimpleNamespace(id=12),
                ),
            ]

        async def download_document(self, _msg, _dest: Path, **_kw):
            raise TimeoutError("zero-byte watchdog abort")

    monkeypatch.setattr(telethon_mod, "TelegramGateway", _MultiChanGateway)
    monkeypatch.setattr(
        harvester,
        "TgIndexContext",
        lambda: SimpleNamespace(
            group_index=None, subject_index=None, teacher_index=None,
            subject_institute_map={}, institute_map={}, subject_map={},
        ),
    )
    monkeypatch.setattr(harvester, "ensure_tg_source", lambda handle, **_k: 10 if "chan_a" in handle else 20)
    monkeypatch.setattr(harvester.repository, "get_source", lambda _sid: {})
    monkeypatch.setattr(harvester.repository, "find_queue_by_unique_id", lambda *_a: False)
    monkeypatch.setattr(harvester.repository, "due_media_retries", lambda **_k: [])
    monkeypatch.setattr(
        harvester.repository,
        "enqueue_media_retry",
        lambda sid, cid, mid, *, error="": enqueued.append((sid, cid, mid, error)) or {"status": "pending"},
    )

    report = asyncio.run(
        harvester.sync_tg_channels(
            _settings(tmp_path),
            max_messages=50,
            config_path=cfg,
            checkpoint_path=ckpt,
            chats_path=chats,
        )
    )
    assert report["ready"] is True
    assert gw_opens["count"] == 1, "TelegramGateway должен открываться ОДИН раз вне цикла каналов"
    assert len(enqueued) == 2
    assert all("TimeoutError" in item[3] for item in enqueued)
    saved = harvester.load_checkpoint(ckpt)
    assert harvester.checkpoint_last_id(saved, "chan_a") == 12
    assert harvester.checkpoint_last_id(saved, "chan_b") == 12


def test_process_due_media_retries_drains_and_marks_dead_after_3(
    monkeypatch, tmp_path: Path
) -> None:
    from scraper.repository import retries_repo

    # Проверяем расчёт backoff `5m * 2^attempts`.
    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    assert retries_repo.compute_next_retry_at(0, now=t0) == t0 + timedelta(minutes=5)
    assert retries_repo.compute_next_retry_at(1, now=t0) == t0 + timedelta(minutes=10)
    assert retries_repo.compute_next_retry_at(2, now=t0) == t0 + timedelta(minutes=20)

    done_ids: list[int] = []
    failed_calls: list[tuple[int, str]] = []

    monkeypatch.setattr(
        harvester.repository,
        "due_media_retries",
        lambda **_kw: [
            {"id": 1, "source_id": 5, "chat_id": -1001, "message_id": 101, "attempts": 0},
            {"id": 2, "source_id": 5, "chat_id": -1001, "message_id": 102, "attempts": 2},
        ],
    )
    monkeypatch.setattr(harvester.repository, "mark_media_retry_done", lambda rid: done_ids.append(rid))
    monkeypatch.setattr(
        harvester.repository,
        "mark_media_retry_failed",
        lambda rid, *, error="": failed_calls.append((rid, error)) or ("dead" if rid == 2 else "pending"),
    )
    monkeypatch.setattr(harvester.repository, "get_source", lambda _sid: {})

    class _RetryGw:
        async def resolve_chat(self, _ref):
            return SimpleNamespace(id=1, broadcast=True, title="MAI", username="mai_ch")

        async def refresh_messages(self, _entity, ids):
            mid = ids[0]
            return [
                SimpleNamespace(
                    id=mid,
                    chat_id=-1001,
                    message="Конспект",
                    grouped_id=None,
                    photo=None,
                    document=SimpleNamespace(
                        id=mid,
                        size=5000,
                        mime_type="application/pdf",
                        attributes=[SimpleNamespace(file_name=f"doc_{mid}.pdf")],
                    ),
                )
            ]

        async def download_document(self, raw, dest: Path, **_kw):
            mid = int(getattr(raw, "message_id", 0) or getattr(raw, "id", 0))
            if mid == 102:
                raise asyncio.IncompleteReadError(b"", 8)
            dest.write_bytes(b"%PDF-1.4 content")
            return dest.stat().st_size

    monkeypatch.setattr(
        harvester_retries,
        "process_staged_entry",
        lambda *a, **k: asyncio.sleep(0, result="ingested"),
    )
    ctx = SimpleNamespace(
        group_index=None, subject_index=None, teacher_index=None,
        subject_institute_map={}, institute_map={}, subject_map={},
    )
    summary = asyncio.run(
        harvester_sync.process_due_media_retries(
            _RetryGw(), _settings(tmp_path), ctx=ctx, tmp_dir=tmp_path
        )
    )
    assert summary["checked"] == 2
    assert summary["done"] == 1 and done_ids == [1]
    assert summary["dead"] == 1 and failed_calls[0][0] == 2


def test_page_grouping_merges_without_grouped_id_and_mixed_album_series_key(
    monkeypatch, tmp_path: Path
) -> None:
    t0 = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
    # 1. Последовательные фото без grouped_id с тем же топиком и автором сливаются.
    same_topic_posts = [
        TgPost(message_id=1, kind=KIND_PHOTO, grouped_id=None, sender_id=42, topic_id=10, date=t0),
        TgPost(message_id=2, kind=KIND_PHOTO, grouped_id=None, sender_id=42, topic_id=10, date=t0 + timedelta(minutes=2)),
        # Другой топик — НЕ сливается.
        TgPost(message_id=3, kind=KIND_PHOTO, grouped_id=None, sender_id=42, topic_id=20, date=t0 + timedelta(minutes=3)),
    ]
    groups = group_photo_series(same_topic_posts, window_minutes=10)
    assert len(groups) == 2
    assert [p.message_id for p in groups[0]] == [1, 2]
    assert [p.message_id for p in groups[1]] == [3]

    # 2. Документы смешанного альбома получают общий `series_key = f"tg_album:{chat_id}:{grouped_id}"`.
    mixed_unit = [
        TgPost(message_id=10, kind=KIND_ALBUM, grouped_id=555, text="Деталь Е варианты"),
        TgPost(message_id=11, kind=KIND_DOCUMENT, grouped_id=555, document_name="var1.pdf", document_size=4000),
        TgPost(message_id=12, kind=KIND_DOCUMENT, grouped_id=555, document_name="var2.pdf", document_size=4000),
    ]
    entries = harvester_albums.expand_unit_items(
        mixed_unit, last_id=0, max_file_bytes=10 * 1024 * 1024, select_fn=harvester.select_post
    )
    doc_entries = [e for e in entries if e["kind"] == "document"]
    assert len(doc_entries) == 2
    assert all(e["album_grouped_id"] == 555 for e in entries if e["kind"] != "skip")

    published_series: list[str | None] = []
    p1 = tmp_path / "var1.pdf"
    p1.write_bytes(b"%PDF-1.4")
    doc_entries[0]["path"] = p1
    doc_entries[0]["filename"] = "var1.pdf"
    doc_entries[0]["context_text"] = "Деталь Е"

    monkeypatch.setattr(
        harvester,
        "_publish",
        lambda *a, **kw: published_series.append(kw.get("series_key")) or "ingested",
    )
    asyncio.run(
        harvester_albums.process_staged_entry(
            harvester,
            SimpleNamespace(),
            _settings(tmp_path),
            doc_entries[0],
            handle="mai_ch",
            chat_id=-100777,
            source_id=1,
            stats=harvester.SyncStats(),
            phash=None,
            tmp_dir=tmp_path,
            max_file_bytes=10 * 1024 * 1024,
        )
    )
    assert published_series == ["tg_album:-100777:555"]


def test_gdrive_recursive_folder_embedded_and_af_fallback() -> None:
    folder_link = cloud_detect.classify_cloud_url("https://drive.google.com/drive/folders/ROOT_FOLDER_1")
    assert folder_link is not None
    assert folder_link.kind == "folder" and folder_link.is_supported is True
    assert cloud_detect.detect_cloud_links("Материалы: https://drive.google.com/drive/folders/ROOT_FOLDER_1")

    root_html = """
    <div class="flip-entry" id="entry-SUB_1">
      <a href="https://drive.google.com/drive/folders/SUB_1"></a>
      <div class="flip-entry-title">ЛР1</div>
    </div>
    <div class="flip-entry" id="entry-FILE_ROOT">
      <a href="https://drive.google.com/file/d/FILE_ROOT/view"></a>
      <div class="flip-entry-title">Syllabus.pdf</div>
    </div>
    """
    sub_af_html = """
    <script>
      AF_initDataCallback({key: 'ds:4', hash: '1', data: [
        ["FILE_CODE_123456", ["SUB_1"], "main.cpp", "text/x-c++src"],
        ["FILE_EXE_1234567", ["SUB_1"], "virus.exe", "application/x-msdownload"],
        ["SUB_2_FOLDER_ID", ["SUB_1"], "Второй уровень", "application/vnd.google-apps.folder"]
      ]});
    </script>
    """

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "embeddedfolderview?id=ROOT_FOLDER_1" in url:
            return httpx.Response(200, text=root_html)
        if "embeddedfolderview?id=SUB_1" in url:
            return httpx.Response(404, text="")
        if "/drive/folders/SUB_1" in url:
            return httpx.Response(200, text=sub_af_html)
        if "embeddedfolderview?id=SUB_2_FOLDER_ID" in url:
            return httpx.Response(
                200,
                text='<a href="https://drive.google.com/file/d/DEEP_PY_1/view">solve.py</a>',
            )
        return httpx.Response(404, text="")

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        files = gdrive.resolve(client, folder_link)
    names = [f.filename_hint for f in files]
    assert "Syllabus.pdf" in names
    assert "main.cpp" in names
    assert "solve.py" in names
    assert "virus.exe" not in names
    cpp_file = next(f for f in files if f.filename_hint == "main.cpp")
    assert cpp_file.folder_path == "/ЛР1"
