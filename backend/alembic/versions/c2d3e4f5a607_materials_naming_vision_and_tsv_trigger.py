"""W2-03: поля нейминга, Vision, честный chunk_count и триггер search_tsv на materials.

Линейная аддитивная миграция от `b1d2e3f4a506`:
- `source_kind` (`digital|photo|scan|handwritten|slides|archive`), `DEFAULT 'digital'`;
- `page_count` (`> 0` или `NULL`);
- `title_source` (`manual|vision|llm|heuristic|filename|legacy`), `DEFAULT 'legacy'`;
- `vision_summary` (`TEXT NULL`);
- `vision_meta` (`JSONB NULL`);
- `chunk_count` (`>= 0`, `DEFAULT 0`);
- `indexing_notice_code` (`ocr_empty|ocr_partial_5p|unsupported_format|doc_legacy|processing_failed` или `NULL`);
- функция `materials_build_search_tsv(...)` (`IMMUTABLE`) и триггер `trg_materials_sync_search_tsv`
  (`BEFORE INSERT OR UPDATE OF title, description, vision_summary, discipline, teacher, content_text`).

Revision ID: c2d3e4f5a607
Revises: b1d2e3f4a506
Create Date: 2026-12-21
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

from alembic import op

revision: str = "c2d3e4f5a607"
down_revision: Union[str, None] = "b1d2e3f4a506"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE materials
            ADD COLUMN IF NOT EXISTS source_kind VARCHAR(20) NOT NULL DEFAULT 'digital',
            ADD COLUMN IF NOT EXISTS page_count INTEGER NULL,
            ADD COLUMN IF NOT EXISTS title_source VARCHAR(20) NOT NULL DEFAULT 'legacy',
            ADD COLUMN IF NOT EXISTS vision_summary TEXT NULL,
            ADD COLUMN IF NOT EXISTS vision_meta JSONB NULL,
            ADD COLUMN IF NOT EXISTS chunk_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS indexing_notice_code VARCHAR(32) NULL;
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_materials_source_kind'
            ) THEN
                ALTER TABLE materials
                    ADD CONSTRAINT ck_materials_source_kind
                    CHECK (source_kind IN ('digital','photo','scan','handwritten','slides','archive'));
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_materials_page_count_pos'
            ) THEN
                ALTER TABLE materials
                    ADD CONSTRAINT ck_materials_page_count_pos
                    CHECK (page_count IS NULL OR page_count > 0);
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_materials_title_source'
            ) THEN
                ALTER TABLE materials
                    ADD CONSTRAINT ck_materials_title_source
                    CHECK (title_source IN ('manual','vision','llm','heuristic','filename','legacy'));
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_materials_chunk_count_nonneg'
            ) THEN
                ALTER TABLE materials
                    ADD CONSTRAINT ck_materials_chunk_count_nonneg
                    CHECK (chunk_count >= 0);
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_materials_indexing_notice_code'
            ) THEN
                ALTER TABLE materials
                    ADD CONSTRAINT ck_materials_indexing_notice_code
                    CHECK (
                        indexing_notice_code IS NULL
                        OR indexing_notice_code IN (
                            'ocr_empty',
                            'ocr_partial_5p',
                            'unsupported_format',
                            'doc_legacy',
                            'processing_failed'
                        )
                    );
            END IF;
        END $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION materials_build_search_tsv(
            p_title text,
            p_description text,
            p_vision_summary text,
            p_discipline text,
            p_teacher text,
            p_content_text text
        ) RETURNS tsvector
        LANGUAGE sql
        IMMUTABLE
        AS $$
            SELECT
                setweight(to_tsvector('russian', left(coalesce(p_title, ''), 400)), 'A') ||
                setweight(to_tsvector('russian', left(coalesce(p_discipline, ''), 200)), 'A') ||
                setweight(to_tsvector('russian', left(coalesce(p_teacher, ''), 200)), 'B') ||
                setweight(to_tsvector('russian', left(coalesce(p_description, ''), 20000)), 'B') ||
                setweight(to_tsvector('russian', left(coalesce(p_vision_summary, ''), 2000)), 'B') ||
                setweight(to_tsvector('russian', left(coalesce(p_content_text, ''), 180000)), 'C');
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION materials_sync_search_tsv_trg() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            NEW.search_tsv := materials_build_search_tsv(
                NEW.title,
                NEW.description,
                NEW.vision_summary,
                NEW.discipline,
                NEW.teacher,
                NEW.content_text
            );
            RETURN NEW;
        END;
        $$;
        """
    )

    op.execute("DROP TRIGGER IF EXISTS trg_materials_sync_search_tsv ON materials")
    op.execute(
        """
        CREATE TRIGGER trg_materials_sync_search_tsv
            BEFORE INSERT OR UPDATE OF title, description, vision_summary, discipline, teacher, content_text
            ON materials
            FOR EACH ROW
            EXECUTE FUNCTION materials_sync_search_tsv_trg();
        """
    )

    _logger.info("W2-03 migration c2d3e4f5a607 applied: columns + CHECK + trg_materials_sync_search_tsv")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_materials_sync_search_tsv ON materials")
    op.execute("DROP FUNCTION IF EXISTS materials_sync_search_tsv_trg()")
    op.execute("DROP FUNCTION IF EXISTS materials_build_search_tsv(text, text, text, text, text, text)")

    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS ck_materials_indexing_notice_code,
            DROP CONSTRAINT IF EXISTS ck_materials_chunk_count_nonneg,
            DROP CONSTRAINT IF EXISTS ck_materials_title_source,
            DROP CONSTRAINT IF EXISTS ck_materials_page_count_pos,
            DROP CONSTRAINT IF EXISTS ck_materials_source_kind;
        """
    )

    op.execute(
        """
        ALTER TABLE materials
            DROP COLUMN IF EXISTS indexing_notice_code,
            DROP COLUMN IF EXISTS chunk_count,
            DROP COLUMN IF EXISTS vision_meta,
            DROP COLUMN IF EXISTS vision_summary,
            DROP COLUMN IF EXISTS title_source,
            DROP COLUMN IF EXISTS page_count,
            DROP COLUMN IF EXISTS source_kind;
        """
    )
