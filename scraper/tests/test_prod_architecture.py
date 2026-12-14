"""Фаза 18: прод-архитектура scraper — быстрые офлайн-тесты (без сети/LLM).

Покрывают: гибкие интервалы и cron (`AUTOHEAL_DEEP_CRON`), TG_SYNC_MINUTES,
стартовый сбор при простое, проверку SHA GitHub, выборку быстрого автохила
(`heal_retry_count < 3`, только грязные записи), очередь точечных задач,
backfill dHash и лимиты 100 МБ.
"""
from __future__ import annotations

import io
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from PIL import Image

from scraper import autoheal, repository
from scraper.adapters import github_mai
from scraper.backfill_dhash import dhash_for_material_file, phash_hex
from scraper.extract import image_dedup
from scraper.full_sync import changed_repos, github_repos_to_check
from scraper.settings import get_settings
from scraper.sync_queue import parse_redis_url, parse_sync_job


def _jpeg_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (120, 160), (120, 40, 200)).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def test_settings_flexible_schedule_defaults(monkeypatch):
    monkeypatch.delenv("TG_SYNC_MINUTES", raising=False)
    monkeypatch.delenv("TG_SYNC_INTERVAL_MINUTES", raising=False)
    for name in (
        "GITHUB_SYNC_HOURS",
        "WEB_HARVEST_HOURS",
        "REVIEWS_SYNC_DAYS",
        "AUTOHEAL_FAST_MINUTES",
        "AUTOHEAL_DEEP_CRON",
        "STARTUP_SYNC_IF_STALE_HOURS",
        "GITHUB_MAX_FILE_MB",
        "TG_MAX_FILE_MB",
        "SCRAPER_MAX_FILE_MB",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.tg_sync_interval_minutes == 30
        assert settings.github_sync_hours == 24
        assert settings.web_harvest_hours == 24
        assert settings.reviews_sync_days == 7
        assert settings.autoheal_fast_minutes == 45
        assert settings.autoheal_deep_cron == "0 4 * * 0"
        assert settings.startup_sync_if_stale_hours == 6
        assert settings.github_max_file_mb == 100
        assert settings.tg_max_file_mb == 100
        assert settings.max_file_mb == 100
        assert settings.full_sync_enabled is False
    finally:
        get_settings.cache_clear()


def test_tg_sync_minutes_env_overrides_legacy(monkeypatch):
    monkeypatch.delenv("TG_SYNC_INTERVAL_MINUTES", raising=False)
    monkeypatch.setenv("TG_SYNC_MINUTES", "30")
    get_settings.cache_clear()
    try:
        assert get_settings().tg_sync_interval_minutes == 30
    finally:
        get_settings.cache_clear()
    monkeypatch.delenv("TG_SYNC_MINUTES", raising=False)
    monkeypatch.setenv("TG_SYNC_INTERVAL_MINUTES", "180")
    get_settings.cache_clear()
    try:
        assert get_settings().tg_sync_interval_minutes == 180
    finally:
        get_settings.cache_clear()


def test_cron_matches_sunday_0400():
    from scraper.scheduler import cron_due, cron_matches

    sunday = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)  # воскресенье
    assert cron_matches("0 4 * * 0", sunday) is True
    assert cron_matches("0 4 * * 7", sunday) is True
    assert cron_matches("0 4 * * 0", sunday.replace(minute=1)) is False
    assert cron_matches("0 4 * * 0", sunday.replace(hour=5)) is False
    monday = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)
    assert cron_matches("0 4 * * 0", monday) is False
    assert cron_matches("*/15 * * * *", sunday.replace(minute=30)) is True
    assert cron_due("0 4 * * 0", sunday, None) is True
    assert cron_due("0 4 * * 0", sunday + timedelta(seconds=20), sunday) is False


def test_interval_due_hours_days_minutes():
    from scraper.scheduler import interval_due

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert interval_due(now=now, last_run_at=None, hours=24) is True
    assert interval_due(now=now, last_run_at=now - timedelta(hours=23), hours=24) is False
    assert interval_due(now=now, last_run_at=now - timedelta(hours=25), hours=24) is True
    assert interval_due(now=now, last_run_at=now - timedelta(minutes=44), minutes=45) is False
    assert interval_due(now=now, last_run_at=now - timedelta(days=8), days=7) is True


