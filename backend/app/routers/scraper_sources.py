"""Роутер «Центра источников»: репозитории GitHub/GitLab и импорт Telegram-диалогов."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..deps import require_admin
from ..schemas import PositiveInt32
from ..schemas_api import OkOut
from ..schemas_sources import (
    AddRepoOut,
    RepoRunOut,
    TgDialogDisableIn,
    TgDialogDisableOut,
    TgDialogEnableIn,
    TgDialogEnableOut,
    TgDialogListOut,
    TrackedRepoListOut,
    TrackedRepoUpdateIn,
    TrackedRepositoryOut,
)
from ..services import source_center_service
from ..services.text_safety import NulSafeModel

router = APIRouter(prefix="/scraper", tags=["scraper-sources"])


class AddRepoIn(NulSafeModel):
    value: str = Field(..., min_length=1, max_length=1000)


@router.get(
    "/repositories",
    response_model=TrackedRepoListOut,
    dependencies=[Depends(require_admin)],
)
async def list_repositories(
    provider: Literal["all", "github", "gitlab"] = Query(default="all"),
    status: Literal["all", "active", "paused", "error", "pending"] = Query(default="all"),
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.list_repositories(
        db, provider=provider, status=status, q=q, limit=limit, offset=offset
    )


@router.post(
    "/repositories",
    response_model=AddRepoOut,
    dependencies=[Depends(require_admin)],
)
async def add_repository(
    data: AddRepoIn,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.add_repository(db, data.value)


@router.patch(
    "/repositories/{repo_id}",
    response_model=TrackedRepositoryOut,
    dependencies=[Depends(require_admin)],
)
async def update_repository(
    repo_id: PositiveInt32,
    data: TrackedRepoUpdateIn,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.update_repository(
        db,
        repo_id,
        is_active=data.is_active,
        reset_status=data.reset_status,
    )


@router.post(
    "/repositories/{repo_id}/run",
    response_model=RepoRunOut,
    dependencies=[Depends(require_admin)],
)
async def run_repository(
    repo_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.run_repository(db, repo_id)


@router.get(
    "/tg-dialogs",
    response_model=TgDialogListOut,
    dependencies=[Depends(require_admin)],
)
async def list_tg_dialogs(
    q: str = Query(default="", max_length=200),
    kind: Literal["all", "channel", "megagroup", "group", "forum"] = Query(default="all"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=100_000),
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.list_tg_dialogs(
        db, q=q, kind=kind, limit=limit, offset=offset
    )


@router.post(
    "/tg-dialogs/refresh",
    response_model=OkOut,
    dependencies=[Depends(require_admin)],
)
async def refresh_tg_dialogs():
    return await source_center_service.request_tg_dialogs_refresh()


@router.post(
    "/tg-dialogs/enable",
    response_model=TgDialogEnableOut,
    dependencies=[Depends(require_admin)],
)
async def enable_tg_dialogs(
    data: TgDialogEnableIn,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.enable_tg_dialogs(
        db,
        dialog_ids=list(data.dialog_ids),
        default_institute_id=data.default_institute_id,
        trigger_sync=data.trigger_sync,
    )


@router.post(
    "/tg-dialogs/disable",
    response_model=TgDialogDisableOut,
    dependencies=[Depends(require_admin)],
)
async def disable_tg_dialogs(
    data: TgDialogDisableIn,
    db: AsyncSession = Depends(get_db),
):
    return await source_center_service.disable_tg_dialogs(
        db, dialog_ids=list(data.dialog_ids)
    )
