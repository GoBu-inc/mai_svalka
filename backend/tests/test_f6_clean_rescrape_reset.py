"""Автотесты F6-3: `scripts/clean_rescrape_reset.py` (0 мутаций боевой БД)."""
from __future__ import annotations

import hashlib
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import clean_rescrape_reset as crr  # noqa: E402


class FakeResetEnv:
    def __init__(
        self,
        *,
        tables: list[str] | None = None,
        minio_keys: list[str] | None = None,
        bug_attachments: list[str] | None = None,
    ) -> None:
        all_37 = sorted(crr.PRESERVE_FULL | crr.PRESERVE_FILTERED | crr.CLEAN_TABLES)
        self.tables = tables if tables is not None else all_37
        self.minio_keys = minio_keys if minio_keys is not None else [
            "clean/1/a.pdf",
            "quarantine-raw/1/a.pdf",
            "preview/1/p1.webp",
            "0123456789abcdef0123456789abcdef/file.bin",
            "report-attachments/bug_10.png",
        ]
        self.bug_attachments = bug_attachments if bug_attachments is not None else [
            "report-attachments/bug_10.png"
        ]
        self.executed_sql: list[str] = []
        self.deleted_minio: list[str] = []
        self.flushed_cache = False
        self.redis_apply_calls: list[bool] = []

    def get_public_tables(self) -> list[str]:
        return list(self.tables)

    def get_bug_report_attachments(self) -> list[str]:
        return list(self.bug_attachments)

    def get_db_counts(self) -> dict[str, int]:
        return {"materials": 100, "teachers": 200}

    def execute_db_sql(self, sql: str) -> None:
        self.executed_sql.append(sql)

    def list_minio_keys(self) -> list[str]:
        return list(self.minio_keys)

    def delete_minio_keys(self, keys: list[str]) -> int:
        self.deleted_minio.extend(keys)
        return len(keys)

    def flush_redis_cache(self) -> None:
        self.flushed_cache = True

    def clean_redis_main(self, *, apply: bool) -> dict[str, int]:
        self.redis_apply_calls.append(apply)
        return {"queues_deleted": 3 if apply else 0, "rl_singleflight_keys": 5}


def _create_valid_backup_dir(root: Path, *, toc_tables: int = 37) -> None:
    (root / "minio").mkdir(parents=True, exist_ok=True)
    dump = root / "db.dump"
    dump.write_bytes(b"PGDMP_TEST_PAYLOAD_" + b"x" * 2048)

    toc_lines = [f"{i}; 1259 {16000 + i} TABLE public tbl_{i} forum" for i in range(1, toc_tables + 1)]
    toc = root / "db.toc.txt"
    toc.write_text("\n".join(toc_lines) + "\n", encoding="utf-8")

    sample_minio = root / "minio" / "obj.bin"
    sample_minio.write_bytes(b"hello-minio")

    sums_lines: list[str] = []
    for rel in ("db.dump", "db.toc.txt", "minio/obj.bin"):
        digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        sums_lines.append(f"{digest}  {rel}")
    (root / "SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")


def _setup_tmp_state_dir(state_dir: Path, *, cooldown_dt: datetime) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "backup_before_reset").mkdir(exist_ok=True)
    (state_dir / "backup_before_reset" / "keep.txt").write_text("keep", encoding="utf-8")
    (state_dir / "tg_user.session").write_bytes(b"SESSION_BYTES_PROTECTED")
    (state_dir / "tg_session_string.txt").write_text("STRING_SESSION_PROTECTED", encoding="utf-8")
    (state_dir / "tg_session_source.txt").write_text("env", encoding="utf-8")
    (state_dir / "tg_chats.txt").write_text("-100123456\n", encoding="utf-8")

    (state_dir / "tg_sync_checkpoint.json").write_text('{"channels": {"1": 999}}', encoding="utf-8")
    (state_dir / "github_mai_sync_checkpoint.json").write_text('{"done_repos": ["a/b"]}', encoding="utf-8")
    (state_dir / "retro_discover_etags.json").write_text('{"repo": "etag1"}', encoding="utf-8")
    (state_dir / "scheduler_state.json").write_text(
        f'{{"last_full_sync_at": "2026-12-26T00:00:00+00:00", "tg_discovery_cooldown_until": "{cooldown_dt.isoformat()}"}}',
        encoding="utf-8",
    )


