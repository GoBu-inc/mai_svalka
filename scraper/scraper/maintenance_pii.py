"""Ретро-санитайзер ПДн/контактов и `anonymous-source` (Фаза 14, сплит F.2)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from . import pii_sanitizer, privacy
from .logging_setup import get_logger

logger = get_logger("maintenance")


def _m():
    return sys.modules[__package__ + ".maintenance"]


def run_anonymous_pii(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Идемпотентная зачистка ПДн `anonymous-source` (Фаза 23, P1-5)."""
    mod = _m()
    repo = mod.repository
    stats: dict[str, Any] = {
        "scanned": 0,
        "titles_fixed": 0,
        "teachers_cleared": 0,
        "errors": 0,
        "dry_run": dry_run,
    }
    for row in repo.anonymous_materials(limit):
        stats["scanned"] += 1
        material_id = int(row["id"])
        old_title = str(row.get("title") or "")
        new_title = privacy.sanitize_title(old_title) if old_title else old_title
        old_teacher = str(row.get("teacher") or "")
        teacher_unverified = row.get("teacher_id") is None and bool(old_teacher)
        new_teacher = "" if teacher_unverified else old_teacher
        title_changed = bool(new_title) and new_title != old_title
        teacher_changed = new_teacher != old_teacher
        if not (title_changed or teacher_changed):
            continue
        if dry_run:
            if title_changed:
                stats["titles_fixed"] += 1
            if teacher_changed:
                stats["teachers_cleared"] += 1
            mod.append_log(
                log_path,
                f"pii-anonymous (dry-run) #{material_id}: title {old_title!r} → {new_title!r}; "
                f"teacher {old_teacher!r} → {new_teacher!r}",
            )
            continue
        try:
            if repo.update_material_public_fields(
                material_id,
                title=new_title if title_changed else None,
                description=None,
                teacher=new_teacher if teacher_changed else None,
            ):
                if title_changed:
                    stats["titles_fixed"] += 1
                if teacher_changed:
                    stats["teachers_cleared"] += 1
        except Exception as exc:  # noqa: BLE001 — одна запись не ломает проход
            stats["errors"] += 1
            logger.warning("pii-anonymous: материал %s не очищен: %s", material_id, exc)
    logger.info(
        "pii-anonymous: просканировано=%s, заголовков исправлено=%s, teacher очищено=%s, ошибок=%s%s",
        stats["scanned"],
        stats["titles_fixed"],
        stats["teachers_cleared"],
        stats["errors"],
        " (dry-run)" if dry_run else "",
    )
    return stats


def run_pii(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Модуль `pii`: ретро-маскировка контактов в публичных полях и чанках."""
    mod = _m()
    repo = mod.repository
    materials_total = repo.count_materials_with_contacts()
    chunks_total = repo.count_chunks_with_contacts()
    progress = mod.ProgressReporter("pii", materials_total + chunks_total, log_path)
    stats: dict[str, Any] = {
        "materials_scanned": 0,
        "materials_masked": 0,
        "chunks_scanned": 0,
        "chunks_masked": 0,
        "errors": 0,
        "dry_run": dry_run,
    }

    for row in repo.materials_with_contacts(limit):
        stats["materials_scanned"] += 1
        title = pii_sanitizer.mask_contacts(row.get("title"))
        description = pii_sanitizer.mask_contacts(row.get("description"))
        if title != (row.get("title") or "") or description != (
            row.get("description") or ""
        ):
            if dry_run:
                stats["materials_masked"] += 1
            else:
                try:
                    if repo.update_material_public_fields(
                        int(row["id"]), title=title, description=description
                    ):
                        stats["materials_masked"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("pii: материал %s не очищен: %s", row["id"], exc)
        progress.advance(
            1,
            extra=(
                f"материалов: {stats['materials_masked']}/{materials_total}, "
                f"чанков: {stats['chunks_masked']}/{chunks_total}"
            ),
        )

    for chunk in repo.chunks_with_contacts(limit):
        stats["chunks_scanned"] += 1
        original = str(chunk.get("content") or "")
        cleaned = pii_sanitizer.mask_contacts(original)
        if cleaned != original:
            if dry_run:
                stats["chunks_masked"] += 1
            else:
                try:
                    if repo.update_chunk_content(int(chunk["id"]), cleaned):
                        stats["chunks_masked"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("pii: чанк %s не очищен: %s", chunk["id"], exc)
        progress.advance(
            1,
            extra=(
                f"материалов: {stats['materials_masked']}/{materials_total}, "
                f"чанков: {stats['chunks_masked']}/{chunks_total}"
            ),
        )

    try:
        anonymous = mod.run_anonymous_pii(
            limit=limit, dry_run=dry_run, log_path=log_path
        )
        stats["anonymous"] = anonymous
        stats["errors"] += int(anonymous.get("errors") or 0)
    except Exception as exc:  # noqa: BLE001 — модуль pii не должен падать целиком
        stats["errors"] += 1
        logger.warning("pii: зачистка anonymous-source не выполнена: %s", exc)

    progress.finish(
        extra=(
            f"материалов очищено={stats['materials_masked']}/{materials_total}, "
            f"чанков очищено={stats['chunks_masked']}/{chunks_total}, "
            f"ошибок={stats['errors']}"
        )
    )
    return stats


__all__ = ["run_anonymous_pii", "run_pii"]
