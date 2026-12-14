"""Карантинная модерация UGC: очередь, одобрение, отклонение с чистым откатом.

Доступ — только по `X-Admin-Token` (`require_admin`, fail-closed). Бот
`/mod` и сайт-админка используют одни и те же ручки.

`reject` — «чистый откат»: объекты удаляются из MinIO **до** пометки записи
отклонённой, строки `material_files`, чанки RAG и перцептивный отпечаток
удаляются, сама запись `materials` остаётся со `moderation_status='rejected'`
и причиной (аудит + защита от повторной загрузки того же мусора).
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .. import storage
from ..db import get_db
from ..deps import require_admin
from ..models import Material, MaterialFile

router = APIRouter(prefix="/moderation", tags=["moderation"])

STATUSES = ("pending", "approved", "rejected")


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


@router.get("/queue", dependencies=[Depends(require_admin)], summary="Очередь модерации UGC")
async def moderation_queue(
    status: str = Query(default="pending", description="pending|approved|rejected"),
    limit: int = Query(default=20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    """Старые загрузки первыми: админ разгребает очередь в порядке поступления."""
    if status not in STATUSES:
        raise HTTPException(400, f"Unknown moderation status: {status}")
    rows = (
        await db.execute(
            select(Material)
            .where(Material.moderation_status == status)
            .options(selectinload(Material.files))
            .order_by(Material.created_at.asc(), Material.id.asc())
            .limit(limit)
        )
    ).scalars().all()
    return [_item(material) for material in rows]


@router.get("/count", dependencies=[Depends(require_admin)], summary="Счётчики модерации")
async def moderation_count(db: AsyncSession = Depends(get_db)):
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


@router.post("/{mid}/approve", dependencies=[Depends(require_admin)], summary="Одобрить материал")
async def approve_material(
    mid: int,
    note: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
):
    material = await db.get(Material, mid)
    if material is None:
        raise HTTPException(404, "Material not found")
    material.moderation_status = "approved"
    material.moderation_note = (note or "Одобрено модератором")[:500]
    material.moderated_at = func.now()
    await db.commit()
    return {"status": "approved", "material_id": mid, "url": f"/m/{mid}"}


@router.post("/{mid}/reject", dependencies=[Depends(require_admin)], summary="Отклонить и удалить файл")
async def reject_material(
    mid: int,
    reason: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Удаляет объекты MinIO, файлы, чанки и dHash; запись помечается `rejected`."""
    material = await db.get(Material, mid)
    if material is None:
        raise HTTPException(404, "Material not found")

    files = (
        await db.execute(select(MaterialFile).where(MaterialFile.material_id == mid))
    ).scalars().all()
    keys = [str(file.storage_key) for file in files if file.storage_key]

    # Сначала фиксируем решение в БД, потом трогаем MinIO: иначе сбой транзакции
    # оставлял материал `pending` без файлов (файлы уже удалены).
    await db.execute(delete(MaterialFile).where(MaterialFile.material_id == mid))
    await db.execute(text("DELETE FROM document_chunks WHERE material_id = :mid"), {"mid": mid})
    await db.execute(text("DELETE FROM material_phashes WHERE material_id = :mid"), {"mid": mid})
    await db.execute(
        update(Material)
        .where(Material.id == mid)
        .values(
            moderation_status="rejected",
            moderation_note=(reason or "Отклонено модератором")[:500],
            moderated_at=func.now(),
        )
    )
    await db.commit()

    removed = 0
    for key in keys:
        # MinIO-клиент синхронный — уводим в поток (event loop не блокируем).
        # `storage.remove` не бросает исключений: объект либо удалён, либо уже нет.
        await asyncio.to_thread(storage.remove, key)
        removed += 1
    return {
        "status": "rejected",
        "material_id": mid,
        "removed_objects": removed,
        "reason": (reason or "Отклонено модератором")[:500],
    }


__all__ = ["router"]
