"""Операции мягкого сброса курсоров/чекпоинтов перед soak-прогоном (Трек C / INF-010)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .shell_clients import CONTAINER_STATE_DIR, MSK, DockerCli, parse_iso

SCHEDULER_RESET_KEYS = (
    "last_full_sync_at",
    "last_full_sync_status",
    "last_full_sync_elapsed_sec",
    "last_full_sync_stages",
    "full_sync_progress",
    "last_tg_sync_at",
    "last_tg_sync_status",
    "last_tg_sync_summary",
    "last_github_sync_at",
    "last_github_sync_status",
    "last_github_sync_summary",
    "github_repo_shas",
    "github_shas_checked_at",
    "last_web_harvest_at",
    "last_web_harvest_status",
    "last_web_harvest_summary",
    "last_reviews_sync_at",
    "last_reviews_sync_status",
    "last_reviews_sync_summary",
    "last_autoheal_fast_at",
    "last_autoheal_fast_summary",
    "last_autoheal_deep_at",
    "last_autoheal_deep_summary",
    "last_discovery_at",
    "last_discovery_status",
    "last_discovery_summary",
    "last_auto_decide_at",
    "last_auto_decide_status",
    "last_auto_decide_summary",
    "last_tg_discovery_at",
    "last_tg_discovery_status",
    "last_tg_discovery_summary",
    "last_web_discovery_at",
    "last_web_discovery_status",
    "last_web_discovery_summary",
    "tg_discovery_cursor",
    "web_discovery_gitlab_cursor",
)

COOLDOWN_KEY = "tg_discovery_cooldown_until"

PROTECTED_TABLES = (
    "materials",
    "material_files",
    "document_chunks",
    "teachers",
    "teacher_reviews",
    "scraped_items_queue",
    "telegram_messages",
    "discovered_sources",
    "crawl_runs",
    "web_sources",
)
PROTECTED_REDIS_PREFIX = "llm_budget:"

WRITE_STATE_SCRIPT = r"""
import json, os, shutil, sys
from pathlib import Path

payload = json.loads(sys.stdin.read())
target = Path(payload["path"])
target.parent.mkdir(parents=True, exist_ok=True)
backup = None
if target.exists() and payload.get("backup"):
    backup_path = target.parent / payload["backup"]
    try:
        shutil.copy2(str(target), str(backup_path))
        backup = str(backup_path)
    except OSError:
        backup = None
tmp = target.with_name(target.name + ".tmp")
tmp.write_text(json.dumps(payload["data"], ensure_ascii=False, indent=1), encoding="utf-8")
os.replace(str(tmp), str(target))
print(json.dumps({"ok": True, "path": str(target), "backup": backup}))
"""

MINIO_SNAPSHOT_SCRIPT = r"""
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

SETTINGS_SNAPSHOT_SCRIPT = r"""
import json
from scraper.settings import get_settings

s = get_settings()
print(json.dumps({
    "tg_sync_chunk_messages": int(getattr(s, "tg_sync_chunk_messages", 0) or 0),
    "tg_sync_interval_minutes": int(getattr(s, "tg_sync_interval_minutes", 0) or 0),
    "tg_sync_max_messages": int(getattr(s, "tg_sync_max_messages", 0) or 0),
    "tg_delay_min": float(getattr(s, "tg_delay_min", 0) or 0),
    "tg_delay_max": float(getattr(s, "tg_delay_max", 0) or 0),
    "tg_lock_wait_seconds": int(getattr(s, "tg_lock_wait_seconds", 0) or 0),
    "llm_max_calls_per_day": int(getattr(s, "llm_max_calls_per_day", 0) or 0),
    "vision_max_calls_per_day": int(getattr(s, "vision_max_calls_per_day", 0) or 0),
    "llm_max_daily_yuan": float(getattr(s, "llm_max_daily_yuan", 0) or 0),
}))
"""

