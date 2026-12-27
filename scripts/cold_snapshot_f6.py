#!/usr/bin/env python3
"""Холодный pre-rescrape снапшот (F6-1) для Windows-хоста (чистый stdlib).

Режимы:
    python scripts/cold_snapshot_f6.py --preflight-only
    python scripts/cold_snapshot_f6.py --run --output-dir C:\\Backups\\mai_svalka_pre_rescrape
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from soak.shell_clients import compose_cmd, load_env_defaults, run_cmd, safe_print  # noqa: E402

STOP_SERVICES: tuple[str, ...] = ("scraper", "worker", "worker-bulk", "bot", "backend")
DEFAULT_MIN_FREE_GIB = 8.0
MIN_TOC_TABLES = 35
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_SHA_LINE_RE = re.compile(r"^([0-9a-f]{64})  (.+)$")

PREFLIGHT_DB_SQL = r'''
SELECT json_build_object(
  'materials', (SELECT count(*) FROM materials),
  'material_files', (SELECT count(*) FROM material_files),
  'teachers', (SELECT count(*) FROM teachers),
  'teacher_reviews', (SELECT count(*) FROM teacher_reviews),
  'web_sources', (SELECT count(*) FROM web_sources),
  'tracked_repositories', (SELECT count(*) FROM tracked_repositories),
  'tg_dialog_candidates', (SELECT count(*) FROM tg_dialog_candidates)
)::text
'''

MINIO_COUNT_SCRIPT = r"""
import json
from scraper import storage

