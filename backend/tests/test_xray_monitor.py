"""Unit-тесты X-Ray монитора (`scripts/soak/xray_*.py` и `collectors.py` G1).

Совместим с `python -m unittest backend/tests/test_xray_monitor.py -v` на хосте
и с `pytest` (при отсутствии `scripts/` внутри контейнера корректно пропускается).
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


def _find_repo_root() -> Path | None:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "scripts" / "soak" / "xray_anomalies.py").is_file():
            return candidate
    return None


REPO_ROOT = _find_repo_root()
if REPO_ROOT is not None:
    _SCRIPTS_DIR = str(REPO_ROOT / "scripts")
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)


@unittest.skipIf(REPO_ROOT is None, "каталог scripts/ не смонтирован в окружение")
class TestXrayMonitor(unittest.TestCase):
    def test_xray_sql_readonly_and_pii_masking(self) -> None:
        from soak import xray_sql

        self.assertIn("SET default_transaction_read_only = on;", xray_sql.XRAY_SQL_SCRIPT)
        self.assertIn("unmapped_subject_candidates", xray_sql.XRAY_SQL_SCRIPT)
        self.assertIn("tg_media_retries", xray_sql.XRAY_SQL_SCRIPT)
        self.assertIn("interval '20 minutes'", xray_sql.XRAY_SQL_SCRIPT)
        self.assertIn("NOT IN ('manual_review', 'failed')", xray_sql.XRAY_SQL_SCRIPT)
        self.assertIn(r"'\[\s*скрыто\s*\]'", xray_sql.XRAY_SQL_SCRIPT)
        self.assertNotIn(r"'\\[\\s*скрыто\\s*\\]'", xray_sql.XRAY_SQL_SCRIPT)

        masked = xray_sql.mask_no_pii("Пишите user.name@mail.ru или +7 999 123-45-67")
        self.assertNotIn("user.name@mail.ru", masked)
        self.assertNotIn("999", masked)
        self.assertIn("[email]", masked)
        self.assertIn("[phone]", masked)

        payload = xray_sql.sanitize_xray_payload(
            {
                "tick_materials": [
                    {
                        "id": 10,
                        "raw_title": "ivan@gmail.com",
                        "title": "Лабораторная 1",
                        "moderation_note": "+7 916 111-22-33",
                        "source_url": "https://disk.yandex.ru/d/abc?token=secret123",
                    }
                ]
            }
        )
        row = payload["tick_materials"][0]
        self.assertNotIn("token=", row["source_url"])
        self.assertNotIn("ivan@gmail.com", row["raw_title"])
        self.assertNotIn("916", row["moderation_note"])

        fake_json = json.dumps({"cursor": {"max_material_id": 5}, "tick_materials": []})
        with patch.object(xray_sql, "compose_cmd", return_value=(0, f"SET\n{fake_json}\n", "")):
            res = xray_sql.collect_xray_db(REPO_ROOT, prev_tick_ts="2026-12-31T00:00:00+00:00", last_seen_id=4)
        self.assertEqual(res["cursor"]["max_material_id"], 5)

    def test_xray_collectors_metrics_and_redis(self) -> None:
        from soak import xray_collectors

        prom = "\n".join(
            [
                "# HELP mai_celery_queue_depth depth",
                'mai_celery_queue_depth{queue="high"} 2',
                'mai_celery_queue_depth{queue="bulk-fast"} 17',
                'mai_celery_queue_depth{queue="bulk"} 5',
                'mai_celery_queue_depth{queue="celery"} 1',
                'mai_llm_cost_yuan_total{scope="live"} 0.12500000',
                'mai_llm_cost_yuan_total{scope="bg"} 1.50000000',
                'mai_llm_cost_yuan_total{scope="vision"} 0.37500000',
                'mai_outbox_events{status="pending"} 4',
                'mai_ai_cache_total{result="hit"} 9',
            ]
        )
        parsed = xray_collectors.parse_prometheus_metrics(prom)
        self.assertEqual(parsed["queue_depths"]["bulk-fast"], 17)
        self.assertEqual(parsed["queue_depths"]["celery"], 1)
        self.assertEqual(parsed["llm_cost_yuan"]["vision"], 0.375)
        self.assertEqual(parsed["outbox"]["pending"], 4)
        self.assertEqual(parsed["ai_cache"]["hit"], 9)

        cb_open, cb_rem, _ = xray_collectors._parse_cb_until(str(2000.0), now_ts=1940.0)
        self.assertTrue(cb_open)
        self.assertEqual(cb_rem, 60)
        cb_closed, cb_rem2, _ = xray_collectors._parse_cb_until(str(1900.0), now_ts=1940.0)
        self.assertFalse(cb_closed)
        self.assertEqual(cb_rem2, 0)

        def _fake_compose(_dir, *args, **_kw):
            if "redis-cache" in args:
                if "INFO" in args and "memory" in args:
                    return 0, "used_memory_human:9.50M\nused_memory:9961472\nmaxmemory:134217728\n", ""
                if "INFO" in args and "stats" in args:
                    return 0, "keyspace_hits:80\nkeyspace_misses:20\nevicted_keys:0\n", ""
                if "DBSIZE" in args:
                    return 0, "42", ""
                if "--scan" in args:
                    return 0, "llm_meta:v1:aaa\nllm_meta:v1:bbb\n", ""
            if "redis" in args:
                if "LLEN" in args and "bulk-fast" in args:
                    return 0, "11", ""
                if "LLEN" in args:
                    return 0, "0", ""
                if "GET" in args and "llm_cb:deepseek:until" in args:
                    return 0, "", ""
                if "GET" in args and "vision_yuan" in args[-1]:
                    return 0, "0.42", ""
                if "GET" in args:
                    return 0, "1", ""
                if "--scan" in args:
                    return 0, "", ""
                if "INFO" in args:
                    return 0, "used_memory_human:11.0M\n", ""
            return 0, "", ""

        with patch.object(xray_collectors, "compose_cmd", side_effect=_fake_compose):
            rx = xray_collectors.collect_redis_xray(REPO_ROOT)
        self.assertEqual(rx["queues"]["bulk-fast"], 11)
        self.assertEqual(rx["quotas"]["vision_yuan"], "0.42")
        self.assertEqual(rx["redis_cache"]["llm_meta_keys"], 2)
        self.assertEqual(rx["redis_cache"]["hit_rate"], 0.8)

    def test_xray_anomalies_all_10_flags(self) -> None:
        from soak.xray_anomalies import evaluate_xray_anomalies

        now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        stale_tick = (now - timedelta(seconds=1000)).isoformat()
        fresh_tick = (now - timedelta(seconds=10)).isoformat()

        anomalies = evaluate_xray_anomalies(
            xray_db={
                "anomalies_data": {
                    "approved_zero_chunks_ids": [101],
                    "raw_title_stuck_ids": [102],
                    "bracket_leak_ids": [103],
                    "official_skipped_llm_ids": [104],
                    "drawing_pdf_total": 20,
                    "drawing_stamp_count": 6,
                    "drawing_stamp_ids": [105],
                    "student_zero_redactions_ids": [106],
                    "series_unmerged_collisions": [{"series_key": "var:s1:rgr:abcd", "material_ids": [107, 108]}],
                    "raw_storage_orphan_ids": [109],
                    "frozen_or_dns_sources": [
                        {"id": 11, "name": "Known", "frozen_reason": "nxdomain_auto_frozen", "consecutive_dns_failures": 0},
                        {"id": 12, "name": "NewFail", "frozen_reason": "nxdomain_auto_frozen", "consecutive_dns_failures": 3},
                    ],
                    "tick_files_total": 20,
                    "tick_quarantined_pii_count": 5,
                    "tick_quarantined_pii_ids": [110, 111, 112],
                }
            },
            xray_runtime={
                "redis_xray": {
                    "queues": {"high": 0, "celery": 0, "bulk-fast": 0, "bulk": 0},
                    "deepseek_cb": {"open": True, "remaining_s": 120, "until": "2026-12-31T12:02:00+00:00"},
                },
                "minio_prefixes": {"quarantine_old_1h_count": 2, "quarantine_old_1h_keys": ["quarantine-raw/old.pdf"]},
            },
            health={
                "scraper": {
                    "tg_loop_alive": True,
                    "tg_last_tick": fresh_tick,
                    "github_loop_alive": False,
                    "github_last_tick": fresh_tick,
                    "web_loop_alive": True,
                    "web_last_tick": stale_tick,
                }
            },
            db_snap={"outbox_by_status": {"pending": 0, "claimed": 0}},
            now_utc=now,
            known_frozen_source_ids={11},
        )
        by_code = {a.code: a for a in anomalies}
        expected_codes = {
            "APPROVED_ZERO_CHUNKS",
            "RAW_TITLE_STUCK",
            "BRACKET_LEAK_IN_TITLE",
            "OFFICIAL_SKIPPED_LLM",
            "DRAWING_FALSE_POSITIVE_SPIKE",
            "SERIES_UNMERGED_COLLISION",
            "RAW_STORAGE_ORPHAN",
            "LOOP_DEAD_OR_STALLED",
            "SOURCE_FROZEN_OR_DNS_FAIL",
            "DEEPSEEK_CB_OPEN",
            "QUARANTINE_SPIKE",
        }
        self.assertEqual(set(by_code.keys()), expected_codes)
        self.assertEqual(list(by_code["SOURCE_FROZEN_OR_DNS_FAIL"].ids), [12])
        self.assertEqual(list(by_code["LOOP_DEAD_OR_STALLED"].ids), ["github:alive=False", "web:stale=1000s"])

        # Чистый срез -> 0 аномалий
        clean = evaluate_xray_anomalies(
            xray_db={
                "anomalies_data": {
                    "drawing_pdf_total": 10,
                    "drawing_stamp_count": 1,
                    "tick_files_total": 10,
                    "tick_quarantined_pii_count": 1,
                }
            },
            xray_runtime={"redis_xray": {"deepseek_cb": {"open": False}}, "minio_prefixes": {}},
            health={
                "scraper": {
                    "tg_loop_alive": True, "tg_last_tick": fresh_tick,
                    "github_loop_alive": True, "github_last_tick": fresh_tick,
                    "web_loop_alive": True, "web_last_tick": fresh_tick,
                    "loops_ok": True,
                }
            },
            now_utc=now,
        )
        self.assertEqual(clean, [])

    def test_xray_report_md_and_collectors_g1_redacted_ratio(self) -> None:
        from soak.collectors import TICK_SQL_TEMPLATE
        from soak.xray_report_md import append_xray_tick_jsonl, write_xray_report

        # Проверка G1 исправления redacted_ratio в TICK_SQL_TEMPLATE
        self.assertIn("COALESCE(redactions_count, 0) > 0", TICK_SQL_TEMPLATE)
        self.assertIn("COALESCE((sanitization_meta->>'redactions_count')::int, 0) > 0", TICK_SQL_TEMPLATE)
        self.assertIn("sanitization_note IN ('scan_ocr_redacted', 'ocr_fallback_clean')", TICK_SQL_TEMPLATE)
        self.assertIn("COALESCE(sanitization_note, '') ~* 'redacted|red=[1-9]'", TICK_SQL_TEMPLATE)

        payload = {
            "run_id": "xray_test",
            "tick_index": 1,
            "time_utc": "2026-12-31T03:00:00+00:00",
            "anomalies": [],
            "xray_db": {
                "tick_materials": [
                    {
                        "id": 77,
                        "raw_title": "lab1.pdf",
                        "title": "Лабораторная работа №1",
                        "title_source": "llm",
                        "subject_id": 10,
                        "subject_name": "Физика",
                        "resolve_mode": "exact",
                        "semester": 2,
                        "origin_institute": "И8",
                        "is_folder": False,
                        "files_count": 1,
                        "chunk_count": 4,
                        "status": "ready",
                        "moderation_status": "approved",
                        "adapter_name": "github_mai",
                        "source_name": "GitHub",
                        "files": [
                            {"mode": "vector_pdf", "sanitization_status": "clean", "redactions_count": 2, "source_ext": "pdf", "categories": ["person"]}
                        ],
                    }
                ],
                "sanitizer_summary": {"by_status": {"clean": 1}, "by_mode": [], "doc_conversion": {"total_doc": 0}},
                "sources_matrix": [],
            },
            "xray_runtime": {"backend_ready": {"http_status": 200, "latency_ms": 5}, "redis_xray": {"queues": {}, "redis_cache": {}, "deepseek_cb": {}}},
            "health": {"scraper": {"ok": True, "loops_ok": True}},
            "logs": {"xray_events": {}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "soak_xray_report.md"
            jsonl_path = Path(tmp) / "soak_xray_ticks.jsonl"
            write_xray_report(md_path, payload)
            append_xray_tick_jsonl(jsonl_path, {"tick": 1, "ok": True})
            raw_md = md_path.read_bytes()
            self.assertFalse(raw_md.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw_md)
            txt = raw_md.decode("utf-8")
            self.assertIn("Авто-аномалии качества", txt)
            self.assertIn("Поштучный журнал материалов тика", txt)
            self.assertIn("Лабораторная работа №1", txt)
            self.assertTrue(json.loads(jsonl_path.read_text(encoding="utf-8").strip())["ok"])

    def test_xray_zero_start_guards_and_compact_jsonl(self) -> None:
        from soak.collectors import TICK_SQL_TEMPLATE
        from soak.xray_anomalies import evaluate_xray_anomalies
        from soak.xray_report_md import compact_tick_materials

        # collectors.py: approved_zero_chunks требует status='ready' и возраст >= 20 минут
        self.assertIn(
            "WHERE status = 'ready' AND moderation_status = 'approved' AND COALESCE(chunk_count, 0) = 0 AND created_at < now() - interval '20 minutes'",
            TICK_SQL_TEMPLATE,
        )

        # N < 20 и пауза/активный шаг <= 960s не дают ложных алертов при старте с 0 материалов
        now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        anomalies = evaluate_xray_anomalies(
            xray_db={
                "anomalies_data": {
                    "drawing_pdf_total": 10,
                    "drawing_stamp_count": 5,
                    "tick_files_total": 10,
                    "tick_quarantined_pii_count": 5,
                }
            },
            xray_runtime={"redis_xray": {"deepseek_cb": {"open": False}}, "minio_prefixes": {}},
            health={
                "scraper": {
                    "tg_loop_alive": True,
                    "tg_last_tick": (now - timedelta(seconds=900)).isoformat(),
                    "tg_busy": False,
                    "tg_next_expected_at": (now + timedelta(seconds=60)).isoformat(),
                    "github_loop_alive": True,
                    "github_last_tick": (now - timedelta(seconds=550)).isoformat(),
                    "github_busy": True,
                    "github_step_started_at": (now - timedelta(seconds=400)).isoformat(),
                    "web_loop_alive": True,
                    "web_last_tick": (now - timedelta(seconds=910)).isoformat(),
                    "loops_ok": True,
                }
            },
            now_utc=now,
        )
        self.assertEqual(anomalies, [])

        compact = compact_tick_materials([
            {
                "id": 77,
                "raw_title": "lab1.pdf",
                "title": "Лабораторная работа №1",
                "title_source": "llm",
                "subject_id": 10,
                "subject_name": "Физика",
                "semester": 2,
                "origin_institute": "И8",
                "is_folder": True,
                "files_count": 3,
                "series_key": "var:s10:lab:abc",
                "chunk_count": 12,
                "status": "ready",
                "moderation_status": "approved",
                "adapter_name": "github_mai",
                "source_name": "GitHub",
                "files": [
                    {"mode": "vector_pdf", "sanitization_status": "clean", "redactions_count": 1, "source_ext": "pdf", "categories": ["person"]}
                ],
            }
        ])
        self.assertEqual(len(compact), 1)
        expected_fields = {
            "id", "source", "raw_title", "title", "title_source", "subject",
            "semester", "institute", "is_folder", "files_count", "series_key",
            "chunk_count", "status", "moderation_status", "sanitizer",
        }
        self.assertEqual(set(compact[0].keys()), expected_fields)
        self.assertEqual(compact[0]["id"], 77)
        self.assertEqual(compact[0]["source"], "github_mai:GitHub")
        self.assertEqual(compact[0]["subject"], "#10 Физика")
        self.assertIn("vector_pdf/clean", compact[0]["sanitizer"])


if __name__ == "__main__":
    unittest.main()
