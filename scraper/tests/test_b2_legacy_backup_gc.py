"""Трек B.2: unit-тесты `run_legacy_backup_gc`, интеграции в `autoheal-deep` и `storage_keys()`."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import pytest

from scraper import autoheal, repository
from scraper.ai import budget as llm_budget
from scraper.repository import maintenance_repo
from scraper.settings import get_settings


def _settings(**overrides):
    base = replace(
        get_settings(),
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="ingest-token-b2",
    )
    return replace(base, **overrides) if overrides else base


def test_run_legacy_backup_gc_dry_run_and_no_url(monkeypatch):
    def _forbidden(*args, **kwargs):
        raise AssertionError("dry_run не должен делать HTTP-запрос")

    monkeypatch.setattr(autoheal.httpx, "Client", _forbidden)
    assert autoheal.run_legacy_backup_gc(_settings(), dry_run=True) == {
        "dry_run": True,
        "skipped": True,
    }
    res = autoheal.run_legacy_backup_gc(_settings(ingest_url=""), dry_run=False)
    assert res == {"dry_run": False, "skipped": True, "reason": "no_backend_url"}


def test_run_legacy_backup_gc_posts_with_token_and_payload(monkeypatch):
    captured: dict = {}

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"dry_run": False, "eligible_count": 0, "enqueued_deletes": 0}

    class _Client:
        def __init__(self, *, timeout=None):
            captured["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, *, json=None, headers=None):
            captured["url"] = url
            captured["json"] = dict(json or {})
            captured["headers"] = dict(headers or {})
            return _Resp()

    monkeypatch.setattr(autoheal.httpx, "Client", _Client)
    out = autoheal.run_legacy_backup_gc(_settings(), limit=150, min_age_days=14, dry_run=False)
    assert out["enqueued_deletes"] == 0
    assert captured["timeout"] == autoheal.LEGACY_BACKUP_GC_TIMEOUT
    assert captured["url"] == "http://backend:8000/internal/maintenance/cleanup-legacy-backups"
    assert captured["json"] == {"dry_run": False, "limit": 150, "min_age_days": 14}
    assert captured["headers"]["X-Ingest-Token"] == "ingest-token-b2"


def test_run_legacy_backup_gc_handles_backend_disabled_flag(monkeypatch):
    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "dry_run": False,
                "skipped_disabled": True,
                "disabled_reason": "disabled_during_migration",
                "enqueued_deletes": 0,
                "cleared_rows": 0,
            }

    class _Client:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, *_a, **_kw):
            return _Resp()

    monkeypatch.setattr(autoheal.httpx, "Client", _Client)
    out = autoheal.run_legacy_backup_gc(_settings(), limit=100, min_age_days=14, dry_run=False)
    assert out["skipped_disabled"] is True
    assert out["disabled_reason"] == "disabled_during_migration"
    assert out["enqueued_deletes"] == 0
    assert out["dry_run"] is False


def test_run_legacy_backup_gc_raises_on_http_error(monkeypatch):
    class _Resp:
        status_code = 503
        text = "ingest disabled"

    class _Client:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, *_a, **_kw):
            return _Resp()

    monkeypatch.setattr(autoheal.httpx, "Client", _Client)
    with pytest.raises(RuntimeError, match="HTTP 503"):
        autoheal.run_legacy_backup_gc(_settings(), dry_run=False)


def test_run_autoheal_deep_calls_gc_and_isolates_failure(monkeypatch):
    calls: list[dict] = []

    def _stub_common():
        monkeypatch.setattr(
            repository,
            "duplicate_material_pairs",
            lambda **kwargs: {"by_file_hash": [], "by_phash": []},
        )
        monkeypatch.setattr(autoheal, "run_tree", lambda **kwargs: {})
        monkeypatch.setattr(autoheal, "run_storage", lambda **kwargs: {})
        monkeypatch.setattr(autoheal, "run_reports", lambda *a, **k: {})
        monkeypatch.setattr(autoheal, "run_processing_watchdog", lambda *a, **k: {})
        monkeypatch.setattr(autoheal, "run_vision_audit", lambda *a, **k: {})
        monkeypatch.setattr(autoheal, "run_ugc_pending_audit", lambda *a, **k: {})
        monkeypatch.setattr(autoheal, "run_applicability_refresh_missing", lambda *a, **k: {})
        monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {})
        monkeypatch.setattr(llm_budget, "log_cycle_summary", lambda *a, **k: "")

    _stub_common()

    def _ok_gc(settings, *, limit=None, min_age_days=None, dry_run=False):
        calls.append({"limit": limit, "min_age_days": min_age_days, "dry_run": dry_run})
        return {"eligible_count": 0, "enqueued_deletes": 0, "dry_run": dry_run}

    monkeypatch.setattr(autoheal, "run_legacy_backup_gc", _ok_gc)
    res_ok = autoheal.run_autoheal_deep(_settings(), dry_run=False, limit=3000)
    assert calls == [{"limit": 2000, "min_age_days": None, "dry_run": False}]
    assert res_ok["legacy_backup_gc"]["enqueued_deletes"] == 0
    assert res_ok["errors"] == 0

    def _boom_gc(*_a, **_kw):
        raise RuntimeError("backend timeout")

    monkeypatch.setattr(autoheal, "run_legacy_backup_gc", _boom_gc)
    res_err = autoheal.run_autoheal_deep(_settings(), dry_run=False)
    assert res_err["errors"] == 1
    assert res_err["legacy_backup_gc"] == {}
    assert "finished_at" in res_err


def test_storage_keys_includes_backups_raw_previews_and_reports(monkeypatch):
    class _Res:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakeDb:
        def execute(self, stmt):
            sql = str(stmt)
            if "FROM material_files" in sql:
                return _Res(
                    [
                        (10, "clean/10.pdf", "quarantine-raw/10.pdf", "legacy/10.pdf", 2),
                        (11, "clean/11.pdf", None, None, 0),
                    ]
                )
            if "FROM user_reports" in sql:
                return _Res([("reports/att1.png",)])
            raise AssertionError(f"Неожиданный SQL: {sql}")

    @contextmanager
    def _fake_session():
        yield _FakeDb()

    monkeypatch.setattr(maintenance_repo, "session", _fake_session)
    keys = maintenance_repo.storage_keys()
    assert keys == {
        "clean/10.pdf",
        "quarantine-raw/10.pdf",
        "legacy/10.pdf",
        "preview/10/p1.webp",
        "preview/10/p2.webp",
        "clean/11.pdf",
        "reports/att1.png",
    }
