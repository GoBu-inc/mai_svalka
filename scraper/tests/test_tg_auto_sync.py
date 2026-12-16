"""Фаза 17: автоматический TG-сбор, топики форумов, lock и full-sync (офлайн)."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from scraper import locks
from scraper.settings import get_settings
from scraper.tg import discover, harvester
from scraper.tg import telethon as telethon_mod
from scraper.tg.harvester import (
    TgPost,
    attach_topic_titles,
    checkpoint_last_id,
    collect_channel_refs,
    document_check,
    load_checkpoint,
    select_post,
)
from scraper.tg.types import KIND_TEXT, TgMessage, TgTopic, message_view, topic_view


def _settings(tmp_path: Path, **kwargs):
    base = replace(
        get_settings(),
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="s",
        tg_session_file=str(tmp_path / "none.session"),
        tg_chats_file=str(tmp_path / "tg_chats.txt"),
        tg_staging_dir=str(tmp_path),
        image_hash_path=str(tmp_path / "hashes.json"),
        tg_delay_min=0.0,
        tg_delay_max=0.0,
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        full_sync_log=str(tmp_path / "full_sync.log"),
    )
    return replace(base, **kwargs)


# --- 1. Список приватных чатов и объединение источников -----------------------


def test_load_chat_list_parses_ids_comments_and_handles(tmp_path):
    chats = tmp_path / "tg_chats.txt"
    chats.write_text(
        "# комментарий\n"
        "-1003505936948\n"
        "  -1003012967605  # конспекты~\n"
        "-1003505936948\n"
        "\n"
        "не-id\n"
        "t.me/+InviteLink\n"
        "@public_chat\n",
        encoding="utf-8",
    )
    loaded = discover.load_chat_list(chats)
    assert loaded == ["-1003505936948", "-1003012967605", "public_chat"]
    assert discover.load_chat_list(tmp_path / "missing.txt") == []


def test_collect_channel_refs_combines_approved_and_chat_file(tmp_path):
    config = tmp_path / "tg_channels.yaml"
    config.write_text(
        "seeds: []\napproved:\n  - \"@mai_konspekty_pmi\"\n", encoding="utf-8"
    )
    chats = tmp_path / "tg_chats.txt"
    chats.write_text("-1003505936948\n-1003012967605\n", encoding="utf-8")

    refs = collect_channel_refs(config_path=config, chats_path=chats)
    assert refs == ["mai_konspekty_pmi", "-1003505936948", "-1003012967605"]

    # Явный --channels переопределяет оба источника.
    explicit = collect_channel_refs(["@other"], config_path=config, chats_path=chats)
    assert explicit == ["other"]


# --- 2. Топики форумов --------------------------------------------------------


def test_topic_id_of_extracts_forum_branch():
    reply = SimpleNamespace(forum_topic=True, reply_to_top_id=2046, reply_to_msg_id=2300)
    message = SimpleNamespace(
        id=2301,
        chat_id=-1003505936948,
        message="конспект",
        grouped_id=None,
        document=None,
        photo=None,
        reply_to=reply,
    )
    view = message_view(message, chat_title="экзамены")
    assert view.topic_id == 2046

    direct = SimpleNamespace(forum_topic=True, reply_to_top_id=None, reply_to_msg_id=177)
    message.reply_to = direct
    assert message_view(message).topic_id == 177

    message.reply_to = None  # General-ветка форума
    assert message_view(message).topic_id is None

    message.reply_to = SimpleNamespace(forum_topic=False, reply_to_msg_id=10)
    assert message_view(message).topic_id is None


def test_attach_topic_titles_maps_general_and_named_topics():
    posts = [
        TgPost(message_id=1),
        TgPost(message_id=2, topic_id=2046),
    ]
    attach_topic_titles(
        posts,
        [TgTopic(1, "Боже храни нас"), TgTopic(2046, "Матанчик 2 сем")],
        handle="exam_chat",
    )
    assert posts[0].topic_id == 1
    assert posts[0].topic_title == "Боже храни нас"
    assert posts[1].topic_id == 2046
    assert posts[1].topic_title == "Матанчик 2 сем"

    # Пустая карта (не форум/не удалось получить топики) ничего не ломает.
    untouched = [TgPost(message_id=3)]
    attach_topic_titles(untouched, [], handle="x")
    assert untouched[0].topic_id is None


def test_topic_view_skips_deleted_topics():
    class ForumTopicDeleted(SimpleNamespace):
        pass

    assert topic_view(None) is None
    assert topic_view(ForumTopicDeleted(id=5, title="Удалённая")) is None
    assert topic_view(SimpleNamespace(id=7, title="")) is None
    assert topic_view(SimpleNamespace(id=7, title="Физика")) == TgTopic(7, "Физика")


# --- 3. Лимит файлов из env и forward-обход чекпоинта -------------------------


def test_document_limit_is_configurable_and_capped():
    settings = _settings(Path("/tmp"))
    assert settings.tg_max_file_mb == 100
    max_bytes = settings.tg_max_file_bytes
    assert document_check("scan.pdf", 40 * 1024 * 1024, max_bytes=max_bytes) == (True, "")
    assert document_check("scan.pdf", 120 * 1024 * 1024, max_bytes=max_bytes)[1] == "file_too_large"

    big = TgPost(message_id=5, document_name="scan.pdf", document_size=40 * 1024 * 1024)
    assert select_post(big, max_doc_bytes=max_bytes)[0] is True
    # Старый порог 15 МБ всё ещё можно задать явно (обратная совместимость).
    assert select_post(big, max_doc_bytes=15 * 1024 * 1024)[1] == "file_too_large"
    # env больше 100 МБ не расширяет жёсткий предохранитель.
    assert document_check("scan.pdf", 250 * 1024 * 1024, max_bytes=500 * 1024 * 1024)[1] == "file_too_large"


class _FakeGateway:
    """Мини-шлюз Telethon: топики + forward-история без сети."""

    def __init__(self, entity, topics, messages, calls):
        self.entity = entity
        self.topics = topics
        self.messages = messages
        self.calls = calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def resolve_chat(self, ref):
        self.calls["resolved"] = ref
        return self.entity

    async def fetch_topics(self, entity, *, limit=0):
        self.calls["topics_entity"] = entity
        return self.topics

    async def fetch_history(self, entity, *, limit, min_id=0, reverse=False, reply_to=None):
        self.calls["history"] = {
            "limit": int(limit),
            "min_id": int(min_id),
            "reverse": bool(reverse),
        }
        return self.messages


def test_sync_tg_channels_reads_chat_file_topics_and_forward_history(monkeypatch, tmp_path):
    chats = tmp_path / "tg_chats.txt"
    chats.write_text("-1003505936948\n", encoding="utf-8")
    config = tmp_path / "tg_channels.yaml"
    config.write_text("approved: []\n", encoding="utf-8")
    checkpoint = tmp_path / "tg_sync_checkpoint.json"
    calls: dict = {}
    entity = SimpleNamespace(
        id=3505936948,
        broadcast=True,
        megagroup=True,
        forum=True,
        title="экзамены",
        username="",
    )
    topics = [TgTopic(1, "General"), TgTopic(177, "Общая физика")]
    messages = [
        TgMessage(
            chat_id=-1003505936948,
            chat_title="экзамены",
            message_id=10,
            text="привет",
            kind=KIND_TEXT,
        ),
        TgMessage(
            chat_id=-1003505936948,
            chat_title="экзамены",
            message_id=20,
            text="пока",
            kind=KIND_TEXT,
        ),
    ]
    monkeypatch.setattr(
        telethon_mod,
        "TelegramGateway",
        lambda settings: _FakeGateway(entity, topics, messages, calls),
    )
    monkeypatch.setattr(
        harvester,
        "TgIndexContext",
        lambda: SimpleNamespace(
            group_index=None,
            subject_index=None,
            teacher_index=None,
            subject_institute_map={},
            institute_map={},
            subject_map={},
        ),
    )
    monkeypatch.setattr(harvester, "ensure_tg_source", lambda handle, title="", chat_id=None: 1)

    settings = _settings(tmp_path)
    report = asyncio.run(
        harvester.sync_tg_channels(
            settings,
            dry_run=False,
            max_messages=1500,
            resume=True,
            config_path=config,
            checkpoint_path=checkpoint,
            chats_path=chats,
        )
    )

    assert report["ready"] is True
    assert report["channels"] == ["-1003505936948"]
    assert report["chats_file"] == str(chats)
    assert calls["resolved"] == "-1003505936948"
    assert calls["history"] == {"limit": 1500, "min_id": 0, "reverse": True}
    stats = report["stats"]
    assert stats["messages_scanned"] == 2
    assert stats["topics_seen"] == 2
    saved = load_checkpoint(checkpoint)
    # Отфильтрованные короткие сообщения тоже считаются обработанными:
    # чекпоинт двигается на 20, следующий проход начнёт с min_id=20.
    assert checkpoint_last_id(saved, "-1003505936948") == 20


# --- 4. Межпроцессные блокировки ----------------------------------------------


def test_file_lock_mutual_exclusion_and_reentrancy(tmp_path):
    path = tmp_path / "state" / "pipeline.lock"
    first = locks.FileLock(path, reentrant=True)
    assert first.acquire(timeout=0.0) is True
    borrowed = locks.FileLock(path, reentrant=True)
    assert borrowed.acquire(timeout=0.0) is True  # тот же процесс — не блокирует себя
    foreign = locks.FileLock(path, reentrant=False)
    assert foreign.acquire(timeout=0.0) is False  # отдельный flock-дескриптор занят
    borrowed.release()
    assert first.acquired is True
    first.release()
    assert foreign.acquire(timeout=0.0) is True
    foreign.release()


# --- 5. full-sync: порядок этапов, маркеры, lock ------------------------------


def test_full_sync_runs_stages_in_order_with_markers(monkeypatch, tmp_path):
    from scraper import full_sync

    monkeypatch.setenv("SCRAPER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(locks, "overnight_pid", lambda *a, **k: None)
    settings = _settings(tmp_path)
    order: list[str] = []

    def make(name: str, result: dict):
        def stage(_settings):
            order.append(name)
            return result

        return stage

    stage_functions = {
        "sync-tg-mai": make(
            "sync-tg-mai",
            {"ready": True, "stats": {"channels_done": 6, "messages_scanned": 300}},
        ),
        "sync-github-mai": make(
            "sync-github-mai", {"ingest_failures": 0, "files_ingested": 5}
        ),
        "harvest-materials": make("harvest-materials", {"returncode": 0}),
        "overnight": make("overnight", {"returncode": 0}),
        "autonomous_maintenance": make(
            "autonomous_maintenance", {"modules": {"tree": {"errors": 0}}}
        ),
    }
    summary = full_sync.run_full_sync(
        settings, trigger="test", stage_functions=stage_functions
    )
    assert summary["ok"] is True
    assert order == list(full_sync.STAGES)
    log_text = Path(settings.full_sync_log).read_text(encoding="utf-8")
    assert "FULL-SYNC START" in log_text and "FULL-SYNC DONE" in log_text
    for index, name in enumerate(full_sync.STAGES, start=1):
        assert f"[{index}/5] {name}: START" in log_text
    state = full_sync.read_state(settings.scheduler_state)
    assert state.get("last_full_sync_at")
    assert state["last_full_sync_status"] == "ok"


def test_full_sync_skips_when_pipeline_lock_held(monkeypatch, tmp_path):
    from scraper import full_sync

    monkeypatch.setenv("SCRAPER_STATE_DIR", str(tmp_path / "state"))
    settings = _settings(tmp_path)
    holder = locks.FileLock(locks.default_pipeline_lock_path(), reentrant=False)
    assert holder.acquire(timeout=0.0) is True
    called: list[str] = []
    try:
        summary = full_sync.run_full_sync(
            settings,
            stage_functions={
                name: (lambda _s, name=name: called.append(name) or {})
                for name in full_sync.STAGES
            },
        )
    finally:
        holder.release()
    assert summary["skipped"] == "pipeline_locked"
    assert called == []


# --- 6. Планировщик: интервалы и авто-TG-сбор ---------------------------------


def test_tg_sync_due_and_nightly_window():
    from scraper.maintenance import maintenance_due
    from scraper.scheduler import tg_sync_due

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert tg_sync_due(now=now, last_run_at=None, interval_minutes=180) is True
    assert (
        tg_sync_due(now=now, last_run_at=now - timedelta(minutes=10), interval_minutes=180)
        is False
    )
    assert (
        tg_sync_due(now=now, last_run_at=now - timedelta(minutes=200), interval_minutes=180)
        is True
    )

    night = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
    assert maintenance_due(now=night, hour_from=2, hour_to=5, interval_hours=24, last_run_at=None)
    assert not maintenance_due(now=now, hour_from=2, hour_to=5, interval_hours=24, last_run_at=None)
    assert not maintenance_due(
        now=night,
        hour_from=2,
        hour_to=5,
        interval_hours=24,
        last_run_at=night - timedelta(hours=23),
    )
    assert maintenance_due(
        now=night,
        hour_from=2,
        hour_to=5,
        interval_hours=24,
        last_run_at=night - timedelta(hours=25),
    )


def test_startup_sync_blocks_parallel_auto_tg_and_tick(monkeypatch, tmp_path):
    """Стартовый full-sync не должен конкурировать с AUTO TG SYNC в тот же тик."""
    from scraper import scheduler
    from scraper.tg import harvester as harvester_mod

    settings = _settings(tmp_path, tg_auto_sync_enabled=True)
    calls: list[dict] = []

    async def fake_sync(_settings, **kwargs):
        calls.append(kwargs)
        return {"ready": True, "channels": [], "stats": {}, "error": ""}

    autoheal_calls: list[str] = []
    monkeypatch.setattr(harvester_mod, "sync_tg_channels", fake_sync)
    monkeypatch.setattr(
        scheduler,
        "maybe_run_autoheal_fast",
        lambda _s: autoheal_calls.append("fast") or {"errors": 0, "candidates": 0},
    )
    monkeypatch.setattr(
        scheduler,
        "maybe_run_autoheal_deep",
        lambda _s: autoheal_calls.append("deep") or {"errors": 0},
    )
    scheduler._state["startup_sync_active"] = True
    try:
        assert scheduler.startup_sync_active() is True
        assert scheduler.auto_tg_sync(settings) is None
        scheduler.tick(settings)
        assert calls == [], "AUTO TG SYNC не должен запускаться при активном стартовом сборе"
        assert autoheal_calls == ["fast"], (
            "Фаза 23 (P1-3): autoheal-fast (Vision-аудит + watchdog processing) обязан "
            "работать по расписанию даже при активном startup_sync_active"
        )
    finally:
        scheduler._state["startup_sync_active"] = False
    assert scheduler.startup_sync_active() is False


def test_auto_tg_sync_runs_once_per_interval(monkeypatch, tmp_path):
    from scraper import scheduler
    from scraper.tg import harvester as harvester_mod

    settings = _settings(tmp_path, tg_auto_sync_enabled=True)
    calls: list[dict] = []

    async def fake_sync(_settings, **kwargs):
        calls.append(kwargs)
        return {
            "ready": True,
            "channels": ["mai_konspekty_pmi", "-1003505936948"],
            "stats": {"messages_scanned": 300, "files_ingested": 2, "errors": 0},
            "error": "",
        }

    monkeypatch.setattr(harvester_mod, "sync_tg_channels", fake_sync)
    result = scheduler.auto_tg_sync(settings)
    assert result is not None and result["ok"] is True
    assert result["messages_scanned"] == 300
    assert result["files_ingested"] == 2
    assert calls and calls[0]["resume"] is True
    # Пакет D: порционный бэкфилл — за тик не больше TG_SYNC_CHUNK_MESSAGES (200).
    assert calls[0]["max_messages"] == min(
        settings.tg_sync_max_messages, settings.tg_sync_chunk_messages
    )
    # Второй тик до истечения интервала не запускает сбор повторно.
    assert scheduler.auto_tg_sync(settings) is None
    persisted = scheduler.read_state(settings.scheduler_state)
    assert persisted.get("last_tg_sync_at")
