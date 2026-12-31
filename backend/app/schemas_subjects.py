"""Pydantic v2 схемы админ-API закрытого реестра дисциплин МАИ (`/admin/subjects/*`, M3)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .schemas import PositiveInt32
from .services.text_safety import NulSafeModel


class UnmappedSubjectOut(BaseModel):
    id: int
    raw_name: str
    norm_key: str
    source_kind: str
    sample_material_id: int | None = None
    occurrences: int = 1
    suggested_subject_id: int | None = None
    suggested_subject_name: str | None = None
    status: str = "pending"
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UnmappedSubjectListOut(BaseModel):
    items: list[UnmappedSubjectOut] = Field(default_factory=list)
    total: int = 0


class MapUnmappedSubjectIn(NulSafeModel):
    subject_id: PositiveInt32
    add_alias: bool = True
    alias_type: Literal["slang", "abbr", "official_variant", "typo"] = "official_variant"


class MapUnmappedSubjectOut(BaseModel):
    ok: bool = True
    candidate_id: int
    subject_id: int
    alias_added: bool = False
    materials_updated: int = 0


class IgnoreUnmappedSubjectOut(BaseModel):
    ok: bool = True
    candidate_id: int
    status: str = "ignored"


__all__ = [
    "IgnoreUnmappedSubjectOut",
    "MapUnmappedSubjectIn",
    "MapUnmappedSubjectOut",
    "UnmappedSubjectListOut",
    "UnmappedSubjectOut",
]
