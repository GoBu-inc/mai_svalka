"""Двухуровневый инкрементальный автохил (Фаза 18).

* **Быстрый санитар** (`autoheal-fast`, каждые `AUTOHEAL_FAST_MINUTES=45`):
  выбирает из БД ТОЛЬКО грязные/новые записи — `subject_id IS NULL`, низкая
  уверенность классификации (`confidence < 0.7`), открытая жалоба,
  `status='failed'` или новые непроверенные загрузки, строго при
  `heal_retry_count < 3`. Чисто размеченные материалы повторно через LLM не
  гоняются (их выборка не возвращает). Каждая попытка увеличивает
  `heal_retry_count` (CHECK <= 3 в БД) и обновляет `markup_quality`.
* **Глубокая ревизия** (`autoheal-deep`, cron `AUTOHEAL_DEEP_CRON=0 4 * * 0`):
  глобальный поиск дублей (sha256-хэши и dHash), проверка висячих файлов в
  хранилище (осиротевшие объекты MinIO) и актуализация дерева
  предметов/институтов/преподавателей.

Модуль не импортирует ML/backend — только stdlib + scraper.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import repository
from .logging_setup import get_logger
from .maintenance import (
    TreeResolver,
    _row_text,
    run_reports,
    run_storage,
    run_tree,
)
from .settings import Settings

logger = get_logger("autoheal")

FAST_DEFAULT_LIMIT = 25
DEEP_DUPLICATES_LIMIT = 100


def is_clean_state(row: dict[str, Any], *, threshold: float = 0.7) -> bool:
    """Материал размечен чисто: предмет есть, не failed, нет жалоб и низкой уверенности."""
    if str(row.get("status") or "") == "failed":
        return False
    if row.get("subject_id") is None:
        return False
    if row.get("has_open_report"):
        return False
    confidence = row.get("ai_confidence")
    if confidence is not None:
        try:
            if float(confidence) < float(threshold):
                return False
        except (TypeError, ValueError):
            pass
    return True


def run_autoheal_fast(
    settings: Settings,
    *,
    limit: int = FAST_DEFAULT_LIMIT,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Быстрый инкрементальный санитар: только грязные/новые записи."""
    candidates = repository.autoheal_candidates(
        limit=limit,
        max_retries=repository.AUTOHEAL_MAX_RETRIES,
        confidence_threshold=repository.AUTOHEAL_CONFIDENCE_THRESHOLD,
    )
    stats: dict[str, Any] = {
        "candidates": len(candidates),
        "processed": 0,
        "matched": 0,
        "clean": 0,
        "dirty": 0,
        "retries_incremented": 0,
        "reports": {},
        "errors": 0,
        "dry_run": dry_run,
    }
    if not candidates:
        stats["finished_at"] = datetime.now(timezone.utc).isoformat()
        return stats

    ids = [int(row["id"]) for row in candidates]
    resolver = TreeResolver(**repository.tree_reference_data())
    heads = repository.material_chunk_heads(ids)
    processed: list[int] = []
    for row in candidates:
        material_id = int(row["id"])
        processed.append(material_id)
        stats["processed"] += 1
        try:
            match = resolver.resolve(_row_text(row, heads.get(material_id, "")))
            updates = match.updates_for(row)
            if updates and not dry_run:
                applied = repository.update_material_tree(material_id, **updates)
                if any(applied.values()):
                    stats["matched"] += 1
            elif updates:
                stats["matched"] += 1
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning("autoheal-fast: материал %s не обработан: %s", material_id, exc)

    if not dry_run and processed:
        stats["retries_incremented"] = repository.increment_heal_retry(processed)
        states = repository.materials_autoheal_state(processed)
        clean_ids = [
            int(item["id"])
            for item in states
            if is_clean_state(
                item, threshold=repository.AUTOHEAL_CONFIDENCE_THRESHOLD
            )
        ]
        dirty_ids = [int(item["id"]) for item in states if int(item["id"]) not in set(clean_ids)]
        repository.set_markup_quality(clean_ids, "clean")
        repository.set_markup_quality(dirty_ids, "dirty")
        stats["clean"] = len(clean_ids)
        stats["dirty"] = len(dirty_ids)

    open_reports = sum(1 for row in candidates if row.get("has_open_report"))
    if open_reports:
        try:
            stats["reports"] = run_reports(
                settings,
                limit=min(5, max(1, open_reports)),
                dry_run=dry_run,
                log_path=log_path,
            )
        except Exception as exc:  # noqa: BLE001 — жалобы не должны ломать санитар
            stats["errors"] += 1
            logger.warning("autoheal-fast: разбор жалоб не выполнен: %s", exc)

    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    return stats


def run_autoheal_deep(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int = 0,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Глубокая ревизия: дубли, висячие файлы хранилища, дерево, жалобы."""
    stats: dict[str, Any] = {
        "dry_run": dry_run,
        "duplicates": {},
        "tree": {},
        "storage": {},
        "reports": {},
        "errors": 0,
    }
    try:
        duplicates = repository.duplicate_material_pairs(
            max_distance=getattr(settings, "image_phash_distance", 6),
            limit=DEEP_DUPLICATES_LIMIT,
        )
        stats["duplicates"] = {
            "file_hash_groups": len(duplicates.get("by_file_hash") or []),
            "phash_pairs": len(duplicates.get("by_phash") or []),
            "file_hash_sample": (duplicates.get("by_file_hash") or [])[:10],
            "phash_sample": (duplicates.get("by_phash") or [])[:10],
        }
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: поиск дублей не выполнен: %s", exc)

    try:
        stats["tree"] = run_tree(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: дерево не обновлено: %s", exc)

    try:
        stats["storage"] = run_storage(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: хранилище не проверено: %s", exc)

    try:
        stats["reports"] = run_reports(
            settings, limit=20, dry_run=dry_run, log_path=log_path
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: жалобы не разобраны: %s", exc)

    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    return stats


__all__ = [
    "FAST_DEFAULT_LIMIT",
    "is_clean_state",
    "run_autoheal_deep",
    "run_autoheal_fast",
]

