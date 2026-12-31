"""Сборщики метрик Docker/HTTP/PostgreSQL/Redis/MinIO для soak-мониторинга (Трек C / F.6)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from .shell_clients import (
    MSK,
    SERVICES,
    compose_cmd,
    http_get,
    parse_mem_mib,
    run_cmd,
)

TICK_SQL_TEMPLATE = r'''
SELECT json_build_object(
  'materials_total', (SELECT count(*) FROM materials),
  'materials_by_status', (SELECT COALESCE(json_object_agg(COALESCE(status, 'null'), n), '{}'::json) FROM (SELECT status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_subject_null', (SELECT count(*) FROM materials WHERE subject_id IS NULL),
  'materials_approved_subject_null', (SELECT count(*) FROM materials WHERE moderation_status = 'approved' AND subject_id IS NULL),
  'materials_subject_24', (SELECT count(*) FROM materials WHERE subject_id = 24),
  'materials_origin_inst_null', (SELECT count(*) FROM materials WHERE origin_institute_id IS NULL),
  'materials_approved_origin_inst_null', (SELECT count(*) FROM materials WHERE moderation_status = 'approved' AND origin_institute_id IS NULL),
  'materials_approved_semester_set', (SELECT count(*) FROM materials WHERE moderation_status = 'approved' AND semester IS NOT NULL),
  'materials_approved_zero_chunks', (SELECT count(*) FROM materials WHERE status = 'ready' AND moderation_status = 'approved' AND COALESCE(chunk_count, 0) = 0 AND created_at < now() - interval '20 minutes'),
  'materials_subjects_distinct', (SELECT count(DISTINCT subject_id) FROM materials WHERE subject_id IS NOT NULL),
  'materials_photo', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['photo-material']),
  'materials_scan', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['scan-material']),
  'document_chunks', (SELECT count(*) FROM document_chunks),
  'material_files', (SELECT count(*) FROM material_files),
  'sanitization_by_status', (SELECT COALESCE(json_object_agg(COALESCE(sanitization_status, 'null'), n), '{}'::json) FROM (SELECT sanitization_status, count(*) AS n FROM material_files GROUP BY 1) s),
  'sanitization_telemetry', (
    SELECT json_build_object(
      'total_files', count(*),
      'clean_or_skipped', count(*) FILTER (WHERE sanitization_status IN ('clean', 'skipped_official')),
      'legacy_count', count(*) FILTER (WHERE sanitization_status = 'legacy'),
      'redacted_count', count(*) FILTER (
        WHERE sanitization_status IN ('clean', 'skipped_official')
          AND (
            COALESCE(redactions_count, 0) > 0
            OR COALESCE((sanitization_meta->>'redactions_count')::int, 0) > 0
            OR sanitization_note IN ('scan_ocr_redacted', 'ocr_fallback_clean')
            OR COALESCE(sanitization_note, '') ~* 'redacted|red=[1-9]'
          )
      ),
      'redacted_ratio', COALESCE(ROUND((
        count(*) FILTER (
          WHERE sanitization_status IN ('clean', 'skipped_official')
            AND (
              COALESCE(redactions_count, 0) > 0
              OR COALESCE((sanitization_meta->>'redactions_count')::int, 0) > 0
              OR sanitization_note IN ('scan_ocr_redacted', 'ocr_fallback_clean')
              OR COALESCE(sanitization_note, '') ~* 'redacted|red=[1-9]'
            )
        )
      )::numeric / NULLIF(count(*) FILTER (WHERE sanitization_status IN ('clean', 'skipped_official')), 0), 4), 0),
      'legacy_ratio', COALESCE(ROUND((
        count(*) FILTER (WHERE sanitization_status = 'legacy')
      )::numeric / NULLIF(count(*), 0), 4), 0)
    ) FROM material_files
  ),
  'outbox_by_status', (SELECT COALESCE(json_object_agg(COALESCE(status, 'null'), n), '{}'::json) FROM (SELECT status, count(*) AS n FROM outbox_events GROUP BY 1) s),
  'teachers', (SELECT count(*) FROM teachers),
  'teacher_reviews', (SELECT count(*) FROM teacher_reviews),
  'discovered_total', (SELECT count(*) FROM discovered_sources),
  'discovered_candidates', (SELECT count(*) FROM discovered_sources WHERE status = 'candidate'),
  'discovered_by_type_status', (SELECT COALESCE(json_agg(row_to_json(d)), '[]'::json) FROM (SELECT source_type, status, COALESCE(decided_by, '') AS decided_by, count(*) AS n FROM discovered_sources GROUP BY 1, 2, 3 ORDER BY 1, 2, 3) d),
  'queue_total', (SELECT count(*) FROM scraped_items_queue),
  'queue_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM scraped_items_queue GROUP BY 1) s),
  'queue_by_adapter', (SELECT COALESCE(json_object_agg(adapter, n), '{}'::json) FROM (SELECT COALESCE(ws.source_type, 'unknown') AS adapter, count(*) AS n FROM scraped_items_queue q LEFT JOIN web_sources ws ON ws.id = q.source_id GROUP BY 1) s),
  'queue_by_adapter_mod', (SELECT COALESCE(json_agg(row_to_json(q)), '[]'::json) FROM (SELECT COALESCE(ws.source_type, 'unknown') AS adapter, q.moderation_status, count(*) AS n FROM scraped_items_queue q LEFT JOIN web_sources ws ON ws.id = q.source_id GROUP BY 1, 2 ORDER BY 1, 2) q),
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
        OR m.title ~* '(titlepage|add your files|/guillemotleft\.cyr|описание изображения \(deepseek vision\))'
        OR m.title ~* '^\s*(конспект|лабораторная работа|лекция|практика|семинар|экзамен)\s*$'
        OR m.title ~ '[а-яё][А-ЯЁ]'
    ))
  ),
  'crawl_runs_by_status', (SELECT COALESCE(json_object_agg(status, n), '{}'::json) FROM (SELECT status, count(*) AS n FROM crawl_runs GROUP BY 1) s),
  'crawl_runs_since', (SELECT COALESCE(json_object_agg(status, n), '{}'::json) FROM (SELECT status, count(*) AS n FROM crawl_runs WHERE started_at >= '__SINCE__'::timestamptz GROUP BY 1) s),
  'crawl_runs_recent', (SELECT COALESCE(json_agg(row_to_json(r)), '[]'::json) FROM (SELECT id, source_id, status, items_created, items_skipped, left(COALESCE(error_summary, ''), 200) AS error_summary FROM crawl_runs ORDER BY id DESC LIMIT 15) r),
  'crawl_runs_errors_since', (SELECT COALESCE(json_agg(row_to_json(r)), '[]'::json) FROM (SELECT id, source_id, status, left(COALESCE(error_summary, ''), 200) AS error_summary FROM crawl_runs WHERE started_at >= '__SINCE__'::timestamptz AND (status <> 'ok' OR COALESCE(error_summary, '') <> '') ORDER BY id DESC LIMIT 25) r),
  'web_sources_total', (SELECT count(*) FROM web_sources),
  'web_sources_active', (SELECT count(*) FROM web_sources WHERE is_active),
  'web_sources_frozen', (SELECT count(*) FROM web_sources WHERE frozen_reason IS NOT NULL),
  'unmapped_subject_candidates', (SELECT json_build_object('total', count(*), 'pending', count(*) FILTER (WHERE status = 'pending'), 'mapped', count(*) FILTER (WHERE status = 'mapped'), 'ignored', count(*) FILTER (WHERE status = 'ignored')) FROM unmapped_subject_candidates),
  'tg_media_retries', (SELECT json_build_object('total', count(*), 'pending', count(*) FILTER (WHERE status = 'pending'), 'done', count(*) FILTER (WHERE status = 'done'), 'dead', count(*) FILTER (WHERE status = 'dead')) FROM tg_media_retries),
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


def _resolve_service_name(container_name: str, services_map: dict[str, str] | None) -> str | None:
    name_to_service = {name: svc for svc, name in (services_map or {}).items()}
    service = name_to_service.get(container_name)
    if service is not None:
        return service
    match = re.match(r"^.+?-([a-z][a-z0-9-]*)-1$", container_name)
    if match and match.group(1) in SERVICES:
        return match.group(1)
    return match.group(1) if match else None


def parse_docker_stats_output(raw_out: str, services_map: dict[str, str] | None = None) -> dict[str, Any]:
    """Разбирает вывод `docker stats --no-stream` по сервисам."""
    stats: dict[str, Any] = {}
    for line in (raw_out or "").splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 4:
            continue
        name, cpu_raw, mem_raw, pids_raw = parts[0], parts[1], parts[2], parts[3]
        service = _resolve_service_name(name, services_map)
        if service is None:
            continue
        try:
            cpu_pct: float | None = float(str(cpu_raw).replace("%", "").strip() or 0.0)
        except ValueError:
            cpu_pct = None
        try:
            pids: int | None = int(str(pids_raw).strip() or 0)
        except ValueError:
            pids = None
        stats[service] = {
            "container": name,
            "ram_mib": parse_mem_mib(mem_raw),
            "cpu_pct": cpu_pct,
            "pids": pids,
            "restart_count": 0,
            "oom_killed": False,
        }
    return stats


def parse_docker_inspect_output(raw_out: str, services_map: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Разбирает вывод `docker inspect --format '{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}'`."""
    result: dict[str, dict[str, Any]] = {}
    for line in (raw_out or "").splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 3:
            continue
        name = parts[0].lstrip("/")
        service = _resolve_service_name(name, services_map)
        if service is None:
            continue
        try:
            restart_count = int(parts[1])
        except ValueError:
            restart_count = 0
        oom_killed = parts[2].lower() == "true"
        result[service] = {
            "container": name,
            "restart_count": restart_count,
            "oom_killed": oom_killed,
        }
    return result