BASELINE_SQL = r'''
SELECT json_build_object(
  'materials_total', (SELECT count(*) FROM materials),
  'materials_by_status', (SELECT COALESCE(json_object_agg(COALESCE(status, 'null'), n), '{}'::json) FROM (SELECT status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM materials GROUP BY 1) s),
  'materials_subject_null', (SELECT count(*) FROM materials WHERE subject_id IS NULL),
  'materials_subjects_distinct', (SELECT count(DISTINCT subject_id) FROM materials WHERE subject_id IS NOT NULL),
  'materials_photo', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['photo-material']),
  'materials_scan', (SELECT count(*) FROM materials WHERE tags::text[] @> ARRAY['scan-material']),
  'materials_markup_quality', (SELECT COALESCE(json_object_agg(COALESCE(markup_quality, 'null'), n), '{}'::json) FROM (SELECT markup_quality, count(*) AS n FROM materials GROUP BY 1) s),
  'markers_heal_retry_positive', (SELECT count(*) FROM materials WHERE COALESCE(heal_retry_count, 0) > 0),
  'markers_ai_vision_note', (SELECT count(*) FROM materials WHERE moderation_note LIKE 'AI Vision:%'),
  'document_chunks', (SELECT count(*) FROM document_chunks),
  'material_files', (SELECT count(*) FROM material_files),
  'teachers', (SELECT count(*) FROM teachers),
  'teacher_reviews', (SELECT count(*) FROM teacher_reviews),
  'subjects', (SELECT count(*) FROM subjects),
  'discovered_total', (SELECT count(*) FROM discovered_sources),
  'discovered_by_type_status', (SELECT COALESCE(json_agg(row_to_json(d)), '[]'::json) FROM (SELECT source_type, status, COALESCE(decided_by, '') AS decided_by, count(*) AS n FROM discovered_sources GROUP BY 1, 2, 3 ORDER BY 1, 2, 3) d),
  'queue_total', (SELECT count(*) FROM scraped_items_queue),
  'queue_by_moderation', (SELECT COALESCE(json_object_agg(COALESCE(moderation_status, 'null'), n), '{}'::json) FROM (SELECT moderation_status, count(*) AS n FROM scraped_items_queue GROUP BY 1) s),
  'crawl_runs_by_status', (SELECT COALESCE(json_object_agg(status, n), '{}'::json) FROM (SELECT status, count(*) AS n FROM crawl_runs GROUP BY 1) s),
  'web_sources_total', (SELECT count(*) FROM web_sources),
  'web_sources_active', (SELECT count(*) FROM web_sources WHERE is_active),
  'web_sources_by_type', (SELECT COALESCE(json_agg(row_to_json(w)), '[]'::json) FROM (SELECT source_type, count(*) AS total, count(*) FILTER (WHERE is_active) AS active FROM web_sources GROUP BY 1 ORDER BY 1) w),
  'crawled_pages', (SELECT count(*) FROM crawled_pages)
)::text
'''

PLAN_SQL = r'''
SELECT json_build_object(
  'web_sources_active_non_tg', (SELECT count(*) FROM web_sources WHERE is_active AND source_type <> 'telegram'),
  'web_sources_active_non_tg_sample', (SELECT COALESCE(json_agg(name ORDER BY id), '[]'::json) FROM (SELECT id, name FROM web_sources WHERE is_active AND source_type <> 'telegram' ORDER BY id LIMIT 10) s),
  'crawled_pages_active_sources', (SELECT count(*) FROM crawled_pages cp JOIN web_sources ws ON ws.id = cp.source_id WHERE ws.is_active AND ws.source_type <> 'telegram'),
  'tg_sources', (SELECT count(*) FROM web_sources WHERE source_type = 'telegram'),
  'tg_sources_with_cursor', (SELECT count(*) FROM web_sources WHERE source_type = 'telegram' AND (last_message_id IS NOT NULL OR last_sync_at IS NOT NULL)),
  'materials_heal_retry_positive', (SELECT count(*) FROM materials WHERE COALESCE(heal_retry_count, 0) > 0),
  'materials_markup_clean_or_dirty', (SELECT count(*) FROM materials WHERE markup_quality IN ('clean', 'dirty')),
  'materials_ai_vision_notes', (SELECT count(*) FROM materials WHERE moderation_note LIKE 'AI Vision:%')
)::text
'''


def collect_redis_snapshot(d: DockerCli) -> dict[str, Any]:
    """Снимок Redis: дневные квоты LLM/Vision, длины очередей Celery, `rl:*`."""
    day = datetime.now(MSK).strftime("%Y-%m-%d")
    quotas: dict[str, str] = {}
    for metric in ("text_calls", "vision_calls", "yuan", "prompt_tokens", "completion_tokens"):
        raw = d.redis("GET", "llm_budget:%s:%s" % (day, metric))
        quotas[metric] = raw or "0"
    queues: dict[str, int | None] = {}
    for queue in ("celery", "high", "bulk"):
        raw = d.redis("LLEN", queue)
        try:
            queues[queue] = int(raw)
        except ValueError:
            queues[queue] = None
    scan = d.redis("--scan", "--pattern", "rl:*")
    rl_keys = len([line for line in scan.splitlines() if line.strip()])
    return {"day_msk": day, "quotas": quotas, "queues": queues, "rl_keys": rl_keys}


