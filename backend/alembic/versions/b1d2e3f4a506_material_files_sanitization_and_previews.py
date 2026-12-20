"""W2-02a: расширение material_files для санитизации бинарников и WebP-превью.

Линейная аддитивная миграция от `a5c5e8f1b605`:
- добавляет поля `original_sha256`, `original_ext`, `raw_storage_key`,
  `legacy_storage_key`, `sanitization_status`, `sanitized_at`,
  `sanitization_note`, `preview_status`, `preview_pages`;
- создаёт частичный индекс `ix_material_files_original_sha256`;
- добавляет CHECK-ограничения на статусы и `preview_pages >= 0`;
- помечает существующие строки как `sanitization_status = 'legacy'`,
  чтобы ни одна опубликованная карточка не стала 404 до бэкфилла `W2-02b`.

Revision ID: b1d2e3f4a506
Revises: a5c5e8f1b605
Create Date: 2026-12-21 01:35:00
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "b1d2e3f4a506"
down_revision: Union[str, None] = "a5c5e8f1b605"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE material_files
            ADD COLUMN IF NOT EXISTS original_sha256 VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS original_ext VARCHAR(16) NULL,
            ADD COLUMN IF NOT EXISTS raw_storage_key VARCHAR(300) NULL,
            ADD COLUMN IF NOT EXISTS legacy_storage_key VARCHAR(300) NULL,
            ADD COLUMN IF NOT EXISTS sanitization_status VARCHAR(24) NOT NULL DEFAULT 'pending',
            ADD COLUMN IF NOT EXISTS sanitized_at TIMESTAMPTZ NULL,
            ADD COLUMN IF NOT EXISTS sanitization_note TEXT NULL,
            ADD COLUMN IF NOT EXISTS preview_status VARCHAR(16) NOT NULL DEFAULT 'none',
            ADD COLUMN IF NOT EXISTS preview_pages SMALLINT NOT NULL DEFAULT 0
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_material_files_original_sha256
            ON material_files (original_sha256)
            WHERE original_sha256 IS NOT NULL
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_material_files_sanitization_status'
            ) THEN
                ALTER TABLE material_files
                    ADD CONSTRAINT ck_material_files_sanitization_status
                    CHECK (sanitization_status IN (
                        'pending', 'clean', 'failed', 'manual_review',
                        'skipped_official', 'legacy'
                    ));
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_material_files_preview_status'
            ) THEN
                ALTER TABLE material_files
                    ADD CONSTRAINT ck_material_files_preview_status
                    CHECK (preview_status IN (
                        'none', 'pending', 'ready', 'failed', 'unsupported'
                    ));
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_material_files_preview_pages_nonneg'
            ) THEN
                ALTER TABLE material_files
                    ADD CONSTRAINT ck_material_files_preview_pages_nonneg
                    CHECK (preview_pages >= 0);
            END IF;
        END $$;
        """
    )

    conn = op.get_bind()
    result = conn.execute(
        text(
            r"""
            UPDATE material_files
            SET sanitization_status = 'legacy',
                original_ext = NULLIF(lower(substring(filename from '\.([A-Za-z0-9]{1,12})$')), '')
            WHERE sanitization_status = 'pending' AND raw_storage_key IS NULL
            """
        )
    )
    _logger.info(
        "W2-02a migration b1d2e3f4a506: помечено existing material_files как legacy: %s",
        result.rowcount,
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_material_files_original_sha256")
    op.execute(
        """
        ALTER TABLE material_files
            DROP CONSTRAINT IF EXISTS ck_material_files_preview_pages_nonneg,
            DROP CONSTRAINT IF EXISTS ck_material_files_preview_status,
            DROP CONSTRAINT IF EXISTS ck_material_files_sanitization_status
        """
    )
    op.execute(
        """
        ALTER TABLE material_files
            DROP COLUMN IF EXISTS preview_pages,
            DROP COLUMN IF EXISTS preview_status,
            DROP COLUMN IF EXISTS sanitization_note,
            DROP COLUMN IF EXISTS sanitized_at,
            DROP COLUMN IF EXISTS sanitization_status,
            DROP COLUMN IF EXISTS legacy_storage_key,
            DROP COLUMN IF EXISTS raw_storage_key,
            DROP COLUMN IF EXISTS original_ext,
            DROP COLUMN IF EXISTS original_sha256
        """
    )
