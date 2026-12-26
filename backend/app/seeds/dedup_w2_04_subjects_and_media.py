"""CLI-скрипт W2-04: дедупликация `subjects`, заполнение `subject_aliases`,
бэкфилл `material_phashes`, дедуп `teacher_reviews` и точных текстовых дублей.

Бюджет DeepSeek: **0** (только чистый stdlib, PostgreSQL, MinIO, PyMuPDF/Pillow).
По умолчанию работает в режиме `--dry-run`.

Использование:
    python -m app.seeds.dedup_w2_04_subjects_and_media --dry-run --stage all
    python -m app.seeds.dedup_w2_04_subjects_and_media --apply --stage all
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.ai_cache import bump_ai_cache_epoch_sync
from .w2_04_media import (  # noqa: F401 — реэкспорт для совместимости
    MAX_PHASH_IMAGE_BYTES,
    _PHASH_CHECKPOINT_PATH,
    _PROTECTED_MATERIAL_IDS,
    _TEXT_DUPES_REPORT_PATH,
    _load_phash_checkpoint,
    _save_phash_checkpoint,
    run_phashes_stage,
    run_reviews_stage,
    run_text_dupes_stage,
)
from .w2_04_subjects import (  # noqa: F401 — реэкспорт для совместимости
    _EXPLICIT_AUTO_SAFE_PAIRS,
    _GENERIC_ALIAS_BLOCKLIST,
    _MANUAL_REVIEW_PATH,
    _NUMBER_RE,
    _SPACE_RE,
    _WORD_RE,
    _backup_jsonl,
    _classify_subject_pair,
    _clean_spelling_score,
    _is_pure_word_permutation,
    _is_singular_plural_pair,
    _load_subjects_with_stats,
    _merge_subject_pair,
    _pick_winner,
    _sync_engine,
    run_aliases_stage,
    run_subjects_stage,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="W2-04: синонимы и дедупликация")
    parser.add_argument("--dry-run", action="store_true", help="Только анализ (по умолчанию)")
    parser.add_argument("--apply", action="store_true", help="Применить изменения в БД")
    parser.add_argument(
        "--stage",
        choices=("all", "subjects", "aliases", "phashes", "reviews", "text-dupes"),
        default="all",
    )
    args = parser.parse_args()
    apply = bool(args.apply)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/w2_04_backup_{ts}.jsonl")

    engine = _sync_engine()
    result: dict[str, Any] = {"mode": "apply" if apply else "dry-run", "stage": args.stage}
    if apply:
        result["backup_path"] = str(backup_path)

    if args.stage in ("all", "subjects"):
        result["subjects"] = run_subjects_stage(engine, apply=apply, backup_path=backup_path)
    if args.stage in ("all", "aliases"):
        result["aliases"] = run_aliases_stage(engine, apply=apply)
    if args.stage in ("all", "phashes"):
        result["phashes"] = run_phashes_stage(engine, apply=apply)
    if args.stage in ("all", "reviews"):
        result["reviews"] = run_reviews_stage(engine, apply=apply, backup_path=backup_path)
    if args.stage in ("all", "text-dupes"):
        result["text_dupes"] = run_text_dupes_stage(engine, apply=apply, backup_path=backup_path)

    if apply:
        bump_ai_cache_epoch_sync()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
