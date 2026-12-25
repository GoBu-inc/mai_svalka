"""Фаза 23 (Пакет A, P1-1/P1-3): watchdog `processing` и живучесть full-sync.

Офлайн-тесты (БД/HTTP подменяются заглушками):
* `run_processing_watchdog` возвращает зависшие `processing` в очередь, считает
  попытки через `heal_retry_count` и помечает исчерпанные `failed`;
* `run_autoheal_fast` вызывает watchdog и Vision-аудит, даже если грязных
  кандидатов нет;
* `run_full_sync` продолжает с сохранённого прогресса, откладывает этап,
  прерванный `STAGE_MAX_INTERRUPTED_ATTEMPTS` раз, и уважает watchdog-лимит
  длительности стартового сбора.
"""
from __future__ import annotations

import inspect
from dataclasses import replace
from datetime import datetime, timezone

from scraper import autoheal, full_sync, repository
from scraper.ai import budget as llm_budget
from scraper.maintenance import read_state, write_state
from scraper.settings import get_settings


def _settings(tmp_path=None, **kwargs):
    base = get_settings()
    if tmp_path is not None:
        base = replace(
            base,
            scheduler_state=str(tmp_path / "scheduler_state.json"),
            full_sync_log=str(tmp_path / "full_sync.log"),
        )
    kwargs.setdefault("startup_sync_max_minutes", 60)
    return replace(base, **kwargs)


def test_processing_watchdog_requeues_and_marks_exhausted(monkeypatch):
    events: list = []
    monkeypatch.setattr(
        repository,
        "stuck_processing_materials",
        lambda **kwargs: [{"id": 5, "heal_retry_count": 1}, {"id": 6, "heal_retry_count": 2}],
    )
    monkeypatch.setattr(repository, "fail_exhausted_stuck_processing", lambda **kwargs: [9])
    monkeypatch.setattr(
        repository, "increment_heal_retry", lambda ids: events.append(("retry", list(ids))) or 1
    )
    monkeypatch.setattr(
        autoheal, "_post_reprocess", lambda settings, mid: events.append(("reprocess", mid))
    )
    stats = autoheal.run_processing_watchdog(_settings(None))
    assert stats["stuck"] == 2
    assert stats["requeued"] == 2
    assert stats["failed"] == 1
    assert stats["failed_ids"] == [9]
    assert stats["ids"] == [5, 6]
    assert events == [
        ("reprocess", 5),
        ("retry", [5]),
        ("reprocess", 6),
        ("retry", [6]),
    ]


def test_processing_watchdog_dry_run_does_not_touch_db(monkeypatch):
    posted: list = []
    called = {"fail": False}
    monkeypatch.setattr(
        repository,
        "stuck_processing_materials",
        lambda **kwargs: [{"id": 7, "heal_retry_count": 0}],
    )

    def fake_fail(**kwargs):
        called["fail"] = True
        return [1]

    monkeypatch.setattr(repository, "fail_exhausted_stuck_processing", fake_fail)
    monkeypatch.setattr(
        repository, "increment_heal_retry", lambda ids: posted.append(("retry", ids)) or 1
    )
    monkeypatch.setattr(
        autoheal, "_post_reprocess", lambda settings, mid: posted.append(("reprocess", mid))
    )
    stats = autoheal.run_processing_watchdog(_settings(None), dry_run=True)
    assert stats["dry_run"] is True
    assert stats["stuck"] == 1
    assert stats["requeued"] == 0
    assert stats["failed"] == 0
    assert called["fail"] is False
    assert posted == []


def test_watchdog_sql_contract():
    stuck_sql = inspect.getsource(repository.stuck_processing_materials)
    fail_sql = inspect.getsource(repository.fail_exhausted_stuck_processing)
    assert "m.status = 'processing'" in stuck_sql
    assert "make_interval(mins => :minutes)" in stuck_sql
    assert "m.heal_retry_count < :max_retries" in stuck_sql
    assert "status = 'failed'" in fail_sql
    assert "heal_retry_count >= :max_retries" in fail_sql
    assert repository.STUCK_PROCESSING_MINUTES == 15


