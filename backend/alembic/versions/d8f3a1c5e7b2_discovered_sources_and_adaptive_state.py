"""Пакет D: единая очередь находок `discovered_sources` + адаптивное состояние источников.

Revision ID: d8f3a1c5e7b2
Revises: e5c2a9f7d1b3

Что добавляется:
* таблица `discovered_sources` — полуавтомат находок источников
  (telegram/github/website/cloud_folder) с дедупом по `identifier`,
  превью (`preview_meta`), релевантностью `score` (0..100) и статусом
  `candidate|approved|rejected` (rejected = постоянный чёрный список);
* `web_sources.{etag, last_modified, last_new_item_at, empty_runs_count}` —
  условные запросы (`304 Not Modified`) и адаптивная частота опроса;
* `scraped_items_queue.file_unique_id` и `telegram_messages.file_unique_id` —
  дедуп Telegram-медиа ДО `GetFileRequest` (без скачивания).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8f3a1c5e7b2"
down_revision: Union[str, None] = "e5c2a9f7d1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "discovered_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("identifier", sa.String(length=600), nullable=False, unique=True),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("url", sa.String(length=1000), nullable=True),
        sa.Column("discovered_from", sa.String(length=1000), nullable=True),
        sa.Column(
            "preview_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="candidate"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "source_type IN ('telegram', 'github', 'website', 'cloud_folder')",
            name="ck_discovered_source_type",
        ),
        sa.CheckConstraint(
            "status IN ('candidate', 'approved', 'rejected')", name="ck_discovered_status"
        ),
        sa.CheckConstraint("score >= 0 AND score <= 100", name="ck_discovered_score"),
    )
    op.create_index(
        "ix_discovered_status_score", "discovered_sources", ["status", "score"], unique=False
    )
    op.create_index("ix_discovered_created_at", "discovered_sources", ["created_at"], unique=False)
    op.create_index("ix_discovered_type", "discovered_sources", ["source_type"], unique=False)

    for column in (
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_modified", sa.String(length=100), nullable=True),
        sa.Column("last_new_item_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("empty_runs_count", sa.Integer(), nullable=False, server_default="0"),
    ):
        op.add_column("web_sources", column)

    for table, index_name in (
        ("scraped_items_queue", "ix_queue_file_unique_id"),
        ("telegram_messages", "ix_tg_messages_file_unique_id"),
    ):
        op.add_column(table, sa.Column("file_unique_id", sa.String(length=128), nullable=True))
        op.create_index(index_name, table, ["file_unique_id"], unique=False)


def downgrade() -> None:
    for table, index_name in (
        ("telegram_messages", "ix_tg_messages_file_unique_id"),
        ("scraped_items_queue", "ix_queue_file_unique_id"),
    ):
        op.drop_index(index_name, table_name=table)
        op.drop_column(table, "file_unique_id")

    for column in ("empty_runs_count", "last_new_item_at", "last_modified", "etag"):
        op.drop_column("web_sources", column)

    op.drop_index("ix_discovered_type", table_name="discovered_sources")
    op.drop_index("ix_discovered_created_at", table_name="discovered_sources")
    op.drop_index("ix_discovered_status_score", table_name="discovered_sources")
    op.drop_table("discovered_sources")
