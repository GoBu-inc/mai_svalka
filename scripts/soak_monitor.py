#!/usr/bin/env python3
"""Автономный наблюдатель soak-теста (4 часа, Windows-хост, ТОЛЬКО stdlib).

Запускается на хосте пользователя и работает без участия агента:
    python scripts/soak_monitor.py --duration-minutes 240 --interval-minutes 5

Каждый тик (по умолчанию каждые 5 минут):
  1. `docker stats --no-stream` по 12 контейнерам проекта (RAM MiB / CPU % / PIDs);
  2. `/health/ready` backend (код + latency) и `/health` scraper (last_tick,
     pipeline_held, telegram_held, маркеры `last_*`, sources_active, queue_pending);
  3. срез БД через `docker compose exec -T db psql`: materials по статусам,
     discovered_sources, scraped_items_queue, аномалии целостности, crawl_runs,
     web_sources, новые материалы/источники за прогон;
  4. Redis: длины очередей Celery (`celery`/`high`/`bulk`), дневные квоты
     LLM/Vision (`llm_budget:*`), число `rl:*` ключей;
  5. раз в час (и на первом/последнем тике) — сверка MinIO ↔ `material_files`;
  6. дельта логов 12 контейнеров (`docker compose logs --since <interval+1>m
     --no-color --timestamps`): Traceback/CRITICAL/ERROR/WARNING/FloodWait/429/
     500/SSL/Timeout/PermissionError/AuthKeyDuplicated группируются по сигнатуре;
  7. дописывает снимок в `docs/soak_logs/soak_<ts>.jsonl`, печатает строку
     прогресса и обновляет `docs/soak_logs/soak_<ts>_summary.md` (отчёт готов
     уже после первого тика и при досрочном Ctrl+C).

Никаких сторонних пакетов: subprocess/urllib/json/re/datetime/pathlib.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
MSK = timezone(timedelta(hours=3))
SERVICES = (
    "backend", "worker", "worker-bulk", "ml-service", "bot", "scraper",
    "frontend", "db", "pgbouncer", "redis", "redis-cache", "minio",
)
DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
DEFAULT_SCRAPER_URL = "http://127.0.0.1:9100"

#: Признаки ошибок (severity=error) и предупреждений (severity=warn).
ERROR_PATTERNS = (
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"\bCRITICAL\b"),
    re.compile(r"\bERROR\b"),
    re.compile(r"PermissionError"),
    re.compile(r"AuthKeyDuplicated"),
    re.compile(r"HTTP 500\b|\bstatus[=: ]?500\b|\b500 Internal Server Error\b"),
    re.compile(r"TimeoutError|ReadTimeout|ConnectTimeout|Timed out|timed out"),
    re.compile(r"SSLError|CERTIFICATE_VERIFY_FAILED|certificate verify failed|\bSSL: "),
)
WARN_PATTERNS = (
    re.compile(r"\bWARNING\b"),
    re.compile(r"FloodWait"),
    re.compile(r"\b429\b"),
    re.compile(r"\bSSL\b"),
    re.compile(r"\b[Tt]imeout\b"),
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


def run_cmd(cmd, *, cwd=None, timeout=120, input_text=None):
    """Запуск процесса без shell; возвращает (rc, stdout, stderr)."""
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


def compose_cmd(compose_dir, *args, timeout=120, input_text=None):
    return run_cmd(
        ["docker", "compose"] + list(args), cwd=compose_dir, timeout=timeout, input_text=input_text
    )


def http_get(url: str, timeout: float = 10.0):
    """GET JSON/текста: (status_code, latency_ms, body_text, error)."""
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


def parse_mem_mib(raw: str):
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


def parse_iso(value):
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


def discover_services(compose_dir):
    """Карта `service -> container name` через `docker compose ps --format`."""
    mapping = {}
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


def collect_stats(compose_dir, services_map):
    """`docker stats --no-stream` → {service: {ram_mib, cpu_pct, pids}}."""
    rc, out, err = run_cmd(
        [
            "docker", "stats", "--no-stream",
            "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.PIDs}}",
        ],
        timeout=90,
    )
    stats = {}
    if rc != 0:
        return {"error": (err or out or "docker stats failed")[:300]}
    name_to_service = {name: service for service, name in (services_map or {}).items()}
    for line in out.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 4:
            continue
        name, cpu_raw, mem_raw, pids_raw = parts[0], parts[1], parts[2], parts[3]
        service = name_to_service.get(name)
        if service is None:
            # Фолбэк: имя вида `mai_svalka-<service>-1`
            match = re.match(r"^.+?-([a-z][a-z0-9-]*)-1$", name)
            service = match.group(1) if match else None
        if service is None:
            continue
        try:
            cpu_pct = float(str(cpu_raw).replace("%", "").strip() or 0.0)
        except ValueError:
            cpu_pct = None
        try:
            pids = int(str(pids_raw).strip() or 0)
        except ValueError:
            pids = None
        stats[service] = {
            "container": name,
            "ram_mib": parse_mem_mib(mem_raw),
            "cpu_pct": cpu_pct,
            "pids": pids,
        }
    return stats


def collect_health(backend_url, scraper_url):
    """`/health/ready` backend + `/health` scraper (ключевые поля состояния)."""
    result = {"backend": {}, "scraper": {}}
    status, latency, _body, error = http_get(backend_url.rstrip("/") + "/health/ready", 10.0)
    result["backend"] = {"status": status, "latency_ms": latency, "error": error}
    status, latency, body, error = http_get(scraper_url.rstrip("/") + "/health", 10.0)
    scraper = {"http_status": status, "latency_ms": latency, "error": error}
    data = {}
    if body:
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
    scraper["ok"] = data.get("ok")
    for key in (
        "last_tick", "pipeline_held", "telegram_held",
        "last_tg_sync_at", "last_github_sync_at", "last_web_harvest_at",
        "last_discovery_at", "last_tg_discovery_status", "last_web_discovery_status",
        "tg_discovery_cooldown_until", "last_autoheal_fast_at",
        "last_full_sync_at", "last_full_sync_status",
        "sources_active", "tg_sources_active", "queue_pending",
        "startup_sync_active", "last_error",
    ):
        scraper[key] = data.get(key)
    result["scraper"] = scraper
    return result


TICK_SQL_TEMPLATE = r'''
SELECT json_build_object(
  'materials_total', (SELECT count(*) FROM materials),
  'materials_by_status', (SELECT COALESCE(json_object_agg(COALESCE(status, 'null'), n), '{}'::json) FROM (SELECT status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_subject_null', (SELECT count(*) FROM materials WHERE subject_id IS NULL),
  'materials_subjects_distinct', (SELECT count(DISTINCT subject_id) FROM materials WHERE subject_id IS NOT NULL),
  'materials_photo', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['photo-material']),
  'materials_scan', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['scan-material']),
  'document_chunks', (SELECT count(*) FROM document_chunks),
  'material_files', (SELECT count(*) FROM material_files),
  'teachers', (SELECT count(*) FROM teachers),
  'teacher_reviews', (SELECT count(*) FROM teacher_reviews),
  'discovered_total', (SELECT count(*) FROM discovered_sources),
  'discovered_candidates', (SELECT count(*) FROM discovered_sources WHERE status = 'candidate'),
  'discovered_by_type_status', (SELECT COALESCE(json_agg(row_to_json(d)), '[]'::json) FROM (SELECT source_type, status, COALESCE(decided_by, '') AS decided_by, count(*) AS n FROM discovered_sources GROUP BY 1, 2, 3 ORDER BY 1, 2, 3) d),
  'queue_total', (SELECT count(*) FROM scraped_items_queue),
  'queue_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM scraped_items_queue GROUP BY 1) s),
  'anomalies', json_build_object(
    'dup_chunk_groups', (SELECT count(*) FROM (SELECT material_id, md5(content) FROM document_chunks GROUP BY 1, 2 HAVING count(*) > 1) t),
    'approved_without_files', (SELECT count(*) FROM materials m WHERE m.moderation_status = 'approved' AND NOT EXISTS (SELECT 1 FROM material_files f WHERE f.material_id = m.id)),
    'rejected_with_files', (SELECT count(*) FROM materials m WHERE m.moderation_status = 'rejected' AND EXISTS (SELECT 1 FROM material_files f WHERE f.material_id = m.id)),
    'processing_over_15m', (SELECT count(*) FROM materials WHERE status = 'processing' AND updated_at < now() - interval '15 minutes'),
    'needs_rename', (SELECT count(*) FROM materials m WHERE m.status = 'ready' AND m.moderation_status IN ('approved', 'pending') AND (
        char_length(COALESCE(m.title, '')) < 5
        OR m.title ~* '(\s|^)(по|за|для|на|им\.?|и|в|с|к|о|об|от|до|из|при|про)\s*$'
        OR m.title ~ '(им\.?\s*)?([А-ЯЁ]\.\s*){1,2}([А-ЯЁ]\.?)?\s*$'
        OR (char_length(m.title) - char_length(replace(m.title, '(', ''))) <> (char_length(m.title) - char_length(replace(m.title, ')', '')))
        OR m.title ~ '[,\-–—;:]\s*$'
    ))
  ),
  'crawl_runs_by_status', (SELECT COALESCE(json_object_agg(status, n), '{}'::json) FROM (SELECT status, count(*) AS n FROM crawl_runs GROUP BY 1) s),
  'crawl_runs_since', (SELECT COALESCE(json_object_agg(status, n), '{}'::json) FROM (SELECT status, count(*) AS n FROM crawl_runs WHERE started_at >= '__SINCE__'::timestamptz GROUP BY 1) s),
  'crawl_runs_recent', (SELECT COALESCE(json_agg(row_to_json(r)), '[]'::json) FROM (SELECT id, source_id, status, items_created, items_skipped, left(COALESCE(error_summary, ''), 200) AS error_summary FROM crawl_runs ORDER BY id DESC LIMIT 15) r),
  'crawl_runs_errors_since', (SELECT COALESCE(json_agg(row_to_json(r)), '[]'::json) FROM (SELECT id, source_id, status, left(COALESCE(error_summary, ''), 200) AS error_summary FROM crawl_runs WHERE started_at >= '__SINCE__'::timestamptz AND (status <> 'ok' OR COALESCE(error_summary, '') <> '') ORDER BY id DESC LIMIT 25) r),
  'web_sources_total', (SELECT count(*) FROM web_sources),
  'web_sources_active', (SELECT count(*) FROM web_sources WHERE is_active),
  'web_sources_by_type', (SELECT COALESCE(json_agg(row_to_json(w)), '[]'::json) FROM (SELECT source_type, count(*) AS total, count(*) FILTER (WHERE is_active) AS active FROM web_sources GROUP BY 1 ORDER BY 1) w),
  'new_materials_since', (SELECT COALESCE(json_agg(row_to_json(m)), '[]'::json) FROM (SELECT id, left(COALESCE(title, ''), 120) AS title, status, moderation_status FROM materials WHERE created_at >= '__SINCE__'::timestamptz ORDER BY id DESC LIMIT 200) m),
  'moderated_materials_since', (SELECT COALESCE(json_agg(row_to_json(m)), '[]'::json) FROM (SELECT id, left(COALESCE(title, ''), 120) AS title, moderation_status FROM materials WHERE moderated_at >= '__SINCE__'::timestamptz ORDER BY moderated_at DESC LIMIT 200) m),
  'new_discovered_since', (SELECT COALESCE(json_agg(row_to_json(d)), '[]'::json) FROM (SELECT id, source_type, status, COALESCE(decided_by, '') AS decided_by, left(identifier, 120) AS identifier FROM discovered_sources WHERE created_at >= '__SINCE__'::timestamptz ORDER BY id DESC LIMIT 200) d),
  'new_sources_since', (SELECT COALESCE(json_agg(row_to_json(w)), '[]'::json) FROM (SELECT id, name, source_type, is_active FROM web_sources WHERE created_at >= '__SINCE__'::timestamptz ORDER BY id DESC LIMIT 50) w),
  'disabled_sources_since', (SELECT COALESCE(json_agg(row_to_json(w)), '[]'::json) FROM (SELECT id, name, source_type, last_status FROM web_sources WHERE NOT is_active AND updated_at >= '__SINCE__'::timestamptz ORDER BY id DESC LIMIT 50) w),
  'new_teachers_since', (SELECT count(*) FROM teachers WHERE created_at >= '__SINCE__'::timestamptz),
  'new_reviews_since', (SELECT count(*) FROM teacher_reviews WHERE created_at >= '__SINCE__'::timestamptz)
)::text
'''


def collect_db(compose_dir, since_iso: str):
    """Срез БД одним `psql -At -c` (JSON-объект)."""
    safe_since = str(since_iso).replace("'", "''")
    sql = TICK_SQL_TEMPLATE.replace("__SINCE__", safe_since)
    rc, out, err = compose_cmd(
        compose_dir, "exec", "-T", "db", "psql", "-U", "forum", "-d", "forum", "-At", "-c", sql,
        timeout=120,
    )
    if rc != 0:
        return {"error": (err or out or "psql failed")[:400]}
    text = (out or "").strip()
    if not text:
        return {"error": "psql: пустой ответ"}
    try:
        return json.loads(text)
    except ValueError as exc:
        return {"error": "psql JSON parse: %s" % exc, "raw": text[:300]}


def collect_redis(compose_dir):
    """Redis: длины очередей Celery, суточные квоты LLM/Vision, число `rl:*`."""
    day = datetime.now(MSK).strftime("%Y-%m-%d")

    def redis(*args):
        rc, out, _err = compose_cmd(
            compose_dir, "exec", "-T", "redis", "redis-cli", *args, timeout=30
        )
        return (out or "").strip() if rc == 0 else ""

    queues = {}
    for name in ("celery", "high", "bulk"):
        raw = redis("LLEN", name)
        try:
            queues[name] = int(raw)
        except ValueError:
            queues[name] = None
    quotas = {}
    for metric in ("text_calls", "vision_calls", "yuan"):
        raw = redis("GET", "llm_budget:%s:%s" % (day, metric))
        quotas[metric] = raw or "0"
    scan = redis("--scan", "--pattern", "rl:*")
    rl_keys = len([line for line in scan.splitlines() if line.strip()])
    return {"day_msk": day, "queues": queues, "quotas": quotas, "rl_keys": rl_keys}


MINIO_SCRIPT = r"""
import json
from scraper import repository, storage

