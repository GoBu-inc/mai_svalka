"""Автотесты для `scripts/cold_snapshot_f6.py` (F6-1)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _find_repo_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "scripts" / "cold_snapshot_f6.py").is_file():
            return candidate
    pytest.skip("каталог scripts/ не смонтирован в окружение")


REPO_ROOT = _find_repo_root()
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cold_snapshot_f6 as snap  # noqa: E402


def test_parse_tg_list_chats_handles_logs_and_rc0_text_error() -> None:
    ok_res = snap.parse_tg_list_chats_output(
        0,
        '2026-12-27 07:48:37,853 | INFO    | telethon.crypto.aes | libssl detected\n'
        '[{"title": "МАИ", "kind": "channel", "chat_id": -1001, "username": "mai", "participants": 10}]',
        "",
    )
    assert ok_res["ok"] is True
    assert ok_res["count"] == 1

    # При неготовой сессии tg_cmds.py возвращает RC=0 с текстом ошибки
    err_rc0 = snap.parse_tg_list_chats_output(
        0,
        "Сессия не готова:\n  - нет файла сессии",
        "",
    )
    assert err_rc0["ok"] is False
    assert "не JSON" in err_rc0["error"]

    bad_type = snap.parse_tg_list_chats_output(0, '{"error": "not list"}', "")
    assert bad_type["ok"] is False
    assert "JSON-список" in bad_type["error"]

    bad_rc = snap.parse_tg_list_chats_output(1, "", "boom")
    assert bad_rc["ok"] is False


def test_check_disk_space_and_toc_count(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(snap.shutil, "disk_usage", lambda _p: SimpleNamespace(free=10 * 1024**3, total=100 * 1024**3))
    ok = snap.check_disk_space(tmp_path / "nested" / "snap", min_free_gib=8.0)
    assert ok["ok"] is True
    assert ok["free_gib"] == 10.0

    monkeypatch.setattr(snap.shutil, "disk_usage", lambda _p: SimpleNamespace(free=4 * 1024**3, total=100 * 1024**3))
    low = snap.check_disk_space(tmp_path, min_free_gib=8.0)
    assert low["ok"] is False

    toc = "\n".join(f"{i}; 1259 {16000 + i} TABLE public tbl_{i} forum" for i in range(36))
    assert snap.count_toc_tables(toc) == 36


def test_sha256sums_generation_format_and_verification(tmp_path: Path) -> None:
    (tmp_path / "minio" / "clean").mkdir(parents=True)
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "db.dump").write_bytes(b"PGDMP\x00\r\n\xff")
    (tmp_path / "db.toc.txt").write_text("1; 1259 1 TABLE public materials forum\n", encoding="utf-8")
    (tmp_path / "minio" / "clean" / "a.pdf").write_bytes(b"%PDF-1.4\n")
    (tmp_path / "state" / "tg_sync_checkpoint.json").write_text("{}", encoding="utf-8")
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")

    sums_path, count = snap.generate_sha256sums(tmp_path)
    assert count == 4
    raw = sums_path.read_bytes()
    assert b"\r" not in raw
    assert not raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 4
    assert all("  " in ln and "\\" not in ln for ln in lines)
    assert all("manifest.json" not in ln and "SHA256SUMS" not in ln for ln in lines)

    ok = snap.verify_sha256sums(tmp_path)
    assert ok == {"ok": True, "checked": 4, "error": ""}

    # Порча файла -> ошибка верификации
    (tmp_path / "minio" / "clean" / "a.pdf").write_bytes(b"%PDF-corrupt\n")
    bad = snap.verify_sha256sums(tmp_path)
    assert bad["ok"] is False
    assert "несовпадение SHA256" in bad["error"]


def test_run_snapshot_binary_pg_dump_and_manifest(tmp_path: Path, monkeypatch) -> None:
    compose_dir = tmp_path / "repo"
    (compose_dir / "scraper" / ".state").mkdir(parents=True)
    (compose_dir / "scraper" / "seed").mkdir(parents=True)
    (compose_dir / "backend" / ".state").mkdir(parents=True)
    (compose_dir / "scraper" / ".state" / "tg_user.session").write_bytes(b"SESSION_BYTES")
    (compose_dir / "scraper" / "seed" / "tg_chats.txt").write_text("@mai\n", encoding="utf-8")

    binary_dump_payload = b"PGDMP\x01\x0e\x00\r\n\x1a\xffbinary_payload"
    toc_payload = "\n".join(f"{i}; 1259 {16000 + i} TABLE public t_{i} forum" for i in range(39)) + "\n"
    stopped_calls: list[tuple] = []

    def fake_compose_cmd(_cwd, *args, **_kw):
        if args[:2] == ("ps", "-q"):
            return 0, f"cid_{args[2]}\n", ""
        if args[0] == "stop":
            stopped_calls.append(args[1:])
            return 0, "", ""
        if args[:3] == ("exec", "-T", "db"):
            return 0, json.dumps({"materials": 100, "teachers": 50}), ""
        if args[:4] == ("exec", "-T", "minio", "printenv"):
            return 0, "SECRET_VAL\n", ""
        return 0, "", ""

    def fake_run_cmd(cmd, **_kw):
        if cmd[:2] == ["docker", "inspect"]:
            return 0, "postgres:16-alpine\n", ""
        if "pg_restore" in cmd:
            return 0, toc_payload, ""
        if "sh" in cmd and any("mc " in str(a) for a in cmd):
            out_mount = [str(a) for a in cmd if ":/backup-out" in str(a)][0]
            host_minio = Path(out_mount.split(":/backup-out", 1)[0])
            (host_minio / "clean").mkdir(parents=True, exist_ok=True)
            (host_minio / "clean" / "file1.pdf").write_bytes(b"PDFDATA")
            return 0, "", ""
        return 0, "", ""

    def fake_subprocess_run(cmd, *, stdout=None, **_kw):
        assert "pg_dump" in cmd
        assert stdout is not None and "b" in getattr(stdout, "mode", "")
        stdout.write(binary_dump_payload)
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(snap, "compose_cmd", fake_compose_cmd)
    monkeypatch.setattr(snap, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(snap.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(snap.shutil, "disk_usage", lambda _p: SimpleNamespace(free=20 * 1024**3, total=100 * 1024**3))

    out_dir = tmp_path / "backup_out"
    runner = snap.ColdSnapshotRunner(compose_dir, db_user="forum", db_name="forum")
    manifest = runner.run_snapshot(out_dir)

    assert stopped_calls == [snap.STOP_SERVICES]
    assert (out_dir / "db.dump").read_bytes() == binary_dump_payload
    assert manifest["toc_table_count"] == 39
    assert manifest["minio_files_count"] == 1
    assert manifest["sha256sums_verified"] is True
    assert "SECRET_VAL" not in (out_dir / "manifest.json").read_text(encoding="utf-8")
    assert snap.verify_sha256sums(out_dir)["ok"] is True