def collect_baseline(d: DockerCli) -> dict[str, Any]:
    db_snapshot = d.psql_json(BASELINE_SQL) or {}
    redis_snapshot = collect_redis_snapshot(d)
    try:
        minio_snapshot = json.loads(d.exec_scraper_python(MINIO_SNAPSHOT_SCRIPT, timeout=240))
    except Exception as exc:  # noqa: BLE001
        minio_snapshot = {"error": "%s: %s" % (type(exc).__name__, exc)}
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "captured_at_msk": datetime.now(MSK).isoformat(),
        "db": db_snapshot,
        "redis": redis_snapshot,
        "minio": minio_snapshot,
        "protected_tables": list(PROTECTED_TABLES),
        "protected_redis_prefix": PROTECTED_REDIS_PREFIX,
    }


def reset_scheduler_state(old: dict | None, now=None):
    """`scheduler_state.json` → `(новый state, удалённые ключи, сохранённый cooldown)`."""
    now = now or datetime.now(timezone.utc)
    state = json.loads(json.dumps(old or {}))
    removed = []
    for key in SCHEDULER_RESET_KEYS:
        if key in state:
            state.pop(key, None)
            removed.append(key)
    cooldown_dt = parse_iso(state.get(COOLDOWN_KEY))
    if cooldown_dt is not None and cooldown_dt > now:
        kept = str(state.get(COOLDOWN_KEY))
    else:
        kept = ""
        state.pop(COOLDOWN_KEY, None)
    return state, removed, kept


def reset_tg_checkpoint(old: dict | None):
    """`tg_sync_checkpoint.json` → `(state с last_msg_id=0, список изменений)`."""
    data = json.loads(json.dumps(old or {}))
    changed = []
    channels = data.get("channels") if isinstance(data, dict) else None
    if isinstance(channels, dict):
        for handle, entry in channels.items():
            if not isinstance(entry, dict):
                continue
            old_id = int(entry.get("last_msg_id") or 0)
            entry["last_msg_id"] = 0
            changed.append({"channel": str(handle), "old_last_msg_id": old_id})
    return data, changed


def reset_github_checkpoint(_old: dict | None = None) -> dict[str, Any]:
    return {
        "done_repos": [],
        "ingested": 0,
        "files_selected": 0,
        "updated_at": time.time(),
    }


def build_plan(d: DockerCli) -> dict[str, Any]:
    db_plan = d.psql_json(PLAN_SQL) or {}
    try:
        settings = json.loads(d.exec_scraper_python(SETTINGS_SNAPSHOT_SCRIPT))
    except Exception:  # noqa: BLE001
        settings = {}
    scheduler_state = d.read_state("scheduler_state.json") or {}
    _new_state, removed_keys, kept_cooldown = reset_scheduler_state(scheduler_state)
    tg_checkpoint = d.read_state("tg_sync_checkpoint.json") or {}
    _tg_new, tg_channels = reset_tg_checkpoint(tg_checkpoint)
    github_state = d.read_state("github_mai_sync_checkpoint.json") or {}
    retro_state = d.read_state("retro_discover_etags.json") or {}
    return {
        "db": db_plan,
        "settings": settings,
        "scheduler_state_keys_to_remove": removed_keys,
        "scheduler_state_keys_total": sorted(scheduler_state.keys()) if isinstance(scheduler_state, dict) else [],
        "cooldown_raw": scheduler_state.get(COOLDOWN_KEY),
        "cooldown_kept": kept_cooldown,
        "tg_channels": tg_channels,
        "github_done_repos": len(github_state.get("done_repos") or []) if isinstance(github_state, dict) else 0,
        "retro_discover_etags": len(retro_state) if isinstance(retro_state, dict) else 0,
    }