objs = storage.list_objects()
print(json.dumps({"objects": len(objs)}))
"""


def _existing_parent(target: Path) -> Path:
    cur = target.resolve()
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return cur


def check_disk_space(target_dir: str | Path, min_free_gib: float = DEFAULT_MIN_FREE_GIB) -> dict[str, Any]:
    """Проверяет свободное место на целевом диске (`>= min_free_gib` GiB)."""
    probe = _existing_parent(Path(target_dir))
    usage = shutil.disk_usage(probe)
    free_gib = round(usage.free / (1024 ** 3), 2)
    total_gib = round(usage.total / (1024 ** 3), 2)
    return {
        "path": str(probe),
        "free_bytes": usage.free,
        "free_gib": free_gib,
        "total_gib": total_gib,
        "min_required_gib": float(min_free_gib),
        "ok": usage.free >= int(float(min_free_gib) * (1024 ** 3)),
    }


_LOG_LINE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[,.]\d+\s+\|\s+")


def parse_tg_list_chats_output(rc: int, stdout: str, stderr: str) -> dict[str, Any]:
    """Валидирует `tg-list-chats --json` (учёт логов до JSON и RC=0 с текстом ошибки)."""
    if rc != 0:
        return {"ok": False, "count": 0, "error": (stderr or stdout or f"rc={rc}").strip()[:300]}
    raw = (stdout or "").strip()
    if not raw:
        return {"ok": False, "count": 0, "error": "пустой stdout от tg-list-chats"}
    non_log_lines = [ln for ln in raw.splitlines() if not _LOG_LINE_PREFIX_RE.match(ln)]
    candidate = "\n".join(non_log_lines).strip()
    if not candidate:
        return {"ok": False, "count": 0, "error": "в stdout только логи без JSON"}
    try:
        parsed = json.loads(candidate)
    except ValueError as exc:
        first_line = candidate.splitlines()[0][:180]
        return {"ok": False, "count": 0, "error": f"не JSON ({exc}): {first_line}"}
    if not isinstance(parsed, list):
        return {"ok": False, "count": 0, "error": f"ожидался JSON-список, получено {type(parsed).__name__}"}
    return {"ok": True, "count": len(parsed), "error": ""}


def count_toc_tables(toc_text: str) -> int:
    """Число таблиц (` TABLE `) в выводе `pg_restore --list`."""
    return sum(1 for line in (toc_text or "").splitlines() if " TABLE " in line)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def generate_sha256sums(root_dir: Path) -> tuple[Path, int]:
    """Генерирует `<root_dir>/SHA256SUMS` в строгом формате `<64-hex>  <posix_relpath>`."""
    excluded = {"SHA256SUMS", "manifest.json"}
    entries: list[tuple[str, str]] = []
    files = sorted(
        (
            p for p in root_dir.rglob("*")
            if p.is_file() and p.relative_to(root_dir).as_posix() not in excluded
        ),
        key=lambda p: p.relative_to(root_dir).as_posix(),
    )
    for file_path in files:
        rel = file_path.relative_to(root_dir).as_posix()
        entries.append((_sha256_file(file_path), rel))
    sums_path = root_dir / "SHA256SUMS"
    body = "".join(f"{digest}  {rel}\n" for digest, rel in entries)
    sums_path.write_bytes(body.encode("utf-8"))
    return sums_path, len(entries)


def verify_sha256sums(root_dir: Path) -> dict[str, Any]:
    """Верифицирует `<root_dir>/SHA256SUMS` (формат, наличие файлов и хеши)."""
    sums_path = root_dir / "SHA256SUMS"
    if not sums_path.is_file():
        return {"ok": False, "checked": 0, "error": "SHA256SUMS отсутствует"}
    raw_bytes = sums_path.read_bytes()
    if b"\r" in raw_bytes or raw_bytes.startswith(b"\xef\xbb\xbf"):
        return {"ok": False, "checked": 0, "error": "SHA256SUMS содержит CR или BOM"}
    lines = [ln for ln in raw_bytes.decode("utf-8").splitlines() if ln.strip()]
    checked = 0
    for line in lines:
        m = _SHA_LINE_RE.match(line)
        if not m:
            return {"ok": False, "checked": checked, "error": f"неверный формат строки: {line[:80]}"}
        expected_hash, rel = m.group(1), m.group(2)
        if "\\" in rel or rel in ("SHA256SUMS", "manifest.json"):
            return {"ok": False, "checked": checked, "error": f"недопустимый путь в SHA256SUMS: {rel}"}
        target = root_dir / Path(rel)
        if not target.is_file():
            return {"ok": False, "checked": checked, "error": f"файл отсутствует: {rel}"}
        actual_hash = _sha256_file(target)
        if actual_hash != expected_hash:
            return {"ok": False, "checked": checked, "error": f"несовпадение SHA256: {rel}"}
        checked += 1
    return {"ok": checked > 0, "checked": checked, "error": "" if checked > 0 else "SHA256SUMS пуст"}


def _validate_bucket(bucket: str) -> str:
    if not _BUCKET_RE.match(bucket) or ".." in bucket:
        raise ValueError(f"недопустимое имя бакета MINIO_BUCKET: {bucket!r}")
    return bucket


def _copy_state_tree(src: Path, dst: Path) -> int:
    if not src.exists():
        return 0
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.tmp", "*.lock"))
    return sum(1 for p in dst.rglob("*") if p.is_file())


class ColdSnapshotRunner:
    """Исполнитель preflight и холодного снапшота F6-1."""

    def __init__(
        self,
        compose_dir: str | Path,
        *,
        db_user: str,
        db_name: str,
        minio_bucket: str = "materials",
        min_free_gib: float = DEFAULT_MIN_FREE_GIB,
    ) -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.db_name = db_name
        self.minio_bucket = _validate_bucket(minio_bucket)
        self.min_free_gib = float(min_free_gib)

    def collect_db_counts(self) -> dict[str, Any]:
        rc, out, err = compose_cmd(
            self.compose_dir,
            "exec", "-T", "db", "psql", "-U", self.db_user, "-d", self.db_name,
            "-At", "-c", PREFLIGHT_DB_SQL,
            timeout=60,
        )
        if rc != 0 or not out.strip():
            return {"ok": False, "error": (err or out or "psql failed").strip()[:300]}
        try:
            return {"ok": True, "counts": json.loads(out.strip())}
        except ValueError as exc:
            return {"ok": False, "error": f"psql JSON error: {exc}"}

    def collect_minio_count(self) -> dict[str, Any]:
        rc, out, err = compose_cmd(
            self.compose_dir,
            "exec", "-T", "scraper", "python", "-c", MINIO_COUNT_SCRIPT,
            timeout=180,
        )
        if rc != 0 or not out.strip():
            return {"ok": False, "error": (err or out or "minio check failed").strip()[:300]}
        try:
            data = json.loads(out.strip())
            return {"ok": True, "objects": int(data.get("objects") or 0)}
        except ValueError as exc:
            return {"ok": False, "error": f"minio JSON error: {exc}"}

    def check_tg_session(self) -> dict[str, Any]:
        rc, out, err = compose_cmd(
            self.compose_dir,
            "exec", "-T", "scraper", "python", "-m", "scraper", "tg-list-chats", "--json",
            timeout=90,
        )
        return parse_tg_list_chats_output(rc, out, err)

    def run_preflight(self, target_dir: str | Path | None = None) -> tuple[bool, dict[str, Any]]:
        disk = check_disk_space(target_dir or self.compose_dir, self.min_free_gib)
        tg = self.check_tg_session()
        db = self.collect_db_counts()
        minio = self.collect_minio_count()
        ok = bool(disk["ok"] and tg["ok"] and db["ok"] and minio["ok"])
        report = {
            "ok": ok,
            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
            "disk": disk,
            "tg_list_chats": tg,
            "db": db,
            "minio": minio,
        }
        return ok, report

    def _container_cid_and_image(self, service: str) -> tuple[str, str]:
        rc, out, err = compose_cmd(self.compose_dir, "ps", "-q", service, timeout=30)
        cid = out.strip()
        if rc != 0 or not cid:
            raise RuntimeError(f"контейнер сервиса {service} не найден: {err.strip()}")
        rc2, img_out, err2 = run_cmd(
            ["docker", "inspect", "-f", "{{.Config.Image}}", cid],
            cwd=self.compose_dir,
            timeout=30,
        )
        image = img_out.strip()
        if rc2 != 0 or not image:
            raise RuntimeError(f"не удалось определить образ {service}: {err2.strip()}")
        return cid, image

    def _dump_postgres_binary(self, out_dir: Path, db_image: str) -> tuple[int, int]:
        dump_path = out_dir / "db.dump"
        cmd = [
            "docker", "compose", "exec", "-T", "db", "pg_dump",
            "-U", self.db_user, "-d", self.db_name, "-Fc", "--no-owner", "--no-acl",
        ]
        with dump_path.open("wb") as fh:
            proc = subprocess.run(
                cmd,
                cwd=self.compose_dir,
                stdout=fh,
                stderr=subprocess.PIPE,
                shell=False,
                timeout=600,
            )
        if proc.returncode != 0:
            err_msg = (proc.stderr or b"").decode("utf-8", "replace")[:400]
            raise RuntimeError(f"pg_dump rc={proc.returncode}: {err_msg}")
        dump_size = dump_path.stat().st_size
        if dump_size <= 0:
            raise RuntimeError("db.dump имеет нулевой размер")

        rc_toc, toc_out, toc_err = run_cmd(
            [
                "docker", "run", "--rm",
                "-v", f"{out_dir.resolve()}:/dump:ro",
                db_image,
                "pg_restore", "--list", "/dump/db.dump",
            ],
            cwd=self.compose_dir,
            timeout=180,
        )
        if rc_toc != 0:
            raise RuntimeError(f"pg_restore --list rc={rc_toc}: {toc_err[:300]}")
        toc_clean = toc_out.replace("\r\n", "\n")
        (out_dir / "db.toc.txt").write_bytes(toc_clean.encode("utf-8"))
        table_count = count_toc_tables(toc_clean)
        if table_count < MIN_TOC_TABLES:
            raise RuntimeError(f"в db.toc.txt найдено таблиц {table_count} (< {MIN_TOC_TABLES})")
        return dump_size, table_count

    def _mirror_minio(self, minio_dir: Path, minio_cid: str, minio_image: str) -> int:
        rc_u, u_out, _ = compose_cmd(self.compose_dir, "exec", "-T", "minio", "printenv", "MINIO_ROOT_USER", timeout=30)
        rc_p, p_out, _ = compose_cmd(self.compose_dir, "exec", "-T", "minio", "printenv", "MINIO_ROOT_PASSWORD", timeout=30)
        m_user = u_out.strip()
        m_pass = p_out.strip()
        if rc_u != 0 or rc_p != 0 or not m_user or not m_pass:
            raise RuntimeError("не удалось получить учётные данные minio из контейнера")
        sh_script = (
            'mc --config-dir /tmp/.mc alias set local http://127.0.0.1:9000 '
            '"$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && '
            f'mc --config-dir /tmp/.mc mirror --overwrite local/{self.minio_bucket} /backup-out >/dev/null'
        )
        rc, _out, err = run_cmd(
            [
                "docker", "run", "--rm",
                "--network", f"container:{minio_cid}",
                "-e", f"MINIO_ROOT_USER={m_user}",
                "-e", f"MINIO_ROOT_PASSWORD={m_pass}",
                "-v", f"{minio_dir.resolve()}:/backup-out",
                "--entrypoint", "sh",
                minio_image,
                "-c", sh_script,
            ],
            cwd=self.compose_dir,
            timeout=900,
        )
        if rc != 0:
            raise RuntimeError(f"mc mirror rc={rc}: {err[:300]}")
        return sum(1 for p in minio_dir.rglob("*") if p.is_file())

    def run_snapshot(self, output_dir: str | Path) -> dict[str, Any]:
        out_dir = Path(output_dir).resolve()
        disk = check_disk_space(out_dir, self.min_free_gib)
        if not disk["ok"]:
            raise RuntimeError(
                f"недостаточно места на диске {disk['path']}: {disk['free_gib']} GiB < {self.min_free_gib} GiB"
            )
        minio_dir = out_dir / "minio"
        state_dir = out_dir / "state"
        minio_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)

        db_counts = self.collect_db_counts()
        _db_cid, db_image = self._container_cid_and_image("db")
        minio_cid, minio_image = self._container_cid_and_image("minio")

        rc_stop, _out, err_stop = compose_cmd(self.compose_dir, "stop", *STOP_SERVICES, timeout=180)
        if rc_stop != 0:
            raise RuntimeError(f"остановка сервисов не удалась: {err_stop[:300]}")

        dump_size, toc_tables = self._dump_postgres_binary(out_dir, db_image)
        minio_files = self._mirror_minio(minio_dir, minio_cid, minio_image)

        base = Path(self.compose_dir)
        state_files = 0
        state_files += _copy_state_tree(base / "scraper" / ".state", state_dir / "scraper_state")
        state_files += _copy_state_tree(base / "scraper" / "seed", state_dir / "scraper_seed")
        state_files += _copy_state_tree(base / "backend" / ".state", state_dir / "backend_state")

        _sums_path, sums_count = generate_sha256sums(out_dir)
        verify = verify_sha256sums(out_dir)
        if not verify["ok"]:
            raise RuntimeError(f"верификация SHA256SUMS провалена: {verify['error']}")

        manifest = {
            "phase": "F6-1",
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "db_user": self.db_user,
            "db_name": self.db_name,
            "minio_bucket": self.minio_bucket,
            "stopped_services": list(STOP_SERVICES),
            "db_dump_bytes": dump_size,
            "toc_table_count": toc_tables,
            "minio_files_count": minio_files,
            "state_files_count": state_files,
            "sha256sums_count": sums_count,
            "sha256sums_verified": True,
            "db_counts": db_counts.get("counts") if db_counts.get("ok") else {},
        }
        (out_dir / "manifest.json").write_bytes(
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        )
        return manifest


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Холодный снапшот F6-1 (stdlib CLI)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight-only", action="store_true", help="только preflight-проверка (по умолчанию)")
    mode.add_argument("--run", action="store_true", help="остановить сервисы и снять полный снапшот")
    parser.add_argument("--output-dir", default=None, help="целевой каталог снапшота (обязателен для --run)")
    parser.add_argument("--compose-dir", default=str(ROOT_DIR), help="каталог docker compose")
    parser.add_argument("--db-user", default=None, help="пользователь PostgreSQL (дефолт из .env)")
    parser.add_argument("--db-name", default=None, help="имя БД PostgreSQL (дефолт из .env)")
    parser.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB, help="минимум свободного места GiB")
    args = parser.parse_args(argv)

    env_cfg = load_env_defaults(args.compose_dir)
    runner = ColdSnapshotRunner(
        args.compose_dir,
        db_user=args.db_user or env_cfg.db_user,
        db_name=args.db_name or env_cfg.db_name,
        minio_bucket=env_cfg.minio_bucket,
        min_free_gib=args.min_free_gib,
    )
    if args.run:
        if not args.output_dir:
            safe_print("ERROR: для --run требуется --output-dir <PATH>")
            return 2
        manifest = runner.run_snapshot(args.output_dir)
        safe_print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    ok, report = runner.run_preflight(args.output_dir)
    safe_print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