objects = {str(item.get("key")) for item in storage.list_objects()}
db_keys = set(repository.storage_keys())
print(json.dumps({
    "objects": len(objects),
    "db_keys": len(db_keys),
    "orphans": len(objects - db_keys),
    "missing": len(db_keys - objects),
}))
"""


def collect_minio(compose_dir):
    """Сверка MinIO ↔ `material_files` (через scraper-контейнер)."""
    rc, out, err = compose_cmd(
        compose_dir, "exec", "-T", "scraper", "python", "-c", MINIO_SCRIPT, timeout=240
    )
    if rc != 0:
        return {"error": (err or out or "minio snapshot failed")[:300]}
    try:
        return json.loads((out or "").strip())
    except ValueError:
        return {"error": "minio snapshot JSON", "raw": (out or "")[:200]}


LOG_LINE_RE = re.compile(r"^(?P<svc>[A-Za-z0-9_.-]+)\s+\|\s?(?P<rest>.*)$")
TS_PREFIX_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\s?(?P<msg>.*)$"
)


def log_signature(message: str) -> str:
    """Нормализованная сигнатура строки лога (без id/чисел/таймстампов)."""
    text = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\s]*", "<ts>", message)
    text = re.sub(r"\b[0-9a-fA-F]{8,}\b", "<hex>", text)
    text = re.sub(r"\d+(?:\.\d+)?", "N", text)
    text = re.sub(r"\s+", " ", text).strip()
    return (text or message.strip())[:140]


def classify_log_line(message: str) -> str:
    """`error` | `warn` | '' по словарю паттернов.

    Явные уровни (`Traceback/CRITICAL/ERROR/PermissionError/AuthKeyDuplicated`)
    приоритетнее всего; строка с явным `WARNING` (даже с `ReadTimeout`/`429`)
    считается предупреждением, а не ошибкой.
    """
    for pattern in ERROR_PATTERNS[:5]:
        if pattern.search(message):
            return "error"
    if WARN_PATTERNS[0].search(message):
        return "warn"
    for pattern in ERROR_PATTERNS[5:]:
        if pattern.search(message):
            return "error"
    for pattern in WARN_PATTERNS[1:]:
        if pattern.search(message):
            return "warn"
    return ""


def collect_logs(compose_dir, since_minutes, seen, groups):
    """Дельта логов всех сервисов; обновляет `groups` и возвращает счётчики окна."""
    since_arg = "%dm" % max(1, int(since_minutes))
    rc, out, err = compose_cmd(
        compose_dir, "logs", "--since", since_arg, "--no-color", "--timestamps", timeout=180
    )
    if rc != 0 and not out:
        return {"error": (err or "docker compose logs failed")[:300], "errors": 0,
                "warnings": 0, "samples": []}
    counts = {"errors": 0, "warnings": 0}
    samples = []
    for line in out.splitlines():
        match = LOG_LINE_RE.match(line)
        if not match:
            continue
        svc = re.sub(r"-\d+$", "", match.group("svc").strip())
        rest = match.group("rest")
        ts_match = TS_PREFIX_RE.match(rest)
        ts = ts_match.group("ts") if ts_match else ""
        msg = ts_match.group("msg") if ts_match else rest
        if not msg.strip():
            continue
        severity = classify_log_line(msg)
        if not severity:
            continue
        seen_key = (svc, ts, msg[:200])
        if seen_key in seen:
            continue
        seen.add(seen_key)
        if len(seen) > 80000:
            seen.clear()
            seen.add(seen_key)
        counts["errors" if severity == "error" else "warnings"] += 1
        sig = log_signature(msg)
        key = "%s|%s|%s" % (svc, severity, sig)
        group = groups.get(key)
        if group is None:
            group = {
                "service": svc, "severity": severity, "signature": sig,
                "count": 0, "first_ts": ts, "last_ts": ts,
                "sample": msg.strip()[:300],
            }
            groups[key] = group
        if ts and (not group.get("first_ts") or ts < group["first_ts"]):
            group["first_ts"] = ts
        if ts and (not group.get("last_ts") or ts > group["last_ts"]):
            group["last_ts"] = ts
        group["count"] = int(group.get("count") or 0) + 1
        if len(samples) < 8:
            samples.append({
                "service": svc, "severity": severity, "signature": sig,
                "sample": msg.strip()[:200],
            })
    return {
        "errors": counts["errors"],
        "warnings": counts["warnings"],
        "samples": samples,
        "groups_total": len(groups),
    }


# ---- сводный отчёт (_summary.md) -------------------------------------------


def _dget(data, *path):
    cur = data
    for key in path:
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _dget0(data, *path):
    value = _dget(data, *path)
    return 0 if value is None else value


def _as_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _delta_str(before, after):
    b, a = _as_int(before), _as_int(after)
    if b is None or a is None:
        return "-"
    diff = a - b
    return ("+%d" % diff) if diff > 0 else str(diff)


def _discovered_count(snapshot, status):
    groups = _dget(snapshot, "db", "discovered_by_type_status") or []
    total = 0
    for item in groups:
        if isinstance(item, dict) and item.get("status") == status:
            total += int(item.get("n") or 0)
    return total


def _metric_rows(before, after):
    """Строки таблицы «Было на старте → Стало → Дельта»."""

    def m(label, getter):
        b = getter(before) if before else None
        a = getter(after) if after else None
        return (label, b, a, _delta_str(b, a))

    return [
        m("materials всего", lambda s: _dget(s, "db", "materials_total")),
        m("materials approved", lambda s: _dget0(s, "db", "materials_by_moderation", "approved")),
        m("materials pending", lambda s: _dget0(s, "db", "materials_by_moderation", "pending")),
        m("materials rejected", lambda s: _dget0(s, "db", "materials_by_moderation", "rejected")),
        m("materials ready (status)", lambda s: _dget0(s, "db", "materials_by_status", "ready")),
        m("materials processing", lambda s: _dget0(s, "db", "materials_by_status", "processing")),
        m("materials subject_id NULL", lambda s: _dget(s, "db", "materials_subject_null")),
        m("subjects (различных у материалов)", lambda s: _dget(s, "db", "materials_subjects_distinct")),
        m("materials [photo-material]", lambda s: _dget(s, "db", "materials_photo")),
        m("materials [scan-material]", lambda s: _dget(s, "db", "materials_scan")),
        m("document_chunks", lambda s: _dget(s, "db", "document_chunks")),
        m("material_files", lambda s: _dget(s, "db", "material_files")),
        m("teachers", lambda s: _dget(s, "db", "teachers")),
        m("teacher_reviews", lambda s: _dget(s, "db", "teacher_reviews")),
        m("discovered_sources всего", lambda s: _dget(s, "db", "discovered_total")),
        m("discovered candidate", lambda s: _dget(s, "db", "discovered_candidates")),
        m("discovered approved", lambda s: _discovered_count(s, "approved")),
        m("discovered rejected", lambda s: _discovered_count(s, "rejected")),
        m("scraped_items_queue всего", lambda s: _dget(s, "db", "queue_total")),
        m("queue pending", lambda s: _dget0(s, "db", "queue_by_moderation", "pending")),
        m("queue approved", lambda s: _dget0(s, "db", "queue_by_moderation", "approved")),
        m("queue rejected", lambda s: _dget0(s, "db", "queue_by_moderation", "rejected")),
        m("web_sources active", lambda s: _dget(s, "db", "web_sources_active")),
        m("web_sources всего", lambda s: _dget(s, "db", "web_sources_total")),
        m("MinIO objects", lambda s: _dget(s, "minio", "objects")),
        m("MinIO orphans", lambda s: _dget(s, "minio", "orphans")),
        m("MinIO missing", lambda s: _dget(s, "minio", "missing")),
        m("Redis celery queue", lambda s: _dget(s, "redis", "queues", "celery")),
        m("Redis high queue", lambda s: _dget(s, "redis", "queues", "high")),
        m("Redis bulk queue", lambda s: _dget(s, "redis", "queues", "bulk")),
        m("Redis llm_budget text_calls", lambda s: _dget(s, "redis", "quotas", "text_calls")),
        m("Redis llm_budget vision_calls", lambda s: _dget(s, "redis", "quotas", "vision_calls")),
        m("Redis llm_budget yuan", lambda s: _dget(s, "redis", "quotas", "yuan")),
        m("Redis rl:* ключей", lambda s: _dget(s, "redis", "rl_keys")),
    ]


def _anomaly_rows(before, after):
    def m(label, key):
        b = _dget(before, "db", "anomalies", key)
        a = _dget(after, "db", "anomalies", key)
        return (label, b, a, _delta_str(b, a))

    return [
        m("дубли document_chunks (группы material_id+md5)", "dup_chunk_groups"),
        m("approved без файлов", "approved_without_files"),
        m("rejected с файлами", "rejected_with_files"),
        m("processing > 15 минут", "processing_over_15m"),
        m("кривые/короткие заголовки (needs-rename ≈)", "needs_rename"),
    ]


def _stats_table(baseline, ticks):
    """Таблица RAM/CPU/PIDs по контейнерам: start/min/max/end/delta."""
    series = {}
    for snap in [baseline] + list(ticks or []):
        stats = (snap or {}).get("stats") or {}
        if not isinstance(stats, dict):
            continue
        for svc, item in stats.items():
            if not isinstance(item, dict):
                continue
            entry = series.setdefault(svc, {"ram": [], "cpu": [], "pids": []})
            if item.get("ram_mib") is not None:
                entry["ram"].append(float(item["ram_mib"]))
            if item.get("cpu_pct") is not None:
                entry["cpu"].append(float(item["cpu_pct"]))
            if item.get("pids") is not None:
                entry["pids"].append(int(item["pids"]))
    rows = []
    for svc in sorted(series.keys(), key=lambda n: (SERVICES.index(n) if n in SERVICES else 99, n)):
        data = series[svc]
        rams = [r for r in data["ram"] if r is not None]
        cpus = data["cpu"]
        pids = data["pids"]
        first = data["ram"][0] if data["ram"] else None
        last = data["ram"][-1] if data["ram"] else None
        delta = round(last - first, 1) if first is not None and last is not None else None
        rows.append((
            svc, first, min(rams) if rams else None, max(rams) if rams else None,
            last, delta,
            round(sum(cpus) / len(cpus), 1) if cpus else None,
            round(max(cpus), 1) if cpus else None,
            max(pids) if pids else None,
        ))
    return rows


def _scheduler_section(ticks, interval_minutes):
    """Зависания планировщика: паузы `last_tick` и удержания локов."""
    stale_ticks = 0
    max_gap_sec = 0.0
    last_seen = None
    for snap in ticks or []:
        scr = _dget(snap, "health", "scraper") or {}
        lt = parse_iso(scr.get("last_tick"))
        if lt is None:
            stale_ticks += 1
            continue
        if last_seen is None:
            last_seen = lt
            continue
        if lt > last_seen:
            gap = (lt - last_seen).total_seconds()
            if gap > max_gap_sec:
                max_gap_sec = gap
            last_seen = lt
        else:
            stale_ticks += 1

    def longest_held(key):
        current = 0
        longest = 0
        for snap in ticks or []:
            held = bool(_dget(snap, "health", "scraper", key))
            current = current + 1 if held else 0
            longest = max(longest, current)
        return longest

    p_ticks = longest_held("pipeline_held")
    t_ticks = longest_held("telegram_held")
    last_snap = (list(ticks or []) or [None])[-1] or {}
    scr = _dget(last_snap, "health", "scraper") or {}
    return {
        "stale_ticks": stale_ticks,
        "max_last_tick_gap_sec": round(max_gap_sec, 1),
        "pipeline_held_longest_ticks": p_ticks,
        "pipeline_held_longest_min": p_ticks * int(interval_minutes),
        "telegram_held_longest_ticks": t_ticks,
        "telegram_held_longest_min": t_ticks * int(interval_minutes),
        "last_tick": scr.get("last_tick"),
        "last_error": scr.get("last_error"),
    }


def _build_errors_section(groups):
    lines = ["## 4. Ошибки и предупреждения (сводный каталог)", ""]
    items = list((groups or {}).values())
    if not items:
        lines.append("Ошибок и предупреждений в логах за прогон не найдено.")
        lines.append("")
        return lines
    errors = sorted(
        [g for g in items if g.get("severity") == "error"],
        key=lambda g: -int(g.get("count") or 0),
    )
    warns = sorted(
        [g for g in items if g.get("severity") != "error"],
        key=lambda g: -int(g.get("count") or 0),
    )
    lines.append(
        "Итого: error-групп **%d** (строк %d), warn-групп **%d** (строк %d)."
        % (
            len(errors), sum(int(g.get("count") or 0) for g in errors),
            len(warns), sum(int(g.get("count") or 0) for g in warns),
        )
    )
    lines.append("")
    for title, group_list in (
        ("### Ошибки (ERROR/CRITICAL/Traceback/500/Timeout/SSL/PermissionError/AuthKeyDuplicated)", errors),
        ("### Предупреждения (WARNING/FloodWait/429/SSL/timeout)", warns),
    ):
        lines.append(title)
        lines.append("")
        if not group_list:
            lines.append("_нет_")
            lines.append("")
            continue
        lines.append("| Сервис | Строк | Первый | Последний | Сигнатура / пример |")
        lines.append("|---|---:|---|---|---|")
        for group in group_list[:80]:
            sample = str(group.get("sample") or group.get("signature") or "")
            sample = sample.replace("|", "\\|").replace("\n", " ")[:160]
            lines.append(
                "| %s | %s | %s | %s | `%s` |"
                % (
                    group.get("service"), group.get("count"),
                    group.get("first_ts") or "-", group.get("last_ts") or "-", sample,
                )
            )
        lines.append("")
    return lines


def _build_activity_section(last_db):
    db = last_db or {}
    lines = ["## 5. Активность за прогон: новые/отключённые источники и материалы", ""]
    new_disc = db.get("new_discovered_since") or []
    lines.append("### discovered_sources (новые за прогон): %d" % len(new_disc))
    lines.append("")
    if new_disc:
        lines.append("| id | type | status | decided_by | identifier |")
        lines.append("|---:|---|---|---|---|")
        for item in new_disc[:30]:
            ident = str(item.get("identifier") or "").replace("|", "\\|")[:100]
            lines.append(
                "| %s | %s | %s | %s | `%s` |"
                % (item.get("id"), item.get("source_type"), item.get("status"),
                   item.get("decided_by") or "-", ident)
            )
        lines.append("")
    new_src = db.get("new_sources_since") or []
    lines.append("### web_sources (новые за прогон): %d" % len(new_src))
    lines.append("")
    for item in new_src[:20]:
        lines.append("- #%s %s (%s, is_active=%s)" % (
            item.get("id"), item.get("name"), item.get("source_type"), item.get("is_active")))
    if new_src:
        lines.append("")
    disabled = db.get("disabled_sources_since") or []
    lines.append("### web_sources отключённые за прогон: %d" % len(disabled))
    lines.append("")
    for item in disabled[:20]:
        lines.append("- #%s %s (%s, last_status=%s)" % (
            item.get("id"), item.get("name"), item.get("source_type"), item.get("last_status")))
    if disabled:
        lines.append("")
    new_mat = db.get("new_materials_since") or []
    lines.append("### Новые материалы за прогон: %d (показано до 30)" % len(new_mat))
    lines.append("")
    for item in new_mat[:30]:
        title = str(item.get("title") or "").replace("\n", " ")[:90]
        lines.append("- #%s [%s/%s] %s" % (
            item.get("id"), item.get("status"), item.get("moderation_status"), title))
    if new_mat:
        lines.append("")
    mod_mat = db.get("moderated_materials_since") or []
    lines.append("### Пересортированные материалы (moderated_at за прогон): %d (до 30)" % len(mod_mat))
    lines.append("")
    for item in mod_mat[:30]:
        title = str(item.get("title") or "").replace("\n", " ")[:90]
        lines.append("- #%s [%s] %s" % (item.get("id"), item.get("moderation_status"), title))
    if mod_mat:
        lines.append("")
    crawl_errors = db.get("crawl_runs_errors_since") or []
    lines.append("### crawl_runs с ошибками/partial за прогон: %d" % len(crawl_errors))
    lines.append("")
    for item in crawl_errors[:15]:
        err = str(item.get("error_summary") or "").replace("\n", " ")[:120]
        lines.append("- run #%s source=%s status=%s: %s" % (
            item.get("id"), item.get("source_id"), item.get("status"), err))
    if crawl_errors:
        lines.append("")
    return lines


def _fmt_value(value):
    if value is None:
        return "-"
    if isinstance(value, float):
        return ("%.2f" % value).rstrip("0").rstrip(".")
    return str(value)


def build_summary_markdown(state):
    args = state.get("args") or {}
    baseline = state.get("baseline") or {}
    ticks = state.get("ticks") or []
    groups = state.get("groups") or {}
    last = ticks[-1] if ticks else baseline
    interval = int(args.get("interval_minutes") or 5)
    duration = int(args.get("duration_minutes") or 240)
    started = state.get("started_at_utc") or baseline.get("time_utc")
    finished = state.get("finished_at_utc") or (last or {}).get("time_utc")
    lines = []
    lines.append("# Soak-тест: сводка наблюдателя (`%s`)" % state.get("run_id"))
    lines.append("")
    lines.append("- Старт (UTC): %s; окончание: %s" % (started, finished))
    lines.append(
        "- План: %s мин, интервал %s мин; тиков выполнено: %s из %s"
        % (duration, interval, len(ticks), state.get("total_ticks"))
    )
    lines.append(
        "- Хост: %s; Python %s; compose-dir: `%s`"
        % (state.get("host"), state.get("python"), args.get("compose_dir"))
    )
    if state.get("finalized_early"):
        lines.append("- **Внимание:** прогон прерван досрочно (Ctrl+C) — отчёт содержит данные на момент остановки.")
    lines.append("")

    lines.append("## 1. Счётчики: Было на старте → Стало через %s → Дельта" % state.get("elapsed_human", "-"))
    lines.append("")
    lines.append("| Счётчик | Было на старте | Стало | Дельта |")
    lines.append("|---|---:|---:|---:|")
    for label, before, after, delta in _metric_rows(baseline, last):
        lines.append("| %s | %s | %s | %s |" % (label, _fmt_value(before), _fmt_value(after), delta))
    lines.append("")
    lines.append("### 1b. Аномалии целостности")
    lines.append("")
    lines.append("| Аномалия | Было | Стало | Дельта |")
    lines.append("|---|---:|---:|---:|")
    for label, before, after, delta in _anomaly_rows(baseline, last):
        lines.append("| %s | %s | %s | %s |" % (label, _fmt_value(before), _fmt_value(after), delta))
    lines.append("")
    lines.append(
        "_Примечание:_ квоты Redis `llm_budget:*` обнуляются в 00:00 МСК — "
        "при переходе через полночь дельта по ним может быть отрицательной."
    )
    lines.append("")

    lines.append("## 2. RAM / CPU по контейнерам (MiB, %)")
    lines.append("")
    lines.append("| Контейнер | RAM start | RAM min | RAM max | RAM end | Δ RAM | CPU avg % | CPU max % | PIDs max |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for svc, first, low, high, end, delta, cpu_avg, cpu_max, pids_max in _stats_table(baseline, ticks):
        delta_str = ("%+0.1f" % delta) if isinstance(delta, (int, float)) else "-"
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (svc, _fmt_value(first), _fmt_value(low), _fmt_value(high),
               _fmt_value(end), delta_str, _fmt_value(cpu_avg),
               _fmt_value(cpu_max), _fmt_value(pids_max))
        )
    lines.append("")

    sched = _scheduler_section(ticks, interval)
    last_scr = _dget(last, "health", "scraper") or {}
    lines.append("## 3. Проверка зависаний планировщика")
    lines.append("")
    lines.append("- Сэмплов, где `last_tick` не двигался: **%s** из %s" % (sched["stale_ticks"], len(ticks)))
    lines.append("- Максимальная пауза между обновлениями `last_tick`: **%s c** (штатный тик планировщика 60 c)" % sched["max_last_tick_gap_sec"])
    lines.append("- `pipeline.lock` удерживался подряд максимум: **%s тик(ов) ≈ %s мин**" % (
        sched["pipeline_held_longest_ticks"], sched["pipeline_held_longest_min"]))
    lines.append("- `telegram.lock` удерживался подряд максимум: **%s тик(ов) ≈ %s мин**" % (
        sched["telegram_held_longest_ticks"], sched["telegram_held_longest_min"]))
    lines.append(
        "- Последний `last_tick`: %s; `last_error`: %s"
        % (last_scr.get("last_tick"), last_scr.get("last_error"))
    )
    lines.append(
        "- Маркеры на конец прогона: last_tg_sync_at=%s, last_github_sync_at=%s, "
        "last_web_harvest_at=%s, last_discovery_at=%s, last_autoheal_fast_at=%s"
        % (
            last_scr.get("last_tg_sync_at"), last_scr.get("last_github_sync_at"),
            last_scr.get("last_web_harvest_at"), last_scr.get("last_discovery_at"),
            last_scr.get("last_autoheal_fast_at"),
        )
    )
    lines.append(
        "- discovery статусы: tg=%s, web=%s; cooldown=%s; startup_sync_active=%s; "
        "pipeline_held=%s; telegram_held=%s"
        % (
            last_scr.get("last_tg_discovery_status"), last_scr.get("last_web_discovery_status"),
            last_scr.get("tg_discovery_cooldown_until"), last_scr.get("startup_sync_active"),
            last_scr.get("pipeline_held"), last_scr.get("telegram_held"),
        )
    )
    lines.append(
        "- sources_active=%s, tg_sources_active=%s, queue_pending=%s"
        % (last_scr.get("sources_active"), last_scr.get("tg_sources_active"), last_scr.get("queue_pending"))
    )
    lines.append("")

    lines.extend(_build_errors_section(groups))
    lines.extend(_build_activity_section(_dget(last, "db")))
    return "\n".join(lines) + "\n"


def collect_snapshot(compose_dir, args, services_map, since_iso, *, do_minio, seen, groups,
                     index=0, total=0, elapsed=0.0):
    """Полный снимок одного тика (baseline — index=0)."""
    now = datetime.now(timezone.utc)
    snapshot = {
        "type": "tick" if index else "baseline",
        "index": index,
        "total": total,
        "time_utc": now.isoformat(),
        "time_msk": now.astimezone(MSK).isoformat(),
        "elapsed_sec": round(elapsed, 1),
        "stats": collect_stats(compose_dir, services_map),
        "health": collect_health(args.backend_url, args.scraper_url),
        "db": collect_db(compose_dir, since_iso),
        "redis": collect_redis(compose_dir),
    }
    snapshot["minio"] = collect_minio(compose_dir) if do_minio else None
    if index:
        snapshot["logs"] = collect_logs(
            compose_dir, int(args.interval_minutes) + 1, seen, groups
        )
    else:
        snapshot["logs"] = {"errors": 0, "warnings": 0, "samples": [], "groups_total": 0}
    return snapshot


def format_progress(snapshot, index, total, elapsed_sec, prev_last_tick):
    db = snapshot.get("db") or {}
    mod = db.get("materials_by_moderation") or {}
    logs = snapshot.get("logs") or {}
    stats = snapshot.get("stats") or {}
    ram = _dget(stats, "backend", "ram_mib")
    scr = _dget(snapshot, "health", "scraper") or {}
    last_tick = scr.get("last_tick")
    fresh = "fresh" if last_tick and last_tick != prev_last_tick else "stale"
    hours = int(elapsed_sec // 3600)
    mins = int((elapsed_sec % 3600) // 60)
    return (
        "[%d/%d %02d:%02d] mat: %s/%s/%s | disc: %s | errs: %s | warn: %s | "
        "ram_backend: %sM | tick: %s"
        % (
            index, total, hours, mins,
            mod.get("approved", "-"), mod.get("pending", "-"), mod.get("rejected", "-"),
            db.get("discovered_total", "-"),
            logs.get("errors", 0), logs.get("warnings", 0),
            _fmt_value(ram), fresh,
        )
    )


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(
        description="Автономный наблюдатель soak-теста (только stdlib, Windows-хост)"
    )
    parser.add_argument("--duration-minutes", type=int, default=240, help="длительность прогона (по умолчанию 240)")
    parser.add_argument("--interval-minutes", type=int, default=5, help="интервал тика (по умолчанию 5)")
    parser.add_argument("--out-dir", default=str(ROOT_DIR / "docs" / "soak_logs"), help="каталог для JSONL/summary")
    parser.add_argument("--compose-dir", default=str(ROOT_DIR), help="каталог docker compose (по умолчанию корень репо)")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL, help="URL backend (по умолчанию http://127.0.0.1:8000)")
    parser.add_argument("--scraper-url", default=DEFAULT_SCRAPER_URL, help="URL health scraper (по умолчанию http://127.0.0.1:9100)")
    args = parser.parse_args(argv)
    if args.duration_minutes <= 0 or args.interval_minutes <= 0:
        safe_print("ERROR: --duration-minutes и --interval-minutes должны быть > 0")
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = out_dir / ("soak_%s.jsonl" % run_ts)
    summary_path = out_dir / ("soak_%s_summary.md" % run_ts)
    total_ticks = max(1, int(round(args.duration_minutes / float(args.interval_minutes))))
    interval_seconds = float(args.interval_minutes) * 60.0
    start_wall = datetime.now(timezone.utc)
    since_iso = start_wall.isoformat()
    start_mono = time.monotonic()

    state = {
        "run_id": run_ts,
        "args": vars(args),
        "started_at_utc": since_iso,
        "total_ticks": total_ticks,
        "baseline": None,
        "ticks": [],
        "groups": {},
        "host": platform.node(),
        "python": platform.python_version(),
        "elapsed_human": "0 мин",
    }
    seen = set()

    def append_jsonl(record):
        with jsonl_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def write_summary(finalized_early=False):
        state["finalized_early"] = finalized_early
        state["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        summary_path.write_text(build_summary_markdown(state), encoding="utf-8", newline="\n")

    services_map = discover_services(args.compose_dir)
    safe_print(
        "[soak] старт %s: duration=%sмин interval=%sмин ticks=%s out=%s"
        % (since_iso, args.duration_minutes, args.interval_minutes, total_ticks, out_dir)
    )
    try:
        baseline = collect_snapshot(
            args.compose_dir, args, services_map, since_iso,
            do_minio=True, seen=seen, groups=state["groups"],
            index=0, total=total_ticks, elapsed=0.0,
        )
    except Exception as exc:  # noqa: BLE001 — baseline не должен ронять прогон
        baseline = {"type": "baseline", "time_utc": since_iso, "error": str(exc)}
    state["baseline"] = baseline
    append_jsonl(baseline)
    write_summary()
    safe_print("[soak] baseline снят; первый тик через %s мин" % args.interval_minutes)

    prev_last_tick = _dget(baseline, "health", "scraper", "last_tick")
    every = max(1, int(60 / max(1, int(args.interval_minutes))))
    try:
        for index in range(1, total_ticks + 1):
            target = start_mono + index * interval_seconds
            while True:
                remaining = target - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))
            elapsed = time.monotonic() - start_mono
            do_minio = (index == 1) or (index == total_ticks) or (index % every == 0)
            snapshot = collect_snapshot(
                args.compose_dir, args, services_map, since_iso,
                do_minio=do_minio, seen=seen, groups=state["groups"],
                index=index, total=total_ticks, elapsed=elapsed,
            )
            state["ticks"].append(snapshot)
            state["elapsed_human"] = "%.0f мин" % (elapsed / 60.0)
            append_jsonl(snapshot)
            write_summary()
            safe_print(format_progress(snapshot, index, total_ticks, elapsed, prev_last_tick))
            prev_last_tick = _dget(snapshot, "health", "scraper", "last_tick")
    except KeyboardInterrupt:
        safe_print("[soak] Ctrl+C — сохраняю сводку и выхожу")
        write_summary(finalized_early=True)
        safe_print("[soak] summary: %s" % summary_path)
        return 0
    write_summary()
    safe_print("[soak] готово. JSONL: %s" % jsonl_path)
    safe_print("[soak] summary: %s" % summary_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