def print_plan(plan: dict, baseline: dict, out_dir: str) -> None:
    db = plan.get("db") or {}
    settings = plan.get("settings") or {}
    db_snap = baseline.get("db") or {}
    redis_snap = baseline.get("redis") or {}
    lines = [
        "=" * 78,
        "ПЛАН МЯГКОГО СБРОСА (dry-run; НИЧЕГО НЕ ИЗМЕНЕНО)",
        "=" * 78,
        f"[0] Baseline ({out_dir}/baseline_<ts>.json): materials={db_snap.get('materials_total')} "
        f"| chunks={db_snap.get('document_chunks')} | files={db_snap.get('material_files')} "
        f"| MinIO={(baseline.get('minio') or {}).get('objects')}",
        f"    Redis {redis_snap.get('day_msk')}: квоты={json.dumps(redis_snap.get('quotas'), ensure_ascii=False)} "
        f"| очереди={json.dumps(redis_snap.get('queues'), ensure_ascii=False)} | rl:*={redis_snap.get('rl_keys')}",
        f"[1] Web/GitHub/Я.Диск: web_sources={db.get('web_sources_active_non_tg')}, "
        f"crawled_pages={db.get('crawled_pages_active_sources')}, "
        f"github_done={plan.get('github_done_repos')}, retro_etags={plan.get('retro_discover_etags')}",
        f"[2] Telegram: sources={db.get('tg_sources')} (с курсором={db.get('tg_sources_with_cursor')}), "
        f"каналов в checkpoint={len(plan.get('tg_channels') or [])}, "
        f"chunk={settings.get('tg_sync_chunk_messages')}, interval={settings.get('tg_sync_interval_minutes')}m",
        f"[3] scheduler_state.json: ключей к удалению={len(plan.get('scheduler_state_keys_to_remove') or [])}, "
        f"cooldown_kept={plan.get('cooldown_kept') or 'нет'}",
        f"[4] Маркеры materials: heal_retry={db.get('materials_heal_retry_positive')}, "
        f"markup={db.get('materials_markup_clean_or_dirty')}, ai_vision_notes={db.get('materials_ai_vision_notes')}",
        "[5] ГАРАНТИИ — НЕ трогаются: " + ", ".join(PROTECTED_TABLES) + f"; квоты {PROTECTED_REDIS_PREFIX}*; .env",
        "=" * 78,
    ]
    print("\n".join(lines))


def write_state_file(d: DockerCli, name: str, data, backup_name: str) -> dict:
    payload = {
        "path": "%s/%s" % (CONTAINER_STATE_DIR, name),
        "data": data,
        "backup": backup_name,
    }
    out = d.exec_scraper_python(WRITE_STATE_SCRIPT, payload=payload, timeout=120)
    try:
        return json.loads(out or "{}")
    except ValueError:
        return {"ok": False, "raw": (out or "")[:200]}


class SoftResetExecutor:
    """Исполнитель мягкого сброса перед soak-тестом."""

    def __init__(self, docker_cli: DockerCli, apply_sql: str) -> None:
        self.docker = docker_cli
        self.apply_sql = apply_sql

    def run_dry(self, out_dir: str) -> int:
        plan = build_plan(self.docker)
        baseline = collect_baseline(self.docker)
        print_plan(plan, baseline, out_dir)
        return 0

    def run_apply(self, out_dir: str) -> int:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        plan = build_plan(self.docker)
        baseline = collect_baseline(self.docker)
        baseline["plan_before_apply"] = plan
        baseline_path = out_path / ("baseline_%s.json" % ts)
        baseline_path.write_text(
            json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
        )
        print("[apply] baseline сохранён: %s" % baseline_path)

        db_result = self.docker.psql_json(self.apply_sql) or {}
        print("[apply] БД: " + json.dumps(db_result, ensure_ascii=False))

        scheduler_state = self.docker.read_state("scheduler_state.json") or {}
        new_state, removed, kept_cooldown = reset_scheduler_state(scheduler_state)
        res_sched = write_state_file(
            self.docker, "scheduler_state.json", new_state, "soak_backup_%s_scheduler_state.json" % ts
        )
        print("[apply] scheduler_state.json: removed=%s cooldown=%s backup=%s" % (
            len(removed), kept_cooldown or "-", res_sched.get("backup")
        ))

        tg_checkpoint = self.docker.read_state("tg_sync_checkpoint.json") or {}
        new_tg, tg_changed = reset_tg_checkpoint(tg_checkpoint)
        if tg_changed:
            res_tg = write_state_file(
                self.docker, "tg_sync_checkpoint.json", new_tg, "soak_backup_%s_tg_sync_checkpoint.json" % ts
            )
            print("[apply] tg_sync_checkpoint.json: channels=%s backup=%s" % (len(tg_changed), res_tg.get("backup")))

        github_state = self.docker.read_state("github_mai_sync_checkpoint.json") or {}
        res_gh = write_state_file(
            self.docker,
            "github_mai_sync_checkpoint.json",
            reset_github_checkpoint(github_state),
            "soak_backup_%s_github_mai_sync_checkpoint.json" % ts,
        )
        print("[apply] github_mai_sync_checkpoint.json: backup=%s" % res_gh.get("backup"))

        res_retro = write_state_file(
            self.docker, "retro_discover_etags.json", {}, "soak_backup_%s_retro_discover_etags.json" % ts
        )
        print("[apply] retro_discover_etags.json: backup=%s" % res_retro.get("backup"))
        return 0
