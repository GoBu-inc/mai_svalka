"""W2-01 (P1-07, B-2.3, B-4.2): document_chunks.{file_id, chunk_index, page_number, section_heading}.

Линейная аддитивная миграция от `a3c3e6f9b403`:
- `file_id` оставлен nullable для обратной совместимости с legacy-строками и фикстурами;
- бэкфилл `file_id` и `chunk_index` выполняется единым UPDATE батчами по 250 `material_id`
  с увеличенным транзакционным `statement_timeout = '300000'`.

Revision ID: a4c4e7f0b504
Revises: a3c3e6f9b403
Create Date: 2026-12-21 01:10:03
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a4c4e7f0b504"
down_revision: Union[str, None] = "a3c3e6f9b403"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_BATCH_MATERIALS = 250

_BACKFILL_SQL = sa.text(
    """
    WITH first_file AS (
        SELECT DISTINCT ON (material_id) material_id, id AS file_id
        FROM material_files
        WHERE material_id = ANY(:mids)
        ORDER BY material_id, id ASC
    ),
    target AS (
        SELECT
            dc.id,
            COALESCE(dc.file_id, ff.file_id) AS new_file_id,
            (row_number() OVER (
                PARTITION BY dc.material_id, COALESCE(dc.file_id, ff.file_id, 0)
                ORDER BY dc.id ASC
            ) - 1)::integer AS new_chunk_index
        FROM document_chunks dc
        LEFT JOIN first_file ff ON ff.material_id = dc.material_id
        WHERE dc.material_id = ANY(:mids)
    )
    UPDATE document_chunks dc
    SET file_id = t.new_file_id,
        chunk_index = t.new_chunk_index
    FROM target t
    WHERE dc.id = t.id
      AND (
          dc.file_id IS DISTINCT FROM t.new_file_id
          OR dc.chunk_index IS DISTINCT FROM t.new_chunk_index
      )
    """
)


def upgrade() -> None:
    # В docker-compose.yml задан statement_timeout=15000 (15с); для бэкфилла ~72k чанков расширяем локально.
    op.execute("SET LOCAL statement_timeout = '300000'")
    op.execute("SET LOCAL lock_timeout = '30000'")

    op.execute(
        """
        ALTER TABLE document_chunks
            ADD COLUMN IF NOT EXISTS file_id INTEGER NULL
                CONSTRAINT fk_document_chunks_file_id
                REFERENCES material_files(id) ON DELETE CASCADE,
            ADD COLUMN IF NOT EXISTS chunk_index INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS page_number INTEGER NULL,
            ADD COLUMN IF NOT EXISTS section_heading TEXT NULL
        """
    )
    op.execute(
        """
        ALTER TABLE document_chunks
            DROP CONSTRAINT IF EXISTS ck_document_chunks_chunk_index_nonneg,
            ADD CONSTRAINT ck_document_chunks_chunk_index_nonneg
                CHECK (chunk_index >= 0),
            DROP CONSTRAINT IF EXISTS ck_document_chunks_page_number_pos,
            ADD CONSTRAINT ck_document_chunks_page_number_pos
                CHECK (page_number IS NULL OR page_number >= 1)
        """
    )

    bind = op.get_bind()
    material_ids = [
        int(row[0])
        for row in bind.execute(
            sa.text("SELECT DISTINCT material_id FROM document_chunks ORDER BY material_id")
        ).fetchall()
    ]
    total_updated = 0
    for start in range(0, len(material_ids), _BATCH_MATERIALS):
        batch = material_ids[start : start + _BATCH_MATERIALS]
        res = bind.execute(_BACKFILL_SQL, {"mids": batch})
        total_updated += int(res.rowcount or 0)
    logger.info(
        "chunks_file_id_and_meta: бэкфилл file_id/chunk_index завершён "
        "(материалов=%d, обновлено строк=%d)",
        len(material_ids),
        total_updated,
    )

    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_chunks_file_chunk
            ON document_chunks (file_id, chunk_index)
            WHERE file_id IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_chunks_material_file
            ON document_chunks (material_id, file_id)
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL statement_timeout = '300000'")
    op.execute("SET LOCAL lock_timeout = '30000'")

    op.execute("DROP INDEX IF EXISTS ix_chunks_material_file")
    op.execute("DROP INDEX IF EXISTS ix_chunks_file_chunk")
    op.execute(
        """
        ALTER TABLE document_chunks
            DROP CONSTRAINT IF EXISTS ck_document_chunks_page_number_pos,
            DROP CONSTRAINT IF EXISTS ck_document_chunks_chunk_index_nonneg,
            DROP CONSTRAINT IF EXISTS fk_document_chunks_file_id,
            DROP COLUMN IF EXISTS section_heading,
            DROP COLUMN IF EXISTS page_number,
            DROP COLUMN IF EXISTS chunk_index,
            DROP COLUMN IF EXISTS file_id
        """
    )
