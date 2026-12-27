"""Pydantic v2 схемы «Центра источников» (`tracked_repositories`, `tg_dialog_candidates`, discovery)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .schemas import PositiveInt32
from .services.text_safety import NulSafeModel


class DiscoveredSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_type: str
    identifier: str
    title: str | None = None
    url: str | None = None
    discovered_from: str | None = None
    preview_meta: dict = Field(default_factory=dict)
    score: int = 0
    status: str = "candidate"
    created_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None


class TrackedRepositoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    provider: Literal["github", "gitlab"]
    full_name: str
    html_url: str
    default_branch: str | None = None
    last_commit_sha: str | None = None
    last_status: str | None = None
    last_error: str | None = None
    files_total: int = 0
    files_ingested: int = 0
    pending_files_count: int = 0
    materials_published: int = 0
    institute_number: int | None = None
    is_seed: bool = False
    is_active: bool = True
    last_crawled_at: datetime | None = None


class TrackedRepoListOut(BaseModel):
    items: list[TrackedRepositoryOut] = Field(default_factory=list)
    total: int = 0
    counts: dict[str, int] = Field(default_factory=dict)


class TrackedRepoUpdateIn(NulSafeModel):
    is_active: bool | None = None
    reset_status: bool = False


class AddRepoOut(BaseModel):
    ok: bool = True
    provider: Literal["github", "gitlab"]
    full_name: str
    repository: TrackedRepositoryOut
    added: bool = False
    queued: bool = False
    message: str = ""


class RepoRunOut(BaseModel):
    queued: bool = True
    repo_id: int
    provider: str
    full_name: str


class DiscoveredPageOut(BaseModel):
    items: list[DiscoveredSourceOut] = Field(default_factory=list)
    total: int = 0
    counts_by_status: dict[str, int] = Field(default_factory=dict)


class TgDialogCandidateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tg_chat_id: int
    topic_id: int = 0
    title: str
    topic_title: str | None = None
    kind: Literal["channel", "megagroup", "group"]
    tg_username: str | None = None
    tg_link: str | None = None
    participants_count: int = 0
    is_forum: bool = False
    is_enabled: bool = False
    source_id: int | None = None
    synced_at: datetime | None = None


class TgDialogListOut(BaseModel):
    items: list[TgDialogCandidateOut] = Field(default_factory=list)
    total: int = 0
    last_synced_at: datetime | None = None
    refresh_queued: bool = False


class TgDialogEnableIn(NulSafeModel):
    dialog_ids: list[PositiveInt32] = Field(..., min_length=1, max_length=100)
    default_institute_id: PositiveInt32 | None = None
    trigger_sync: bool = True


class TgDialogEnableOut(BaseModel):
    ok: bool = True
    enabled: int = 0
    queued: int = 0
    source_ids: list[int] = Field(default_factory=list)


class TgDialogDisableIn(NulSafeModel):
    dialog_ids: list[PositiveInt32] = Field(..., min_length=1, max_length=100)


class TgDialogDisableOut(BaseModel):
    ok: bool = True
    disabled: int = 0


class TgDialogInternalItem(NulSafeModel):
    tg_chat_id: int = Field(..., ge=-9_223_372_036_854_775_808, le=9_223_372_036_854_775_807)
    topic_id: int = Field(default=0, ge=0, le=2_147_483_647)
    title: str = Field(..., min_length=1, max_length=300)
    topic_title: str | None = Field(default=None, max_length=300)
    kind: Literal["channel", "megagroup", "group"]
    tg_username: str | None = Field(default=None, max_length=100)
    participants_count: int = Field(default=0, ge=0, le=2_147_483_647)
    is_forum: bool = False


class TgDialogsInternalSyncIn(NulSafeModel):
    dialogs: list[TgDialogInternalItem] = Field(default_factory=list, max_length=2000)


class RepoSyncInternalItem(NulSafeModel):
    provider: Literal["github", "gitlab"]
    full_name: str = Field(..., min_length=3, max_length=255)
    html_url: str | None = Field(default=None, max_length=600)
    default_branch: str | None = Field(default=None, max_length=100)
    last_commit_sha: str | None = Field(default=None, max_length=64)
    etag: str | None = Field(default=None, max_length=300)
    last_status: str | None = Field(default=None, max_length=24)
    last_error: str | None = None
    files_total: int | None = Field(default=None, ge=0)
    files_ingested: int | None = Field(default=None, ge=0)
    pending_files_count: int | None = Field(default=None, ge=0)
    institute_number: int | None = Field(default=None, ge=1, le=14)


class RepoSyncInternalIn(NulSafeModel):
    repositories: list[RepoSyncInternalItem] = Field(default_factory=list, max_length=500)


__all__ = [
    "AddRepoOut",
    "DiscoveredPageOut",
    "DiscoveredSourceOut",
    "RepoRunOut",
    "RepoSyncInternalIn",
    "RepoSyncInternalItem",
    "TgDialogCandidateOut",
    "TgDialogDisableIn",
    "TgDialogDisableOut",
    "TgDialogEnableIn",
    "TgDialogEnableOut",
    "TgDialogInternalItem",
    "TgDialogListOut",
    "TgDialogsInternalSyncIn",
    "TrackedRepoListOut",
    "TrackedRepoUpdateIn",
    "TrackedRepositoryOut",
]
