#!/usr/bin/env python3
"""Пост-прогонная сверка старого снапшота с новой БД и добор пропусков (F6-5).

Рабочая БД `forum` при сверке открывается строго в режиме READ ONLY.
Старый дамп разворачивается во временную БД `mai_old_snapshot` с
`--exclude-table-data=document_chunks` (без пересборки HNSW в 768m RAM).
Добор пропущенных материалов идёт строго через `POST /internal/ingest/material`.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Protocol

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from diff_old_vs_new_ops import (  # noqa: E402
    ROOT_DIR,
    clean_restore_title,
    compare_catalogs,
    encode_multipart_form,
    load_ingest_token,
    resolve_backup_file_relpath,
    resolve_restore_filename,
    validate_safe_relpath,
)
from f6_cleanup_ops import load_env_db_defaults  # noqa: E402

CATALOG_EXPORT_SQL = """
WITH files_agg AS (
    SELECT
        mf.material_id,
        (array_agg(mf.storage_key ORDER BY mf.id))[1] AS storage_key,
        (array_agg(mf.legacy_storage_key ORDER BY mf.id))[1] AS legacy_storage_key,
        (array_agg(mf.filename ORDER BY mf.id))[1] AS filename,
        (array_agg(mf.original_ext ORDER BY mf.id))[1] AS original_ext,
        (array_agg(mf.mime_type ORDER BY mf.id))[1] AS mime_type,
        (array_agg(mf.file_hash ORDER BY mf.id))[1] AS file_sha256,
        (array_agg(mf.original_sha256 ORDER BY mf.id))[1] AS original_sha256,
        (array_agg(mf.sanitization_status ORDER BY mf.id))[1] AS sanitization_status,
        (array_agg(mf.sanitization_note ORDER BY mf.id))[1] AS sanitization_note,
        array_remove(array_agg(DISTINCT mf.file_hash) || array_agg(DISTINCT mf.original_sha256), NULL) AS sha256s
    FROM material_files mf
    GROUP BY mf.material_id
),
queue_agg AS (
    SELECT
        sq.material_id,
        (array_agg(ws.adapter_name ORDER BY sq.id))[1] AS adapter_name,
        array_remove(array_agg(DISTINCT sq.url) || array_agg(DISTINCT sq.file_url), NULL) AS q_urls,
        json_agg(
            DISTINCT jsonb_build_array(
                COALESCE(
                    NULLIF(sq.payload_json->>'tg_chat_id', '')::bigint,
                    tm.chat_id
                ),
                COALESCE(
                    NULLIF(sq.payload_json->>'tg_message_id', '')::bigint,
                    tm.message_id
                )
            )
        ) FILTER (
            WHERE COALESCE(NULLIF(sq.payload_json->>'tg_chat_id', '')::bigint, tm.chat_id) IS NOT NULL
              AND COALESCE(NULLIF(sq.payload_json->>'tg_message_id', '')::bigint, tm.message_id) IS NOT NULL
        ) AS tg_coords
    FROM scraped_items_queue sq
    LEFT JOIN web_sources ws ON ws.id = sq.source_id
    LEFT JOIN telegram_messages tm ON tm.queue_item_id = sq.id
    WHERE sq.material_id IS NOT NULL
    GROUP BY sq.material_id
)
SELECT
    m.id AS material_id,
    m.title,
    m.description,
    m.discipline,
    COALESCE(s.canonical_name, m.discipline, '') AS subject_name,
    m.institute,
    m.course,
    m.teacher,
    m.type,
    COALESCE(m.tags, ARRAY[]::varchar[])::text[] AS tags,
    m.moderation_status,
    m.moderation_note,
    m.uploader_kind,
    m.source_url,
    m.vision_summary,
    fa.storage_key AS old_storage_key,
    fa.legacy_storage_key AS old_legacy_storage_key,
    fa.filename,
    fa.original_ext,
    fa.mime_type,
    fa.file_sha256,
    fa.original_sha256,
    fa.sanitization_status,
    fa.sanitization_note,
    COALESCE(fa.sha256s, ARRAY[]::varchar[])::text[] AS sha256s,
    mp.phash,
    COALESCE(qa.adapter_name, '') AS adapter_name,
    COALESCE(qa.tg_coords, '[]'::json) AS tg_coords,
    array_remove(COALESCE(qa.q_urls, ARRAY[]::text[]) || ARRAY[m.source_url]::text[], NULL) AS urls
