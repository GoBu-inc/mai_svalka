#!/usr/bin/env python3
"""Мягкий сброс «памяти» парсеров и автохила перед soak-тестом (тонкий CLI-фасад).

`APPLY_SQL` сохранён непосредственно в этом файле для обратной совместимости с
`scraper/tests/test_soak_prep.py`. Логика вынесена в `scripts/soak/soft_reset_ops.py`.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from soak.shell_clients import DockerCli, load_env_defaults  # noqa: E402
from soak.soft_reset_ops import (  # noqa: E402
    BASELINE_SQL,
    COOLDOWN_KEY,
    PLAN_SQL,
    PROTECTED_REDIS_PREFIX,
    PROTECTED_TABLES,
    SCHEDULER_RESET_KEYS,
    SoftResetExecutor,
    build_plan,
    collect_baseline,
    collect_redis_snapshot,
    print_plan,
    reset_github_checkpoint,
    reset_scheduler_state,
    reset_tg_checkpoint,
    write_state_file,
)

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

Docker = DockerCli

__all__ = [
    "APPLY_SQL",
    "BASELINE_SQL",
    "COOLDOWN_KEY",
    "Docker",
    "PLAN_SQL",
    "PROTECTED_REDIS_PREFIX",
    "PROTECTED_TABLES",
    "SCHEDULER_RESET_KEYS",
    "SoftResetExecutor",
    "build_plan",
    "collect_baseline",
    "collect_redis_snapshot",
    "main",
    "print_plan",
    "reset_github_checkpoint",
    "reset_scheduler_state",
    "reset_tg_checkpoint",
    "write_state_file",
]


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(
        description="Мягкий сброс «памяти» парсеров/автохила перед soak-тестом (без удаления данных)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="только показать план (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="применить сброс (baseline + изменения)")
    parser.add_argument("--compose-dir", default=str(ROOT_DIR), help="каталог docker compose")
    parser.add_argument("--out-dir", default=str(ROOT_DIR / "docs" / "soak_logs"), help="каталог для baseline_<ts>.json")
    parser.add_argument("--db-user", default=None, help="пользователь PostgreSQL (дефолт из .env)")
    parser.add_argument("--db-name", default=None, help="имя БД PostgreSQL (дефолт из .env)")
    args = parser.parse_args(argv)

    env_cfg = load_env_defaults(args.compose_dir)
    db_user = args.db_user or env_cfg.db_user
    db_name = args.db_name or env_cfg.db_name
    executor = SoftResetExecutor(DockerCli(args.compose_dir, db_user=db_user, db_name=db_name), APPLY_SQL)
    if args.apply:
        return executor.run_apply(args.out_dir)
    return executor.run_dry(args.out_dir)


if __name__ == "__main__":
    raise SystemExit(main())
