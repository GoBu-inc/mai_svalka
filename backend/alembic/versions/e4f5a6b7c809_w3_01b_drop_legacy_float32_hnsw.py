"""W3-01b: удаление старого float32 HNSW-индекса `ix_chunks_embedding`.

Revision ID: e4f5a6b7c809
Revises: d3e4f5a6b708
Create Date: 2026-12-21 05:10:00.000000

Применяется СТРОГО после подтверждения `mean_recall@20 >= 0.98` скриптом
`app.seeds.verify_w3_01_halfvec_recall`.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "e4f5a6b7c809"
down_revision: Union[str, None] = "d3e4f5a6b708"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET statement_timeout = '0'")
        try:
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_chunks_embedding")
        finally:
            op.execute("RESET statement_timeout")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute("SET maintenance_work_mem = '128MB'")
        op.execute("SET statement_timeout = '0'")
        try:
            op.execute(
                """
                CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chunks_embedding
                ON public.document_chunks USING hnsw (embedding vector_cosine_ops)
                """
            )
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET maintenance_work_mem")
            op.execute("RESET max_parallel_maintenance_workers")
