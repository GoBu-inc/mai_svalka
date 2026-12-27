"""Единый доменный сервис расчёта `centroid_embedding` и `material_applicability` (Трек A.2).

Публичный фасад (sync + async) над `applicability_core` (чистые правила и математика)
и `repositories/applicability_repo` (SQL-операции под `pg_advisory_xact_lock`).
"""
from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncSession

from ..repositories import applicability_repo as repo
from .applicability_core import (
    BARRIER_SCOPE_KINDS,
    CROSS_INSTITUTE_ALLOWED_SCOPE_KINDS,
    DEFAULT_UPDATER,
    EMBEDDING_DIM,
    FALLBACK_SUBJECT_ID,
    GENERAL_MAI_SCORE,
    MANUAL_ADMIN_SOURCE,
    TAU_INSTITUTE,
    TAU_PROGRAM,
    ApplicabilityKey,
    ApplicabilityRefreshResult,
    ApplicabilityRow,
    MaterialApplicabilityInput,
    MaterialApplicabilityUpdater,
    MissingApplicabilitySummary,
    ProgramSubjectEmbedding,
    SubjectApplicabilityContext,
    TeacherGroupBinding,
    Vector,
    build_context,
    build_input_from_row,
    build_refresh_result,
    compute_centroid_vector,
    cosine_similarity,
    diff_applicability_rows,
    format_pg_vector,
    l2_normalize,
    parse_pg_vector,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Sync API (worker, CLI, backfill)
# ---------------------------------------------------------------------------

def acquire_material_lock_sync(conn: Connection, material_id: int) -> None:
    """Берёт `pg_advisory_xact_lock(:mid)` ДО любого `UPDATE materials` (защита от AB-BA deadlock)."""
    repo.acquire_lock_sync(conn, material_id)


def clear_material_applicability_sync(
    conn: Connection, material_id: int, *, clear_centroid: bool = False
) -> int:
    """Атомарно удаляет строки `material_applicability` материала (под advisory lock)."""
    repo.acquire_lock_sync(conn, material_id)
    deleted = repo.delete_all_applicability_sync(conn, material_id)
    if clear_centroid:
        repo.clear_centroid_sync(conn, material_id)
    return deleted


def compute_material_applicability_readonly_sync(
    conn: Connection,
    material_id: int,
    *,
    recompute_centroid: bool = True,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> tuple[MaterialApplicabilityInput | None, list[ApplicabilityRow]]:
    """Read-only расчёт центроида и строк применимости без записи в БД (parity и dry-run)."""
    mat_dict = repo.fetch_material_sync(conn, material_id)
    if mat_dict is None:
        return None, []
    if recompute_centroid:
        cent_vec = compute_centroid_vector(repo.fetch_chunk_embeddings_sync(conn, material_id))
        effective_cent = (
            l2_normalize(parse_pg_vector(repo.cast_halfvec_sync(conn, format_pg_vector(cent_vec))))
            if cent_vec is not None
            else None
        )
    else:
        effective_cent = l2_normalize(parse_pg_vector(mat_dict.get("cent_txt")))

    item = build_input_from_row(mat_dict, effective_centroid=effective_cent)
    if item.moderation_status != "approved":
        return item, []
    t_rows, sps_rows, gst_rows = repo.fetch_subject_context_raw_sync(
        conn,
        subject_id=item.subject_id,
        scope_kind=item.scope_kind,
        origin_teacher_id=item.origin_teacher_id,
        allow_cross=updater.is_cross_institute_allowed(item.subject_id, item.scope_kind),
    )
    return item, updater.compute_rows(item, build_context(t_rows, sps_rows, gst_rows))


def refresh_material_applicability_sync(
    conn: Connection,
    material_id: int,
    *,
    recompute_centroid: bool | None = True,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> ApplicabilityRefreshResult:
    """Идемпотентный инкрементальный пересчёт центроида, `material_applicability` и `subject_teachers`.

    `recompute_centroid`: `True` — всегда пересчитать из `document_chunks`; `False` — не трогать;
    `None` — пересчитать только если `centroid_embedding IS NULL`.
    """
    mid = int(material_id)
    repo.acquire_lock_sync(conn, mid)
    mat_dict = repo.fetch_material_sync(conn, mid)
    if mat_dict is None:
        return build_refresh_result(mid, "missing")

    old_cent_txt = mat_dict.get("cent_txt")
    centroid_updated = False
    effective_cent_txt: str | None = old_cent_txt
    should_recompute = bool(recompute_centroid) or (
        recompute_centroid is None and old_cent_txt is None
    )
    if should_recompute:
        cent_vec = compute_centroid_vector(repo.fetch_chunk_embeddings_sync(conn, mid))
        if cent_vec is None:
            centroid_updated = repo.clear_centroid_sync(conn, mid) if old_cent_txt is not None else False
            effective_cent_txt = None
        else:
            upd_txt = repo.update_centroid_sync(conn, mid, format_pg_vector(cent_vec))
            if upd_txt is not None:
                centroid_updated = True
                effective_cent_txt = upd_txt

    effective_cent = l2_normalize(parse_pg_vector(effective_cent_txt)) if effective_cent_txt else None
    item = build_input_from_row(mat_dict, effective_centroid=effective_cent)
    if item.moderation_status != "approved":
        deleted = repo.delete_all_applicability_sync(conn, mid)
        return build_refresh_result(
            mid, item.moderation_status,
            centroid_updated=centroid_updated, has_centroid=(effective_cent is not None),
            rows_deleted=deleted,
        )

    allow_cross = updater.is_cross_institute_allowed(item.subject_id, item.scope_kind)
    t_rows, sps_rows, gst_rows = repo.fetch_subject_context_raw_sync(
        conn,
        subject_id=item.subject_id,
        scope_kind=item.scope_kind,
        origin_teacher_id=item.origin_teacher_id,
        allow_cross=allow_cross,
    )
    desired_rows = updater.compute_rows(item, build_context(t_rows, sps_rows, gst_rows))
    ids_to_delete, to_upsert = diff_applicability_rows(
        mid, repo.fetch_existing_auto_rows_sync(conn, mid), desired_rows, allow_cross=allow_cross
    )
    written, deleted = repo.apply_applicability_diff_sync(conn, ids_to_delete, to_upsert)
    eff_teacher = item.origin_teacher_id if item.origin_teacher_id is not None else item.teacher_id
    st_synced = (
        repo.upsert_subject_teacher_sync(conn, item.subject_id, eff_teacher)
        if item.subject_id is not None and eff_teacher is not None
        else False
    )
    return build_refresh_result(
        mid, item.moderation_status,
        centroid_updated=centroid_updated, has_centroid=(effective_cent is not None),
        rows_written=written, rows_deleted=deleted, desired_rows=desired_rows,
        subject_teacher_synced=st_synced,
    )


def _plan_material_refresh_sync(
    conn: Connection,
    material_id: int,
    *,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> tuple[bool, int, int, Counter[str]]:
    """Точный read-only расчёт diff `(centroid_changed, rows_written, rows_deleted, kinds)` для dry-run."""
    mid = int(material_id)
    mat_dict = repo.fetch_material_sync(conn, mid)
    if mat_dict is None:
        return False, 0, 0, Counter()
    old_cent_txt = mat_dict.get("cent_txt")
    cent_vec = compute_centroid_vector(repo.fetch_chunk_embeddings_sync(conn, mid))
    new_cent_txt = (
        repo.cast_halfvec_sync(conn, format_pg_vector(cent_vec)) if cent_vec is not None else None
    )
    centroid_changed = old_cent_txt != new_cent_txt
    effective_cent = l2_normalize(parse_pg_vector(new_cent_txt)) if new_cent_txt else None
    item = build_input_from_row(mat_dict, effective_centroid=effective_cent)
    if item.moderation_status != "approved":
        return centroid_changed, 0, repo.count_applicability_sync(conn, mid), Counter()
    allow_cross = updater.is_cross_institute_allowed(item.subject_id, item.scope_kind)
    t_rows, sps_rows, gst_rows = repo.fetch_subject_context_raw_sync(
        conn,
        subject_id=item.subject_id,
        scope_kind=item.scope_kind,
        origin_teacher_id=item.origin_teacher_id,
        allow_cross=allow_cross,
    )
    desired_rows = updater.compute_rows(item, build_context(t_rows, sps_rows, gst_rows))
    ids_to_delete, to_upsert = diff_applicability_rows(
        mid, repo.fetch_existing_auto_rows_sync(conn, mid), desired_rows, allow_cross=allow_cross
    )
    return centroid_changed, len(to_upsert), len(ids_to_delete), Counter(r.match_kind for r in desired_rows)


def refresh_missing_applicability_sync(
    engine: Engine,
    *,
    apply: bool = False,
    limit: int = 0,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> MissingApplicabilitySummary:
    """Страховочный инкрементальный добор отставших `approved` + очистка stale non-approved."""
    effective_limit = int(limit) if limit and int(limit) > 0 else 100_000
    with engine.connect() as conn:
        missing_ids, stale_ids = repo.find_missing_and_stale_sync(conn, effective_limit)

    kinds_acc: Counter[str] = Counter()
    centroids_updated = rows_written = rows_deleted = refreshed = cleared = 0
    if not apply:
        with engine.connect() as conn:
            for mid in missing_ids:
                cent_chg, wr, dl, kinds = _plan_material_refresh_sync(conn, mid, updater=updater)
                centroids_updated += int(cent_chg)
                rows_written += wr
                rows_deleted += dl
                kinds_acc.update(kinds)
            for mid in stale_ids:
                rows_deleted += repo.count_applicability_sync(conn, mid)
        return MissingApplicabilitySummary(
            True, len(missing_ids), len(stale_ids), 0, 0,
            centroids_updated, rows_written, rows_deleted, dict(kinds_acc),
        )

    for mid in missing_ids:
        with engine.begin() as conn:
            res = refresh_material_applicability_sync(conn, mid, recompute_centroid=True, updater=updater)
        refreshed += 1
        centroids_updated += int(res.centroid_updated)
        rows_written += res.rows_written
        rows_deleted += res.rows_deleted
        kinds_acc.update(res.kinds_counts)
    for mid in stale_ids:
        with engine.begin() as conn:
            rows_deleted += clear_material_applicability_sync(conn, mid, clear_centroid=False)
        cleared += 1
    return MissingApplicabilitySummary(
        False, len(missing_ids), len(stale_ids), refreshed, cleared,
        centroids_updated, rows_written, rows_deleted, dict(kinds_acc),
    )


# ---------------------------------------------------------------------------
# Async API (FastAPI / repositories / reports_service)
# ---------------------------------------------------------------------------

async def acquire_material_lock_async(db: AsyncSession, material_id: int) -> None:
    """Берёт `pg_advisory_xact_lock(:mid)` ДО любого `UPDATE materials`/`flush()` (защита от deadlock)."""
    await repo.acquire_lock_async(db, material_id)


async def clear_material_applicability_async(
    db: AsyncSession, material_id: int, *, clear_centroid: bool = False
) -> int:
    """Async-удаление `material_applicability` внутри текущей транзакции (под advisory lock)."""
    await repo.acquire_lock_async(db, material_id)
    deleted = await repo.delete_all_applicability_async(db, material_id)
    if clear_centroid:
        await repo.clear_centroid_async(db, material_id)
    return deleted


async def refresh_material_applicability_async(
    db: AsyncSession,
    material_id: int,
    *,
    recompute_centroid: bool | None = True,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> ApplicabilityRefreshResult:
    """Async-версия инкрементального пересчёта внутри текущей транзакции `AsyncSession`."""
    mid = int(material_id)
    await repo.acquire_lock_async(db, mid)
    mat_dict = await repo.fetch_material_async(db, mid)
    if mat_dict is None:
        return build_refresh_result(mid, "missing")

    old_cent_txt = mat_dict.get("cent_txt")
    centroid_updated = False
    effective_cent_txt: str | None = old_cent_txt
    should_recompute = bool(recompute_centroid) or (
        recompute_centroid is None and old_cent_txt is None
    )
    if should_recompute:
        cent_vec = compute_centroid_vector(await repo.fetch_chunk_embeddings_async(db, mid))
        if cent_vec is None:
            centroid_updated = await repo.clear_centroid_async(db, mid) if old_cent_txt is not None else False
            effective_cent_txt = None
        else:
            upd_txt = await repo.update_centroid_async(db, mid, format_pg_vector(cent_vec))
            if upd_txt is not None:
                centroid_updated = True
                effective_cent_txt = upd_txt

    effective_cent = l2_normalize(parse_pg_vector(effective_cent_txt)) if effective_cent_txt else None
    item = build_input_from_row(mat_dict, effective_centroid=effective_cent)
    if item.moderation_status != "approved":
        deleted = await repo.delete_all_applicability_async(db, mid)
        return build_refresh_result(
            mid, item.moderation_status,
            centroid_updated=centroid_updated, has_centroid=(effective_cent is not None),
            rows_deleted=deleted,
        )

    allow_cross = updater.is_cross_institute_allowed(item.subject_id, item.scope_kind)
    t_rows, sps_rows, gst_rows = await repo.fetch_subject_context_raw_async(
        db,
        subject_id=item.subject_id,
        scope_kind=item.scope_kind,
        origin_teacher_id=item.origin_teacher_id,
        allow_cross=allow_cross,
    )
    desired_rows = updater.compute_rows(item, build_context(t_rows, sps_rows, gst_rows))
    ids_to_delete, to_upsert = diff_applicability_rows(
        mid, await repo.fetch_existing_auto_rows_async(db, mid), desired_rows, allow_cross=allow_cross
    )
    written, deleted = await repo.apply_applicability_diff_async(db, ids_to_delete, to_upsert)
    eff_teacher = item.origin_teacher_id if item.origin_teacher_id is not None else item.teacher_id
    st_synced = (
        await repo.upsert_subject_teacher_async(db, item.subject_id, eff_teacher)
        if item.subject_id is not None and eff_teacher is not None
        else False
    )
    return build_refresh_result(
        mid, item.moderation_status,
        centroid_updated=centroid_updated, has_centroid=(effective_cent is not None),
        rows_written=written, rows_deleted=deleted, desired_rows=desired_rows,
        subject_teacher_synced=st_synced,
    )


async def _plan_material_refresh_async(
    db: AsyncSession,
    material_id: int,
    *,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> tuple[bool, int, int, Counter[str]]:
    """Точный async read-only расчёт diff для `dry_run=True`."""
    mid = int(material_id)
    mat_dict = await repo.fetch_material_async(db, mid)
    if mat_dict is None:
        return False, 0, 0, Counter()
    old_cent_txt = mat_dict.get("cent_txt")
    cent_vec = compute_centroid_vector(await repo.fetch_chunk_embeddings_async(db, mid))
    new_cent_txt = (
        await repo.cast_halfvec_async(db, format_pg_vector(cent_vec)) if cent_vec is not None else None
    )
    centroid_changed = old_cent_txt != new_cent_txt
    effective_cent = l2_normalize(parse_pg_vector(new_cent_txt)) if new_cent_txt else None
    item = build_input_from_row(mat_dict, effective_centroid=effective_cent)
    if item.moderation_status != "approved":
        return centroid_changed, 0, await repo.count_applicability_async(db, mid), Counter()
    allow_cross = updater.is_cross_institute_allowed(item.subject_id, item.scope_kind)
    t_rows, sps_rows, gst_rows = await repo.fetch_subject_context_raw_async(
        db,
        subject_id=item.subject_id,
        scope_kind=item.scope_kind,
        origin_teacher_id=item.origin_teacher_id,
        allow_cross=allow_cross,
    )
    desired_rows = updater.compute_rows(item, build_context(t_rows, sps_rows, gst_rows))
    ids_to_delete, to_upsert = diff_applicability_rows(
        mid, await repo.fetch_existing_auto_rows_async(db, mid), desired_rows, allow_cross=allow_cross
    )
    return centroid_changed, len(to_upsert), len(ids_to_delete), Counter(r.match_kind for r in desired_rows)


async def refresh_missing_applicability_async(
    db: AsyncSession,
    *,
    apply: bool = False,
    limit: int = 200,
    material_ids: Sequence[int] | None = None,
    updater: MaterialApplicabilityUpdater = DEFAULT_UPDATER,
) -> MissingApplicabilitySummary:
    """Async-добор отставших материалов и очистка stale non-approved (для internal API / autoheal)."""
    effective_limit = max(1, min(int(limit or 200), 5000))
    if material_ids is not None:
        missing_ids = sorted({int(mid) for mid in material_ids if int(mid) > 0})[:effective_limit]
        stale_ids: list[int] = []
    else:
        missing_ids, stale_ids = await repo.find_missing_and_stale_async(db, effective_limit)
    kinds_acc: Counter[str] = Counter()
    centroids_updated = rows_written = rows_deleted = refreshed = cleared = 0
    if not apply:
        for mid in missing_ids:
            cent_chg, wr, dl, kinds = await _plan_material_refresh_async(db, mid, updater=updater)
            centroids_updated += int(cent_chg)
            rows_written += wr
            rows_deleted += dl
            kinds_acc.update(kinds)
        for mid in stale_ids:
            rows_deleted += await repo.count_applicability_async(db, mid)
        return MissingApplicabilitySummary(
            True, len(missing_ids), len(stale_ids), 0, 0,
            centroids_updated, rows_written, rows_deleted, dict(kinds_acc),
        )

    for mid in missing_ids:
        res = await refresh_material_applicability_async(db, mid, recompute_centroid=True, updater=updater)
        await db.commit()
        refreshed += 1
        centroids_updated += int(res.centroid_updated)
        rows_written += res.rows_written
        rows_deleted += res.rows_deleted
        kinds_acc.update(res.kinds_counts)
    for mid in stale_ids:
        rows_deleted += await clear_material_applicability_async(db, mid, clear_centroid=False)
        await db.commit()
        cleared += 1
    return MissingApplicabilitySummary(
        False, len(missing_ids), len(stale_ids), refreshed, cleared,
        centroids_updated, rows_written, rows_deleted, dict(kinds_acc),
    )


__all__ = [
    "ApplicabilityKey", "ApplicabilityRefreshResult", "ApplicabilityRow",
    "BARRIER_SCOPE_KINDS", "CROSS_INSTITUTE_ALLOWED_SCOPE_KINDS", "DEFAULT_UPDATER",
    "EMBEDDING_DIM", "FALLBACK_SUBJECT_ID", "GENERAL_MAI_SCORE", "MANUAL_ADMIN_SOURCE",
    "MaterialApplicabilityInput", "MaterialApplicabilityUpdater", "MissingApplicabilitySummary",
    "ProgramSubjectEmbedding", "SubjectApplicabilityContext", "TAU_INSTITUTE", "TAU_PROGRAM",
    "TeacherGroupBinding", "Vector", "acquire_material_lock_async", "acquire_material_lock_sync",
    "clear_material_applicability_async", "clear_material_applicability_sync",
    "compute_centroid_vector", "compute_material_applicability_readonly_sync",
    "cosine_similarity", "format_pg_vector", "l2_normalize", "parse_pg_vector",
    "refresh_material_applicability_async", "refresh_material_applicability_sync",
    "refresh_missing_applicability_async", "refresh_missing_applicability_sync",
]
