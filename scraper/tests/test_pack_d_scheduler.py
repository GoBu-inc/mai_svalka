"""Пакет D: адаптивный интервал опроса и периодический discovery-тик."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from scraper import scheduler


def test_adaptive_interval_active_source_keeps_base() -> None:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    assert scheduler.adaptive_interval_hours(6, last_new_item_at=now - timedelta(days=1), empty_runs_count=2, now=now) == 6
    assert scheduler.adaptive_interval_hours(24, now=now) == 24


def test_adaptive_interval_quiet_by_empty_runs_and_by_age() -> None:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    # 10 пустых прогонов подряд → редкий интервал 7 дней
    assert (
        scheduler.adaptive_interval_hours(
            6, last_new_item_at=now - timedelta(days=1), empty_runs_count=10, now=now
        )
        == 168
    )
    # нет новых файлов > 30 дней → тоже 7 дней
    assert (
        scheduler.adaptive_interval_hours(
            24, last_new_item_at=now - timedelta(days=45), empty_runs_count=0, now=now
        )
        == 168
    )
    # базовый интервал больше «тихого» — не уменьшаем
    assert scheduler.adaptive_interval_hours(200, empty_runs_count=99, now=now) == 200


def test_maybe_run_discovery_respects_interval(monkeypatch, tmp_path) -> None:
    from scraper import discovery

    state_path = str(tmp_path / "scheduler_state.json")
    settings = SimpleNamespace(
        discovery_enabled=True,
        discovery_interval_hours=24,
        scheduler_state=state_path,
    )
    calls: list[bool] = []

    def fake_tick(_settings, **kwargs):
        calls.append(True)
        return {"proposed_count": 3, "found": 5, "queries": 2, "paused": False}

    monkeypatch.setattr(discovery, "run_discovery_tick", fake_tick)
    now = datetime.now().astimezone()
    first = scheduler.maybe_run_discovery(settings, now=now)
    assert first is not None and first["proposed_count"] == 3
    # Повторный вызов до истечения интервала — пропуск.
    assert scheduler.maybe_run_discovery(settings, now=now + timedelta(hours=2)) is None
    assert len(calls) == 1
    persisted = scheduler.read_state(state_path)
    assert persisted.get("last_discovery_at")
    # Через сутки — снова пора.
    again = scheduler.maybe_run_discovery(settings, now=now + timedelta(hours=25))
    assert again is not None and len(calls) == 2


def test_maybe_run_discovery_can_be_disabled() -> None:
    settings = SimpleNamespace(discovery_enabled=False, discovery_interval_hours=24, scheduler_state="")
    assert scheduler.maybe_run_discovery(settings) is None
