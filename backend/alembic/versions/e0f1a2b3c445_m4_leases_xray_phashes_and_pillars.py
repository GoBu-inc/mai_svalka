"""Фаза 4 (M4): lease-колонки обработки, material_file_phashes, X-Ray метаданные и столпы МАИ.

Revision ID: e0f1a2b3c445
Revises: d9e0f1a2b334
Create Date: 2026-12-31 01:40:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e0f1a2b3c445"
down_revision: Union[str, None] = "d9e0f1a2b334"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. material_files: PG-lease колонки, X-Ray метаданные санитайзера и исходное расширение.
    op.add_column(
        "material_files",
        sa.Column("processing_lease_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "material_files",
        sa.Column("processing_lease_token", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "material_files",
        sa.Column(
            "sanitization_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "material_files",
        sa.Column(
            "redactions_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "material_files",
        sa.Column("source_ext", sa.String(length=16), nullable=True),
    )
    op.create_check_constraint(
        "ck_material_files_redactions_count_nonneg",
        "material_files",
        "redactions_count >= 0",
    )

    # 2. Таблица material_file_phashes (per-file dHash) + индексы + бэкфилл с material_phashes.
    op.create_table(
        "material_file_phashes",
        sa.Column(
            "file_id",
            sa.Integer(),
            sa.ForeignKey("material_files.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "material_id",
            sa.Integer(),
            sa.ForeignKey("materials.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("phash", sa.String(length=16), nullable=False),
        sa.Column("b0", sa.SmallInteger(), nullable=False),
        sa.Column("b1", sa.SmallInteger(), nullable=False),
        sa.Column("b2", sa.SmallInteger(), nullable=False),
        sa.Column("b3", sa.SmallInteger(), nullable=False),
        sa.Column("b4", sa.SmallInteger(), nullable=False),
        sa.Column("b5", sa.SmallInteger(), nullable=False),
        sa.Column("b6", sa.SmallInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_material_file_phashes_material_id",
        "material_file_phashes",
        ["material_id"],
        unique=False,
    )
    for band_idx in range(7):
        op.create_index(
            f"ix_material_file_phashes_b{band_idx}",
            "material_file_phashes",
            [f"b{band_idx}"],
            unique=False,
        )

    op.execute(
        """
        INSERT INTO material_file_phashes (
            file_id, material_id, phash, b0, b1, b2, b3, b4, b5, b6, created_at
        )
        SELECT
            first_mf.id,
            mp.material_id,
            mp.phash,
            mp.b0,
            mp.b1,
            mp.b2,
            mp.b3,
            mp.b4,
            mp.b5,
            mp.b6,
            COALESCE(mp.created_at, now())
        FROM material_phashes mp
        CROSS JOIN LATERAL (
            SELECT mf.id
            FROM material_files mf
            WHERE mf.material_id = mp.material_id
            ORDER BY mf.id ASC
            LIMIT 1
        ) first_mf
        ON CONFLICT (file_id) DO NOTHING
        """
    )

    # 3. materials: нормализация files_count >= 0, синхронизация is_folder и CHECK.
    op.execute(
        """
        UPDATE materials
        SET files_count = GREATEST(files_count, 0),
            is_folder = (GREATEST(files_count, 0) > 1)
        WHERE files_count < 0
           OR is_folder IS DISTINCT FROM (GREATEST(files_count, 0) > 1)
        """
    )
    op.create_check_constraint(
        "ck_materials_files_count_nonneg",
        "materials",
        "files_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_materials_files_count_nonneg", "materials", type_="check")

    for band_idx in range(6, -1, -1):
        op.drop_index(
            f"ix_material_file_phashes_b{band_idx}",
            table_name="material_file_phashes",
        )
    op.drop_index(
        "ix_material_file_phashes_material_id",
        table_name="material_file_phashes",
    )
    op.drop_table("material_file_phashes")

    op.drop_constraint(
        "ck_material_files_redactions_count_nonneg",
        "material_files",
        type_="check",
    )
    op.drop_column("material_files", "source_ext")
    op.drop_column("material_files", "redactions_count")
    op.drop_column("material_files", "sanitization_meta")
    op.drop_column("material_files", "processing_lease_token")
    op.drop_column("material_files", "processing_lease_until")
