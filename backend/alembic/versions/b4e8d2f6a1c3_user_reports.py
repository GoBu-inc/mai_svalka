"""Жалобы на материалы и баг-репорты (`user_reports`)

Revision ID: b4e8d2f6a1c3
Revises: f2b7c9d1a4e6
Create Date: 2026-12-14

Что добавляется:
* `user_reports` — тикеты двух видов (`material_report` | `bug_report`) с
  категорией, описанием, URL страницы, `client_meta` (JSONB), опциональным
  скриншотом в MinIO (`attachment_key`), анонимным `reporter_key` без ПДн,
  статусом (`open|auto_fixed|auto_quarantined|resolved|dismissed`),
  `resolution_note` и `auto_action_log` (JSONB — что именно изменила система,
  со старыми значениями для отката);
* индексы `(status, kind, created_at)` — очередь админа/бота и
  `(material_id, reporter_key)` — защита от повторных жалоб и порог карантина.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b4e8d2f6a1c3"
down_revision: Union[str, None] = "f2b7c9d1a4e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("material_id", sa.Integer(), nullable=True),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("page_url", sa.String(length=500), nullable=True),
        sa.Column("client_meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("attachment_key", sa.String(length=300), nullable=True),
        sa.Column("reporter_key", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("auto_action_log", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('material_report', 'bug_report')", name="ck_user_reports_kind"
        ),
        sa.CheckConstraint(
            "status IN ('open', 'auto_fixed', 'auto_quarantined', 'resolved', 'dismissed')",
            name="ck_user_reports_status",
        ),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_user_reports_status_kind_created",
        "user_reports",
        ["status", "kind", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_user_reports_material_reporter",
        "user_reports",
        ["material_id", "reporter_key"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_user_reports_material_reporter", table_name="user_reports")
    op.drop_index("ix_user_reports_status_kind_created", table_name="user_reports")
    op.drop_table("user_reports")
