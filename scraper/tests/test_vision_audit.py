"""Фаза 21: Vision-аудит старых фото/сканов (`autoheal.run_vision_audit`).

Офлайн: БД/HTTP подменяются заглушками — проверяем SQL-контракт выборки,
учёт остатка дневного лимита `vision_calls`, dry-run и подключение к
`run_autoheal_fast`/`run_autoheal_deep`.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from scraper import autoheal, repository
from scraper.ai import budget as llm_budget
from scraper.settings import get_settings


def _settings():
    return replace(
        get_settings(),
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="ingest-token-test",
        vision_max_calls_per_day=100,
    )


def test_vision_audit_candidate_sql_contract():
    sql = repository.VISION_AUDIT_CANDIDATES_SQL
    assert "m.status = 'ready'" in sql
    assert "EXISTS (" in sql and "material_files" in sql
    assert "m.moderation_status = 'pending'" in sql
    assert "m.uploader_kind = 'scraper'" in sql
    assert "m.tags::text[] @> ARRAY['photo-material']" in sql
    assert "m.tags::text[] @> ARRAY['scan-material']" in sql
    assert "m.source_kind IN ('photo', 'scan', 'handwritten')" in sql
    assert "m.vision_meta IS NULL" in sql
    assert "NOT LIKE '%[Vision:%'" not in sql
    assert "CASE WHEN m.moderation_status = 'pending' THEN 0 ELSE 1 END" in sql
    assert callable(autoheal.run_vision_audit)
    # Фаза 23 (P0-3/P2-2): старые approved со scraper-заголовком и маркер цикла.
    assert "m.title ~*" in sql
    assert "ELSE 2" in sql
    assert repository.VISION_NOTE_PREFIX == "AI Vision:%"
    assert "COALESCE(m.moderation_note, '') NOT LIKE 'AI Vision:%'" in sql
    assert sql.count("NOT LIKE 'AI Vision:%'") >= 2, (
        "маркер AI Vision должен исключать и pending, и старые approved"
    )


def test_vision_audit_candidates_skip_already_processed():
    """Защита от бесконечного цикла: прогон через воркер ставит `AI Vision: …`."""
    from sqlalchemy import text

    from scraper.db import session

    try:
        with session() as db:
            rows = db.execute(
                text(
                    "SELECT id FROM materials "
                    "WHERE moderation_status IN ('approved', 'pending') "
                    "AND moderation_note LIKE 'AI Vision:%' LIMIT 200"
                )
            ).all()
    except Exception as exc:  # noqa: BLE001 — тест интеграционный
        pytest.skip(f"БД недоступна: {exc}")
    processed = {int(row[0]) for row in rows}
    if not processed:
        pytest.skip("нет материалов с маркером AI Vision")
    candidates = {int(row["id"]) for row in repository.vision_audit_candidates(200)}
    assert not (processed & candidates), (
        "обработанные новым Vision-гейтом материалы не должны попадать в выборку повторно"
    )


def test_vision_audit_respects_budget_and_posts_reprocess(monkeypatch):
    seen = {"limit": None, "urls": [], "headers": []}

    def fake_candidates(limit):
        seen["limit"] = limit
        return [{"id": 10}, {"id": 11}, {"id": 12}]

    class FakeResponse:
        status_code = 200
        text = ""

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, *, headers=None):
            seen["urls"].append(url)
            seen["headers"].append(dict(headers or {}))
            return FakeResponse()

    monkeypatch.setattr(repository, "vision_audit_candidates", fake_candidates)
    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {"vision_calls": 98})
    monkeypatch.setattr(autoheal.httpx, "Client", FakeClient)

    settings = _settings()
    stats = autoheal.run_vision_audit(settings, limit=15)

    # Остаток лимита 2 → в выборку уходит только 2 кандидата.
    assert seen["limit"] == 2
    assert stats["vision_remaining"] == 2
    assert stats["candidates"] == 3
    assert stats["queued"] == 3
    assert stats["errors"] == 0
    assert seen["urls"] == [
        "http://backend:8000/internal/materials/10/reprocess",
        "http://backend:8000/internal/materials/11/reprocess",
        "http://backend:8000/internal/materials/12/reprocess",
    ]
    assert all(h.get("X-Ingest-Token") == "ingest-token-test" for h in seen["headers"])


def test_vision_audit_skips_when_budget_exhausted(monkeypatch):
    called = {"candidates": False}

    def fake_candidates(limit):
        called["candidates"] = True
        return [{"id": 1}]

    monkeypatch.setattr(repository, "vision_audit_candidates", fake_candidates)
    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {"vision_calls": 100})

    stats = autoheal.run_vision_audit(_settings(), limit=15)
    assert stats["skipped_reason"] == "vision_budget_exhausted"
    assert stats["vision_remaining"] == 0
    assert stats["queued"] == 0
    assert called["candidates"] is False


def test_vision_audit_dry_run_does_not_post(monkeypatch):
    monkeypatch.setattr(
        repository, "vision_audit_candidates", lambda limit: [{"id": 5}, {"id": 6}]
    )
    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {"vision_calls": 0})

    def fail_post(*args, **kwargs):
        raise AssertionError("dry-run не должен ходить в HTTP")

    monkeypatch.setattr(autoheal, "_post_reprocess", fail_post)
    stats = autoheal.run_vision_audit(_settings(), limit=15, dry_run=True)
    assert stats["ids"] == [5, 6]
    assert stats["queued"] == 0
    assert stats["dry_run"] is True


def test_autoheal_fast_and_deep_call_vision_audit(monkeypatch):
    limits: list[int] = []

    def fake_audit(settings, *, limit=0, dry_run=False):
        limits.append(int(limit))
        return {"candidates": 0, "queued": 0, "dry_run": dry_run}

    monkeypatch.setattr(autoheal, "run_vision_audit", fake_audit)
    monkeypatch.setattr(repository, "autoheal_candidates", lambda **kwargs: [])
    monkeypatch.setattr(repository, "stuck_processing_materials", lambda **kwargs: [])
    monkeypatch.setattr(repository, "fail_exhausted_stuck_processing", lambda **kwargs: [])
    monkeypatch.setattr(
        repository, "duplicate_material_pairs", lambda **kwargs: {"by_file_hash": [], "by_phash": []}
    )
    monkeypatch.setattr(autoheal, "run_tree", lambda **kwargs: {})
    monkeypatch.setattr(autoheal, "run_storage", lambda **kwargs: {})
    monkeypatch.setattr(autoheal, "run_reports", lambda *a, **k: {})
    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {})
    monkeypatch.setattr(llm_budget, "log_cycle_summary", lambda *a, **k: "")

    settings = _settings()
    fast = autoheal.run_autoheal_fast(settings, dry_run=True)
    deep = autoheal.run_autoheal_deep(settings, dry_run=True)
    assert limits == [autoheal.FAST_VISION_AUDIT_LIMIT, autoheal.DEEP_VISION_AUDIT_LIMIT]
    assert limits == [15, 60]
    assert fast["vision_audit"].get("dry_run") is True
    assert deep["vision_audit"].get("dry_run") is True
