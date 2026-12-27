"""Базовые stdlib-клиенты shell/Docker/HTTP и безопасный парсер `.env` (INF-010)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MSK = timezone(timedelta(hours=3))
SERVICES: tuple[str, ...] = (
    "backend", "worker", "worker-bulk", "ml-service", "bot", "scraper",
    "frontend", "db", "pgbouncer", "redis", "redis-cache", "minio",
)
DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
DEFAULT_SCRAPER_URL = "http://127.0.0.1:9100"
CONTAINER_STATE_DIR = "/app/.state"

_SECRET_KEYS = frozenset({"TELEGRAM_BOT_TOKEN", "DATABASE_URL", "DEEPSEEK_API_KEY"})


@dataclass(frozen=True)
class EnvConfig:
    """Конфигурация хоста из `.env` / `os.environ` без утечки секретов в `__repr__`."""

    db_user: str = "forum"
    db_name: str = "forum"
    minio_bucket: str = "materials"
    llm_max_daily_yuan: float = 4.0
    tg_admin_chat_id: str = ""
    telegram_bot_token: str = ""

    def __repr__(self) -> str:
        has_token = bool(self.telegram_bot_token)
        return (
            f"EnvConfig(db_user={self.db_user!r}, db_name={self.db_name!r}, "
            f"minio_bucket={self.minio_bucket!r}, llm_max_daily_yuan={self.llm_max_daily_yuan!r}, "
            f"tg_admin_chat_id={'set' if self.tg_admin_chat_id else 'unset'}, "
            f"telegram_bot_token={'***' if has_token else 'unset'})"
        )


def _strip_env_value(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    if val.startswith('"'):
        end = val.find('"', 1)
        return val[1:end] if end != -1 else val[1:]
    if val.startswith("'"):
        end = val.find("'", 1)
        return val[1:end] if end != -1 else val[1:]
    if " #" in val:
        val = val.split(" #", 1)[0].rstrip()
    elif "\t#" in val:
        val = val.split("\t#", 1)[0].rstrip()
    return val.strip()


def _read_env_file(env_path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    try:
        text = env_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return parsed
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        parsed[key] = _strip_env_value(raw_val)
    return parsed


def _parse_db_from_url(database_url: str) -> tuple[str, str]:
    if not database_url:
        return "", ""
    try:
        parsed = urllib.parse.urlparse(database_url)
    except ValueError:
        return "", ""
    user = urllib.parse.unquote(parsed.username or "")
    db_name = (parsed.path or "").lstrip("/").split("/", 1)[0]
    return user.strip(), db_name.strip()


def load_env_defaults(compose_dir: str | Path, env_file: str = ".env") -> EnvConfig:
    """Читает безопасные дефолты БД/TG/LLM из `.env` и `os.environ` (закрытие INF-010)."""
    base = Path(compose_dir)
    env_path = Path(env_file) if Path(env_file).is_absolute() else base / env_file
    file_vals = _read_env_file(env_path)

    def get_val(key: str, default: str = "") -> str:
        env_v = os.environ.get(key)
        if env_v is not None and env_v.strip():
            return env_v.strip()
        file_v = file_vals.get(key, "")
        if file_v.strip():
            return file_v.strip()
        return default

    db_url = get_val("DATABASE_URL") or get_val("DATABASE_DIRECT_URL")
    url_user, url_db = _parse_db_from_url(db_url)
    db_user = get_val("POSTGRES_USER") or url_user or "forum"
    db_name = get_val("POSTGRES_DB") or url_db or "forum"
    minio_bucket = get_val("MINIO_BUCKET", "materials") or "materials"
    raw_yuan = get_val("LLM_MAX_DAILY_YUAN", "4.0")
    try:
        max_yuan = float(raw_yuan)
    except ValueError:
        max_yuan = 4.0
    if max_yuan <= 0:
        max_yuan = 4.0
    tg_chat = get_val("TG_ADMIN_CHAT_ID", "")
    if tg_chat in ("0", "None", "none"):
        tg_chat = ""
    tg_token = get_val("TELEGRAM_BOT_TOKEN", "")
    return EnvConfig(
        db_user=db_user,
        db_name=db_name,
        minio_bucket=minio_bucket,
        llm_max_daily_yuan=max_yuan,
        tg_admin_chat_id=tg_chat,
        telegram_bot_token=tg_token,
    )


def safe_print(text: str) -> None:
    """Печать в консоль Windows без падений на кодировке."""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        try:
            sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        except Exception:  # noqa: BLE001
            print(text.encode("ascii", "replace").decode("ascii"), flush=True)


def run_cmd(cmd: list[Any] | tuple[Any, ...], *, cwd=None, timeout: int = 120, input_text: str | None = None):
    """Запуск процесса без shell; возвращает `(rc, stdout, stderr)`."""
    try:
        proc = subprocess.run(
            [str(item) for item in cmd],
            cwd=cwd,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except FileNotFoundError:
        return 127, "", "command not found: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "timeout %ss" % timeout
    except Exception as exc:  # noqa: BLE001
        return 1, "", "%s: %s" % (type(exc).__name__, exc)


def compose_cmd(compose_dir, *args, timeout: int = 120, input_text: str | None = None):
    return run_cmd(
        ["docker", "compose"] + list(args), cwd=compose_dir, timeout=timeout, input_text=input_text
    )


def http_get(url: str, timeout: float = 10.0):
    """GET JSON/текста: `(status_code, latency_ms, body_text, error)`."""
    started = time.perf_counter()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "soak-monitor/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            status = int(getattr(response, "status", 200))
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            return status, latency_ms, body, ""
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return int(exc.code), latency_ms, body, "HTTPError %s" % exc.code
    except Exception as exc:  # noqa: BLE001
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return 0, latency_ms, "", "%s: %s" % (type(exc).__name__, exc)


def parse_mem_mib(raw: str) -> float | None:
    """`123.4MiB / 1.5GiB` → MiB (float) или None."""
    text = str(raw or "").split("/")[0].strip()
    match = re.match(r"^([\d.]+)\s*([KMGT]?i?B)$", text, re.IGNORECASE)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    factors = {
        "b": 1.0 / (1024 * 1024), "kb": 1.0 / 1024, "kib": 1.0 / 1024,
        "mb": 1.0, "mib": 1.0, "gb": 1024.0, "gib": 1024.0, "tb": 1048576.0,
    }
    return round(value * factors.get(unit, 1.0), 1)


def parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def discover_services(compose_dir) -> dict[str, str]:
    """Карта `service -> container name` через `docker compose ps --format`."""
    mapping: dict[str, str] = {}
    rc, out, _err = compose_cmd(
        compose_dir, "ps", "--format", "{{.Name}}|{{.Service}}", timeout=60
    )
    if rc == 0:
        for line in out.splitlines():
            if "|" not in line:
                continue
            name, service = line.split("|", 1)
            name, service = name.strip(), service.strip()
            if name and service:
                mapping[service] = name
    return mapping


class DockerCli:
    """Обёртка над `docker compose exec` (без shell-интерполяции)."""

    def __init__(self, compose_dir: str | Path, db_user: str = "forum", db_name: str = "forum") -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.db_name = db_name

    def compose(self, *args, timeout: int = 180, input_text: str | None = None, check: bool = True):
        rc, out, err = compose_cmd(
            self.compose_dir, *args, timeout=timeout, input_text=input_text
        )
        if rc == 127:
            raise SystemExit("ERROR: не найден `docker` в PATH")
        if rc == 124 and check:
            raise RuntimeError("timeout %ss: %s" % (timeout, " ".join(str(a) for a in args[:6])))
        if check and rc != 0:
            raise RuntimeError(
                "команда не удалась (rc=%s): %s\n%s"
                % (rc, " ".join(str(a) for a in args[:8]), err[:2000])
            )
        return rc, out, err

    def psql(self, sql: str, timeout: int = 120) -> str:
        _rc, out, _err = self.compose(
            "exec", "-T", "db", "psql", "-U", self.db_user, "-d", self.db_name,
            "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
            timeout=timeout,
        )
        return out.strip()

    def psql_json(self, sql: str, timeout: int = 120):
        out = self.psql(sql, timeout=timeout)
        return json.loads(out) if out else None

    def exec_scraper_python(self, script: str, payload=None, timeout: int = 120) -> str:
        input_text = None if payload is None else json.dumps(payload, ensure_ascii=False)
        _rc, out, _err = self.compose(
            "exec", "-T", "scraper", "python", "-c", script,
            timeout=timeout, input_text=input_text,
        )
        return out.strip()

    def read_state(self, name: str):
        rc, out, _err = self.compose(
            "exec", "-T", "scraper", "cat", "%s/%s" % (CONTAINER_STATE_DIR, name),
            timeout=60, check=False,
        )
        if rc != 0 or not out.strip():
            return None
        try:
            return json.loads(out)
        except ValueError:
            return None

    def redis(self, *args, timeout: int = 30) -> str:
        _rc, out, _err = self.compose(
            "exec", "-T", "redis", "redis-cli", *args, timeout=timeout, check=False
        )
        return out.strip()
