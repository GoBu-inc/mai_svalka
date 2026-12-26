"""Админские эндпоинты реестра `takedown_hashes` и снятия материалов (Трек B.4)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_admin
from ..schemas import NonNegInt32, PositiveInt32
from ..schemas_api import (
    MaterialTakedownIn,
    MaterialTakedownOut,
    TakedownHashCreateIn,
    TakedownHashCreateOut,
    TakedownHashDeleteOut,
    TakedownHashListOut,
    TakedownHashOut,
)
from ..services import takedown_service

router = APIRouter(
    prefix="/admin",
    tags=["admin-takedowns"],
    dependencies=[Depends(require_admin)],
)


def _strip_nul(value: str | None) -> str | None:
    if value is None:
        return None
    return value.replace("\x00", "")


@router.get(
    "/takedown-hashes",
    response_model=TakedownHashListOut,
    summary="Список записей реестра takedown_hashes",
)
async def list_takedown_hashes(
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    data = await takedown_service.list_takedown_hashes_async(
        db, q=_strip_nul(q), limit=limit, offset=offset
    )
    return TakedownHashListOut(
        items=[TakedownHashOut.model_validate(item) for item in data["items"]],
        total=int(data["total"]),
    )


@router.post(
    "/takedown-hashes",
    response_model=TakedownHashCreateOut,
    status_code=status.HTTP_201_CREATED,
    summary="Добавить sha256/dhash вручную или извлечь хеши из материала без его удаления",
)
async def create_takedown_hash(
    payload: TakedownHashCreateIn,
    db: AsyncSession = Depends(get_db),
):
    reason = _strip_nul(payload.reason) or ""
    added_by = _strip_nul(payload.added_by) or "admin"
    orig_fn = _strip_nul(payload.original_filename)
    sha256 = _strip_nul(payload.sha256)
    dhash = _strip_nul(payload.dhash)

    has_manual_hash = bool((sha256 or "").strip() or (dhash or "").strip())
    if not has_manual_hash and payload.material_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Нужно указать sha256/dhash или material_id",
        )

    saved_items: list[dict] = []
    try:
        if has_manual_hash:
            rec, _created = await takedown_service.register_takedown_hash(
                db,
                sha256=sha256,
                dhash=dhash,
                reason=reason,
                source_report_id=payload.source_report_id,
                source_material_id=payload.material_id,
                original_filename=orig_fn,
                added_by=added_by,
                commit=(payload.material_id is None),
            )
            saved_items.append(rec)
        if payload.material_id is not None:
            mat_items = await takedown_service.register_hashes_from_material(
                db,
                material_id=payload.material_id,
                reason=reason,
                source_report_id=payload.source_report_id,
                added_by=added_by,
                commit=True,
            )
            saved_items.extend(mat_items)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    unique_by_id: dict[int, TakedownHashOut] = {}
    for row in saved_items:
        model = TakedownHashOut.model_validate(row)
        unique_by_id[model.id] = model
    models_out = list(unique_by_id.values())
    first = models_out[0] if models_out else None
    return TakedownHashCreateOut(
        id=first.id if first is not None else None,
        item=first,
        items=models_out,
        added=len(models_out),
    )


@router.delete(
    "/takedown-hashes/{takedown_id}",
    response_model=TakedownHashDeleteOut,
    summary="Удалить запись из реестра takedown_hashes",
)
async def delete_takedown_hash(
    takedown_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    deleted = await takedown_service.delete_takedown_hash_async(db, takedown_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Запись takedown_hashes не найдена",
        )
    return TakedownHashDeleteOut(deleted=True, id=takedown_id)


@router.post(
    "/materials/{material_id}/takedown",
    response_model=MaterialTakedownOut,
    summary="Снять материал по требованию: записать хеши, скрыть из выдачи и очистить MinIO через Outbox",
)
async def takedown_material(
    payload: MaterialTakedownIn,
    material_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    try:
        summary = await takedown_service.takedown_material_and_register_hashes(
            db,
            material_id=material_id,
            reason=_strip_nul(payload.reason) or "",
            source_report_id=payload.source_report_id,
            added_by=_strip_nul(payload.added_by) or "admin",
            commit=True,
            drain_outbox=True,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return MaterialTakedownOut(
        material_id=int(summary["material_id"]),
        moderation_status=str(summary["moderation_status"]),
        added_hashes=int(summary["added_hashes"]),
        enqueued_deletes=int(summary["enqueued_deletes"]),
        reason=str(summary["reason"]),
        hashes=[TakedownHashOut.model_validate(item) for item in summary["hashes"]],
    )


__all__ = ["router"]
