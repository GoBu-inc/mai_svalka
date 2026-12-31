"""Автотесты для `scripts/soak/*`, `soak_monitor.py --rescrape-soak` и `soak_soft_reset.py` (F6-4)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def _find_repo_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "scripts" / "soak_monitor.py").is_file():
            return candidate
    pytest.skip("каталог scripts/ не смонтирован в окружение")


REPO_ROOT = _find_repo_root()
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from soak.collectors import (  # noqa: E402
    TICK_SQL_TEMPLATE,
    parse_docker_inspect_output,
    parse_docker_stats_output,
)
from soak.log_analyzer import LogClassifier, classify_log_line, log_signature  # noqa: E402
from soak.report_md import SoakMarkdownReporter  # noqa: E402
from soak.rescrape_checks import (  # noqa: E402
    AlertEvent,
    RescrapeBudgetTracker,
    TelegramAlertSender,
    evaluate_alerts,
)
from soak.shell_clients import load_env_defaults  # noqa: E402
from soak.soft_reset_ops import reset_scheduler_state, reset_tg_checkpoint  # noqa: E402
import soak_monitor  # noqa: E402
import soak_soft_reset  # noqa: E402


def test_load_env_defaults_reads_env_and_hides_secrets(tmp_path: Path, monkeypatch) -> None:
    for key in (
        "POSTGRES_USER", "POSTGRES_DB", "DATABASE_URL", "DATABASE_DIRECT_URL",
        "TELEGRAM_BOT_TOKEN", "TG_ADMIN_CHAT_ID", "LLM_MAX_DAILY_YUAN", "MINIO_BUCKET",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join([
            "# comment",
            "DATABASE_URL=postgresql+asyncpg://pguser:supersecret@db:5432/maidb",
            "TELEGRAM_BOT_TOKEN='123456:SECRET_TOKEN_DO_NOT_LEAK'",
            'TG_ADMIN_CHAT_ID="987654321"',
            "LLM_MAX_DAILY_YUAN=25.5 # comment",
            "MINIO_BUCKET=materials-prod",
        ]) + "\n",
        encoding="utf-8",
    )
    cfg = load_env_defaults(tmp_path)
    assert cfg.db_user == "pguser"
    assert cfg.db_name == "maidb"
    assert cfg.llm_max_daily_yuan == 25.5
    assert cfg.tg_admin_chat_id == "987654321"
    assert cfg.telegram_bot_token == "123456:SECRET_TOKEN_DO_NOT_LEAK"
    assert cfg.minio_bucket == "materials-prod"
    assert "SECRET_TOKEN_DO_NOT_LEAK" not in repr(cfg)

    fallback = load_env_defaults(tmp_path / "missing")
    assert fallback.db_user == "forum"
    assert fallback.db_name == "forum"


def test_parse_docker_stats_and_inspect() -> None:
    services_map = {"backend": "mai_svalka-backend-1", "ml-service": "mai_svalka-ml-service-1"}
    stats_out = "\n".join([
        "mai_svalka-backend-1|12.50%|158.4MiB / 512MiB|16",
        "mai_svalka-ml-service-1|45.00%|1.5GiB / 2.5GiB|24",
    ])
    parsed = parse_docker_stats_output(stats_out, services_map)
    assert parsed["backend"]["ram_mib"] == 158.4
    assert parsed["backend"]["cpu_pct"] == 12.5
    assert parsed["backend"]["pids"] == 16
    assert parsed["ml-service"]["ram_mib"] == 1536.0

    inspect_out = "\n".join([
        "/mai_svalka-backend-1|0|false",
        "/mai_svalka-ml-service-1|2|true",
    ])
    insp = parse_docker_inspect_output(inspect_out, services_map)
    assert insp["backend"] == {"container": "mai_svalka-backend-1", "restart_count": 0, "oom_killed": False}
    assert insp["ml-service"] == {"container": "mai_svalka-ml-service-1", "restart_count": 2, "oom_killed": True}


def test_log_classifier_signatures_and_redactions_dedup() -> None:
    assert classify_log_line("WARNING ReadTimeout while fetching url") == "warn"
    assert classify_log_line("ERROR worker failed: AuthKeyDuplicated") == "error"
    sig = log_signature("2026-12-27T10:00:00Z Material 12345 hash deadbeef1234 failed")
    assert "<ts>" in sig and "<hex>" in sig and "N" in sig

    raw_logs = "\n".join([
        "worker-1 | 2026-12-27T10:00:01Z INFO Материал 10: clean (redactions=4, preview=ready/3)",
        "worker-bulk-1 | 2026-12-27T10:00:02Z INFO Материал 11: clean (redactions=0, preview=ready/1)",
        "worker-bulk-1 | 2026-12-27T10:00:03Z INFO Материал 12: clean (redactions=2, preview=ready/2)",
        "scraper-1 | 2026-12-27T10:00:04Z ERROR AuthKeyDuplicated in session",
        "backend-1 | 2026-12-27T10:00:05Z INFO redactions=99 should_be_ignored_not_worker",
    ])
    seen: set = set()
    groups: dict = {}
    clf = LogClassifier()
    res1 = clf.analyze_output(raw_logs, seen, groups)
    assert res1["errors"] == 1
    assert res1["redactions_events"] == 2
    assert res1["redactions_sum"] == 6
    assert res1["redactions_avg"] == 3.0
    assert res1["auth_key_duplicated"] is True

    # Повторное пересекающееся окно не должно задваивать redactions
    res2 = clf.analyze_output(raw_logs, seen, groups)
    assert res2["errors"] == 0
    assert res2["redactions_events"] == 0
    assert res2["redactions_sum"] == 0


def test_rescrape_budget_tracker_across_msk_midnight() -> None:
    baseline = {"redis": {"day_msk": "2026-12-27", "quotas": {"yuan": "1.20", "live_yuan": "0.10", "text_calls": "50", "vision_calls": "10"}}}
    ticks = [
        {"redis": {"day_msk": "2026-12-27", "quotas": {"yuan": "3.50", "live_yuan": "0.25", "text_calls": "140", "vision_calls": "30"}}},
        # Полночь МСК -> сброс счётчиков в Redis, начинается новый день
        {"redis": {"day_msk": "2026-12-28", "quotas": {"yuan": "0.80", "live_yuan": "0.05", "text_calls": "35", "vision_calls": "8"}}},
        {"redis": {"day_msk": "2026-12-28", "quotas": {"yuan": "4.20", "live_yuan": "0.15", "text_calls": "180", "vision_calls": "42"}}},
        {"redis": {"day_msk": "2026-12-29", "quotas": {"yuan": "1.30", "live_yuan": "0.00", "text_calls": "45", "vision_calls": "12"}}},
    ]
    tracker = RescrapeBudgetTracker.from_snapshots(baseline, ticks, yuan_to_rub=12.0)
    summary = tracker.summary()
    assert summary["days_count"] == 3
    assert summary["total_yuan"] == pytest.approx(9.0)
    assert summary["total_live_yuan"] == pytest.approx(0.40)
    assert summary["total_all_yuan"] == pytest.approx(9.40)
    assert summary["total_rub"] == pytest.approx(108.0)
    assert summary["total_all_rub"] == pytest.approx(112.8)
    assert summary["total_text_calls"] == 365
    assert summary["total_vision_calls"] == 84


def test_alert_triggers_and_telegram_cooldown() -> None:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    prev = {"stats": {"worker": {"restart_count": 0, "oom_killed": False}}}
    stale_tick = (now - timedelta(minutes=20)).isoformat()
    snap = {
        "time_utc": now.isoformat(),
        "stats": {
            "worker": {"restart_count": 1, "oom_killed": True},
        },
        "health": {
            "backend": {"status": 503, "error": "down"},
            "scraper": {"last_tick": stale_tick, "pipeline_held": True, "telegram_held": False},
        },
        "db": {
            "outbox_by_status": {"dead": 2},
            "materials_by_status": {"failed": 15},
            "sanitization_telemetry": {
                "total_files": 100, "clean_or_skipped": 80,
                "legacy_ratio": 0.15, "redacted_ratio": 0.72,
            },
        },
        "redis": {"day_msk": "2026-12-27", "quotas": {"yuan": "3.5"}},
        "logs": {"auth_key_duplicated": True},
    }
    ticks = [{"health": {"scraper": {"pipeline_held": True, "telegram_held": False}}} for _ in range(5)]
    events = evaluate_alerts(
        snap, prev_snapshot=prev, ticks=ticks, interval_minutes=10, max_daily_yuan=4.0
    )
    sigs = {e.signature for e in events}
    assert {
        "oom:worker", "restart:worker", "backend_unhealthy", "scraper_tick_stale",
        "lock_held:pipeline.lock", "outbox_dead", "materials_failed_high",
        "sanitizer_legacy_high", "sanitizer_redacted_high",
        "llm_budget_85pct:2026-12-27", "auth_key_duplicated",
    }.issubset(sigs)

    sent_payloads: list[tuple[str, str]] = []
    sender = TelegramAlertSender(
        "tok", "123", cooldown_minutes=30.0,
        transport=lambda cid, text: (sent_payloads.append((cid, text)) or (200, "ok")),
    )
    first = sender.send_alerts([AlertEvent("oom:worker", "critical", "oom")], now_mono=1000.0)
    assert first == ["oom:worker"]
    # Через 10 мин (600с < 1800с) — заблокировано cooldown
    blocked = sender.send_alerts([AlertEvent("oom:worker", "critical", "oom")], now_mono=1600.0)
    assert blocked == []
    # Через 31 мин (1860с >= 1800с) — снова отправляется
    again = sender.send_alerts([AlertEvent("oom:worker", "critical", "oom")], now_mono=2860.0)
    assert again == ["oom:worker"]


def test_report_markdown_utf8_no_bom_lf_and_single_tick_cli(tmp_path: Path, monkeypatch) -> None:
    assert "sanitization_note IN ('scan_ocr_redacted', 'ocr_fallback_clean')" in TICK_SQL_TEMPLATE
    assert "subject_id = 24" in TICK_SQL_TEMPLATE
    assert "origin_institute_id IS NULL" in TICK_SQL_TEMPLATE

    report_path = tmp_path / "docs" / "audits" / "soak_run_report.md"
    out_dir = tmp_path / "soak_logs"

    monkeypatch.setattr(soak_monitor, "discover_services", lambda _d: {"backend": "b1"})
    monkeypatch.setattr(soak_monitor, "collect_stats", lambda _d, _m: {"backend": {"ram_mib": 150.0, "cpu_pct": 1.0, "pids": 8, "restart_count": 0, "oom_killed": False}})
    monkeypatch.setattr(soak_monitor, "collect_health", lambda _b, _s: {"backend": {"status": 200}, "scraper": {"last_tick": "2026-12-27T10:00:00+00:00"}})
    monkeypatch.setattr(soak_monitor, "collect_db", lambda _d, _s, **kw: {
        "materials_total": 10, "materials_by_moderation": {"approved": 8, "pending": 2, "rejected": 0},
        "materials_by_status": {"ready": 10}, "sanitization_by_status": {"clean": 8, "legacy": 2},
        "sanitization_telemetry": {"total_files": 10, "clean_or_skipped": 8, "legacy_count": 2, "legacy_ratio": 0.2, "redacted_count": 2, "redacted_ratio": 0.25},
        "queue_by_adapter": {"telegram": 5, "edu_archive": 5}, "outbox_by_status": {"done": 4},
        "anomalies": {},
    })
    monkeypatch.setattr(soak_monitor, "collect_redis", lambda _d: {"day_msk": "2026-12-27", "queues": {"celery": 0, "high": 0, "bulk": 0}, "quotas": {"yuan": "0.5", "text_calls": "10", "vision_calls": "2"}, "rl_keys": 0})
    monkeypatch.setattr(soak_monitor, "collect_minio", lambda _d: {"objects": 8, "orphans": 0, "missing": 0})
    monkeypatch.setattr(soak_monitor, "collect_logs", lambda _d, _m, _s, _g: {"errors": 0, "warnings": 0, "samples": [], "groups_total": 0, "redactions_events": 1, "redactions_sum": 3, "redactions_avg": 3.0, "auth_key_duplicated": False})

    rc = soak_monitor.main([
        "--rescrape-soak",
        "--duration-minutes", "0",
        "--interval-minutes", "10",
        "--compose-dir", str(tmp_path),
        "--out-dir", str(out_dir),
        "--report-path", str(report_path),
    ])
    assert rc == 0
    raw = report_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert "BinarySanitizer" in text
    assert "scraped_items_queue" in text
    assert "llm_budget:*" in text

    # X-Ray JSONL содержит массив tick_materials
    xray_jsonl = report_path.parent / "soak_xray_ticks.jsonl"
    assert xray_jsonl.is_file()
    xray_row = json.loads(xray_jsonl.read_text(encoding="utf-8").splitlines()[-1])
    assert isinstance(xray_row.get("tick_materials"), list)

    # Проверка совместимости фасада soak_soft_reset.py (APPLY_SQL + reset helpers)
    assert "last_crawled_at = '1970-01-01 00:00:00+00'::timestamptz" in soak_soft_reset.APPLY_SQL
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    new_sched, removed, kept = reset_scheduler_state({"last_full_sync_at": "x", "tg_discovery_cooldown_until": future_iso})
    assert "last_full_sync_at" in removed and "last_full_sync_at" not in new_sched
    assert kept == future_iso
    tg_new, tg_ch = reset_tg_checkpoint({"channels": {"@mai": {"last_msg_id": 500, "documents": ["d1"]}}})
    assert tg_ch == [{"channel": "@mai", "old_last_msg_id": 500}]
    assert tg_new["channels"]["@mai"]["last_msg_id"] == 0
    assert tg_new["channels"]["@mai"]["documents"] == ["d1"]
    assert isinstance(SoakMarkdownReporter().render({"run_id": "x"}), str)
    assert json.loads(json.dumps({"ok": True}))["ok"] is True