class CleanRescrapeResetTests(unittest.TestCase):
    def test_table_partition_is_exact_37_tables(self) -> None:
        self.assertEqual(len(crr.PRESERVE_FULL), 20)
        self.assertEqual(len(crr.PRESERVE_FILTERED), 3)
        self.assertEqual(len(crr.CLEAN_TABLES), 14)
        self.assertEqual(len(crr.PRESERVE_FULL & crr.PRESERVE_FILTERED), 0)
        self.assertEqual(len(crr.PRESERVE_FULL & crr.CLEAN_TABLES), 0)
        self.assertEqual(len(crr.PRESERVE_FILTERED & crr.CLEAN_TABLES), 0)
        self.assertEqual(
            len(crr.PRESERVE_FULL | crr.PRESERVE_FILTERED | crr.CLEAN_TABLES),
            37,
        )

    def test_schema_mismatch_is_fail_closed(self) -> None:
        env = FakeResetEnv(tables=sorted(crr.PRESERVE_FULL | crr.PRESERVE_FILTERED | crr.CLEAN_TABLES) + ["extra_tbl"])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                crr.run_reset(env, state_dir=tmp, apply=False)
            self.assertIn("extra_tbl", str(ctx.exception))
        self.assertEqual(env.executed_sql, [])

    def test_apply_requires_valid_backup_and_sha256sums(self) -> None:
        env = FakeResetEnv()
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir()
            with self.assertRaises(ValueError):
                crr.run_reset(env, state_dir=state_dir, apply=True, backup_dir=None)

            bdir = Path(tmp) / "backup"
            _create_valid_backup_dir(bdir)
            # Портим хеш
            (bdir / "minio" / "obj.bin").write_bytes(b"corrupted")
            with self.assertRaises(ValueError) as ctx:
                crr.run_reset(env, state_dir=state_dir, apply=True, backup_dir=str(bdir))
            self.assertIn("SHA256 mismatch", str(ctx.exception))

            # Невалидный формат строки (1 пробел вместо 2)
            _create_valid_backup_dir(bdir)
            old_sums = (bdir / "SHA256SUMS").read_text(encoding="utf-8")
            (bdir / "SHA256SUMS").write_text(old_sums.replace("  ", " "), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx2:
                crr.validate_backup_dir(bdir)
            self.assertIn("invalid format", str(ctx2.exception))

            # Менее 35 таблиц в db.toc.txt
            _create_valid_backup_dir(bdir, toc_tables=10)
            with self.assertRaises(ValueError) as ctx3:
                crr.validate_backup_dir(bdir)
            self.assertIn("< 35", str(ctx3.exception))

    def test_sql_has_no_cascade_and_preserves_order(self) -> None:
        sql = crr.build_db_reset_sql(keep_rejected_discovered=False)
        self.assertNotIn("CASCADE", sql.upper())
        self.assertIn("DELETE FROM anon_favorites WHERE entity_type = 'material';", sql)
        self.assertIn("DELETE FROM user_reports WHERE kind = 'material_report' OR material_id IS NOT NULL;", sql)
        self.assertIn("UPDATE tracked_repositories SET", sql)
        self.assertIn("TRUNCATE TABLE ", sql)
        self.assertIn("DELETE FROM materials;", sql)
        self.assertIn("ALTER SEQUENCE materials_id_seq RESTART WITH 1;", sql)

        # Порядок: FILTERED -> TRUNCATE -> DELETE FROM materials -> ALTER SEQUENCE
        i_filt = sql.index("DELETE FROM user_reports")
        i_trunc = sql.index("TRUNCATE TABLE")
        i_del_mat = sql.index("DELETE FROM materials;")
        i_seq = sql.index("ALTER SEQUENCE materials_id_seq RESTART WITH 1;")
        self.assertLess(i_filt, i_trunc)
        self.assertLess(i_trunc, i_del_mat)
        self.assertLess(i_del_mat, i_seq)
        # materials не должен попадать в TRUNCATE
        trunc_line = next(ln for ln in sql.splitlines() if ln.startswith("TRUNCATE TABLE"))
        self.assertNotRegex(trunc_line, r"\bmaterials\b")

        sql_keep = crr.build_db_reset_sql(keep_rejected_discovered=True)
        self.assertIn("DELETE FROM discovered_sources WHERE status <> 'rejected';", sql_keep)
        trunc_keep = next(ln for ln in sql_keep.splitlines() if ln.startswith("TRUNCATE TABLE"))
        self.assertNotIn("discovered_sources", trunc_keep)

    def test_dry_run_and_apply_preserve_sessions_and_bug_attachments(self) -> None:
        future_cd = datetime.now(timezone.utc) + timedelta(hours=3)
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp) / "backup"
            sdir = Path(tmp) / "state"
            _create_valid_backup_dir(bdir)
            _setup_tmp_state_dir(sdir, cooldown_dt=future_cd)

            env = FakeResetEnv()
            dry_res = crr.run_reset(env, state_dir=sdir, apply=False)
            self.assertEqual(dry_res["mode"], "dry-run")
            self.assertEqual(env.executed_sql, [])
            self.assertEqual(env.deleted_minio, [])
            self.assertFalse(env.flushed_cache)
            self.assertEqual(env.redis_apply_calls, [False])
            # Чекпоинты не изменены в dry-run
            self.assertIn("a/b", (sdir / "github_mai_sync_checkpoint.json").read_text(encoding="utf-8"))

            apply_res = crr.run_reset(env, state_dir=sdir, apply=True, backup_dir=str(bdir))
            self.assertEqual(apply_res["mode"], "apply")
            self.assertEqual(len(env.executed_sql), 1)
            self.assertTrue(env.flushed_cache)
            self.assertEqual(env.redis_apply_calls, [False, True])
            self.assertNotIn("report-attachments/bug_10.png", env.deleted_minio)
            self.assertEqual(len(env.deleted_minio), 4)

            # Защищённые файлы .state/ не тронуты
            self.assertEqual((sdir / "tg_user.session").read_bytes(), b"SESSION_BYTES_PROTECTED")
            self.assertEqual((sdir / "tg_session_string.txt").read_text(encoding="utf-8"), "STRING_SESSION_PROTECTED")
            self.assertEqual((sdir / "tg_chats.txt").read_text(encoding="utf-8"), "-100123456\n")
            self.assertEqual((sdir / "backup_before_reset" / "keep.txt").read_text(encoding="utf-8"), "keep")

            # Чекпоинты сброшены, будущий cooldown сохранён
            self.assertEqual((sdir / "github_mai_sync_checkpoint.json").read_text(encoding="utf-8").strip(), '{\n  "done_repos": []\n}')
            sched = (sdir / "scheduler_state.json").read_text(encoding="utf-8")
            self.assertIn("tg_discovery_cooldown_until", sched)
            self.assertNotIn("last_full_sync_at", sched)

    def test_expired_cooldown_is_dropped(self) -> None:
        past_cd = datetime.now(timezone.utc) - timedelta(hours=1)
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "state"
            _setup_tmp_state_dir(sdir, cooldown_dt=past_cd)
            res = crr.reset_state_directory(sdir, apply=True)
            self.assertFalse(res["kept_cooldown"])
            self.assertEqual((sdir / "scheduler_state.json").read_text(encoding="utf-8").strip(), "{}")


if __name__ == "__main__":
    unittest.main()
