"""ORM-модель кандидатов нераспознанных дисциплин для закрытого реестра МАИ (M3)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class UnmappedSubjectCandidate(Base):
    """Очередь названий дисциплин, не сопоставленных с закрытым реестром `subjects`."""

    __tablename__ = "unmapped_subject_candidates"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'mapped', 'ignored')",
            name="ck_unmapped_subject_status",
        ),
        Index("ix_unmapped_sample_material_id", "sample_material_id"),
        Index("ix_unmapped_suggested_subject_id", "suggested_subject_id"),
        Index("ix_unmapped_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_name: Mapped[str] = mapped_column(String(200), nullable=False)
    norm_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    sample_material_id: Mapped[int | None] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL"), nullable=True
    )
    occurrences: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    suggested_subject_id: Mapped[int | None] = mapped_column(
        ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = ["UnmappedSubjectCandidate"]
