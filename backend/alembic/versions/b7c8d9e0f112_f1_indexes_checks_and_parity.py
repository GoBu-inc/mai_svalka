"""Фаза F.1 (M1): очистка 5 мёртвых индексов, 3 новых индекса, CHECK и ANALYZE.

Revision ID: b7c8d9e0f112
Revises: a6b7c8d9e011
Create Date: 2026-12-26 20:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "b7c8d9e0f112"
down_revision: Union[str, None] = "a6b7c8d9e011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Удаление неиспользуемых индексов (~20.4 MB) и создание частичных/составных индексов.
    with op.get_context().autocommit_block():
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute("SET maintenance_work_mem = '128MB'")
        op.execute("SET statement_timeout = '0'")
        try:
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_sps_embed_hnsw")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_articles_tsv")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_mat_app_prog_score")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_queue_status")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_materials_discipline")

            op.execute(
                """
                CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_materials_approved_score_id
                ON materials (score DESC, id DESC)
                WHERE moderation_status = 'approved'
                """
            )
            op.execute(
                """
                CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_materials_approved_downloads_id
                ON materials (downloads DESC, id DESC)
                WHERE moderation_status = 'approved'
                """
            )
            op.execute(
                """
                CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_mat_app_material_program
                ON material_applicability (material_id, program_id)
                WHERE program_id IS NOT NULL
                """
            )
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET maintenance_work_mem")
            op.execute("RESET max_parallel_maintenance_workers")

    # 2. CHECK-ограничения целостности (NOT VALID -> VALIDATE CONSTRAINT).
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_votes_value_sign'
                  AND conrelid = 'votes'::regclass
            ) THEN
                ALTER TABLE votes
                ADD CONSTRAINT ck_votes_value_sign
                CHECK (value IN (-1, 1)) NOT VALID;
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE votes VALIDATE CONSTRAINT ck_votes_value_sign")

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'ck_anon_favorites_entity_type'
                  AND conrelid = 'anon_favorites'::regclass
            ) THEN
                ALTER TABLE anon_favorites
                ADD CONSTRAINT ck_anon_favorites_entity_type
                CHECK (entity_type IN ('group', 'subject', 'teacher', 'material')) NOT VALID;
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE anon_favorites VALIDATE CONSTRAINT ck_anon_favorites_entity_type")

    # 3. Обновление статистики планировщика (особенно document_chunks и teacher_reviews).
    with op.get_context().autocommit_block():
        op.execute("ANALYZE document_chunks")
        op.execute("ANALYZE materials")
        op.execute("ANALYZE material_applicability")
        op.execute("ANALYZE teachers")
        op.execute("ANALYZE teacher_reviews")


def downgrade() -> None:
    op.execute("ALTER TABLE anon_favorites DROP CONSTRAINT IF EXISTS ck_anon_favorites_entity_type")
    op.execute("ALTER TABLE votes DROP CONSTRAINT IF EXISTS ck_votes_value_sign")

    with op.get_context().autocommit_block():
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute("SET maintenance_work_mem = '128MB'")
        op.execute("SET statement_timeout = '0'")
        try:
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_mat_app_material_program")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_materials_approved_downloads_id")
            op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_materials_approved_score_id")

            op.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_materials_discipline "
                "ON public.materials USING btree (discipline)"
            )
            op.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_queue_status "
                "ON public.scraped_items_queue USING btree (moderation_status, created_at)"
            )
            op.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_mat_app_prog_score "
                "ON public.material_applicability USING btree (program_id, relevance_score DESC, material_id) "
                "WHERE ((scope_type)::text = 'program'::text)"
            )
            op.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_articles_tsv "
                "ON public.knowledge_articles USING gin (search_tsv)"
            )
            op.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sps_embed_hnsw "
                "ON public.study_program_subjects USING hnsw (annotation_embedding halfvec_cosine_ops) "
                "WITH (m='16', ef_construction='64') WHERE (annotation_embedding IS NOT NULL)"
            )
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET maintenance_work_mem")
            op.execute("RESET max_parallel_maintenance_workers")
