"""Репозиторий карантинной модерации UGC (`/moderation/*`)."""
from __future__ import annotations

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Material, MaterialFile
from ..services.applicability_service import (
    acquire_material_lock_async,
    clear_material_applicability_async,
    refresh_material_applicability_async,
)
from ..services.outbox import collect_file_minio_keys, stage_delete_minio_object

STATUSES = ("pending", "approved", "rejected")


async def list_queue(
    db: AsyncSession, *, status: str, limit: int, offset: int = 0
) -> list[Material]:
    rows = (
        await db.execute(
            select(Material)
            .where(Material.moderation_status == status)
            .options(selectinload(Material.files))
            .order_by(Material.created_at.asc(), Material.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return list(rows)


async def count_by_status(db: AsyncSession) -> dict[str, int]:
    rows = (
        await db.execute(
            text(
                "SELECT moderation_status, count(*) AS cnt FROM materials "
                "GROUP BY moderation_status"
            )
        )
    ).all()
    result = {status: 0 for status in STATUSES}
    for status_name, count in rows:
        if status_name in result:
            result[str(status_name)] = int(count)
    return result


async def approve_material_tx(
    db: AsyncSession, *, material_id: int, note: str
) -> bool:
    await acquire_material_lock_async(db, material_id)
    material = await db.get(Material, material_id)
    if material is None:
        await db.rollback()
        return False
    material.moderation_status = "approved"
    material.moderation_note = (note or "Одобрено модератором")[:500]
    material.moderated_at = func.now()
    await db.flush()
    await refresh_material_applicability_async(db, material_id)
    await db.commit()
    return True


async def reject_material_tx(
    db: AsyncSession, *, material_id: int, reason: str
) -> tuple[bool, int, int, int, str]:
    """Отклоняет материал и ставит удаление всех объектов MinIO в `outbox_events`."""
    await acquire_material_lock_async(db, material_id)
    material = await db.get(Material, material_id)
    if material is None:
        await db.rollback()
        return False, 0, 0, 0, ""

    files = (
        await db.execute(select(MaterialFile).where(MaterialFile.material_id == material_id))
    ).scalars().all()
    primary_keys, aux_keys = collect_file_minio_keys(files)
    all_keys = primary_keys + aux_keys

    # W1-04 (B-2.1/B-2.2) + W2-02a: удаление всех объектов MinIO (основной, raw, legacy, preview)
    # фиксируется в `outbox_events` в той же транзакции, что и `rejected`.
    final_reason = (reason or "Отклонено модератором")[:500]
    has_file_phashes = False
    try:
        from ..services.ugc_dedup import has_file_phashes_table_async

        has_file_phashes = await has_file_phashes_table_async()
    except Exception:  # noqa: BLE001
        has_file_phashes = False
    if has_file_phashes:
        await db.execute(
            text("DELETE FROM material_file_phashes WHERE material_id = :mid"),
            {"mid": material_id},
        )
    await db.execute(delete(MaterialFile).where(MaterialFile.material_id == material_id))
    await db.execute(
        text("DELETE FROM document_chunks WHERE material_id = :mid"),
        {"mid": material_id},
    )
    await db.execute(
        text("DELETE FROM material_phashes WHERE material_id = :mid"),
        {"mid": material_id},
    )
    for key in all_keys:
        await stage_delete_minio_object(
            db,
            storage_key=key,
            material_id=material_id,
            reason="moderation_reject",
        )
    await db.execute(
        update(Material)
        .where(Material.id == material_id)
        .values(
            moderation_status="rejected",
            moderation_note=final_reason,
            moderated_at=func.now(),
            chunk_count=0,
            files_count=0,
            is_folder=False,
            centroid_embedding=None,
            indexing_notice_code=None,
        )
    )
    await clear_material_applicability_async(db, material_id)
    await db.commit()
    return True, len(primary_keys), len(aux_keys), len(all_keys), final_reason
