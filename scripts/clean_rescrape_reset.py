#!/usr/bin/env python3
"""Чистый сброс каталога материалов, MinIO, Redis и чекпоинтов `.state/` (F6-3).

По умолчанию работает в режиме `--dry-run` (только read-only проверки).
`--apply` запрещён без валидного `--backup-dir` (db.dump + db.toc.txt + minio/ + SHA256SUMS).
НИКОГДА не выполняет `TRUNCATE materials ... CASCADE`, чтобы не задеть `user_reports` и `takedown_hashes`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from f6_cleanup_ops import ROOT_DIR, load_env_db_defaults  # noqa: E402

PRESERVE_FULL: frozenset[str] = frozenset({
    "alembic_version", "institutes", "departments", "subjects", "subject_aliases",
    "subject_redirects", "study_programs", "study_program_subjects", "study_groups",
    "group_subject_teachers", "subject_teachers", "teachers", "teacher_reviews",
    "web_sources", "tg_dialog_candidates", "knowledge_articles", "takedown_hashes",
    "anonymous_users", "anon_profiles", "upload_prefs",
})

PRESERVE_FILTERED: frozenset[str] = frozenset({
    "anon_favorites", "user_reports", "tracked_repositories",
})

TRUNCATE_CHILD_TABLES: tuple[str, ...] = (
    "document_chunks", "material_files", "material_phashes", "material_file_phashes",
    "material_applicability",
    "telegram_messages", "scraped_items_queue", "crawl_runs", "crawled_pages",
    "votes", "outbox_events", "posts", "threads",
    "unmapped_subject_candidates", "tg_media_retries",
)

CLEAN_TABLES: frozenset[str] = frozenset(TRUNCATE_CHILD_TABLES) | frozenset({
    "discovered_sources", "materials",
})

PROTECTED_STATE_NAMES: frozenset[str] = frozenset({
    "tg_user.session", "tg_session_string.txt", "tg_session_source.txt",
    "tg_chats.txt", "backup_before_reset",
})

RESET_CHECKPOINT_DEFAULTS: dict[str, Any] = {
    "tg_sync_checkpoint.json": {"channels": {}},
    "github_mai_sync_checkpoint.json": {"done_repos": []},
    "github_mai_priority_checkpoint.json": {"done_repos": []},
    "github_photos_checkpoint.json": {"done_repos": []},
    "tg_photos_checkpoint.json": {"channels": {}},
    "retro_discover_etags.json": {},
    "image_hashes.json": {},
}

_SHA256_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([^\r\n]+)$")
_HEX32_PREFIX_RE = re.compile(r"^[0-9a-f]{32}/")
_MATERIAL_MINIO_PREFIXES: tuple[str, ...] = ("clean/", "quarantine-raw/", "preview/")
_MINIO_BUCKET = "materials"


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def validate_backup_dir(backup_dir: str | Path) -> dict[str, Any]:
    """Fail-closed проверка холодного бэкапа (`db.dump`, `db.toc.txt`, `minio/`, `SHA256SUMS`)."""
    root = Path(backup_dir)
    if not root.is_dir():
        raise ValueError(f"backup-dir does not exist: {root}")
    dump_path = root / "db.dump"
    toc_path = root / "db.toc.txt"
    minio_dir = root / "minio"
    sums_path = root / "SHA256SUMS"

    if not dump_path.is_file() or dump_path.stat().st_size <= 0:
        raise ValueError(f"missing or empty db.dump in {root}")
    if not toc_path.is_file():
        raise ValueError(f"missing db.toc.txt in {root}")
    toc_lines = toc_path.read_text(encoding="utf-8", errors="replace").splitlines()
    table_count = sum(1 for ln in toc_lines if re.search(r"\bTABLE\b", ln))
    if table_count < 35:
        raise ValueError(f"db.toc.txt has only {table_count} TABLE entries (< 35)")
    if not minio_dir.is_dir():
        raise ValueError(f"missing minio/ directory in {root}")
    if not sums_path.is_file():
        raise ValueError(f"missing SHA256SUMS in {root}")

    sum_lines = [ln for ln in sums_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not sum_lines:
        raise ValueError("SHA256SUMS is empty")

    verified_files = 0
    for idx, line in enumerate(sum_lines, start=1):
        m = _SHA256_LINE_RE.match(line)
        if not m:
            raise ValueError(f"SHA256SUMS line {idx} invalid format (expected '<64-hex>  <posix_relpath>')")
        expected_hex, rel_posix = m.group(1), m.group(2)
        if rel_posix.startswith("/") or "\\" in rel_posix or ".." in Path(rel_posix).parts:
            raise ValueError(f"SHA256SUMS line {idx} unsafe path: {rel_posix}")
        target = (root / rel_posix).resolve()
        if not target.is_file():
            raise ValueError(f"SHA256SUMS missing file: {rel_posix}")
        h = hashlib.sha256()
        with target.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        if h.hexdigest() != expected_hex:
            raise ValueError(f"SHA256 mismatch for {rel_posix}")
        verified_files += 1

    return {
        "backup_dir": str(root),
        "db_dump_bytes": dump_path.stat().st_size,
        "toc_table_count": table_count,
        "sha256_verified_files": verified_files,
    }


def verify_schema_coverage(actual_tables: set[str] | list[str]) -> dict[str, Any]:
    """Fail-closed сверка фактических таблиц схемы `public` со списком 40 таблиц (M4)."""
    actual = set(actual_tables)
    expected = PRESERVE_FULL | PRESERVE_FILTERED | CLEAN_TABLES
    if len(expected) != 40:
        raise RuntimeError(f"internal table partition mismatch: {len(expected)} != 40")
    unexpected = sorted(actual - expected)
    missing = sorted(expected - actual)
    if unexpected or missing:
        raise RuntimeError(
            f"schema mismatch: unexpected={unexpected}, missing={missing}"
        )
    return {
        "total_tables": len(actual),
        "preserve_full": len(PRESERVE_FULL),
        "preserve_filtered": len(PRESERVE_FILTERED),
        "clean_tables": len(CLEAN_TABLES),
    }


def build_db_reset_sql(*, keep_rejected_discovered: bool = False) -> str:
    """Строит безопасный транзакционный SQL сброса (СТРОГО без `TRUNCATE materials ... CASCADE`)."""
    truncate_list = list(TRUNCATE_CHILD_TABLES)
    if not keep_rejected_discovered:
        truncate_list.append("discovered_sources")
    stmts = [
        "BEGIN;",
        "DELETE FROM anon_favorites WHERE entity_type = 'material';",
        "DELETE FROM user_reports WHERE kind = 'material_report' OR material_id IS NOT NULL;",
        (
            "UPDATE tracked_repositories SET "
            "last_commit_sha = NULL, etag = NULL, last_status = 'pending', "
            "last_error = NULL, files_total = 0, files_ingested = 0, "
            "pending_files_count = 0, last_crawled_at = NULL, updated_at = now();"
        ),
        (
            "UPDATE web_sources SET "
            "last_message_id = NULL, last_sync_at = NULL, last_crawled_at = NULL, "
            "last_new_item_at = NULL, etag = NULL, last_modified = NULL, "
            "empty_runs_count = 0, last_status = NULL, last_error = NULL, "
            "consecutive_dns_failures = 0, frozen_reason = NULL, "
            "frozen_at = NULL, updated_at = now();"
        ),
        f"TRUNCATE TABLE {', '.join(truncate_list)} RESTART IDENTITY;",
    ]
    if keep_rejected_discovered:
        stmts.append("DELETE FROM discovered_sources WHERE status <> 'rejected';")
    stmts.extend([
        "DELETE FROM materials;",
        "ALTER SEQUENCE materials_id_seq RESTART WITH 1;",
        "COMMIT;",
    ])
    return "\n".join(stmts) + "\n"


def is_material_minio_key(key: str, *, protected_keys: set[str] | frozenset[str] = frozenset()) -> bool:
    """Проверяет, подлежит ли ключ MinIO удалению (сохраняя вложения `bug_report`)."""
    norm = str(key or "").lstrip("/")
    if not norm or norm in protected_keys:
        return False
    if norm.startswith(_MATERIAL_MINIO_PREFIXES):
        return True
    return bool(_HEX32_PREFIX_RE.match(norm))


def reset_state_directory(
    state_dir: str | Path,
    *,
    apply: bool,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Сбрасывает чекпоинты `.state/` без прикосновения к TG-сессии и `tg_chats.txt`."""
    root = Path(state_dir)
    now = now_utc or datetime.now(timezone.utc)
    preserved: list[str] = []
    reset_files: list[str] = []
    kept_cooldown = False
    kept_reviews_sync = False

    if not root.is_dir():
        return {
            "exists": False,
            "preserved": [],
            "reset_files": [],
            "kept_cooldown": False,
            "kept_reviews_sync": False,
        }

    for name in sorted(PROTECTED_STATE_NAMES):
        if (root / name).exists():
            preserved.append(name)

    for fname, default_payload in sorted(RESET_CHECKPOINT_DEFAULTS.items()):
        fpath = root / fname
        if fpath.is_file():
            reset_files.append(fname)
            if apply:
                fpath.write_text(
                    json.dumps(default_payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

    sched_path = root / "scheduler_state.json"
    if sched_path.is_file():
        reset_files.append("scheduler_state.json")
        raw_sched = json.loads(sched_path.read_text(encoding="utf-8"))
        cooldown_val = raw_sched.get("tg_discovery_cooldown_until")
        cooldown_dt = _parse_iso_utc(cooldown_val)
        new_sched: dict[str, Any] = {}
        if cooldown_dt is not None and cooldown_dt > now:
            new_sched["tg_discovery_cooldown_until"] = str(cooldown_val)
            kept_cooldown = True
        reviews_sync_val = raw_sched.get("last_reviews_sync_at")
        reviews_sync_dt = _parse_iso_utc(reviews_sync_val)
        if reviews_sync_dt is not None and (now - reviews_sync_dt) < timedelta(days=7):
            new_sched["last_reviews_sync_at"] = str(reviews_sync_val)
            kept_reviews_sync = True
        if apply:
            sched_path.write_text(
                json.dumps(new_sched, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    return {
        "exists": True,
        "preserved": preserved,
        "reset_files": reset_files,
        "kept_cooldown": kept_cooldown,
        "kept_reviews_sync": kept_reviews_sync,
    }


class ResetEnvironment(Protocol):
    def get_public_tables(self) -> list[str]: ...
    def get_bug_report_attachments(self) -> list[str]: ...
    def get_db_counts(self) -> dict[str, int]: ...
    def execute_db_sql(self, sql: str) -> None: ...
    def list_minio_keys(self) -> list[str]: ...
    def delete_minio_keys(self, keys: list[str]) -> int: ...
    def flush_redis_cache(self) -> None: ...
    def clean_redis_main(self, *, apply: bool) -> dict[str, int]: ...


class DockerResetEnvironment:
    """Реализация операций сброса поверх `docker compose exec` (без shell-инъекций)."""

    def __init__(self, compose_dir: str | Path, db_user: str, db_name: str) -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.db_name = db_name

    def _run(self, cmd: list[str], *, input_text: str | None = None, timeout: int = 180) -> str:
        proc = subprocess.run(
            cmd,
            cwd=self.compose_dir,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"command {cmd[:4]} failed (rc={proc.returncode}): {err[:300]}")
        return proc.stdout or ""

    def _psql(self, sql: str, *, tuple_only: bool = True) -> str:
        cmd = [
            "docker", "compose", "exec", "-T", "db",
            "psql", "-U", self.db_user, "-d", self.db_name, "-v", "ON_ERROR_STOP=1",
        ]
        if tuple_only:
            cmd.extend(["-t", "-A"])
        return self._run(cmd, input_text=sql)

    def get_public_tables(self) -> list[str]:
        out = self._psql("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename;")
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def get_bug_report_attachments(self) -> list[str]:
        out = self._psql(
            "SELECT attachment_key FROM user_reports "
            "WHERE kind = 'bug_report' AND material_id IS NULL AND attachment_key IS NOT NULL;"
        )
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def get_db_counts(self) -> dict[str, int]:
        sql = (
            "SELECT json_build_object("
            "'materials', (SELECT count(*) FROM materials),"
            "'material_files', (SELECT count(*) FROM material_files),"
            "'document_chunks', (SELECT count(*) FROM document_chunks),"
            "'teachers', (SELECT count(*) FROM teachers),"
            "'teacher_reviews', (SELECT count(*) FROM teacher_reviews),"
            "'web_sources', (SELECT count(*) FROM web_sources),"
            "'tracked_repositories', (SELECT count(*) FROM tracked_repositories),"
            "'user_reports_bug', (SELECT count(*) FROM user_reports WHERE kind = 'bug_report' AND material_id IS NULL),"
            "'user_reports_material', (SELECT count(*) FROM user_reports WHERE kind = 'material_report' OR material_id IS NOT NULL),"
            "'takedown_hashes', (SELECT count(*) FROM takedown_hashes)"
            ")::text;"
        )
        return json.loads(self._psql(sql).strip() or "{}")

    def execute_db_sql(self, sql: str) -> None:
        self._psql(sql, tuple_only=False)

    def _mc_env_prefix(self) -> str:
        return (
            'mc --config-dir /tmp/.mc alias set local http://127.0.0.1:9000 '
            '"$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && '
        )

    def list_minio_keys(self) -> list[str]:
        out = self._run([
            "docker", "compose", "exec", "-T", "minio", "sh", "-c",
            self._mc_env_prefix() + f"mc --config-dir /tmp/.mc ls --recursive --json local/{_MINIO_BUCKET}",
        ], timeout=240)
        keys: list[str] = []
        for ln in out.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "file" and obj.get("key"):
                keys.append(str(obj["key"]))
        return keys

    def delete_minio_keys(self, keys: list[str]) -> int:
        if not keys:
            return 0
        payload = "\n".join(f"local/{_MINIO_BUCKET}/{k.lstrip('/')}" for k in keys) + "\n"
        self._run([
            "docker", "compose", "exec", "-T", "minio", "sh", "-c",
            self._mc_env_prefix() + "mc --config-dir /tmp/.mc rm --force --stdin >/dev/null",
        ], input_text=payload, timeout=240)
        return len(keys)

    def flush_redis_cache(self) -> None:
        self._run(["docker", "compose", "exec", "-T", "redis-cache", "redis-cli", "FLUSHDB"])

    def clean_redis_main(self, *, apply: bool) -> dict[str, int]:
        queues_deleted = 0
        if apply:
            out = self._run([
                "docker", "compose", "exec", "-T", "redis", "redis-cli",
                "DEL", "celery", "high", "bulk", "bulk-fast",
            ])
            queues_deleted = int((out or "0").strip() or 0)
        matched_rl = 0
        matched_locks = 0
        for pattern, bucket in (
            ("rl:*", "rl"),
            ("singleflight:*", "rl"),
            ("lock:*", "locks"),
            ("lease:*", "locks"),
        ):
            cursor = "0"
            while True:
                raw = self._run(["docker", "compose", "exec", "-T", "redis", "redis-cli", "SCAN", cursor, "MATCH", pattern, "COUNT", "500"])
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                if not lines:
                    break
                cursor = lines[0]
                batch = [
                    k for k in lines[1:]
                    if not k.startswith("llm_budget:") and k != "scraper:pillars_last_sync_at"
                ]
                if bucket == "rl":
                    matched_rl += len(batch)
                else:
                    matched_locks += len(batch)
                if apply and batch:
                    self._run(["docker", "compose", "exec", "-T", "redis", "redis-cli", "DEL", *batch])
                if cursor == "0":
                    break
        return {
            "queues_deleted": queues_deleted,
            "rl_singleflight_keys": matched_rl,
            "lock_lease_keys": matched_locks,
        }


def run_reset(
    env: ResetEnvironment,
    *,
    state_dir: str | Path,
    apply: bool = False,
    backup_dir: str | None = None,
    keep_rejected_discovered: bool = False,
) -> dict[str, Any]:
    backup_info: dict[str, Any] | None = None
    if apply:
        if not backup_dir:
            raise ValueError("--apply requires --backup-dir with verified cold snapshot")
        backup_info = validate_backup_dir(backup_dir)
    elif backup_dir:
        backup_info = validate_backup_dir(backup_dir)

    tables = env.get_public_tables()
    schema_info = verify_schema_coverage(tables)
    counts_before = env.get_db_counts()
    protected_attachments = set(env.get_bug_report_attachments())
    all_minio_keys = env.list_minio_keys()
    minio_to_delete = [k for k in all_minio_keys if is_material_minio_key(k, protected_keys=protected_attachments)]

    sql = build_db_reset_sql(keep_rejected_discovered=keep_rejected_discovered)
    if apply:
        env.execute_db_sql(sql)
        deleted_minio = env.delete_minio_keys(minio_to_delete)
        env.flush_redis_cache()
        redis_info = env.clean_redis_main(apply=True)
    else:
        deleted_minio = 0
        redis_info = env.clean_redis_main(apply=False)

    state_info = reset_state_directory(state_dir, apply=apply)
    return {
        "mode": "apply" if apply else "dry-run",
        "backup": backup_info,
        "schema": schema_info,
        "db_counts_before": counts_before,
        "keep_rejected_discovered": keep_rejected_discovered,
        "minio": {
            "total_objects": len(all_minio_keys),
            "protected_attachments": len(protected_attachments),
            "to_delete": len(minio_to_delete),
            "deleted": deleted_minio,
        },
        "redis": {
            "redis_cache_flushed": apply,
            "llm_budget_preserved": True,
            "pillars_last_sync_preserved": True,
            **redis_info,
        },
        "state": state_info,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="F6-3: Чистый сброс каталога материалов, MinIO, Redis и .state/")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Проверка схемы и объёма сброса без изменений (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="Выполнить сброс (строго с --backup-dir)")
    p.add_argument("--backup-dir", default=None, help="Путь к холодному снапшоту F6-1")
    p.add_argument("--keep-rejected-discovered", action="store_true", help="Сохранить rejected в discovered_sources")
    p.add_argument("--compose-dir", default=str(ROOT_DIR), help="Каталог docker-compose.yml")
    p.add_argument("--db-user", default=None, help="Пользователь БД (по умолчанию из .env)")
    p.add_argument("--db-name", default=None, help="Имя БД (по умолчанию из .env)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    defaults = load_env_db_defaults(args.compose_dir)
    env = DockerResetEnvironment(
        args.compose_dir,
        args.db_user or defaults["db_user"],
        args.db_name or defaults["db_name"],
    )
    state_dir = Path(args.compose_dir) / "scraper" / ".state"
    report = run_reset(
        env,
        state_dir=state_dir,
        apply=bool(args.apply),
        backup_dir=args.backup_dir,
        keep_rejected_discovered=bool(args.keep_rejected_discovered),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
