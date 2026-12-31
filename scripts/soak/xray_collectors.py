"""Сборщики рантайм-метрик для X-Ray монитора (`/metrics`, `redis-cache`, MinIO префиксы)."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from .shell_clients import MSK, compose_cmd, http_get, parse_iso

_PROM_LINE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})?\s+(?P<val>[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*$"
)
_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="([^"]*)"')

_MINIO_PREFIX_SCRIPT = r"""
import json
from datetime import datetime, timedelta, timezone
from scraper import storage

now = datetime.now(timezone.utc)
cutoff = now - timedelta(hours=1)
buckets = {
    "quarantine-raw/": {"count": 0, "bytes": 0},
    "clean/": {"count": 0, "bytes": 0},
    "preview/": {"count": 0, "bytes": 0},
    "legacy/": {"count": 0, "bytes": 0},
    "other": {"count": 0, "bytes": 0},
}
old_quarantine_keys = []
total_objects = 0
total_bytes = 0

for item in storage.list_objects():
    key = str(item.get("key") or "")
    size = int(item.get("size") or 0)
    total_objects += 1
    total_bytes += size
    matched = "other"
    for prefix in ("quarantine-raw/", "clean/", "preview/", "legacy/"):
        if key.startswith(prefix):
            matched = prefix
            break
    buckets[matched]["count"] += 1
    buckets[matched]["bytes"] += size
    if matched == "quarantine-raw/":
        lm = item.get("last_modified")
        dt = None
        if isinstance(lm, datetime):
            dt = lm if lm.tzinfo else lm.replace(tzinfo=timezone.utc)
        elif lm:
            try:
                raw = str(lm).strip()
                if raw.endswith("Z"):
                    raw = raw[:-1] + "+00:00"
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except ValueError:
                dt = None
        if dt is not None and dt < cutoff:
            old_quarantine_keys.append(key[:120])

for b in buckets.values():
    b["mb"] = round(b["bytes"] / (1024.0 * 1024.0), 2)

