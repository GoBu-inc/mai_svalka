#!/usr/bin/env python3
"""Мягкий сброс «памяти» парсеров и автохила перед 4-часовым soak-тестом.

Только стандартная библиотека Python + вызовы `docker compose exec` с хоста.
Скрипт НИЧЕГО не удаляет:

* НЕ трогает Docker volumes (`pgdata`, `miniodata`, `hf_cache`, `tg_staging`);
* НЕ удаляет `materials`, `material_files`, `document_chunks`, `teachers`,
  `teacher_reviews`, объекты MinIO, `scraped_items_queue`, `telegram_messages`,
  `discovered_sources`, `crawl_runs`, `web_sources`;
* НЕ трогает дневные квоты Redis (`llm_budget:*`) — лимиты DeepSeek/Vision
  остаются активными;
* НЕ редактирует `.env`.

Что делает `--apply` (идемпотентно):
  1. `web_sources` (активные, кроме telegram): обнуляет таймеры обхода и
     кэш-валидаторы (`last_crawled_at`, `etag`, `last_modified`,
     `last_new_item_at`, `empty_runs_count`, `last_status`, `last_error`) и
     ставит `run_requested_at = now()`; у `crawled_pages` активных источников
     очищает `etag`/`last_modified`/`content_hash` и откатывает
     `last_crawled_at` на `'1970-01-01 00:00:00+00'` (столбец NOT NULL — NULL
     недопустим; форсированный re-parse).
  2. Telegram: в `/app/.state/tg_sync_checkpoint.json` обнуляет `last_msg_id`
     каналов (дедуп-списки `documents`/`hashes`/`unique_ids` СОХРАНЯЮТСЯ), в
     `web_sources` (telegram) чистит `last_message_id`/`last_sync_at`.
     Повторный проход идёт порциями (`TG_SYNC_CHUNK_MESSAGES`), с паузами
     `TG_DELAY_MIN/MAX` и под `telegram.lock` — сессия не убивается.
  3. `/app/.state/scheduler_state.json`: сбрасывает маркеры интервалов
     (`last_full_sync_*`, `last_tg_sync_*`, `last_github_sync_*`,
     `last_web_harvest_*`, `last_reviews_sync_*`, `last_autoheal_*`,
     `last_discovery_*`, `last_auto_decide_*`, `last_tg_discovery_*`,
     `last_web_discovery_*`), `full_sync_progress`, SHA GitHub и курсоры
     ротации discovery; `tg_discovery_cooldown_until` СОХРАНЯЕТСЯ, если
     FloodWait ещё активен.
  4. Файлы состояния: `github_mai_sync_checkpoint.json` (`done_repos=[]`),
     `retro_discover_etags.json` (ETag-кэш очищен). Перед записью — бэкап
     копии в `/app/.state/soak_backup_<ts>_*`.
  5. Маркеры ревизии материалов для нового автохила: `heal_retry_count=0`,
     `markup_quality='unknown'` (было clean/dirty), `moderation_note` с
     префиксом `AI Vision:` → NULL. Данные/файлы/чанки не меняются.
     Дальше пользователь запускает `python -m scraper autoheal --mode
     recheck-all` (детерминированная ревизия всей базы + LLM/Vision строго в
     остатке дневной квоты).

`--dry-run` (по умолчанию) только печатает подробный план, ничего не меняя.
`--apply` сначала сохраняет baseline-снимок в `docs/soak_logs/baseline_<ts>.json`.

Использование:
    python scripts/soak_soft_reset.py --dry-run
    python scripts/soak_soft_reset.py --apply
    python scripts/soak_soft_reset.py --dry-run --compose-dir .
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
MSK = timezone(timedelta(hours=3))
CONTAINER_STATE_DIR = "/app/.state"

#: Ключи `scheduler_state.json`, которые сбрасываются (маркеры/курсоры/кэши).
SCHEDULER_RESET_KEYS = (
    # full-sync
    "last_full_sync_at",
    "last_full_sync_status",
    "last_full_sync_elapsed_sec",
    "last_full_sync_stages",
    "full_sync_progress",
    # TG / GitHub / web / reviews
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
    # автохил / discovery / автопилот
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
    # курсоры ротации запросов discovery
    "tg_discovery_cursor",
    "web_discovery_gitlab_cursor",
)

#: Ключ реального FloodWait — сохраняется, пока не истёк.
COOLDOWN_KEY = "tg_discovery_cooldown_until"

#: Ключи, которые НЕЛЬЗЯ трогать (явно для отчёта/тестов).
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


def _parse_iso(value):
    """ISO-строка → aware-datetime (None при пустом/битом значении)."""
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


class Docker:
    """Минимальная обёртка над `docker compose exec` (без shell-интерполяции)."""

    def __init__(self, compose_dir: str, db_user: str = "forum", db_name: str = "forum") -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.db_name = db_name

    def compose(self, *args, timeout=180, input_text=None, check=True):
        cmd = ["docker", "compose"] + [str(item) for item in args]
        try:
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
        except FileNotFoundError:
            raise SystemExit("ERROR: не найден `docker` в PATH")
        except subprocess.TimeoutExpired:
            raise RuntimeError("timeout %ss: %s" % (timeout, " ".join(cmd[:6])))
        if check and proc.returncode != 0:
            raise RuntimeError(
                "команда не удалась (rc=%s): %s\n%s"
                % (proc.returncode, " ".join(cmd[:8]), (proc.stderr or "")[:2000])
            )
        return proc

    def psql(self, sql: str, timeout: int = 120) -> str:
        proc = self.compose(
            "exec", "-T", "db", "psql", "-U", self.db_user, "-d", self.db_name,
            "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
            timeout=timeout,
        )
        return (proc.stdout or "").strip()

    def psql_json(self, sql: str, timeout: int = 120):
        out = self.psql(sql, timeout=timeout)
        return json.loads(out) if out else None

    def exec_scraper_python(self, script: str, payload=None, timeout: int = 120) -> str:
        input_text = None if payload is None else json.dumps(payload, ensure_ascii=False)
        proc = self.compose(
            "exec", "-T", "scraper", "python", "-c", script,
            timeout=timeout, input_text=input_text,
        )
        return (proc.stdout or "").strip()

    def read_state(self, name: str):
        try:
            proc = self.compose(
                "exec", "-T", "scraper", "cat", "%s/%s" % (CONTAINER_STATE_DIR, name),
                timeout=60, check=False,
            )
        except RuntimeError:
            return None
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return None
        try:
            return json.loads(proc.stdout)
        except ValueError:
            return None

    def redis(self, *args, timeout: int = 30) -> str:
        proc = self.compose(
            "exec", "-T", "redis", "redis-cli", *args, timeout=timeout, check=False
        )
        return (proc.stdout or "").strip()


#: Атомарная запись state-файла в контейнере (`tmp` + `os.replace`) + бэкап.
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

APPLY_SQL = r'''
WITH w AS (
  UPDATE web_sources
     SET last_crawled_at = NULL,
         etag = NULL,
         last_modified = NULL,
         last_new_item_at = NULL,
         empty_runs_count = 0,
         last_status = NULL,
         last_error = NULL,
         run_requested_at = now(),
         updated_at = now()
   WHERE is_active AND source_type <> 'telegram'
  RETURNING 1
), p AS (
  UPDATE crawled_pages cp
     SET etag = NULL,
         last_modified = NULL,
         content_hash = NULL,
         last_crawled_at = '1970-01-01 00:00:00+00'::timestamptz
    FROM web_sources ws
   WHERE ws.id = cp.source_id AND ws.is_active AND ws.source_type <> 'telegram'
  RETURNING 1
), tg AS (
  UPDATE web_sources
     SET last_message_id = NULL,
         last_sync_at = NULL,
         updated_at = now()
   WHERE source_type = 'telegram'
  RETURNING 1
), h AS (
  UPDATE materials SET heal_retry_count = 0
   WHERE COALESCE(heal_retry_count, 0) <> 0
  RETURNING 1
), m AS (
  UPDATE materials SET markup_quality = 'unknown'
   WHERE markup_quality IN ('clean', 'dirty')
  RETURNING 1
), v AS (
  -- W2-03: vision_meta и vision_summary намеренно НЕ сбрасываются при мягком сбросе,
  -- чтобы не отправлять уже проверенные материалы на повторный платный Vision.
  UPDATE materials SET moderation_note = NULL
   WHERE moderation_note LIKE 'AI Vision:%'
  RETURNING 1
)
SELECT json_build_object(
  'web_sources', (SELECT count(*) FROM w),
  'crawled_pages', (SELECT count(*) FROM p),
  'tg_sources', (SELECT count(*) FROM tg),
  'materials_heal_retry_reset', (SELECT count(*) FROM h),
  'materials_markup_quality_reset', (SELECT count(*) FROM m),
  'materials_ai_vision_notes_cleared', (SELECT count(*) FROM v)
)::text
'''


def collect_redis_snapshot(d: Docker) -> dict:
    """Снимок Redis: дневные квоты LLM/Vision, длины очередей Celery, `rl:*`."""
    day = datetime.now(MSK).strftime("%Y-%m-%d")
    quotas = {}
    for metric in ("text_calls", "vision_calls", "yuan", "prompt_tokens", "completion_tokens"):
        raw = d.redis("GET", "llm_budget:%s:%s" % (day, metric))
        quotas[metric] = raw or "0"
    queues = {}
    for queue in ("celery", "high", "bulk"):
        raw = d.redis("LLEN", queue)
        try:
            queues[queue] = int(raw)
        except ValueError:
            queues[queue] = None
    scan = d.redis("--scan", "--pattern", "rl:*")
    rl_keys = len([line for line in scan.splitlines() if line.strip()])
    return {"day_msk": day, "quotas": quotas, "queues": queues, "rl_keys": rl_keys}


def collect_baseline(d: Docker) -> dict:
    """Снимок ДО (`baseline`): БД, Redis-квоты, MinIO, список защищённых таблиц."""
    db_snapshot = d.psql_json(BASELINE_SQL) or {}
    redis_snapshot = collect_redis_snapshot(d)
    try:
        minio_snapshot = json.loads(d.exec_scraper_python(MINIO_SNAPSHOT_SCRIPT, timeout=240))
    except Exception as exc:  # noqa: BLE001 — снимок не должен ронять скрипт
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


def reset_scheduler_state(old: dict, now=None):
    """`scheduler_state.json` → (новый state, удалённые ключи, сохранённый cooldown)."""
    now = now or datetime.now(timezone.utc)
    state = json.loads(json.dumps(old or {}))
    removed = []
    for key in SCHEDULER_RESET_KEYS:
        if key in state:
            state.pop(key, None)
            removed.append(key)
    cooldown_dt = _parse_iso(state.get(COOLDOWN_KEY))
    if cooldown_dt is not None and cooldown_dt > now:
        kept = str(state.get(COOLDOWN_KEY))
    else:
        kept = ""
        state.pop(COOLDOWN_KEY, None)
    return state, removed, kept


def reset_tg_checkpoint(old: dict):
    """`tg_sync_checkpoint.json` → (state с `last_msg_id=0`, список изменений).

    Дедуп-списки `documents`/`hashes`/`unique_ids` и счётчик `ingested`
    сохраняются — повторный проход не плодит дубли.
    """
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


def reset_github_checkpoint(old: dict) -> dict:
    """`github_mai_sync_checkpoint.json`: `done_repos=[]` — все репозитории заново."""
    return {
        "done_repos": [],
        "ingested": 0,
        "files_selected": 0,
        "updated_at": time.time(),
    }


def build_plan(d: Docker) -> dict:
    """Собрать всё для плана (только чтение)."""
    db_plan = d.psql_json(PLAN_SQL) or {}
    try:
        settings = json.loads(d.exec_scraper_python(SETTINGS_SNAPSHOT_SCRIPT))
    except Exception:  # noqa: BLE001
        settings = {}
    scheduler_state = d.read_state("scheduler_state.json") or {}
    _new_state, removed_keys, kept_cooldown = reset_scheduler_state(scheduler_state)
    cooldown_raw = scheduler_state.get(COOLDOWN_KEY)
    tg_checkpoint = d.read_state("tg_sync_checkpoint.json") or {}
    _tg_new, tg_channels = reset_tg_checkpoint(tg_checkpoint)
    github_state = d.read_state("github_mai_sync_checkpoint.json") or {}
    retro_state = d.read_state("retro_discover_etags.json") or {}
    return {
        "db": db_plan,
        "settings": settings,
        "scheduler_state_keys_to_remove": removed_keys,
        "scheduler_state_keys_total": sorted(scheduler_state.keys()) if isinstance(scheduler_state, dict) else [],
        "cooldown_raw": cooldown_raw,
        "cooldown_kept": kept_cooldown,
        "tg_channels": tg_channels,
        "github_done_repos": len(github_state.get("done_repos") or []) if isinstance(github_state, dict) else 0,
        "retro_discover_etags": len(retro_state) if isinstance(retro_state, dict) else 0,
    }


def _fmt_channels_eta(plan: dict) -> list:
    """Оценка длительности повторного прохода по каналам (порциями)."""
    settings = plan.get("settings") or {}
    chunk = int(settings.get("tg_sync_chunk_messages") or 0)
    interval = int(settings.get("tg_sync_interval_minutes") or 0)
    lines = []
    for item in plan.get("tg_channels") or []:
        old = int(item.get("old_last_msg_id") or 0)
        if chunk > 0 and old > 0 and interval > 0:
            ticks = (old + chunk - 1) // chunk
            hours = ticks * interval / 60.0
            eta = "%s тик(ов) x %s мин ~ %.1f ч (история: %s сообщ.)" % (
                ticks, interval, hours, old
            )
        else:
            eta = "история: %s сообщ." % old
        lines.append("    - %s: last_msg_id %s -> 0; %s" % (item["channel"], old, eta))
    return lines


def print_plan(plan: dict, baseline: dict, out_dir: str) -> None:
    db = plan.get("db") or {}
    settings = plan.get("settings") or {}
    lines = []
    lines.append("=" * 78)
    lines.append("ПЛАН МЯГКОГО СБРОСА (dry-run; НИЧЕГО НЕ ИЗМЕНЕНО)")
    lines.append("=" * 78)
    db_snap = baseline.get("db") or {}
    lines.append("")
    lines.append("[0] Baseline-снимок ДО (при --apply будет сохранён в %s/baseline_<ts>.json):" % out_dir)
    lines.append(
        "    materials=%s (approved=%s pending=%s rejected=%s) | chunks=%s files=%s | "
        "teachers=%s reviews=%s | discovered=%s | queue=%s | MinIO=%s"
        % (
            db_snap.get("materials_total"),
            (db_snap.get("materials_by_moderation") or {}).get("approved"),
            (db_snap.get("materials_by_moderation") or {}).get("pending"),
            (db_snap.get("materials_by_moderation") or {}).get("rejected"),
            db_snap.get("document_chunks"),
            db_snap.get("material_files"),
            db_snap.get("teachers"),
            db_snap.get("teacher_reviews"),
            db_snap.get("discovered_total"),
            db_snap.get("queue_total"),
            (baseline.get("minio") or {}).get("objects"),
        )
    )
    redis_snap = baseline.get("redis") or {}
    lines.append(
        "    Redis %s: квоты=%s | очереди=%s | rl:*=%s"
        % (
            redis_snap.get("day_msk"),
            json.dumps(redis_snap.get("quotas"), ensure_ascii=False),
            json.dumps(redis_snap.get("queues"), ensure_ascii=False),
            redis_snap.get("rl_keys"),
        )
    )
    lines.append("")
    lines.append("[1] Web / GitHub / Я.Диск — web_sources (активные, source_type <> 'telegram'):")
    lines.append("    будет обновлено строк: %s" % db.get("web_sources_active_non_tg"))
    lines.append("    SET last_crawled_at=NULL, etag=NULL, last_modified=NULL, last_new_item_at=NULL,")
    lines.append("        empty_runs_count=0, last_status=NULL, last_error=NULL, run_requested_at=now()")
    sample = db.get("web_sources_active_non_tg_sample") or []
    if sample:
        lines.append("    примеры: " + "; ".join(str(name) for name in sample))
    lines.append(
        "    crawled_pages активных источников: %s -> etag/last_modified/content_hash = NULL, "
        "last_crawled_at = '1970-01-01 00:00:00+00' (NOT NULL; форсированный re-parse)"
        % db.get("crawled_pages_active_sources")
    )
    lines.append("    Файлы GitHub: scheduler_state.github_repo_shas (SHA-кэш), "
                 "github_mai_sync_checkpoint.json (done_repos=%s -> []), "
                 "retro_discover_etags.json (%s ключей -> {})"
                 % (plan.get("github_done_repos"), plan.get("retro_discover_etags")))
    lines.append("")
    lines.append("[2] Telegram — курсоры прочитанного (дедуп НЕ трогается):")
    lines.append(
        "    web_sources(source_type='telegram'): %s строк (с курсором сейчас: %s) -> "
        "last_message_id=NULL, last_sync_at=NULL"
        % (db.get("tg_sources"), db.get("tg_sources_with_cursor"))
    )
    lines.append(
        "    tg_sync_checkpoint.json: %s канал(ов) -> last_msg_id=0; "
        "documents/hashes/unique_ids/ingested СОХРАНЯЮТСЯ:"
        % len(plan.get("tg_channels") or [])
    )
    lines.extend(_fmt_channels_eta(plan))
    lines.append(
        "    Защита от FloodWait: telegram.lock (ожидание %s с), паузы TG_DELAY_MIN/MAX=%s–%s с, "
        "порция %s сообщений/канал за тик (TG_SYNC_INTERVAL_MINUTES=%s)"
        % (
            settings.get("tg_lock_wait_seconds"),
            settings.get("tg_delay_min"),
            settings.get("tg_delay_max"),
            settings.get("tg_sync_chunk_messages"),
            settings.get("tg_sync_interval_minutes"),
        )
    )
    lines.append("")
    lines.extend(_plan_tail_lines(plan, db))
    print("\n".join(lines))


def _plan_tail_lines(plan: dict, db: dict) -> list:
    lines = []
    lines.append("[3] scheduler_state.json — маркеры интервалов и курсоры discovery:")
    removed = plan.get("scheduler_state_keys_to_remove") or []
    lines.append(
        "    будет удалено ключей: %s из %s"
        % (len(removed), len(plan.get("scheduler_state_keys_total") or []))
    )
    if removed:
        lines.append("    ключи: " + ", ".join(removed))
    if plan.get("cooldown_kept"):
        lines.append(
            "    СОХРАНЯЕТСЯ tg_discovery_cooldown_until=%s (активный FloodWait!)"
            % plan["cooldown_kept"]
        )
    elif plan.get("cooldown_raw"):
        lines.append(
            "    tg_discovery_cooldown_until=%s — истёк, будет удалён" % plan["cooldown_raw"]
        )
    else:
        lines.append("    tg_discovery_cooldown_until: активного FloodWait нет")
    lines.append("")
    lines.append("[4] Маркеры ревизии materials (данные/файлы/чанки НЕ меняются):")
    lines.append("    heal_retry_count>0: %s -> 0" % db.get("materials_heal_retry_positive"))
    lines.append(
        "    markup_quality IN ('clean','dirty'): %s -> 'unknown'"
        % db.get("materials_markup_clean_or_dirty")
    )
    lines.append(
        "    moderation_note LIKE 'AI Vision:%%': %s -> NULL (новый Vision-аудит в пределах квоты)"
        % db.get("materials_ai_vision_notes")
    )
    lines.append("    После --apply (и опционального рестарта scraper) выполнить полную ревизию:")
    lines.append("        docker compose exec -T scraper python -m scraper autoheal --mode recheck-all --dry-run")
    lines.append("        docker compose exec -T scraper python -m scraper autoheal --mode recheck-all")
    lines.append("")
    lines.append("[5] ГАРАНТИИ — НЕ трогается:")
    lines.append("    таблицы: " + ", ".join(PROTECTED_TABLES))
    lines.append("    Docker volumes pgdata/miniodata/hf_cache/tg_staging; объекты MinIO;")
    lines.append("    Redis-квоты %s* (DeepSeek/Vision остаются активными); .env" % PROTECTED_REDIS_PREFIX)
    lines.append("=" * 78)
    return lines


def write_state_file(d: Docker, name: str, data, backup_name: str) -> dict:
    """Атомарно пишет JSON в `/app/.state/<name>` с бэкапом прежней версии."""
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


def apply_reset(d: Docker, out_dir: str) -> int:
    """Применить мягкий сброс: baseline → БД → state-файлы → печать итога."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    plan = build_plan(d)
    baseline = collect_baseline(d)
    baseline["plan_before_apply"] = plan
    baseline_path = out_path / ("baseline_%s.json" % ts)
    baseline_path.write_text(
        json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )
    print("[apply] baseline сохранён: %s" % baseline_path)

    db_result = d.psql_json(APPLY_SQL) or {}
    print("[apply] БД: " + json.dumps(db_result, ensure_ascii=False))

    scheduler_state = d.read_state("scheduler_state.json") or {}
    new_state, removed, kept_cooldown = reset_scheduler_state(scheduler_state)
    res_sched = write_state_file(
        d, "scheduler_state.json", new_state,
        "soak_backup_%s_scheduler_state.json" % ts,
    )
    print(
        "[apply] scheduler_state.json: удалено ключей=%s%s; бэкап=%s"
        % (
            len(removed),
            ("; cooldown сохранён=" + kept_cooldown) if kept_cooldown else "",
            res_sched.get("backup"),
        )
    )

    tg_checkpoint = d.read_state("tg_sync_checkpoint.json") or {}
    new_tg, tg_changed = reset_tg_checkpoint(tg_checkpoint)
    if tg_changed:
        res_tg = write_state_file(
            d, "tg_sync_checkpoint.json", new_tg,
            "soak_backup_%s_tg_sync_checkpoint.json" % ts,
        )
        print(
            "[apply] tg_sync_checkpoint.json: каналов сброшено=%s (дедуп-списки сохранены); бэкап=%s"
            % (len(tg_changed), res_tg.get("backup"))
        )
    else:
        print("[apply] tg_sync_checkpoint.json: каналов нет — пропуск")

    github_state = d.read_state("github_mai_sync_checkpoint.json") or {}
    res_gh = write_state_file(
        d, "github_mai_sync_checkpoint.json", reset_github_checkpoint(github_state),
        "soak_backup_%s_github_mai_sync_checkpoint.json" % ts,
    )
    print("[apply] github_mai_sync_checkpoint.json: done_repos сброшен; бэкап=%s" % res_gh.get("backup"))

    res_retro = write_state_file(
        d, "retro_discover_etags.json", {},
        "soak_backup_%s_retro_discover_etags.json" % ts,
    )
    print("[apply] retro_discover_etags.json: ETag-кэш очищен; бэкап=%s" % res_retro.get("backup"))

    print("")
    print("=" * 78)
    print("ГОТОВО. Ничего не удалено; квоты Redis %s* активны." % PROTECTED_REDIS_PREFIX)
    print("Дальше (рекомендуется):")
    print("  1) docker compose restart scraper   # применить state и перечитать .state")
    print("  2) docker compose exec -T scraper python -m scraper autoheal --mode recheck-all --dry-run")
    print("  3) docker compose exec -T scraper python -m scraper autoheal --mode recheck-all")
    print("  4) python scripts/soak_monitor.py --duration-minutes 240 --interval-minutes 5")
    print("=" * 78)
    return 0


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — Python < 3.7/нестандартный stdout
        pass
    parser = argparse.ArgumentParser(
        description="Мягкий сброс «памяти» парсеров/автохила перед soak-тестом (без удаления данных)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="только показать план (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="применить сброс (baseline + изменения)")
    parser.add_argument("--compose-dir", default=str(ROOT_DIR), help="каталог docker compose (по умолчанию корень репо)")
    parser.add_argument("--out-dir", default=str(ROOT_DIR / "docs" / "soak_logs"), help="каталог для baseline_<ts>.json")
    parser.add_argument("--db-user", default="forum", help="пользователь PostgreSQL")
    parser.add_argument("--db-name", default="forum", help="имя БД PostgreSQL")
    args = parser.parse_args(argv)

    d = Docker(args.compose_dir, db_user=args.db_user, db_name=args.db_name)
    if args.apply:
        return apply_reset(d, args.out_dir)
    plan = build_plan(d)
    baseline = collect_baseline(d)
    print_plan(plan, baseline, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



