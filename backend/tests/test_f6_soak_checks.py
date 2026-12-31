"""Автономные юнит-тесты порогов и KPI-проверок `scripts/soak/rescrape_checks.py` (Milestone 5B)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path


def _find_repo_root() -> Path | None:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "scripts" / "soak" / "rescrape_checks.py").is_file():
            return candidate
    return None


REPO_ROOT = _find_repo_root()
if REPO_ROOT is not None and str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


@unittest.skipIf(REPO_ROOT is None, "каталог scripts/ не смонтирован в окружение")
class RescrapeChecksThresholdsTest(unittest.TestCase):
    def setUp(self) -> None:
        from soak.rescrape_checks import evaluate_alerts, evaluate_rescrape_kpis

        self.evaluate_alerts = evaluate_alerts
        self.evaluate_rescrape_kpis = evaluate_rescrape_kpis

    def test_redacted_ratio_threshold_lowered_to_025(self) -> None:
        snap_ok = {
            "db": {
                "sanitization_telemetry": {
                    "total_files": 100,
                    "clean_or_skipped": 100,
                    "legacy_ratio": 0.0,
                    "redacted_ratio": 0.24,
                },
            }
        }
        sigs_ok = {e.signature for e in self.evaluate_alerts(snap_ok)}
        self.assertNotIn("sanitizer_redacted_high", sigs_ok)

        snap_warn = {
            "db": {
                "sanitization_telemetry": {
                    "total_files": 100,
                    "clean_or_skipped": 100,
                    "legacy_ratio": 0.0,
                    "redacted_ratio": 0.26,
                },
            }
        }
        events = self.evaluate_alerts(snap_warn)
        sigs_warn = {e.signature for e in events}
        self.assertIn("sanitizer_redacted_high", sigs_warn)
        msg = next(e.message for e in events if e.signature == "sanitizer_redacted_high")
        self.assertIn("25%", msg)

    def test_pre_rescrape_zero_rows_does_not_false_alert(self) -> None:
        snap_empty = {
            "db": {
                "materials_by_moderation": {"approved": 0, "pending": 0, "rejected": 0},
                "materials_approved_zero_chunks": 0,
                "materials_approved_subject_null": 0,
                "materials_approved_origin_inst_null": 0,
                "materials_approved_semester_set": 0,
                "anomalies": {"needs_rename": 0},
                "sanitization_telemetry": {
                    "total_files": 0,
                    "clean_or_skipped": 0,
                    "legacy_ratio": 0.0,
                    "redacted_ratio": 0.0,
                },
                "unmapped_subject_candidates": {"total": 0, "pending": 0, "mapped": 0, "ignored": 0},
                "tg_media_retries": {"total": 0, "pending": 0, "done": 0, "dead": 0},
                "web_sources_frozen": 0,
            }
        }
        self.assertEqual(self.evaluate_alerts(snap_empty), [])
        kpi = self.evaluate_rescrape_kpis(snap_empty)
        self.assertTrue(kpi["available"])
        self.assertIsNone(kpi["checks"]["subject_null_ratio"]["passed"])
        self.assertIsNone(kpi["checks"]["redacted_ratio"]["passed"])
        self.assertTrue(kpi["checks"]["approved_zero_chunks"]["passed"])
        self.assertTrue(kpi["checks"]["needs_rename"]["passed"])

    def test_target_kpi_alerts_trigger_on_violations(self) -> None:
        snap_bad = {
            "db": {
                "materials_by_moderation": {"approved": 100, "pending": 5, "rejected": 0},
                "materials_approved_zero_chunks": 2,
                "materials_approved_subject_null": 6,
                "materials_approved_origin_inst_null": 12,
                "materials_approved_semester_set": 30,
                "anomalies": {"needs_rename": 3},
                "sanitization_telemetry": {
                    "total_files": 100,
                    "clean_or_skipped": 100,
                    "legacy_ratio": 0.0,
                    "redacted_ratio": 0.30,
                },
                "unmapped_subject_candidates": {"total": 4, "pending": 3, "mapped": 1, "ignored": 0},
                "tg_media_retries": {"total": 5, "pending": 1, "done": 2, "dead": 2},
                "web_sources_frozen": 1,
            }
        }
        events = self.evaluate_alerts(snap_bad)
        sigs = {e.signature for e in events}
        self.assertEqual(
            sigs,
            {
                "sanitizer_redacted_high",
                "approved_zero_chunks",
                "approved_subject_null_high",
                "approved_origin_inst_null_high",
                "approved_semester_low",
                "needs_rename_nonzero",
                "tg_media_retries_dead",
            },
        )
        crit = [e.signature for e in events if e.severity == "critical"]
        self.assertEqual(crit, ["approved_zero_chunks"])

        kpi = self.evaluate_rescrape_kpis(snap_bad)
        for name in (
            "redacted_ratio",
            "approved_zero_chunks",
            "subject_null_ratio",
            "origin_inst_null_ratio",
            "semester_set_ratio",
            "needs_rename",
        ):
            self.assertFalse(kpi["checks"][name]["passed"], name)
        self.assertEqual(kpi["info"]["unmapped_subject_candidates"]["pending"], 3)
        self.assertEqual(kpi["info"]["tg_media_retries"]["dead"], 2)
        self.assertEqual(kpi["info"]["web_sources_frozen"], 1)

    def test_target_kpi_passes_when_within_bounds(self) -> None:
        snap_good = {
            "db": {
                "materials_by_moderation": {"approved": 100, "pending": 0, "rejected": 0},
                "materials_approved_zero_chunks": 0,
                "materials_approved_subject_null": 4,
                "materials_approved_origin_inst_null": 9,
                "materials_approved_semester_set": 45,
                "anomalies": {"needs_rename": 0},
                "sanitization_telemetry": {
                    "total_files": 100,
                    "clean_or_skipped": 100,
                    "legacy_ratio": 0.0,
                    "redacted_ratio": 0.18,
                },
                "unmapped_subject_candidates": {"total": 2, "pending": 0, "mapped": 2, "ignored": 0},
                "tg_media_retries": {"total": 3, "pending": 0, "done": 3, "dead": 0},
                "web_sources_frozen": 1,
            }
        }
        self.assertEqual(self.evaluate_alerts(snap_good), [])
        kpi = self.evaluate_rescrape_kpis(snap_good)
        for name, item in kpi["checks"].items():
            self.assertTrue(item["passed"], f"{name}: {item}")

    def test_build_summary_markdown_empty_and_with_groups_and_activity(self) -> None:
        from soak.report_md import build_summary_markdown

        empty_md = build_summary_markdown({})
        self.assertIn("## 4. Ошибки и предупреждения", empty_md)
        self.assertIn("Ошибок и предупреждений в логах за прогон не найдено.", empty_md)
        self.assertIn("## 5. Активность за прогон", empty_md)
        self.assertIn("## 6. Телеметрия BinarySanitizer", empty_md)

        state = {
            "run_id": "test_5b",
            "args": {"rescrape_soak": True, "interval_minutes": 10, "duration_minutes": 60, "yuan_to_rub": 12.0},
            "baseline": {
                "time_utc": "2026-12-30T10:00:00+00:00",
                "db": {"materials_total": 0},
            },
            "ticks": [
                {
                    "time_utc": "2026-12-30T10:10:00+00:00",
                    "db": {
                        "materials_total": 100,
                        "materials_by_moderation": {"approved": 100, "pending": 0, "rejected": 0},
                        "materials_approved_zero_chunks": 0,
                        "materials_approved_subject_null": 2,
                        "materials_approved_origin_inst_null": 5,
                        "materials_approved_semester_set": 60,
                        "anomalies": {"needs_rename": 0},
                        "sanitization_telemetry": {
                            "total_files": 100,
                            "clean_or_skipped": 100,
                            "legacy_count": 0,
                            "legacy_ratio": 0.0,
                            "redacted_count": 15,
                            "redacted_ratio": 0.15,
                        },
                        "unmapped_subject_candidates": {"total": 2, "pending": 1, "mapped": 1, "ignored": 0},
                        "tg_media_retries": {"total": 1, "pending": 0, "done": 1, "dead": 0},
                        "web_sources_frozen": 1,
                        "new_discovered_since": [{"id": 1, "source_type": "github", "status": "approved", "identifier": "mai/lab"}],
                        "new_materials_since": [{"id": 10, "status": "ready", "moderation_status": "approved", "title": "Лабораторная 1"}],
                        "crawl_runs_errors_since": [{"id": 7, "source_id": 3, "status": "partial", "error_summary": "timeout"}],
                    },
                    "redis": {"day_msk": "2026-12-30", "queues": {"celery": 0, "high": 0, "bulk-fast": 1, "bulk": 0}, "quotas": {"yuan": "0.1"}},
                    "logs": {"redactions_events": 1, "redactions_sum": 2},
                }
            ],
            "groups": {
                "err1": {"severity": "error", "service": "worker", "count": 2, "first_ts": "10:01", "last_ts": "10:02", "sample": "boom"},
                "warn1": {"severity": "warn", "service": "scraper", "count": 3, "first_ts": "10:03", "last_ts": "10:04", "sample": "retry"},
            },
        }
        full_md = build_summary_markdown(state)
        self.assertIn("Итого: error-групп **1** (строк 2), warn-групп **1** (строк 3).", full_md)
        self.assertIn("| worker | 2 | 10:01 | 10:02 | `boom` |", full_md)
        self.assertIn("| scraper | 3 | 10:03 | 10:04 | `retry` |", full_md)
        self.assertIn("#1 [github/approved] `mai/lab`", full_md)
        self.assertIn("#10 [ready/approved] Лабораторная 1", full_md)
        self.assertIn("run #7 source=3 status=partial: timeout", full_md)
        self.assertEqual(full_md.count("### 6e. Целевые KPI и счётчики M3"), 1)
        self.assertIn("`redacted_ratio`: value=`0.15`, target=`< 0.20 (alert > 0.25)`, status=`PASS`", full_md)
        self.assertIn("`web_sources_frozen`: `1`", full_md)

    def test_small_sample_suppresses_ratio_alerts_and_lock_held_uses_current_streak(self) -> None:
        # N < 20 не должно поднимать процентные/долевые алерты при старте с 0 материалов
        snap_small = {
            "db": {
                "materials_by_moderation": {"approved": 10, "pending": 0, "rejected": 0},
                "materials_approved_zero_chunks": 0,
                "materials_approved_subject_null": 5,
                "materials_approved_origin_inst_null": 5,
                "materials_approved_semester_set": 1,
                "anomalies": {"needs_rename": 0},
                "sanitization_telemetry": {
                    "total_files": 10,
                    "clean_or_skipped": 10,
                    "legacy_ratio": 0.50,
                    "redacted_ratio": 0.60,
                },
            }
        }
        self.assertEqual(self.evaluate_alerts(snap_small), [])

        # Исторический всплеск удержания лока, завершившийся до текущего тика, не должен залипать
        ticks_released = [
            {"health": {"scraper": {"telegram_held": True}}} for _ in range(6)
        ] + [{"health": {"scraper": {"telegram_held": False}}}]
        sigs_released = {
            e.signature
            for e in self.evaluate_alerts(
                ticks_released[-1], ticks=ticks_released, interval_minutes=10
            )
        }
        self.assertNotIn("lock_held:telegram.lock", sigs_released)

        # Текущее непрерывное удержание > 45 мин по-прежнему срабатывает
        ticks_active = [
            {"health": {"scraper": {"telegram_held": False}}},
            *({"health": {"scraper": {"telegram_held": True}}} for _ in range(5)),
        ]
        sigs_active = {
            e.signature
            for e in self.evaluate_alerts(
                ticks_active[-1], ticks=ticks_active, interval_minutes=10
            )
        }
        self.assertIn("lock_held:telegram.lock", sigs_active)


if __name__ == "__main__":
    unittest.main()