print(json.dumps({
    "total_objects": total_objects,
    "total_mb": round(total_bytes / (1024.0 * 1024.0), 2),
    "prefixes": buckets,
    "quarantine_old_1h_count": len(old_quarantine_keys),
    "quarantine_old_1h_keys": old_quarantine_keys[:20],
}))
"""


def parse_prometheus_metrics(raw_text: str) -> dict[str, Any]:
    """Разбирает ключевые метрики `/metrics` без сторонних зависимостей."""
    parsed: dict[str, Any] = {
        "queue_depths": {},
        "outbox": {},
        "llm_cost_yuan": {},
        "llm_calls": {},
        "ai_cache": {},
    }
    for line in (raw_text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _PROM_LINE_RE.match(line)
        if not m:
            continue
        name = m.group("name")
        labels = dict(_LABEL_RE.findall(m.group("labels") or ""))
        try:
            val = float(m.group("val"))
        except ValueError:
            continue
        if name == "mai_celery_queue_depth" and "queue" in labels:
            parsed["queue_depths"][labels["queue"]] = int(val)
        elif name == "mai_outbox_events" and "status" in labels:
            parsed["outbox"][labels["status"]] = int(val)
        elif name == "mai_llm_cost_yuan_total" and "scope" in labels:
            parsed["llm_cost_yuan"][labels["scope"]] = round(val, 6)
        elif name == "mai_llm_calls_total" and "scope" in labels:
            parsed["llm_calls"][labels["scope"]] = int(val)
        elif name == "mai_ai_cache_total" and "result" in labels:
            parsed["ai_cache"][labels["result"]] = int(val)
    return parsed


def collect_backend_metrics(backend_url: str) -> dict[str, Any]:
    """Собирает `/metrics` с backend (в т.ч. очереди `bulk-fast` и `celery`)."""
    url = backend_url.rstrip("/") + "/metrics"
    status, latency_ms, body, error = http_get(url, 10.0)
    if status != 200 or not body:
        return {"http_status": status, "latency_ms": latency_ms, "error": error or f"HTTP {status}"}
    data = parse_prometheus_metrics(body)
    data["http_status"] = status
    data["latency_ms"] = latency_ms
    return data


def collect_backend_ready(backend_url: str) -> dict[str, Any]:
    """Собирает `/health/ready` с backend."""
    url = backend_url.rstrip("/") + "/health/ready"
    status, latency_ms, body, error = http_get(url, 10.0)
    checks: dict[str, Any] = {}
    ok: bool | None = None
    if body:
        try:
            loaded = json.loads(body)
            if isinstance(loaded, dict):
                ok = loaded.get("ok")
                if isinstance(loaded.get("checks"), dict):
                    checks = loaded["checks"]
        except ValueError:
            pass
    return {
        "http_status": status,
        "latency_ms": latency_ms,
        "ok": ok if ok is not None else (status == 200),
        "checks": checks,
        "error": error,
    }


def _parse_redis_info(raw_info: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (raw_info or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip()
    return out


def _to_int(raw: Any, default: int = 0) -> int:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


def _parse_cb_until(raw_val: str, now_ts: float | None = None) -> tuple[bool, int, str]:
    val = str(raw_val or "").strip()
    if not val:
        return False, 0, ""
    now_epoch = time.time() if now_ts is None else float(now_ts)
    try:
        until_epoch = float(val)
        rem = max(0, int(round(until_epoch - now_epoch)))
        return until_epoch > now_epoch, rem, val
    except ValueError:
        pass
    dt = parse_iso(val)
    if dt is not None:
        until_epoch = dt.timestamp()
        rem = max(0, int(round(until_epoch - now_epoch)))
        return until_epoch > now_epoch, rem, val
    return False, 0, val


def _redis_exec(compose_dir: Any, service: str, *args: str, timeout: int = 20) -> str:
    rc, out, _err = compose_cmd(
        compose_dir, "exec", "-T", service, "redis-cli", *args, timeout=timeout
    )
    return (out or "").strip() if rc == 0 else ""


def _scan_keys(compose_dir: Any, service: str, pattern: str, *, limit: int = 100) -> list[str]:
    raw = _redis_exec(compose_dir, service, "--scan", "--pattern", pattern, timeout=25)
    if not raw:
        return []
    keys = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return keys[:limit]


def collect_redis_xray(compose_dir: Any) -> dict[str, Any]:
    """Срез `redis` (CB, бюджет, alerts, doc_conv_attempts, locks) и `redis-cache`."""
    day = datetime.now(MSK).strftime("%Y-%m-%d")

    queues: dict[str, int | None] = {}
    for q in ("high", "celery", "bulk-fast", "bulk"):
        raw = _redis_exec(compose_dir, "redis", "LLEN", q)
        queues[q] = _to_int(raw, -1) if raw else None
        if queues[q] == -1:
            queues[q] = None

    quotas: dict[str, str] = {}
    for metric in (
        "text_calls", "vision_calls", "yuan", "vision_yuan",
        "live_calls", "live_yuan", "prompt_tokens", "completion_tokens",
    ):
        quotas[metric] = _redis_exec(compose_dir, "redis", "GET", f"llm_budget:{day}:{metric}") or "0"

    cb_raw = _redis_exec(compose_dir, "redis", "GET", "llm_cb:deepseek:until")
    cb_open, cb_rem_s, cb_until = _parse_cb_until(cb_raw)

    alerts_len = _to_int(_redis_exec(compose_dir, "redis", "LLEN", "scraper:admin_alerts"))
    alerts_sample_raw = _redis_exec(compose_dir, "redis", "LRANGE", "scraper:admin_alerts", "0", "4")
    alerts_sample = [ln.strip()[:160] for ln in alerts_sample_raw.splitlines() if ln.strip()][:5]

    doc_keys = _scan_keys(compose_dir, "redis", "doc_conv_attempts:*", limit=50)
    doc_attempts: dict[str, int] = {}
    for key in doc_keys[:20]:
        doc_attempts[key] = _to_int(_redis_exec(compose_dir, "redis", "GET", key))

    lock_keys = _scan_keys(compose_dir, "redis", "lock:*", limit=100)
    lease_keys = _scan_keys(compose_dir, "redis", "lease:*", limit=100)
    redis_mem = _parse_redis_info(_redis_exec(compose_dir, "redis", "INFO", "memory"))

    cache_mem = _parse_redis_info(_redis_exec(compose_dir, "redis-cache", "INFO", "memory"))
    cache_stats = _parse_redis_info(_redis_exec(compose_dir, "redis-cache", "INFO", "stats"))
    cache_dbsize = _to_int(_redis_exec(compose_dir, "redis-cache", "DBSIZE"))
    llm_meta_keys = _scan_keys(compose_dir, "redis-cache", "llm_meta:v1:*", limit=500)

    hits = _to_int(cache_stats.get("keyspace_hits"))
    misses = _to_int(cache_stats.get("keyspace_misses"))
    hit_rate = round(hits / (hits + misses), 4) if (hits + misses) > 0 else None

    return {
        "day_msk": day,
        "queues": queues,
        "quotas": quotas,
        "deepseek_cb": {
            "open": cb_open,
            "remaining_s": cb_rem_s,
            "until": cb_until,
        },
        "admin_alerts_len": alerts_len,
        "admin_alerts_sample": alerts_sample,
        "doc_conv_attempts_count": len(doc_keys),
        "doc_conv_attempts": doc_attempts,
        "locks_count": len(lock_keys),
        "leases_count": len(lease_keys),
        "redis_memory_human": redis_mem.get("used_memory_human") or "-",
        "redis_cache": {
            "used_memory_human": cache_mem.get("used_memory_human") or "-",
            "used_memory": _to_int(cache_mem.get("used_memory")),
            "maxmemory": _to_int(cache_mem.get("maxmemory")),
            "dbsize": cache_dbsize,
            "llm_meta_keys": len(llm_meta_keys),
            "keyspace_hits": hits,
            "keyspace_misses": misses,
            "hit_rate": hit_rate,
            "evicted_keys": _to_int(cache_stats.get("evicted_keys")),
        },
    }


def collect_minio_prefixes(compose_dir: Any) -> dict[str, Any]:
    """Разбивка MinIO по префиксам (`quarantine-raw/`, `clean/`, `preview/`, `legacy/`)."""
    rc, out, err = compose_cmd(
        compose_dir, "exec", "-T", "scraper", "python", "-c", _MINIO_PREFIX_SCRIPT, timeout=180
    )
    if rc != 0:
        return {"error": (err or out or "minio prefix snapshot failed")[:300]}
    try:
        loaded = json.loads((out or "").strip())
        return loaded if isinstance(loaded, dict) else {"error": "minio prefix non-dict"}
    except ValueError:
        return {"error": "minio prefix JSON parse", "raw": (out or "")[:200]}


def collect_xray_runtime(
    compose_dir: Any,
    *,
    backend_url: str,
    include_minio: bool = True,
) -> dict[str, Any]:
    """Собирает все рантайм-срезы X-Ray (metrics, /health/ready, redis/cache, MinIO)."""
    return {
        "backend_metrics": collect_backend_metrics(backend_url),
        "backend_ready": collect_backend_ready(backend_url),
        "redis_xray": collect_redis_xray(compose_dir),
        "minio_prefixes": collect_minio_prefixes(compose_dir) if include_minio else None,
    }
