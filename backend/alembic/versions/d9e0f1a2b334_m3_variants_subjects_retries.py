"""Фаза 3 (M3): варианты-папки, закрытый реестр дисциплин, семестры РП и ретраи TG/DNS.

Revision ID: d9e0f1a2b334
Revises: c8d9e0f1a223
Create Date: 2026-12-30 22:15:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d9e0f1a2b334"
down_revision: Union[str, None] = "c8d9e0f1a223"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. materials: raw_title, series_key, is_folder, files_count + backfill + индекс + CHECK.
    op.add_column("materials", sa.Column("raw_title", sa.String(length=500), nullable=True))
    op.add_column("materials", sa.Column("series_key", sa.String(length=160), nullable=True))
    op.add_column(
        "materials",
        sa.Column("is_folder", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "materials",
        sa.Column("files_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.execute(
        """
        UPDATE materials m
        SET files_count = COALESCE(
            (SELECT count(*) FROM material_files f WHERE f.material_id = m.id),
            0
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_series_key "
        "ON materials (series_key) "
        "WHERE series_key IS NOT NULL AND moderation_status != 'rejected'"
    )

    op.execute("ALTER TABLE materials DROP CONSTRAINT IF EXISTS ck_materials_indexing_notice_code")
    op.execute(
        """
        ALTER TABLE materials ADD CONSTRAINT ck_materials_indexing_notice_code
        CHECK (
            indexing_notice_code IS NULL
            OR indexing_notice_code IN (
                'ocr_empty',
                'ocr_partial_5p',
                'ocr_partial_25p',
                'unsupported_format',
                'doc_legacy',
                'processing_failed',
                'empty_or_unindexable'
            )
        )
        """
    )

    op.execute("ALTER TABLE materials DROP CONSTRAINT IF EXISTS ck_materials_title_source")
    op.execute(
        """
        ALTER TABLE materials ADD CONSTRAINT ck_materials_title_source
        CHECK (title_source IN ('manual','vision','llm','heuristic','filename','legacy','raw'))
        """
    )

    # 2. material_files: original_filename, variant_label, sort_order, code_language.
    op.add_column(
        "material_files",
        sa.Column("original_filename", sa.String(length=300), nullable=True),
    )
    op.add_column(
        "material_files",
        sa.Column("variant_label", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "material_files",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "material_files",
        sa.Column("code_language", sa.String(length=32), nullable=True),
    )

    # 3. study_program_subjects: semesters SMALLINT[].
    op.add_column(
        "study_program_subjects",
        sa.Column(
            "semesters",
            postgresql.ARRAY(sa.SmallInteger()),
            nullable=False,
            server_default=sa.text("'{}'::smallint[]"),
        ),
    )

    # 4. web_sources: consecutive_dns_failures, frozen_reason, frozen_at.
    op.add_column(
        "web_sources",
        sa.Column(
            "consecutive_dns_failures",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "web_sources",
        sa.Column("frozen_reason", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "web_sources",
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 5. Таблица unmapped_subject_candidates + 100% FK-индексы.
    op.create_table(
        "unmapped_subject_candidates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("raw_name", sa.String(length=200), nullable=False),
        sa.Column("norm_key", sa.String(length=200), nullable=False, unique=True),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column(
            "sample_material_id",
            sa.Integer(),
            sa.ForeignKey("materials.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "occurrences",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "suggested_subject_id",
            sa.Integer(),
            sa.ForeignKey("subjects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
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
            "status IN ('pending', 'mapped', 'ignored')",
            name="ck_unmapped_subject_status",
        ),
    )
    op.create_index(
        "ix_unmapped_sample_material_id",
        "unmapped_subject_candidates",
        ["sample_material_id"],
        unique=False,
    )
    op.create_index(
        "ix_unmapped_suggested_subject_id",
        "unmapped_subject_candidates",
        ["suggested_subject_id"],
        unique=False,
    )
    op.create_index(
        "ix_unmapped_status",
        "unmapped_subject_candidates",
        ["status"],
        unique=False,
    )

    # 6. Таблица tg_media_retries + индексы.
    op.create_table(
        "tg_media_retries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("web_sources.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "next_retry_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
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
        sa.UniqueConstraint("chat_id", "message_id", name="uq_tg_media_retries_chat_msg"),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'dead')",
            name="ck_tg_media_retries_status",
        ),
    )
    op.create_index(
        "ix_tg_media_retries_source_id",
        "tg_media_retries",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        "ix_tg_media_retries_due",
        "tg_media_retries",
        ["status", "next_retry_at"],
        unique=False,
    )

    # 7. Идемпотентный добор MAI_SLANG_SEED -> subject_aliases на свежей БД (BUG-P3-02).
    try:
        from app.seeds.sync_slang_aliases import sync_slang_aliases_sync

        bind = op.get_bind()
        with bind.begin_nested():
            sync_slang_aliases_sync(bind)
    except Exception:  # noqa: BLE001 — при пустой таблице subjects до seed пропускается
        pass


def downgrade() -> None:
    op.drop_index("ix_tg_media_retries_due", table_name="tg_media_retries")
    op.drop_index("ix_tg_media_retries_source_id", table_name="tg_media_retries")
    op.drop_table("tg_media_retries")

    op.drop_index("ix_unmapped_status", table_name="unmapped_subject_candidates")
    op.drop_index("ix_unmapped_suggested_subject_id", table_name="unmapped_subject_candidates")
    op.drop_index("ix_unmapped_sample_material_id", table_name="unmapped_subject_candidates")
    op.drop_table("unmapped_subject_candidates")

    op.drop_column("web_sources", "frozen_at")
    op.drop_column("web_sources", "frozen_reason")
    op.drop_column("web_sources", "consecutive_dns_failures")

    op.drop_column("study_program_subjects", "semesters")

    op.drop_column("material_files", "code_language")
    op.drop_column("material_files", "sort_order")
    op.drop_column("material_files", "variant_label")
    op.drop_column("material_files", "original_filename")

    op.execute("UPDATE materials SET title_source = 'heuristic' WHERE title_source = 'raw'")
    op.execute("ALTER TABLE materials DROP CONSTRAINT IF EXISTS ck_materials_title_source")
    op.execute(
        """
        ALTER TABLE materials ADD CONSTRAINT ck_materials_title_source
        CHECK (title_source IN ('manual','vision','llm','heuristic','filename','legacy'))
        """
    )

    op.execute(
        "UPDATE materials SET indexing_notice_code = 'unsupported_format' "
        "WHERE indexing_notice_code = 'empty_or_unindexable'"
    )
    op.execute(
        "UPDATE materials SET indexing_notice_code = 'ocr_partial_5p' "
        "WHERE indexing_notice_code = 'ocr_partial_25p'"
    )
    op.execute("ALTER TABLE materials DROP CONSTRAINT IF EXISTS ck_materials_indexing_notice_code")
    op.execute(
        """
        ALTER TABLE materials ADD CONSTRAINT ck_materials_indexing_notice_code
        CHECK (
            indexing_notice_code IS NULL
            OR indexing_notice_code IN (
                'ocr_empty',
                'ocr_partial_5p',
                'unsupported_format',
                'doc_legacy',
                'processing_failed'
            )
        )
        """
    )

    op.execute("DROP INDEX IF EXISTS ix_materials_series_key")
    op.drop_column("materials", "files_count")
    op.drop_column("materials", "is_folder")
    op.drop_column("materials", "series_key")
    op.drop_column("materials", "raw_title")