def test_autoheal_fast_calls_processing_watchdog(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        autoheal,
        "run_processing_watchdog",
        lambda settings, **kwargs: calls.append("watchdog")
        or {"stuck": 2, "requeued": 1, "failed": 1, "errors": 0, "minutes": 15},
    )
    monkeypatch.setattr(
        autoheal, "run_vision_audit", lambda settings, **kwargs: {"candidates": 0, "queued": 0}
    )
    monkeypatch.setattr(repository, "autoheal_candidates", lambda **kwargs: [])
    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {})
    monkeypatch.setattr(llm_budget, "log_cycle_summary", lambda *a, **k: "")

    stats = autoheal.run_autoheal_fast(_settings(None), dry_run=True)
    assert calls == ["watchdog"]
    assert stats["stuck_processing"] == 2
    assert stats["processing_watchdog"]["stuck"] == 2


def _write_progress(path: str, *, completed=None, attempts=None) -> None:
    now = datetime.now(timezone.utc).isoformat()
    write_state(
        path,
        {
            "full_sync_progress": {
                "trigger": "startup",
                "started_at": now,
                "updated_at": now,
                "current_stage": None,
                "completed": list(completed or []),
                "stage_attempts": dict(attempts or {}),
            }
        },
    )


def test_full_sync_resumes_and_defers_interrupted_stage(tmp_path):
    settings = _settings(tmp_path)
    _write_progress(
        settings.scheduler_state,
        completed=["sync-tg-mai"],
        attempts={"sync-tg-mai": 1, "sync-github-mai": 2},
    )
    called: list[str] = []
    fakes = {
        name: (lambda _s, _n=name: called.append(_n) or {"returncode": 0})
        for name in full_sync.STAGES
    }
    summary = full_sync.run_full_sync(settings, trigger="startup", stage_functions=fakes)
    assert summary["resumed"] is True
    assert "sync-tg-mai" not in called, "выполненный этап не повторяется"
    assert "sync-github-mai" not in called, (
        "этап, прерванный STAGE_MAX_INTERRUPTED_ATTEMPTS раз, откладывается"
    )
    assert called == ["harvest-materials", "overnight", "autonomous_maintenance"]
    assert summary["stages"]["sync-tg-mai"]["status"] == "skipped"
    assert "прерывался" in summary["stages"]["sync-github-mai"]["detail"]
    state = read_state(settings.scheduler_state)
    assert state.get("last_full_sync_at")
    assert full_sync.PROGRESS_STATE_KEY not in state, "прогресс очищается после прогона"


def test_full_sync_watchdog_deadline_defers_remaining_stages(tmp_path, monkeypatch):
    settings = _settings(tmp_path, startup_sync_max_minutes=1)
    called: list[str] = []
    fakes = {
        name: (lambda _s, _n=name: called.append(_n) or {"returncode": 0})
        for name in full_sync.STAGES
    }
    ticks = iter([0.0, 0.0, 10.0, 5000.0, 5000.0, 5000.0, 5000.0])
    monkeypatch.setattr(full_sync.time, "monotonic", lambda: next(ticks, 9999.0))
    summary = full_sync.run_full_sync(settings, trigger="startup", stage_functions=fakes)
    assert called == ["sync-tg-mai"], "после лимита стартового сбора этапы откладываются"
    assert "watchdog" in summary["stages"]["sync-github-mai"]["detail"]
    # W5-01 (P2-31): штатное откладывание остатка на инкрементальные тики
    # (`budget_yield`) отличается от реального `failed`.
    assert summary["ok"] is True
    assert summary["status"] == "ok"
    assert summary["budget_yield"] is True
    assert summary["failed_stages"] == 0
    # Для ручного/ночного триггера лимит не применяется.
    called.clear()
    ticks = iter([0.0, 0.0, 10.0, 5000.0, 5000.0, 5000.0, 5000.0, 5000.0])
    monkeypatch.setattr(full_sync.time, "monotonic", lambda: next(ticks, 9999.0))
    summary_manual = full_sync.run_full_sync(settings, trigger="manual", stage_functions=fakes)
    assert called == list(full_sync.STAGES)
    assert summary_manual["ok"] is True