FROM materials m
LEFT JOIN subjects s ON s.id = m.subject_id
LEFT JOIN files_agg fa ON fa.material_id = m.id
LEFT JOIN material_phashes mp ON mp.material_id = m.id
LEFT JOIN queue_agg qa ON qa.material_id = m.id
ORDER BY m.id
"""

_SAFE_DB_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")


def _validate_db_name(name: str) -> str:
    if not _SAFE_DB_IDENT_RE.fullmatch(name):
        raise ValueError(f"invalid database identifier: {name!r}")
    return name


class SnapshotRunner(Protocol):
    def restore_snapshot(self, backup_dir: Path, snapshot_db: str) -> None: ...
    def cleanup_snapshot(self, snapshot_db: str) -> None: ...
    def fetch_catalog(self, db_name: str, *, read_only: bool) -> list[dict[str, Any]]: ...


class DockerSnapshotRunner:
    """Управление временной БД `mai_old_snapshot` и read-only чтение рабочей БД."""

    def __init__(self, compose_dir: str | Path, db_user: str, prod_db_name: str) -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.prod_db_name = _validate_db_name(prod_db_name)

    def _run(self, cmd: list[str], *, input_text: str | None = None, timeout: int = 600, check: bool = True) -> str:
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
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"command {cmd[:5]} failed (rc={proc.returncode}): {err[:400]}")
        return proc.stdout or ""

    def _db_cid_and_image(self) -> tuple[str, str]:
        cid = self._run(["docker", "compose", "ps", "-q", "db"]).strip()
        if not cid:
            raise RuntimeError("db container is not running")
        img = self._run(["docker", "inspect", "-f", "{{.Config.Image}}", cid]).strip()
        return cid, img

    def restore_snapshot(self, backup_dir: Path, snapshot_db: str) -> None:
        snap = _validate_db_name(snapshot_db)
        if snap == self.prod_db_name:
            raise ValueError("snapshot_db must not match working database")
        dump_path = Path(backup_dir) / "db.dump"
        if not dump_path.is_file() or dump_path.stat().st_size <= 0:
            raise ValueError(f"missing or empty db.dump: {dump_path}")

        self._run(["docker", "compose", "exec", "-T", "db", "dropdb", "--if-exists", "-U", self.db_user, snap])
        self._run(["docker", "compose", "exec", "-T", "db", "createdb", "-U", self.db_user, snap])

        cid, img = self._db_cid_and_image()
        host_backup = str(Path(backup_dir).resolve())
        # pg_restore может вернуть rc=1 на некритичных warnings; проверяем доступность materials после.
        self._run([
            "docker", "run", "--rm", "--network", f"container:{cid}",
            "-v", f"{host_backup}:/dump:ro",
            img,
            "pg_restore", "-h", "127.0.0.1", "-U", self.db_user, "-d", snap,
            "--no-owner", "--no-acl", "--exclude-table-data=document_chunks",
            "/dump/db.dump",
        ], check=False, timeout=900)
        chk = self._run([
            "docker", "compose", "exec", "-T", "db",
            "psql", "-U", self.db_user, "-d", snap, "-t", "-A",
            "-c", "SELECT count(*) FROM materials;",
        ])
        if not chk.strip().isdigit():
            raise RuntimeError(f"snapshot restore verification failed for {snap}: {chk[:200]}")

    def cleanup_snapshot(self, snapshot_db: str) -> None:
        snap = _validate_db_name(snapshot_db)
        if snap == self.prod_db_name:
            raise ValueError("refusing to drop working database")
        self._run(["docker", "compose", "exec", "-T", "db", "dropdb", "--if-exists", "-U", self.db_user, snap])

    def fetch_catalog(self, db_name: str, *, read_only: bool) -> list[dict[str, Any]]:
        target_db = _validate_db_name(db_name)
        prefix = "SET default_transaction_read_only = on;\n" if read_only else ""
        sql = (
            f"{prefix}"
            f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({CATALOG_EXPORT_SQL}) t;"
        )
        out = self._run([
            "docker", "compose", "exec", "-T", "db",
            "psql", "-U", self.db_user, "-d", target_db,
            "-v", "ON_ERROR_STOP=1", "-t", "-A",
        ], input_text=sql, timeout=300)
        # Отбрасываем ведущую строку 'SET' (если была), объединяя многострочный JSON целиком
        lines = [ln for ln in out.splitlines() if ln.strip()]
        if lines and lines[0].strip() == "SET":
            lines = lines[1:]
        payload = "\n".join(lines).strip() or "[]"
        return json.loads(payload)


def default_post_ingest(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float = 120.0,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(getattr(resp, "status", 200)), json.loads(raw or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"detail": raw[:300]}
        return int(exc.code), payload


def restore_missing_materials(
    *,
    manifest_path: str | Path,
    backup_dir: str | Path,
    ids: set[int] | None,
    backend_url: str,
    ingest_token: str,
    post_fn: Callable[[str, dict[str, str], bytes], tuple[int, dict[str, Any]]] = default_post_ingest,
) -> dict[str, Any]:
    """Добирает выбранные карточки из локального `<backup_dir>/minio/` через HTTP ingest."""
    if not ingest_token:
        raise ValueError("SCRAPER_INGEST_TOKEN is required for --restore-missing")

    manifest_raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    entries = manifest_raw if isinstance(manifest_raw, list) else manifest_raw.get("missing_valuable", [])
    endpoint = backend_url.rstrip("/") + "/internal/ingest/material"

    selected = [
        item for item in entries
        if ids is None or int(item["old_material_id"]) in ids
    ]
    results: list[dict[str, Any]] = []
    ok_count = 0
    dup_count = 0
    err_count = 0

    minio_root = (Path(backup_dir) / "minio").resolve()
    for item in selected:
        old_id = int(item["old_material_id"])
        raw_rel = item.get("resolved_backup_relpath")
        used_legacy = bool(item.get("used_legacy_key"))
        rel: str | None = None

        if raw_rel is not None and str(raw_rel).strip() != "":
            rel = validate_safe_relpath(raw_rel)
            if rel is None:
                err_count += 1
                results.append({"old_material_id": old_id, "status": "invalid_backup_path"})
                continue
            cand = (minio_root / rel).resolve()
            if not cand.is_relative_to(minio_root):
                err_count += 1
                results.append({"old_material_id": old_id, "status": "invalid_backup_path"})
                continue
            if not cand.is_file():
                rel = None

        if not rel:
            rel, used_legacy = resolve_backup_file_relpath(
                backup_dir,
                legacy_storage_key=item.get("old_legacy_storage_key"),
                storage_key=item.get("old_storage_key"),
            )
        if not rel:
            err_count += 1
            results.append({"old_material_id": old_id, "status": "missing_backup_file"})
            continue

        file_path = (minio_root / rel).resolve()
        if not file_path.is_relative_to(minio_root) or not file_path.is_file():
            err_count += 1
            results.append({"old_material_id": old_id, "status": "invalid_backup_path"})
            continue
        file_bytes = file_path.read_bytes()
        upload_name = resolve_restore_filename(
            item.get("filename"),
            original_ext=item.get("original_ext"),
            used_legacy_key=used_legacy,
        )
        fields: dict[str, str] = {
            "title": clean_restore_title(item.get("title")),
            "description": str(item.get("description") or ""),
            "discipline": str(item.get("discipline") or item.get("subject_name") or ""),
            "institute": str(item.get("institute") or ""),
            "type": str(item.get("type") or "other"),
            "teacher": str(item.get("teacher") or ""),
            "source_url": str(item.get("source_url") or ""),
            "quarantine_raw": "1",
            "is_anonymous_source": "1" if item.get("is_anonymous_source") else "0",
        }
        if item.get("course") is not None:
            fields["course"] = str(int(item["course"]))
        if item.get("file_sha256") and not used_legacy:
            fields["file_sha256"] = str(item["file_sha256"])
        if item.get("original_sha256"):
            fields["original_sha256"] = str(item["original_sha256"])

        body, content_type = encode_multipart_form(
            fields,
            file_field="file",
            filename=upload_name,
            content_type=str(item.get("mime_type") or "application/octet-stream"),
            file_bytes=file_bytes,
        )
        headers = {
            "X-Ingest-Token": ingest_token,
            "Content-Type": content_type,
        }
        status_code, resp_json = post_fn(endpoint, headers, body)
        if 200 <= status_code < 300:
            if resp_json.get("duplicate"):
                dup_count += 1
            else:
                ok_count += 1
            results.append({
                "old_material_id": old_id,
                "status": "duplicate" if resp_json.get("duplicate") else "ingested",
                "new_material_id": resp_json.get("material_id"),
                "used_legacy_key": used_legacy,
                "filename": upload_name,
            })
        else:
            err_count += 1
            results.append({
                "old_material_id": old_id,
                "status": f"http_{status_code}",
                "detail": resp_json.get("detail"),
            })

    return {
        "selected": len(selected),
        "ingested": ok_count,
        "duplicates": dup_count,
        "errors": err_count,
        "results": results,
    }


def _parse_ids_arg(raw: str | None) -> set[int] | None:
    val = str(raw or "").strip()
    if not val or val.lower() == "all":
        return None
    return {int(x.strip()) for x in val.split(",") if x.strip()}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="F6-5: Сверка старого снапшота с новой БД и добор пропусков")
    p.add_argument("--backup-dir", default=None, help="Путь к холодному снапшоту F6-1")
    p.add_argument("--snapshot-db", default="mai_old_snapshot", help="Имя временной БД старого снапшота")
    p.add_argument("--restore-snapshot", action="store_true", help="Развернуть db.dump во временную БД")
    p.add_argument("--cleanup-snapshot", action="store_true", help="Удалить временную БД снапшота")
    p.add_argument("--out-dir", default=str(ROOT_DIR / "docs" / "audits"), help="Каталог для leaked_junk.json и missing_valuable.json")
    p.add_argument("--restore-missing", action="store_true", help="Добрать выбранные ID из missing_valuable.json")
    p.add_argument("--manifest", default=None, help="Путь к missing_valuable.json")
    p.add_argument("--ids", default="", help="CSV ID старых материалов для --restore-missing (или 'all')")
    p.add_argument("--backend-url", default="http://127.0.0.1:8000", help="URL backend API")
    p.add_argument("--compose-dir", default=str(ROOT_DIR), help="Каталог docker-compose.yml")
    p.add_argument("--db-user", default=None, help="Пользователь БД (по умолчанию из .env)")
    p.add_argument("--db-name", default=None, help="Имя рабочей БД (по умолчанию из .env)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    defaults = load_env_db_defaults(args.compose_dir)
    db_user = args.db_user or defaults["db_user"]
    db_name = args.db_name or defaults["db_name"]

    if args.restore_missing:
        if not args.manifest or not args.backup_dir:
            raise SystemExit("--restore-missing requires --manifest and --backup-dir")
        if not args.ids:
            raise SystemExit("--restore-missing requires --ids <csv|all>")
        token = load_ingest_token(args.compose_dir)
        res = restore_missing_materials(
            manifest_path=args.manifest,
            backup_dir=args.backup_dir,
            ids=_parse_ids_arg(args.ids),
            backend_url=args.backend_url,
            ingest_token=token,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["errors"] == 0 else 1

    runner = DockerSnapshotRunner(args.compose_dir, db_user, db_name)
    if args.cleanup_snapshot and not args.restore_snapshot:
        runner.cleanup_snapshot(args.snapshot_db)
        print(json.dumps({"cleaned_snapshot_db": args.snapshot_db}, ensure_ascii=False))
        return 0

    if args.restore_snapshot:
        if not args.backup_dir:
            raise SystemExit("--restore-snapshot requires --backup-dir")
        runner.restore_snapshot(Path(args.backup_dir), args.snapshot_db)

    old_rows = runner.fetch_catalog(args.snapshot_db, read_only=True)
    new_rows = runner.fetch_catalog(db_name, read_only=True)
    report = compare_catalogs(old_rows, new_rows, backup_dir=args.backup_dir)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "leaked_junk.json").write_text(
        json.dumps(report["leaked_junk"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (out_dir / "missing_valuable.json").write_text(
        json.dumps(report["missing_valuable"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if args.cleanup_snapshot:
        runner.cleanup_snapshot(args.snapshot_db)

    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
