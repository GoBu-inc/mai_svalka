"""W1-04 (B-2.1): таблица Transactional Outbox `outbox_events`.

Аддитивная линейная миграция от `e9a4b6c2f1d3`: хранит события публикации
задач индексации в Celery (`index_material`) и удаления объектов из MinIO
(`delete_minio_object`) с частичной уникальностью активных `dedup_key`,
экспоненциальным backoff и DLQ (`dead`).

Revision ID: f3a8c1d7e2b9
Revises: e9a4b6c2f1d3
Create Date: 2026-12-20 23:55:00
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f3a8c1d7e2b9"
down_revision: Union[str, None] = "e9a4b6c2f1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=120), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "event_type IN ('index_material', 'delete_minio_object')",
            name="ck_outbox_events_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'claimed', 'done', 'dead')",
            name="ck_outbox_events_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
    )
    op.create_index(
        "ix_outbox_events_active_due",
        "outbox_events",
        ["status", "available_at", "id"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'claimed')"),
    )
    op.create_index(
        "uq_outbox_events_active_dedup",
        "outbox_events",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('pending', 'claimed') AND dedup_key IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_outbox_events_active_dedup", table_name="outbox_events")
    op.drop_index("ix_outbox_events_active_due", table_name="outbox_events")
    op.drop_table("outbox_events")
