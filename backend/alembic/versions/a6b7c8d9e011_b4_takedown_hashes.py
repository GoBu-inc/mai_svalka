"""Трек B.4: реестр `takedown_hashes` (SHA-256 + перцептивный dHash).

Защищает от повторной загрузки материалов, удалённых по требованию
правообладателей, DMCA или 152-ФЗ. Проверка выполняется ДО записи в MinIO.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a6b7c8d9e011"
down_revision = "f5a6b7c8d910"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "takedown_hashes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("dhash", sa.String(length=16), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source_report_id", sa.Integer(), nullable=True),
        sa.Column("source_material_id", sa.Integer(), nullable=True),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column(
            "added_by",
            sa.String(length=128),
            server_default=sa.text("'admin'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sha256 IS NOT NULL OR dhash IS NOT NULL",
            name="ck_takedown_hashes_hash_present",
        ),
        sa.CheckConstraint(
            "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_takedown_hashes_sha256_hex",
        ),
        sa.CheckConstraint(
            "dhash IS NULL OR dhash ~ '^[0-9a-f]{16}$'",
            name="ck_takedown_hashes_dhash_hex",
        ),
        sa.ForeignKeyConstraint(
            ["source_report_id"],
            ["user_reports.id"],
            name="fk_takedown_hashes_source_report_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_takedown_hashes_sha256",
        "takedown_hashes",
        ["sha256"],
        unique=True,
        postgresql_where=sa.text("sha256 IS NOT NULL"),
    )
    op.create_index(
        "uq_takedown_hashes_dhash_only",
        "takedown_hashes",
        ["dhash"],
        unique=True,
        postgresql_where=sa.text("sha256 IS NULL AND dhash IS NOT NULL"),
    )
    op.create_index(
        "ix_takedown_hashes_dhash",
        "takedown_hashes",
        ["dhash"],
        unique=False,
        postgresql_where=sa.text("dhash IS NOT NULL"),
    )
    op.create_index(
        "ix_takedown_hashes_source_report_id",
        "takedown_hashes",
        ["source_report_id"],
        unique=False,
        postgresql_where=sa.text("source_report_id IS NOT NULL"),
    )
    op.create_index(
        "ix_takedown_hashes_created_at",
        "takedown_hashes",
        [sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_takedown_hashes_created_at", table_name="takedown_hashes")
    op.drop_index("ix_takedown_hashes_source_report_id", table_name="takedown_hashes")
    op.drop_index("ix_takedown_hashes_dhash", table_name="takedown_hashes")
    op.drop_index("uq_takedown_hashes_dhash_only", table_name="takedown_hashes")
    op.drop_index("uq_takedown_hashes_sha256", table_name="takedown_hashes")
    op.drop_table("takedown_hashes")
