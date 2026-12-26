"""Тесты Фазы F.1: инфраструктура, Caddyfile, PgBouncer, Docker/Redis ACL, init_prod_env, DR и LF/BOM (INF-001..013).

Автономный сьют (работает через `python -m tests.test_f1_infra_and_dr` и `pytest`).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
REPO_ROOT = next(
    (p for p in BACKEND_DIR.parents if (p / "docker-compose.prod.yml").is_file()),
    None,
)


def _need_repo() -> Path | None:
    if REPO_ROOT is None:
        return None
    return REPO_ROOT


def _sum_dev_mem_mib(compose_text: str) -> int:
    # Суммируем mem_limit 12 активных dev-сервисов (исключая опциональный profile tg).
    total = 0
    current_service = ""
    in_services = False
    for raw in compose_text.splitlines():
        if re.match(r"^services:\s*$", raw):
            in_services = True
            continue
        if in_services and re.match(r"^[a-zA-Z0-9_-]+:\s*$", raw):
            break
        if not in_services:
            continue
        svc_m = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", raw)
        if svc_m:
            current_service = svc_m.group(1)
            continue
        if current_service == "tg_collector":
            continue
        mem_m = re.match(r"^\s+mem_limit:\s*(\d+)\s*([mg])b?\s*$", raw, re.IGNORECASE)
        if mem_m:
            val, unit = int(mem_m.group(1)), mem_m.group(2).lower()
            total += val * 1024 if unit == "g" else val
    return total


def test_caddyfile_contracts() -> None:
    root = _need_repo()
    if root is None:
        print("  SKIP caddyfile_contracts: корень репо не смонтирован")
        return
    caddy = (root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    blocked = next((ln for ln in caddy.splitlines() if ln.strip().startswith("@blocked")), "")
    assert "/admin" not in blocked, f"/admin нельзя блокировать: {blocked}"
    for p in ("/internal", "/internal/*", "/internal;*", "/api/internal", "/api/internal/*", "/api/internal;*",
              "/metrics", "/metrics/*", "/api/metrics", "/api/metrics/*", "/docs", "/docs/*", "/api/docs",
              "/api/docs/*", "/redoc", "/redoc/*", "/api/redoc", "/api/redoc/*", "/openapi.json", "/api/openapi.json"):
        assert p in blocked, f"Нет {p} в @blocked"
    assert ":2020 {\n\trespond /healthz \"ok\" 200\n}" in caddy or (":2020" in caddy and "/healthz" in caddy)
    stream_blk = caddy.split("handle /api/search/ai/stream", 1)[1].split("handle /api/search/ai ", 1)[0]
    assert "request_body" in stream_blk and "max_size 16KB" in stream_blk
    assert "header_up X-Forwarded-For" not in caddy, "Лишний header_up X-Forwarded-For"
    assert "header_up X-Real-IP {remote_host}" in caddy


def test_pgbouncer_csv_escaping_and_ini() -> None:
    root = _need_repo()
    if root is None:
        print("  SKIP pgbouncer_csv_escaping: корень репо не смонтирован")
        return
    ep = (root / "deploy" / "pgbouncer" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "sed 's/\"/\"\"/g'" in ep
    assert "stats_users" in ep
    assert "idle_transaction_timeout" in ep
    assert "query_timeout" in ep

    # Проверка реального sed на пароле с кавычками и обратным слэшем: a"b\c -> a""b\c.
    if shutil.which("sh") and shutil.which("sed"):
        proc = subprocess.run(
            ["sh", "-c", r'''DB_PASS='a"b\c'; printf '%s' "$DB_PASS" | sed 's/"/""/g' '''],
            capture_output=True, text=True, check=True,
        )
        assert proc.stdout == r'a""b\c', repr(proc.stdout)


def test_compose_ram_and_redis_acl() -> None:
    root = _need_repo()
    if root is None:
        print("  SKIP compose_ram_and_redis_acl: корень репо не смонтирован")
        return
    dev_compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    dev_mem = _sum_dev_mem_mib(dev_compose)
    assert 0 < dev_mem <= 7680, f"Dev mem_limit={dev_mem} MiB > 7680 MiB"
    assert "BACKEND_WORKERS" in dev_compose

    prod = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert 'user: "999:999"' in prod
    assert "/tmp/users.acl" in prod
    assert "exec redis-server --aclfile /tmp/users.acl" in prod
    assert "--requirepass" not in prod
    assert "http://127.0.0.1:2020/healthz" in prod
    assert not (root / "deploy" / "certs" / "russian_trusted_ca.pem").exists()


def test_init_prod_env_permissions_and_tokens() -> None:
    root = _need_repo()
    if root is None:
        print("  SKIP init_prod_env: корень репо не смонтирован")
        return
    sys.path.insert(0, str(root / "scripts"))
    import init_prod_env  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / ".env.prod"
        rc = init_prod_env.main(["--output", str(out_path)])
        assert rc == 0 and out_path.is_file()
        if os.name == "posix":
            mode = stat.S_IMODE(out_path.stat().st_mode)
            assert mode == 0o600, oct(mode)
        raw = out_path.read_text(encoding="utf-8")
        kv = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line and not line.startswith("#"))
        tokens = {
            kv["ADMIN_API_TOKEN"],
            kv["BOT_INGEST_TOKEN"],
            kv["SCRAPER_INGEST_TOKEN"],
            kv["ANON_TOKEN_HMAC_SECRET"],
            kv["REDIS_PASSWORD"],
            kv["METRICS_TOKEN"],
        }
        assert len(tokens) == 6 and all(len(t) >= 24 for t in tokens), "Токены должны быть уникальными"
        assert "TG_WEBAPP_DATA_SECRET" in kv


def test_dr_scripts_and_ci_yaml() -> None:
    root = _need_repo()
    if root is None:
        print("  SKIP dr_scripts_and_ci: корень репо не смонтирован")
        return
    backup_sh = (root / "scripts" / "backup.sh").read_text(encoding="utf-8")
    restore_sh = (root / "scripts" / "restore.sh").read_text(encoding="utf-8")
    assert "flock -n" in backup_sh
    assert "env_value()" in backup_sh
    assert "pgbouncer" in restore_sh and "tg_collector" in restore_sh
    assert re.search(r"\bmc\b.*\bmb\b.*--ignore-existing", restore_sh), "restore.sh должен создавать bucket перед mirror"

    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pip-audit" in ci and "pip-audit || true" not in ci
    assert 'exit-code: "0"' not in ci
    assert "alembic downgrade -1" in ci
    assert "test_f1_security_and_input" in ci


def test_lf_and_no_bom_hygiene() -> None:
    root = _need_repo()
    targets: list[Path] = [
        *sorted((BACKEND_DIR / "alembic" / "versions").glob("*.py")),
        BACKEND_DIR / "alembic" / "script.py.mako",
        BACKEND_DIR / "alembic.ini",
        *sorted((BACKEND_DIR / "certs").glob("*.pem")),
        *sorted(TESTS_DIR.glob("test_f1_*.py")),
    ]
    if root is not None:
        targets.extend([
            root / "Dockerfile.db",
            root / "deploy" / "Caddyfile",
            root / "deploy" / "pgbouncer" / "entrypoint.sh",
            root / "ml_service" / "tests" / "test_f1_ml_limits.py",
        ])
    bad = []
    for path in targets:
        if not path.is_file():
            continue
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf") or b"\r" in data:
            bad.append(str(path))
    assert not bad, f"Обнаружены CR/BOM: {bad}"


CHECKS = [
    ("caddyfile_contracts", test_caddyfile_contracts),
    ("pgbouncer_csv_escaping_and_ini", test_pgbouncer_csv_escaping_and_ini),
    ("compose_ram_and_redis_acl", test_compose_ram_and_redis_acl),
    ("init_prod_env_permissions_and_tokens", test_init_prod_env_permissions_and_tokens),
    ("dr_scripts_and_ci_yaml", test_dr_scripts_and_ci_yaml),
    ("lf_and_no_bom_hygiene", test_lf_and_no_bom_hygiene),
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
