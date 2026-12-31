"""Операционные ORM-модели (`outbox_events`, `takedown_hashes`, `material_file_phashes`), вынесенные из `models.py` (<= 650 L)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class OutboxEvent(Base):
    """Transactional Outbox для надёжной доставки задач Celery и удалений MinIO (W1-04 / B-2.1)."""

    __tablename__ = "outbox_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    payload = mapped_column(JSONB, nullable=False)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('index_material', 'delete_minio_object')",
            name="ck_outbox_events_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'claimed', 'done', 'dead')",
            name="ck_outbox_events_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
        Index(
            "ix_outbox_events_active_due",
            "status",
            "available_at",
            "id",
            postgresql_where=text("status IN ('pending', 'claimed')"),
        ),
        Index(
            "uq_outbox_events_active_dedup",
            "dedup_key",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'claimed') AND dedup_key IS NOT NULL"
            ),
        ),
    )


class TakedownHash(Base):
    """Реестр хешей заблокированных материалов (правообладатели / DMCA / 152-ФЗ)."""

    __tablename__ = "takedown_hashes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dhash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source_report_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_reports.id", ondelete="SET NULL"), nullable=True
    )
    #: Без FK намеренно, чтобы запись переживала hard-delete материала.
    source_material_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    added_by: Mapped[str] = mapped_column(
        String(128), nullable=False, default="admin", server_default=text("'admin'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "sha256 IS NOT NULL OR dhash IS NOT NULL",
            name="ck_takedown_hashes_hash_present",
        ),
        CheckConstraint(
            "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_takedown_hashes_sha256_hex",
        ),
        CheckConstraint(
            "dhash IS NULL OR dhash ~ '^[0-9a-f]{16}$'",
            name="ck_takedown_hashes_dhash_hex",
        ),
        Index(
            "uq_takedown_hashes_sha256",
            "sha256",
            unique=True,
            postgresql_where=text("sha256 IS NOT NULL"),
        ),
        Index(
            "uq_takedown_hashes_dhash_only",
            "dhash",
            unique=True,
            postgresql_where=text("sha256 IS NULL AND dhash IS NOT NULL"),
        ),
        Index(
            "ix_takedown_hashes_dhash",
            "dhash",
            postgresql_where=text("dhash IS NOT NULL"),
        ),
        Index(
            "ix_takedown_hashes_source_report_id",
            "source_report_id",
            postgresql_where=text("source_report_id IS NOT NULL"),
        ),
        Index(
            "ix_takedown_hashes_created_at",
            text("created_at DESC"),
            text("id DESC"),
        ),
    )


class MaterialFilePhash(Base):
    """Перцептивный dHash отпечаток конкретного файла `material_files` (M4)."""

    __tablename__ = "material_file_phashes"

    file_id: Mapped[int] = mapped_column(
        ForeignKey("material_files.id", ondelete="CASCADE"), primary_key=True
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), nullable=False
    )
    phash: Mapped[str] = mapped_column(String(16), nullable=False)
    b0: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b1: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b2: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b3: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b4: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b5: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b6: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_material_file_phashes_material_id", "material_id"),
        Index("ix_material_file_phashes_b0", "b0"),
        Index("ix_material_file_phashes_b1", "b1"),
        Index("ix_material_file_phashes_b2", "b2"),
        Index("ix_material_file_phashes_b3", "b3"),
        Index("ix_material_file_phashes_b4", "b4"),
        Index("ix_material_file_phashes_b5", "b5"),
        Index("ix_material_file_phashes_b6", "b6"),
    )


__all__ = ["MaterialFilePhash", "OutboxEvent", "TakedownHash"]
