"""CLI ручного запуска 14-дневного GC `material_files.legacy_storage_key` (Трек B.2).

Примеры запуска в контейнере `backend`:
    python -m app.seeds.cleanup_b2_legacy_backups --dry-run
    python -m app.seeds.cleanup_b2_legacy_backups --dry-run --json
    python -m app.seeds.cleanup_b2_legacy_backups --apply --min-age-days 14 --limit 200
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from ..config import settings
from ..services import legacy_backup_gc as svc

logger = logging.getLogger("cleanup_b2_legacy_backups")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Сборщик мусора просроченных бэкапов material_files.legacy_storage_key (через outbox_events)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=True,
        help="Только посчитать план очистки без изменения БД/Outbox (по умолчанию).",
    )
    mode.add_argument(
        "--apply",
        dest="dry_run",
        action="store_false",
        help="Применить очистку: обнулить legacy_storage_key и поставить безопасные ключи в outbox_events.",
    )
    parser.add_argument(
        "--min-age-days",
        type=int,
        default=int(settings.legacy_backup_retention_days),
        help=(
            f"Минимальный возраст бэкапа по sanitized_at в днях "
            f"({svc.MIN_RETENTION_DAYS}..{svc.MAX_RETENTION_DAYS}, по умолчанию "
            f"{settings.legacy_backup_retention_days})."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=int(settings.legacy_backup_gc_batch_size),
        help=(
            f"Максимум строк material_files за один запуск "
            f"({svc.MIN_BATCH_SIZE}..{svc.MAX_BATCH_SIZE}, по умолчанию "
            f"{settings.legacy_backup_gc_batch_size})."
        ),
    )
    parser.add_argument(
        "--no-drain",
        action="store_true",
        help="Не выполнять best-effort drain outbox_events после --apply (оставить фоновому relay).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Вывести строго JSON в stdout без табличного оформления.",
    )
    return parser


def _format_table(data: dict[str, Any]) -> str:
    rows = [
        ("mode", "dry-run" if data["dry_run"] else "apply"),
        ("min_age_days", data["min_age_days"]),
        ("limit", data["limit"]),
        ("cutoff_iso", data["cutoff_iso"]),
        ("total_with_legacy", data["total_with_legacy"]),
        ("eligible_count", data["eligible_count"]),
        ("would_enqueue_delete", data["would_enqueue_delete"]),
        ("enqueued_deletes", data["enqueued_deletes"]),
        ("cleared_rows", data["cleared_rows"]),
        ("shared_active_skipped", data["shared_active_skipped"]),
        ("shared_active_cleared", data["shared_active_cleared"]),
        ("null_timestamp_skipped", data["null_timestamp_skipped"]),
        ("fresh_skipped", data["fresh_skipped"]),
        ("non_clean_skipped", data["non_clean_skipped"]),
        ("sample_ids", data["sample_ids"]),
        ("shared_active_sample_ids", data["shared_active_sample_ids"]),
    ]
    width = max(len(k) for k, _ in rows)
    lines = [f"{k:<{width}} : {v}" for k, v in rows]
    summary_line = (
        f"ИТОГ: mode={'dry-run' if data['dry_run'] else 'apply'} "
        f"eligible={data['eligible_count']} "
        f"enqueued={data['enqueued_deletes']} "
        f"cleared={data['cleared_rows']} "
        f"shared_cleared={data['shared_active_cleared']} "
        f"fresh={data['fresh_skipped']} "
        f"null_ts={data['null_timestamp_skipped']}"
    )
    return "\n".join(lines) + "\n" + summary_line


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.json:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    try:
        days, lim = svc.validate_gc_params(args.min_age_days, args.limit)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    summary = svc.cleanup_expired_legacy_backups_sync(
        min_age_days=days,
        limit=lim,
        dry_run=bool(args.dry_run),
        drain_outbox=not bool(args.no_drain),
    )
    payload = summary.to_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_format_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
