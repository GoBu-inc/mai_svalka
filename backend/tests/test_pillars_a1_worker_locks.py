"""Регрессионные тесты Package A.1 (B1.1–B1.7): воркер, локи, .doc и Outbox.

Автономный сьют без обязательной живой БД, MinIO, Redis или LibreOffice.
Запуск:
  docker compose exec -T backend python -m tests.test_pillars_a1_worker_locks
  docker compose exec -T backend pytest tests/test_pillars_a1_worker_locks.py -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

from app import config, llm_budget, worker, worker_locks, worker_pipeline, worker_pipeline_helpers, worker_sanitization  # noqa: E402
from app.repositories import variant_folder_merge_ops, variant_folder_repo  # noqa: E402
from app.services import binary_sanitizer, outbox, variant_folder_service, worker_doc_convert  # noqa: E402


def test_b1_1_upgraded_clean_reindex_guard() -> None:
    official_no_legacy = {"id": 10, "sanitization_status": "skipped_official", "legacy_storage_key": None}
    assert not worker_pipeline_helpers.is_upgraded_clean_reindex(
        {"moderation_status": "approved", "title_source": "llm"},
        needs_sanitize=False,
        file_rec=official_no_legacy,
        media_tagged=False,
        kind="pdf",
    )
    raw_with_legacy = {"id": 11, "sanitization_status": "clean", "legacy_storage_key": "legacy/11.pdf"}
    for bad_ts in ("", "raw", "filename"):
        assert not worker_pipeline_helpers.is_upgraded_clean_reindex(
            {"moderation_status": "approved", "title_source": bad_ts},
            needs_sanitize=False,
            file_rec=raw_with_legacy,
            media_tagged=False,
            kind="pdf",
        )
    assert worker_pipeline_helpers.is_upgraded_clean_reindex(
        {"moderation_status": "approved", "title_source": "llm"},
        needs_sanitize=False,
        file_rec=raw_with_legacy,
        media_tagged=False,
        kind="pdf",
    )


def test_b1_2_worker_locks_and_split_brain() -> None:
    assert worker_locks.file_lock_key(42, None) == "lock:mat:42"
    assert worker_locks.file_lease_key(None, material_id=42) == "lease:mat:42"
    assert worker_locks.file_lock_key(42, 7) == "lock:index_file:42:7"
    assert worker_locks.file_lease_key(7, material_id=42) == "lease:index_file:7"

    # Pre-M4 fallback: не трогает sanitization_note и использует 2-arg advisory lock (1, fid)
    seen_ns: list[int] = []
    seen_sql: list[str] = []

    class _PreM4Conn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            seen_sql.append(sql)
            if "information_schema.columns" in sql:
                return SimpleNamespace(scalar=lambda: 0)
            if "pg_try_advisory_xact_lock(:ns, :lid)" in sql:
                seen_ns.append(int((params or {})["ns"]))
                return SimpleNamespace(scalar=lambda: True)
            if "FROM material_files mf JOIN materials m" in sql:
                return SimpleNamespace(fetchone=lambda: ("ready", 500.0))
            return SimpleNamespace(fetchone=lambda: None)

    class _PreM4Engine:
        url = "postgresql://test-pre-m4/db"

        @contextmanager
        def begin(self):
            yield _PreM4Conn()

        @contextmanager
        def connect(self):
            yield _PreM4Conn()

    worker_locks.clear_lease_schema_cache()
    try:
        with (
            patch.object(worker_locks, "get_sync_redis", side_effect=ConnectionError("down")),
            patch("app.worker_helpers._db_engine", return_value=_PreM4Engine()),
        ):
            ok, tok, lk = worker_locks.acquire_file_lock(55, 101, "quarantine-raw/101.pdf")
            assert ok is True and tok and tok.startswith("pg:")
            assert seen_ns[-1] == worker_locks.ADVISORY_NS_FILE
            assert all("sanitization_note" not in s for s in seen_sql)
            assert worker_locks.extend_file_lease(101, tok) is True
            worker_locks.release_file_lock(lk, tok, 101)
    finally:
        worker_locks.clear_lease_schema_cache()

    # Split-brain guard: если Redis ожил, но в PG висит активный lease другого воркера -> отказ и cleanup Redis
    class _FakeRedis:
        def __init__(self) -> None:
            self.evals: list[tuple[str, tuple[object, ...]]] = []

        def eval(self, script, numkeys, *args):  # noqa: ANN001
            self.evals.append((str(script), args))
            return 1

    class _PostM4Conn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            if "information_schema.columns" in sql:
                return SimpleNamespace(scalar=lambda: 2)
            if "SELECT processing_lease_token FROM material_files" in sql:
                return SimpleNamespace(fetchone=lambda: ("other-worker-tok",))
            return SimpleNamespace(fetchone=lambda: None)

    class _PostM4Engine:
        url = "postgresql://test-post-m4/db"

        @contextmanager
        def connect(self):
            yield _PostM4Conn()

        @contextmanager
        def begin(self):
            yield _PostM4Conn()

    fake_r = _FakeRedis()
    worker_locks.clear_lease_schema_cache()
    try:
        with (
            patch.object(worker_locks, "get_sync_redis", return_value=fake_r),
            patch("app.worker_helpers._db_engine", return_value=_PostM4Engine()),
        ):
            ok_sb, tok_sb, _ = worker_locks.acquire_file_lock(56, 102, "quarantine-raw/102.pdf")
            assert ok_sb is False and tok_sb is None
            assert len(fake_r.evals) == 3  # acquire + 2 release calls
    finally:
        worker_locks.clear_lease_schema_cache()


def test_b1_3_zero_chunk_and_quarantine_block_variant_merge() -> None:
    merge_calls: list[int] = []
    cleanup_calls: list[tuple[int, int | None, str]] = []
    with (
        patch.object(worker, "_material_context", return_value={"title": "Тест", "moderation_status": "pending", "uploader_kind": "web"}),
        patch.object(worker, "_resolve_file_info", return_value=(201, 1)),
        patch.object(worker, "_material_tags", return_value=["anonymous-source"]),
        patch.object(worker, "_download", return_value=b"text body"),
        patch.object(worker, "_resolve_file_record", return_value={"id": 201, "storage_key": "clean/201.txt", "sanitization_status": "clean"}),
        patch.object(worker, "update_status"),
        patch.object(worker.extractors, "detect_kind", return_value="txt"),
        patch.object(worker.extractors, "extract_text", return_value=("Некоторый текст", None)),
        patch.object(worker, "_index_text", return_value=False),
        patch.object(worker_pipeline_helpers, "process_variant_folder_after_index", side_effect=lambda mid, **_kw: merge_calls.append(mid) or mid),
        patch.object(worker_pipeline, "finalize_terminal_raw_cleanup", side_effect=lambda mid, fid=None, reason="": cleanup_calls.append((mid, fid, reason))),
    ):
        worker_pipeline._process(701, "clean/201.txt", reraise_transient=False)
    assert merge_calls == []
    assert cleanup_calls == [(701, 201, "index_skipped_terminal")]

    # merge_or_assign_variant_folder_sync блокирует chunk_count=0 и карантин ПДн
    class _StateConn:
        def __init__(self, state: dict[str, object]) -> None:
            self.state = state

        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            if "to_regclass" in sql:
                return SimpleNamespace(first=lambda: (None,))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: self.state))

    class _StateEngine:
        def __init__(self, state: dict[str, object]) -> None:
            self.state = state

        @contextmanager
        def connect(self):
            yield _StateConn(self.state)

        @contextmanager
        def begin(self):
            yield _StateConn(self.state)

    with patch.object(variant_folder_repo, "acquire_series_lock_sync", side_effect=AssertionError("should not acquire lock")):
        assert variant_folder_service.merge_or_assign_variant_folder_sync(
            _StateEngine({"id": 702, "moderation_status": "approved", "moderation_note": None, "chunk_count": 0, "first_sanitization_status": "clean"}),
            702,
        ) == 702
        assert variant_folder_service.merge_or_assign_variant_folder_sync(
            _StateEngine({"id": 703, "moderation_status": "pending", "moderation_note": "Карантин ПДн: residual_pii", "chunk_count": 5, "first_sanitization_status": "clean"}),
            703,
        ) == 703


def test_b1_4_per_file_raw_cleanup() -> None:
    files = {
        301: {"id": 301, "storage_key": "clean/301.pdf", "raw_storage_key": "quarantine-raw/301.pdf", "sanitization_status": "clean"},
        302: {"id": 302, "storage_key": "clean/302.pdf", "raw_storage_key": "quarantine-raw/302.pdf", "sanitization_status": "clean"},
    }
    staged: list[str] = []

    class _CleanupConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            p = dict(params or {})
            if "SELECT count(*) FROM material_files" in sql:
                return SimpleNamespace(scalar=lambda: len(files))
            if "SELECT id, storage_key, raw_storage_key FROM material_files" in sql:
                fid = p.get("fid")
                rows = [
                    (f["id"], f["storage_key"], f["raw_storage_key"])
                    for f in files.values()
                    if (fid is None or f["id"] == fid) and f["raw_storage_key"]
                ]
                return SimpleNamespace(fetchall=lambda: rows)
            if "UPDATE material_files SET raw_storage_key = NULL" in sql:
                files[int(p["fid"])]["raw_storage_key"] = None
            if "INSERT INTO outbox_events" in sql and params:
                staged.append(json.loads(params["payload"])["storage_key"])
            return SimpleNamespace(fetchall=lambda: [])

    conn = _CleanupConn()
    assert variant_folder_merge_ops._stage_merged_raw_cleanup_sync(conn, 800, file_id=None) == []
    assert worker_locks.cleanup_raw_storage_keys_sync(conn, 800, file_id=None) == []
    assert staged == []

    res = variant_folder_merge_ops._stage_merged_raw_cleanup_sync(conn, 800, file_id=301)
    assert res == ["quarantine-raw/301.pdf"]
    assert files[301]["raw_storage_key"] is None
    assert files[302]["raw_storage_key"] == "quarantine-raw/302.pdf"


def test_b1_5_doc_convert_env_and_oom_reraise() -> None:
    # 1) Без soffice счётчик попыток в Redis не увеличивается
    incr_calls: list[str] = []
    with (
        patch.object(worker_doc_convert.shutil, "which", return_value=None),
        patch.object(worker_doc_convert, "_increment_doc_attempts", side_effect=lambda fid: incr_calls.append(str(fid))),
    ):
        try:
            worker_doc_convert.convert_legacy_doc_to_pdf(b"docdata", file_id=501)
            raise AssertionError("expected DocConversionError")
        except worker_doc_convert.DocConversionError:
            pass
    assert incr_calls == []

    # 2) TMPDIR и XDG_CONFIG_HOME передаются в env, при успехе счётчик сбрасывается
    captured_env: dict[str, str] = {}
    reset_calls: list[int] = []

    class _FakeProc:
        pid = 999999

        def __init__(self, cmd, env=None, **_kw) -> None:
            captured_env.update(env or {})
            out_dir = Path(cmd[cmd.index("--outdir") + 1])
            (out_dir / "lo_out.pdf").write_bytes(b"%PDF-1.4 ok")

        def poll(self):
            return 0

        def wait(self, timeout=None):  # noqa: ARG002
            return 0

    with (
        patch.object(worker_doc_convert.shutil, "which", return_value="/usr/bin/soffice"),
        patch.object(worker_doc_convert, "_increment_doc_attempts"),
        patch.object(worker_doc_convert, "_reset_doc_attempts", side_effect=lambda fid: reset_calls.append(fid)),
        patch.object(worker_doc_convert.subprocess, "Popen", _FakeProc),
    ):
        pdf = worker_doc_convert.convert_legacy_doc_to_pdf(b"docdata", file_id=502)
    assert pdf.startswith(b"%PDF")
    assert "/tmp/lo_tmp_" in captured_env.get("TMPDIR", "")
    assert captured_env.get("XDG_CONFIG_HOME", "").endswith("/xdg")
    assert reset_calls == [502]

    # 3) Timeout/OOM вызывает proc.wait(timeout=3) и пробрасывается из BinarySanitizer.sanitize
    wait_calls: list[object] = []

    class _HangProc:
        pid = 999998

        def poll(self):
            return None

        def kill(self):
            return None

        def wait(self, timeout=None):
            wait_calls.append(timeout)
            return -9

    with (
        patch.object(worker_doc_convert.shutil, "which", return_value="/usr/bin/soffice"),
        patch.object(worker_doc_convert, "_increment_doc_attempts"),
        patch.object(worker_doc_convert, "_sum_pgid_rss_kib", return_value=0),
        patch.object(worker_doc_convert.subprocess, "Popen", return_value=_HangProc()),
        patch.object(worker_doc_convert.time, "monotonic", side_effect=[0.0, 0.0, 100.0]),
    ):
        try:
            worker_doc_convert.convert_legacy_doc_to_pdf(b"docdata", file_id=503, timeout_sec=5)
            raise AssertionError("expected DocConversionOomOrTimeout")
        except worker_doc_convert.DocConversionOomOrTimeout:
            pass
    assert 3 in wait_calls

    ole_doc = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32 + b"WordDocument"
    with patch.object(binary_sanitizer, "convert_legacy_doc_to_pdf", side_effect=worker_doc_convert.DocConversionOomOrTimeout("oom")):
        try:
            binary_sanitizer.BinarySanitizer.sanitize(ole_doc, filename="lab.doc", anonymous=True, file_id=504)
            raise AssertionError("expected DocConversionOomOrTimeout from sanitize_binary")
        except worker_doc_convert.DocConversionOomOrTimeout:
            pass


def test_b1_6_outbox_dedup_by_file_id_and_claim_timeout() -> None:
    k1 = outbox.index_dedup_key(77, "clean/shared.pdf", file_id=11)
    k2 = outbox.index_dedup_key(77, "clean/shared.pdf", file_id=12)
    assert k1 == "index:77:file:11" and k2 == "index:77:file:12" and k1 != k2
    assert "WHERE outbox_events.status <> 'claimed'" in str(outbox._UPSERT_INDEX_SQL)
    assert config.Settings().outbox_claim_timeout_seconds == 180


def test_b1_7_clean_fallback_file_id_and_soft_time_limit() -> None:
    captured_sql: list[tuple[str, dict[str, object]]] = []

    class _FbConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            captured_sql.append((" ".join(str(stmt).split()), dict(params or {})))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: None))

    class _FbEngine:
        @contextmanager
        def begin(self):
            yield _FbConn()

    with patch.object(worker, "_db_engine", return_value=_FbEngine()):
        worker_sanitization._resolve_clean_fallback_record(99, "quarantine-raw/x.pdf", file_id=444)
    assert captured_sql and "AND id = :fid" in captured_sql[0][0]
    assert captured_sql[0][1]["fid"] == 444

    # SoftTimeLimitExceeded с 0 чанков при approved переводит в pending + failed
    mod_updates: list[tuple[int, str]] = []
    status_updates: list[tuple[int, str]] = []

    class _StlConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            return SimpleNamespace(fetchone=lambda: ("approved", 0))

    class _StlEngine:
        @contextmanager
        def begin(self):
            yield _StlConn()

    with (
        patch.object(worker, "_db_engine", return_value=_StlEngine()),
        patch.object(worker, "_set_moderation_status", side_effect=lambda mid, st, _note="": mod_updates.append((mid, st))),
        patch.object(worker, "update_status", side_effect=lambda mid, st, _msg="": status_updates.append((mid, st))),
        patch.object(worker_pipeline_helpers, "finalize_terminal_raw_cleanup"),
    ):
        worker_pipeline_helpers.handle_soft_time_limit_terminal(88, 555, {"moderation_status": "approved"})
    assert mod_updates == [(88, "pending")]
    assert status_updates == [(88, "failed")]


def test_vision_yuan_wired_in_backend_budget() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        cfg = SimpleNamespace(
            redis_url="",
            llm_budget_state=str(Path(tmp) / "budget.json"),
            deepseek_price_cache_hit_per_m=0.1,
            deepseek_price_input_per_m=1.0,
            deepseek_price_output_per_m=4.0,
        )
        u = {"prompt_tokens": 1000, "completion_tokens": 500}
        rec_bg = llm_budget.record_usage(cfg, u, kind="vision")
        assert rec_bg["vision_yuan"] > 0 and rec_bg["vision_yuan"] == rec_bg["yuan"]
        rec_live = llm_budget.record_live_usage(cfg, u, kind="vision")
        assert rec_live["vision_yuan"] == rec_bg["vision_yuan"]
        snap = llm_budget.snapshot(cfg)
        assert round(snap["vision_yuan"], 8) == round(rec_bg["vision_yuan"] * 2, 8)
        assert round(snap["live_yuan"], 8) == round(rec_live["yuan"], 8)


CHECKS = [
    ("b1_1_upgraded_clean_reindex_guard", test_b1_1_upgraded_clean_reindex_guard),
    ("b1_2_worker_locks_and_split_brain", test_b1_2_worker_locks_and_split_brain),
    ("b1_3_zero_chunk_and_quarantine_block_variant_merge", test_b1_3_zero_chunk_and_quarantine_block_variant_merge),
    ("b1_4_per_file_raw_cleanup", test_b1_4_per_file_raw_cleanup),
    ("b1_5_doc_convert_env_and_oom_reraise", test_b1_5_doc_convert_env_and_oom_reraise),
    ("b1_6_outbox_dedup_by_file_id_and_claim_timeout", test_b1_6_outbox_dedup_by_file_id_and_claim_timeout),
    ("b1_7_clean_fallback_file_id_and_soft_time_limit", test_b1_7_clean_fallback_file_id_and_soft_time_limit),
    ("vision_yuan_wired_in_backend_budget", test_vision_yuan_wired_in_backend_budget),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
