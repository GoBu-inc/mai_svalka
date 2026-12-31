"""Админ-API закрытого реестра дисциплин МАИ (`/admin/subjects/*`, M3)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_admin
from ..schemas import NonNegInt32, PositiveInt32
from ..schemas_subjects import (
    IgnoreUnmappedSubjectOut,
    MapUnmappedSubjectIn,
    MapUnmappedSubjectOut,
    UnmappedSubjectListOut,
)
from ..services import subjects_admin_service

router = APIRouter(
    prefix="/admin/subjects",
    tags=["admin-subjects"],
    dependencies=[Depends(require_admin)],
)


@router.get(
    "/unmapped",
    response_model=UnmappedSubjectListOut,
    summary="Список нераспознанных названий дисциплин (`unmapped_subject_candidates`)",
)
async def list_unmapped_subjects(
    candidate_status: str = Query(
        default="pending",
        alias="status",
        max_length=20,
        description="pending|mapped|ignored|all",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await subjects_admin_service.list_unmapped(
            db, status=candidate_status, limit=limit, offset=offset
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/unmapped/{candidate_id}/map",
    response_model=MapUnmappedSubjectOut,
    summary="Привязать кандидата к каноническому предмету и обновить материалы",
)
async def map_unmapped_subject(
    candidate_id: PositiveInt32,
    payload: MapUnmappedSubjectIn,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await subjects_admin_service.map_unmapped(
            db,
            candidate_id,
            subject_id=payload.subject_id,
            add_alias=payload.add_alias,
            alias_type=payload.alias_type,
        )
    except (
        subjects_admin_service.UnmappedSubjectNotFoundError,
        subjects_admin_service.TargetSubjectNotFoundError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/unmapped/{candidate_id}/ignore",
    response_model=IgnoreUnmappedSubjectOut,
    summary="Пометить кандидата нераспознанной дисциплины как ignored",
)
async def ignore_unmapped_subject(
    candidate_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await subjects_admin_service.ignore_unmapped(db, candidate_id)
    except subjects_admin_service.UnmappedSubjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


__all__ = ["router"]
