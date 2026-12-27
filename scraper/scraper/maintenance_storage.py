"""Досье преподавателей, расписание и гигиена MinIO/processing (Фаза 14, сплит F.2)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .logging_setup import get_logger
from .settings import Settings

logger = get_logger("maintenance")


def _m():
    return sys.modules[__package__ + ".maintenance"]


def needs_dossier(
    *,
    materials_count: int,
    last_material_at: datetime | None,
    profile_updated_at: datetime | None,
    reviews_count: int | None = None,
    new_reviews_count: int | None = None,
    min_new_reviews: int = 3,
) -> bool:
    """Нужно ли пересобирать досье через DeepSeek (троттлинг отзывов)."""
    threshold = max(1, int(min_new_reviews or 3))
    if profile_updated_at is None:
        total = int(reviews_count if reviews_count is not None else new_reviews_count or 0)
        return total >= threshold
    if new_reviews_count is None:
        return False
    return int(new_reviews_count or 0) >= threshold


def maintenance_due(
    *,
    now: datetime,
    hour_from: int,
    hour_to: int,
    interval_hours: int,
    last_run_at: datetime | None,
) -> bool:
    """Пора ли запускать самохил: ночное окно + не чаще `interval_hours`."""
    hour = int(now.hour)
    start = int(hour_from) % 24
    end = int(hour_to) % 24
    if start == end:
        in_window = True
    elif start < end:
        in_window = start <= hour < end
    else:  # окно через полночь (22 → 5)
        in_window = hour >= start or hour < end
    if not in_window:
        return False
    if last_run_at is None:
        return True
    if last_run_at.tzinfo is None:
        last_run_at = last_run_at.replace(tzinfo=now.tzinfo)
    return (now - last_run_at) >= timedelta(hours=max(1, int(interval_hours)))


def orphan_objects(
    objects: Iterable[dict[str, Any]],
    known_keys: set[str],
    *,
    now: datetime,
    min_age_hours: int = 24,
) -> list[dict[str, Any]]:
    """Объекты, которых нет в БД И которые старше `min_age_hours`."""
    cutoff = now - timedelta(hours=max(1, int(min_age_hours)))
    result: list[dict[str, Any]] = []
    for item in objects or []:
        key = str(item.get("key") or "")
        if not key or key in known_keys:
            continue
        modified = item.get("last_modified")
        if modified is None:
            continue
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=timezone.utc)
        if modified >= cutoff:
            continue
        result.append(item)
    return result


def run_dossiers(
    settings: Settings,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Модуль `dossiers`: обновляет досье преподавателей с новыми материалами."""
    from .scheduler import profile_teacher  # локально: убираем циклический импорт

    mod = _m()
    repo = mod.repository
    batch = int(limit or settings.maintenance_dossier_limit)
    candidates = repo.dossier_candidates(scan_limit=max(200, batch * 20))
    min_new_reviews = int(getattr(settings, "dossier_min_new_reviews", 3) or 3)
    due = [
        row
        for row in candidates
        if needs_dossier(
            materials_count=int(row.get("materials_count") or 0),
            last_material_at=row.get("last_material_at"),
            profile_updated_at=row.get("profile_updated_at"),
            reviews_count=row.get("reviews_count"),
            new_reviews_count=row.get("new_reviews_count"),
            min_new_reviews=min_new_reviews,
        )
    ][:batch]

    progress = mod.ProgressReporter("dossiers", len(due), log_path)
    stats: dict[str, Any] = {
        "candidates": len(candidates),
        "due": len(due),
        "throttled": len(candidates) - len(due),
        "min_new_reviews": min_new_reviews,
        "updated": 0,
        "skipped": 0,
        "errors": 0,
        "dry_run": dry_run,
    }
    for row in due:
        teacher_id = int(row["id"])
        if dry_run:
            stats["updated"] += 1
        else:
            try:
                if profile_teacher(settings, teacher_id):
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:  # noqa: BLE001 — один преподаватель не ломает батч
                stats["errors"] += 1
                logger.warning("dossiers: преподаватель %s не обновлён: %s", teacher_id, exc)
        progress.advance(
            1,
            extra=(
                f"обновлено: {stats['updated']}, пропущено: {stats['skipped']}, "
                f"ошибок: {stats['errors']}"
            ),
        )
    progress.finish(
        extra=(
            f"кандидатов={stats['candidates']}, к обновлению={stats['due']}, "
            f"обновлено={stats['updated']}, ошибок={stats['errors']}"
        )
    )
    return stats


def run_storage(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
    min_age_hours: int | None = None,
    stale_hours: int | None = None,
) -> dict[str, Any]:
    """Модуль `storage`: зависшие `processing` и осиротевшие объекты MinIO."""
    mod = _m()
    repo = mod.repository
    store = mod.storage
    eff_min_age = mod.ORPHAN_MIN_AGE_HOURS if min_age_hours is None else min_age_hours
    eff_stale = mod.STALE_PROCESSING_HOURS if stale_hours is None else stale_hours
    stats: dict[str, Any] = {
        "stale_reset": 0,
        "objects": 0,
        "orphans": 0,
        "orphan_bytes": 0,
        "deleted": 0,
        "errors": 0,
        "dry_run": dry_run,
    }

    if dry_run:
        stats["stale_stuck"] = repo.count_stale_processing(eff_stale)
    else:
        try:
            reset_ids = repo.reset_stale_processing(eff_stale)
            stats["stale_reset"] = len(reset_ids)
            if reset_ids:
                logger.info("storage: сброшены зависшие processing: %s", reset_ids[:20])
        except Exception as exc:  # noqa: BLE001 — БД не должна ломать модуль
            stats["errors"] += 1
            logger.warning("storage: не удалось сбросить processing: %s", exc)

    objects = store.list_objects()
    stats["objects"] = len(objects)
    known = repo.storage_keys()
    orphans = orphan_objects(
        objects, known, now=datetime.now(timezone.utc), min_age_hours=eff_min_age
    )
    stats["orphans"] = len(orphans)
    stats["orphan_bytes"] = int(sum(int(item.get("size") or 0) for item in orphans))

    progress = mod.ProgressReporter("storage", len(orphans), log_path)
    to_delete = orphans[: int(limit)] if limit else orphans
    for item in to_delete:
        key = str(item.get("key"))
        if dry_run:
            pass
        elif store.delete_object(key):
            stats["deleted"] += 1
        else:
            stats["errors"] += 1
        progress.advance(
            1,
            extra=(
                f"осиротевших: {stats['orphans']} "
                f"({stats['orphan_bytes'] // 1024} КиБ), удалено: {stats['deleted']}"
            ),
        )
    progress.finish(
        extra=(
            f"объектов={stats['objects']}, осиротевших={stats['orphans']}, "
            f"удалено={stats['deleted']}, сброшено processing={stats['stale_reset']}"
        )
    )
    return stats


__all__ = [
    "maintenance_due",
    "needs_dossier",
    "orphan_objects",
    "run_dossiers",
    "run_storage",
]
