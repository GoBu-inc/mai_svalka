"""Карантинная модерация UGC: очередь, одобрение, отклонение с чистым откатом."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_admin
from ..models import Material
from ..repositories import moderation_repo
from ..schemas import NonNegInt32, PositiveInt32
from ..schemas_api import (
    ModerationApproveOut,
    ModerationCountOut,
    ModerationFileOut,
    ModerationQueueItemOut,
    ModerationRejectOut,
)
from ..services import variant_folder_service
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.material_delivery import drain_outbox_after_tx
from ..services.text_safety import has_unsafe_chars

router = APIRouter(prefix="/moderation", tags=["moderation"])

STATUSES = moderation_repo.STATUSES


def _item(material: Material) -> dict:
    files = list(material.files or [])
    return {
        "id": material.id,
        "title": material.title,
        "description": material.description or "",
        "discipline": material.discipline or "",
        "institute": material.institute or "",
        "teacher": material.teacher or "",
        "type": material.type or "other",
        "course": material.course,
        "tags": list(material.tags or []),
        "uploader_kind": material.uploader_kind or "",
        "moderation_status": material.moderation_status,
        "moderation_note": material.moderation_note,
        "created_at": material.created_at,
        "size": sum(int(file.size or 0) for file in files),
        "files": [
            {"id": file.id, "filename": file.filename, "size": int(file.size or 0)}
            for file in files
        ],
        "url": f"/m/{material.id}",
    }


@router.get(
    "/queue",
    response_model=list[ModerationQueueItemOut],
    dependencies=[Depends(require_admin)],
    summary="Очередь модерации UGC",
)
async def moderation_queue(
    status: str = Query(default="pending", max_length=32, description="pending|approved|rejected"),
    limit: int = Query(default=20, ge=1, le=50),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    if status not in STATUSES:
        raise HTTPException(400, f"Unknown moderation status: {status}")
    rows = await moderation_repo.list_queue(db, status=status, limit=limit, offset=offset)
    return [_item(material) for material in rows]


@router.get(
    "/count",
    response_model=ModerationCountOut,
    dependencies=[Depends(require_admin)],
    summary="Счётчики модерации",
)
async def moderation_count(db: AsyncSession = Depends(get_db)):
    return await moderation_repo.count_by_status(db)


@router.post(
    "/{mid}/approve",
    response_model=ModerationApproveOut,
    dependencies=[Depends(require_admin)],
    summary="Одобрить материал",
)
async def approve_material(
    mid: PositiveInt32,
    note: str = Form(default="", max_length=2000),
    db: AsyncSession = Depends(get_db),
):
    if has_unsafe_chars(note):
        raise HTTPException(422, "Invalid characters in note")
    ok = await moderation_repo.approve_material_tx(db, material_id=mid, note=note)
    if not ok:
        raise HTTPException(404, "Material not found")
    target_id = await variant_folder_service.process_variant_folder_after_index_async(mid)
    await bump_ai_cache_epoch()
    return {"status": "approved", "material_id": target_id, "url": f"/m/{target_id}"}


@router.post(
    "/{mid}/reject",
    response_model=ModerationRejectOut,
    dependencies=[Depends(require_admin)],
    summary="Отклонить и удалить файл",
)
async def reject_material(
    mid: PositiveInt32,
    reason: str = Form(default="", max_length=2000),
    db: AsyncSession = Depends(get_db),
):
    if has_unsafe_chars(reason):
        raise HTTPException(422, "Invalid characters in reason")
    ok, primary_cnt, aux_cnt, total_keys, final_reason = (
        await moderation_repo.reject_material_tx(db, material_id=mid, reason=reason)
    )
    if not ok:
        raise HTTPException(404, "Material not found")
    await bump_ai_cache_epoch()
    if total_keys:
        await drain_outbox_after_tx(limit=max(20, total_keys))
    return {
        "status": "rejected",
        "material_id": mid,
        "removed_objects": primary_cnt,
        "removed_aux_objects": aux_cnt,
        "reason": final_reason,
    }


__all__ = ["router"]