def test_startup_sync_stale_rule(tmp_path):
    from scraper import scheduler
    from scraper.maintenance import write_state

    settings = replace(
        get_settings(),
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        startup_sync_if_stale_hours=6,
    )
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert scheduler.is_startup_sync_stale(settings, now=now) is True
    write_state(
        settings.scheduler_state,
        {"last_full_sync_at": (now - timedelta(hours=3)).isoformat()},
    )
    assert scheduler.is_startup_sync_stale(settings, now=now) is False
    write_state(
        settings.scheduler_state,
        {"last_full_sync_at": (now - timedelta(hours=7)).isoformat()},
    )
    assert scheduler.is_startup_sync_stale(settings, now=now) is True


def test_autoheal_fast_selects_only_dirty_and_retry_cap():
    sql = repository.AUTOHEAL_FAST_CANDIDATES_SQL
    assert repository.AUTOHEAL_MAX_RETRIES == 3
    assert "m.heal_retry_count < :max_retries" in sql
    assert "m.subject_id IS NULL" in sql
    assert "m.status = 'failed'" in sql
    assert "m.markup_quality = 'dirty'" in sql
    assert "q.ai_confidence < :confidence_threshold" in sql
    assert "r.status IN ('open', 'auto_quarantined')" in sql
    # Чисто размеченный материал не является кандидатом на повторный LLM-проход.
    clean = {
        "status": "ready",
        "subject_id": 5,
        "has_open_report": False,
        "ai_confidence": 0.91,
    }
    assert autoheal.is_clean_state(clean) is True
    assert autoheal.is_clean_state({**clean, "subject_id": None}) is False
    assert autoheal.is_clean_state({**clean, "status": "failed"}) is False
    assert autoheal.is_clean_state({**clean, "has_open_report": True}) is False
    assert autoheal.is_clean_state({**clean, "ai_confidence": 0.5}) is False


def test_github_sha_precheck_and_single_repo_config():
    assert changed_repos({"a/b": "1", "c/d": "2"}, {"a/b": "1", "c/d": "2"}) == []
    assert changed_repos({"a/b": "1"}, {"a/b": "2", "c/d": "3"}) == ["a/b", "c/d"]
    assert changed_repos({}, {"a/b": "1"}) == ["a/b"]
    source = {
        "config_json": {"seed_repos": ["a/b", "A/B", "c/d"]},
    }
    assert github_repos_to_check(source) == ["a/b", "c/d"]


def test_sync_queue_parsing():
    assert parse_redis_url("redis://redis:6379/0") == ("redis", 6379)
    assert parse_redis_url("redis:6380") == ("redis", 6380)
    assert parse_sync_job('{"kind":"tg","ref":"@mai"}')["ref"] == "@mai"
    assert parse_sync_job('{"kind":"github","repo":"owner/repo"}')["repo"] == "owner/repo"
    assert parse_sync_job('{"kind":"site","source_id":5}')["source_id"] == 5
    assert parse_sync_job('{"kind":"tg"}') is None
    assert parse_sync_job("not json") is None
    assert parse_sync_job('{"kind":"unknown","ref":"x"}') is None


def test_backfill_dhash_helpers():
    data = _jpeg_bytes()
    value = dhash_for_material_file(data, "scan.jpg")
    assert value is not None and 0 <= int(value) < 2**64
    assert value == image_dedup.dhash_from_bytes(data)
    assert len(phash_hex(value)) == 16
    assert dhash_for_material_file(b"not-an-image", "x.jpg") is None


def test_file_limits_100mb_everywhere():
    assert github_mai.MAX_FILE_BYTES == 100 * 1024 * 1024
    from scraper.tg import harvester

    assert harvester.MAX_DOC_BYTES == 100 * 1024 * 1024
    assert harvester.HARD_MAX_FILE_BYTES == 100 * 1024 * 1024
    from scraper import storage

    assert callable(storage.download_object)