def collect_inspect(compose_dir, services_map: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Снимает `RestartCount` и `State.OOMKilled` для известных контейнеров."""
    containers = [c for c in (services_map or {}).values() if c]
    if not containers:
        return {}
    rc, out, _err = run_cmd(
        ["docker", "inspect", "--format", "{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}"]
        + containers,
        cwd=compose_dir,
        timeout=60,
    )
    if rc != 0 and not out:
        return {}
    return parse_docker_inspect_output(out, services_map)


def collect_stats(compose_dir, services_map: dict[str, str] | None) -> dict[str, Any]:
    """`docker stats --no-stream` + `RestartCount`/`OOMKilled` → `{service: {...}}`."""
    rc, out, err = run_cmd(
        [
            "docker", "stats", "--no-stream",
            "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.PIDs}}",
        ],
        cwd=compose_dir,
        timeout=90,
    )
    if rc != 0:
        return {"error": (err or out or "docker stats failed")[:300]}
    stats = parse_docker_stats_output(out, services_map)
    effective_map = dict(services_map or {})
    for svc, item in stats.items():
        if isinstance(item, dict) and item.get("container") and svc not in effective_map:
            effective_map[svc] = item["container"]
    inspect_map = collect_inspect(compose_dir, effective_map)
    for svc, info in inspect_map.items():
        entry = stats.setdefault(
            svc,
            {"container": info["container"], "ram_mib": None, "cpu_pct": None, "pids": None},
        )
        entry["restart_count"] = info["restart_count"]
        entry["oom_killed"] = info["oom_killed"]
    return stats


def collect_health(backend_url: str, scraper_url: str) -> dict[str, Any]:
    """`/health/ready` backend + `/health` scraper (ключевые поля состояния)."""
    result: dict[str, Any] = {"backend": {}, "scraper": {}}
    status, latency, _body, error = http_get(backend_url.rstrip("/") + "/health/ready", 10.0)
    result["backend"] = {"status": status, "latency_ms": latency, "error": error}
    status, latency, body, error = http_get(scraper_url.rstrip("/") + "/health", 10.0)
    scraper: dict[str, Any] = {"http_status": status, "latency_ms": latency, "error": error}
    data: dict[str, Any] = {}
    if body:
        try:
            loaded = json.loads(body)
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            data = {}
    scraper["ok"] = data.get("ok")
    for key in (
        "last_tick", "pipeline_held", "telegram_held",
        "github_held", "web_held", "maintenance_held",
        "loops_ok", "loops_error", "loops_started",
        "tg_loop_alive", "github_loop_alive", "web_loop_alive",
        "tg_last_tick", "github_last_tick", "web_last_tick",
        "tg_busy", "github_busy", "web_busy",
        "tg_step_started_at", "github_step_started_at", "web_step_started_at",
        "tg_next_expected_at", "github_next_expected_at", "web_next_expected_at",
        "tg_has_more", "backpressure_active", "tg_error_streak",
        "tg_iterations", "github_iterations", "web_iterations",
        "tg_items_staged", "github_items_staged", "web_items_staged",
        "backpressure_pauses",
        "last_tg_sync_at", "last_github_sync_at", "last_web_harvest_at",
        "last_discovery_at", "last_tg_discovery_status", "last_web_discovery_status",
        "tg_discovery_cooldown_until", "last_autoheal_fast_at",
        "last_full_sync_at", "last_full_sync_status",
        "sources_active", "tg_sources_active", "queue_pending",
        "startup_sync_active", "last_error",
    ):
        if key in data or key in (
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


def collect_db(
    compose_dir,
    since_iso: str,
    *,
    db_user: str = "forum",
    db_name: str = "forum",
) -> dict[str, Any]:
    """Срез БД одним `psql -At -c` (JSON-объект)."""
    safe_since = str(since_iso).replace("'", "''")
    sql = TICK_SQL_TEMPLATE.replace("__SINCE__", safe_since)
    rc, out, err = compose_cmd(
        compose_dir,
        "exec", "-T", "db", "psql", "-U", db_user, "-d", db_name, "-At", "-c", sql,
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


def collect_redis(compose_dir) -> dict[str, Any]:
    """Redis: длины очередей Celery, суточные квоты LLM/Vision/live, число `rl:*`."""
    day = datetime.now(MSK).strftime("%Y-%m-%d")

    def redis(*args):
        rc, out, _err = compose_cmd(
            compose_dir, "exec", "-T", "redis", "redis-cli", *args, timeout=30
        )
        return (out or "").strip() if rc == 0 else ""

    def redis_cache(*args):
        rc, out, _err = compose_cmd(
            compose_dir, "exec", "-T", "redis-cache", "redis-cli", *args, timeout=30
        )
        return (out or "").strip() if rc == 0 else ""

    queues: dict[str, int | None] = {}
    for name in ("celery", "high", "bulk-fast", "bulk"):
        raw = redis("LLEN", name)
        try:
            queues[name] = int(raw)
        except ValueError:
            queues[name] = None
    quotas: dict[str, str] = {}
    for metric in (
        "text_calls", "vision_calls", "yuan", "vision_yuan",
        "live_calls", "live_yuan", "prompt_tokens", "completion_tokens",
    ):
        raw = redis("GET", "llm_budget:%s:%s" % (day, metric))
        quotas[metric] = raw or "0"
    scan = redis("--scan", "--pattern", "rl:*")
    rl_keys = len([line for line in scan.splitlines() if line.strip()])

    cache_info: dict[str, Any] = {}
    for line in (redis_cache("INFO", "memory") + "\n" + redis_cache("INFO", "stats")).splitlines():
        if ":" in line and not line.startswith("#"):
            k, v = line.split(":", 1)
            k = k.strip()
            if k in ("used_memory_human", "used_memory", "keyspace_hits", "keyspace_misses", "evicted_keys"):
                cache_info[k] = v.strip()
    dbsize_raw = redis_cache("DBSIZE")
    if dbsize_raw.isdigit():
        cache_info["dbsize"] = int(dbsize_raw)
    return {"day_msk": day, "queues": queues, "quotas": quotas, "rl_keys": rl_keys, "redis_cache": cache_info}


def collect_minio(compose_dir) -> dict[str, Any]:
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


class MetricsCollector:
    """Фасад-коллектор метрик для одного тика soak-мониторинга."""

    def __init__(
        self,
        compose_dir,
        *,
        backend_url: str,
        scraper_url: str,
        db_user: str = "forum",
        db_name: str = "forum",
        services_map: dict[str, str] | None = None,
    ) -> None:
        self.compose_dir = compose_dir
        self.backend_url = backend_url
        self.scraper_url = scraper_url
        self.db_user = db_user
        self.db_name = db_name
        self.services_map = services_map or {}

    def stats(self) -> dict[str, Any]:
        return collect_stats(self.compose_dir, self.services_map)

    def health(self) -> dict[str, Any]:
        return collect_health(self.backend_url, self.scraper_url)

    def db(self, since_iso: str) -> dict[str, Any]:
        return collect_db(self.compose_dir, since_iso, db_user=self.db_user, db_name=self.db_name)

    def redis(self) -> dict[str, Any]:
        return collect_redis(self.compose_dir)

    def minio(self) -> dict[str, Any]:
        return collect_minio(self.compose_dir)
