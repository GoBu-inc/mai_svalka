"""Сервисный слой админки закрытого реестра дисциплин (`/admin/subjects/*`, M3)."""
from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from ..repositories import subjects_admin_repo
from ..schemas_subjects import (
    IgnoreUnmappedSubjectOut,
    MapUnmappedSubjectOut,
    UnmappedSubjectListOut,
    UnmappedSubjectOut,
)
from .ai_cache import bump_ai_cache_epoch
from .applicability_service import refresh_missing_applicability_async
from .material_links_service import reset_directory_cache
from .subject_alias_cache import invalidate_subject_alias_cache

logger = logging.getLogger(__name__)


class UnmappedSubjectNotFoundError(LookupError):
    """Кандидат `unmapped_subject_candidates` не найден."""


class TargetSubjectNotFoundError(LookupError):
    """Целевой предмет `subjects` не найден."""


async def list_unmapped(
    db: AsyncSession,
    *,
    status: str = "pending",
    limit: int = 50,
    offset: int = 0,
) -> UnmappedSubjectListOut:
    norm_status = str(status or "pending").strip().lower()
    if norm_status == "all":
        status_filter = None
    elif norm_status in subjects_admin_repo.UNMAPPED_STATUSES:
        status_filter = norm_status
    else:
        raise ValueError("Неизвестный status: допустимы pending, mapped, ignored, all")

    rows, total = await subjects_admin_repo.list_unmapped_candidates(
        db, status=status_filter, limit=limit, offset=offset
    )
    return UnmappedSubjectListOut(
        items=[UnmappedSubjectOut.model_validate(row) for row in rows],
        total=total,
    )


async def map_unmapped(
    db: AsyncSession,
    candidate_id: int,
    *,
    subject_id: int,
    add_alias: bool = True,
    alias_type: str = "official_variant",
) -> MapUnmappedSubjectOut:
    candidate = await subjects_admin_repo.get_unmapped_candidate(db, candidate_id)
    if candidate is None:
        raise UnmappedSubjectNotFoundError("Кандидат не найден")

    target = await subjects_admin_repo.resolve_target_subject(db, subject_id)
    if target is None or int(target.id) == 24:
        raise TargetSubjectNotFoundError("Целевой предмет не найден в реестре")

    alias_added, updated_ids = await subjects_admin_repo.map_unmapped_candidate(
        db,
        candidate,
        target,
        add_alias=add_alias,
        alias_type=alias_type,
    )

    invalidate_subject_alias_cache()
    reset_directory_cache()
    if updated_ids:
        try:
            await refresh_missing_applicability_async(
                db, apply=True, limit=len(updated_ids), material_ids=updated_ids
            )
        except Exception as exc:  # noqa: BLE001 — пересчёт применим и в фоне
            logger.warning("admin_subjects: не удалось обновить applicability: %s", exc)
    await bump_ai_cache_epoch()

    return MapUnmappedSubjectOut(
        ok=True,
        candidate_id=int(candidate.id),
        subject_id=int(target.id),
        alias_added=alias_added,
        materials_updated=len(updated_ids),
    )


async def ignore_unmapped(
    db: AsyncSession, candidate_id: int
) -> IgnoreUnmappedSubjectOut:
    candidate = await subjects_admin_repo.get_unmapped_candidate(db, candidate_id)
    if candidate is None:
        raise UnmappedSubjectNotFoundError("Кандидат не найден")
    updated = await subjects_admin_repo.ignore_unmapped_candidate(db, candidate)
    return IgnoreUnmappedSubjectOut(
        ok=True,
        candidate_id=int(updated.id),
        status=str(updated.status),
    )


__all__ = [
    "TargetSubjectNotFoundError",
    "UnmappedSubjectNotFoundError",
    "ignore_unmapped",
    "list_unmapped",
    "map_unmapped",
]
