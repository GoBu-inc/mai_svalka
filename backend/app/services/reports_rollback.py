"""Безопасный откат, карантин и решение админа по жалобам (Фаза F.1)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material, MaterialFile, UserReport
from .applicability_service import (
    acquire_material_lock_async,
    clear_material_applicability_async,
    refresh_material_applicability_async,
)
from .outbox import collect_file_minio_keys, stage_delete_minio_object


def quarantine_log(material: Material, reason: str) -> dict[str, Any]:
    """Лог авто-карантина: сохраняет старые значения для отката."""
    return {
        "action": "quarantine",
        "material_id": material.id,
        "old_moderation_status": material.moderation_status or "approved",
        "old_moderation_note": material.moderation_note,
        "reason": reason,
    }


async def set_quarantined(
    db: AsyncSession,
    report: UserReport,
    material: Material,
    reason: str,
    trigger: str,
    extra: dict[str, Any] | None = None,
) -> None:
    """Мягкий карантин: `pending` (скрыт из каталога/поиска), файл в MinIO цел."""
    await acquire_material_lock_async(db, int(material.id))
    log = quarantine_log(material, reason)
    log["trigger"] = trigger
    if extra:
        log.update(extra)
    material.moderation_status = "pending"
    material.moderation_note = f"auto-quarantine: {reason}"[:500]
    material.moderated_at = datetime.now(timezone.utc)
    report.status = "auto_quarantined"
    report.resolution_note = reason[:500]
    report.auto_action_log = log
    await db.flush()
    await clear_material_applicability_async(db, int(material.id))
    await db.execute(
        update(UserReport)
        .where(
            UserReport.material_id == material.id,
            UserReport.id != report.id,
            UserReport.status == "open",
            UserReport.category.in_(("trash", "broken_file", "duplicate")),
        )
        .values(
            status="auto_quarantined",
            resolution_note="Материал отправлен в карантин по связанной жалобе",
        )
    )


async def delete_material_files(db: AsyncSession, material_id: int) -> int:
    """Удаляет `material_files`, чанки и dHash и ставит удаление объектов в `outbox_events`."""
    files = (
        await db.execute(select(MaterialFile).where(MaterialFile.material_id == material_id))
    ).scalars().all()
    primary_keys, aux_keys = collect_file_minio_keys(files)
    all_keys = primary_keys + aux_keys
    for key in all_keys:
        await stage_delete_minio_object(
            db,
            storage_key=key,
            material_id=material_id,
            reason="report_delete_material",
        )
    has_file_phashes = False
    try:
        from .ugc_dedup import has_file_phashes_table_async

        has_file_phashes = await has_file_phashes_table_async()
    except Exception:  # noqa: BLE001
        has_file_phashes = False
    if has_file_phashes:
        await db.execute(
            text("DELETE FROM material_file_phashes WHERE material_id = :m"),
            {"m": material_id},
        )
    await db.execute(delete(MaterialFile).where(MaterialFile.material_id == material_id))
    await db.execute(
        text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": material_id}
    )
    await db.execute(
        text("UPDATE materials SET chunk_count = 0, files_count = 0, is_folder = false WHERE id = :m"),
        {"m": material_id},
    )
    await db.execute(
        text("DELETE FROM material_phashes WHERE material_id = :m"), {"m": material_id}
    )
    return len(primary_keys)


class ReportsRollbackService:
    """ООП-сервис отката/карантина/удаления материалов по жалобам."""

    @staticmethod
    async def set_quarantined(
        db: AsyncSession,
        report: UserReport,
        material: Material,
        reason: str,
        trigger: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        await set_quarantined(db, report, material, reason, trigger, extra)

    @staticmethod
    async def delete_material_files(db: AsyncSession, material_id: int) -> int:
        return await delete_material_files(db, material_id)

    @staticmethod
    async def resolve_report(
        db: AsyncSession,
        report: UserReport,
        *,
        status: str,
        note: str = "",
        restore_material: bool = False,
        delete_material: bool = False,
        quarantine_material: bool = False,
    ) -> UserReport:
        if status not in ("resolved", "dismissed"):
            raise ValueError("status must be 'resolved' or 'dismissed'")

        resolution: dict[str, Any] = {
            "status": status,
            "note": note[:1000],
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if (restore_material or delete_material or quarantine_material) and report.material_id:
            await acquire_material_lock_async(db, int(report.material_id))
            material = await db.get(Material, report.material_id)
            if material is not None:
                log = dict(report.auto_action_log or {})
                if quarantine_material and (material.moderation_status or "approved") != "pending":
                    log.update(
                        {
                            "action": "quarantine",
                            "material_id": material.id,
                            "old_moderation_status": material.moderation_status or "approved",
                            "old_moderation_note": material.moderation_note,
                            "trigger": "admin",
                            "reason": (note or "Карантин по жалобе")[:200],
                        }
                    )
                    material.moderation_status = "pending"
                    material.moderation_note = (note or "Карантин по жалобе")[:500]
                    material.moderated_at = datetime.now(timezone.utc)
                    resolution["quarantined"] = True
                if restore_material:
                    original = str(log.get("old_moderation_status") or "approved")
                    if original not in ("pending", "approved", "rejected"):
                        original = "approved"
                    material.moderation_status = original
                    material.moderation_note = log.get("old_moderation_note")
                    material.moderated_at = None
                    resolution["restored_to"] = original
                if delete_material:
                    resolution["deleted_objects"] = await delete_material_files(
                        db, material.id
                    )
                    material.moderation_status = "rejected"
                    material.moderation_note = (note or "Удалено по жалобе")[:500]
                    material.moderated_at = datetime.now(timezone.utc)
                    material.chunk_count = 0
                    material.files_count = 0
                    material.is_folder = False
                    material.centroid_embedding = None
                    material.indexing_notice_code = None
                log["resolution"] = resolution
                report.auto_action_log = log
                await db.flush()
                if delete_material:
                    await clear_material_applicability_async(
                        db, int(material.id), clear_centroid=True
                    )
                elif (material.moderation_status or "approved") == "approved":
                    await refresh_material_applicability_async(
                        db, int(material.id), recompute_centroid=None
                    )
                else:
                    await clear_material_applicability_async(db, int(material.id))

        report.status = status
        report.resolution_note = (note or report.resolution_note or "")[:1000] or None
        await db.flush()
        return report


async def resolve_report(
    db: AsyncSession,
    report: UserReport,
    *,
    status: str,
    note: str = "",
    restore_material: bool = False,
    delete_material: bool = False,
    quarantine_material: bool = False,
) -> UserReport:
    return await ReportsRollbackService.resolve_report(
        db,
        report,
        status=status,
        note=note,
        restore_material=restore_material,
        delete_material=delete_material,
        quarantine_material=quarantine_material,
    )


__all__ = [
    "ReportsRollbackService",
    "delete_material_files",
    "quarantine_log",
    "resolve_report",
    "set_quarantined",
]
