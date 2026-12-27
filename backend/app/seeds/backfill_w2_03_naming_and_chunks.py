"""Идемпотентный CLI-фасад бэкфилла W2-03 (0 вызовов DeepSeek, Трек C)."""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .w2_03 import (
    DEFAULT_CHECKPOINT,
    DEFAULT_REPORT,
    VisionSplitStage,
    _append_backup,
    _classify_notice,
    _clean_candidate_title,
    _compile_subject_matchers,
    _compose_heuristic_title,
    _detect_source_kind,
    _extract_pages_from_tags,
    _is_good_extracted_title,
    _is_good_public_title,
    _is_noncritical_info_note,
    _load_checkpoint,
    _make_engine,
    _match_subject,
    _norm_key,
    _save_checkpoint,
    _sync_db_url,
    _title_has_legacy_marker,
    rollback_from_backup,
    stage_anomalies,
    stage_chunks,
    stage_reembed_sample,
    stage_titles,
    stage_vision_split,
)

logger = logging.getLogger("backfill_w2_03")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="W2-03 idempotent backfill (0 DeepSeek calls)")
    parser.add_argument("--dry-run", action="store_true", help="Только посчитать изменения (по умолчанию)")
    parser.add_argument("--apply", action="store_true", help="Применить изменения в БД")
    parser.add_argument(
        "--stage",
        choices=("all", "vision-split", "anomalies", "titles", "chunks", "reembed-sample"),
        default="all",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--checkpoint", default=DEFAULT_CHECKPOINT)
    parser.add_argument("--backup", default="")
    parser.add_argument("--rollback", default="")
    parser.add_argument("--report", default=DEFAULT_REPORT)
    args = parser.parse_args()

    engine = _make_engine()
    if args.rollback:
        res = rollback_from_backup(engine, Path(args.rollback))
        print(json.dumps({"rollback": res}, ensure_ascii=False, indent=2))
        return

    apply = bool(args.apply) and not bool(args.dry_run)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(args.backup or f"/tmp/w2_03_backup_{ts}.jsonl")
    checkpoint_path = Path(args.checkpoint)
    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "stage": args.stage,
        "backup_path": str(backup_path) if apply else None,
        "results": {},
    }

    stages = (
        ["vision-split", "anomalies", "titles", "chunks"]
        if args.stage == "all"
        else [args.stage]
    )
    for st in stages:
        if st == "vision-split":
            report["results"][st] = stage_vision_split(
                engine, apply=apply, backup_path=backup_path, limit=args.limit
            )
        elif st == "anomalies":
            report["results"][st] = stage_anomalies(
                engine, apply=apply, backup_path=backup_path
            )
        elif st == "titles":
            report["results"][st] = stage_titles(
                engine, apply=apply, backup_path=backup_path, limit=args.limit
            )
        elif st == "chunks":
            report["results"][st] = stage_chunks(
                engine,
                apply=apply,
                backup_path=backup_path,
                checkpoint_path=checkpoint_path,
                limit=args.limit,
            )
        elif st == "reembed-sample":
            report["results"][st] = stage_reembed_sample(
                engine,
                apply=apply,
                checkpoint_path=checkpoint_path,
                limit=args.limit or 100,
            )

    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


__all__ = [
    "DEFAULT_CHECKPOINT",
    "DEFAULT_REPORT",
    "VisionSplitStage",
    "_append_backup",
    "_classify_notice",
    "_clean_candidate_title",
    "_compile_subject_matchers",
    "_compose_heuristic_title",
    "_detect_source_kind",
    "_extract_pages_from_tags",
    "_is_good_extracted_title",
    "_is_good_public_title",
    "_is_noncritical_info_note",
    "_load_checkpoint",
    "_make_engine",
    "_match_subject",
    "_norm_key",
    "_save_checkpoint",
    "_sync_db_url",
    "_title_has_legacy_marker",
    "main",
    "rollback_from_backup",
    "stage_anomalies",
    "stage_chunks",
    "stage_reembed_sample",
    "stage_titles",
    "stage_vision_split",
]

if __name__ == "__main__":
    main()
