"""W3-01a: TOAST search_tsv (16000), горячие индексы, чистка избыточных индексов и halfvec(1024) HNSW.

Revision ID: d3e4f5a6b708
Revises: c2d3e4f5a607
Create Date: 2026-12-21 05:00:00.000000

Старый `ix_chunks_embedding` (float32) здесь НЕ удаляется — удаление выполняется
отдельной миграцией `e4f5a6b7c809` строго после гейта `recall@20 >= 0.98`.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "d3e4f5a6b708"
down_revision: Union[str, None] = "c2d3e4f5a607"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Облегчение TOAST materials.search_tsv: 180000 -> 16000 символов тела.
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
                setweight(to_tsvector('russian', left(coalesce(p_content_text, ''), 16000)), 'C');
        $$;
        """
    )

    op.execute(
        """
        DO $$
        DECLARE
            batch_ids integer[];
            last_id integer := 0;
        BEGIN
            PERFORM set_config('statement_timeout', '300000', true);
            LOOP
                SELECT array_agg(id ORDER BY id) INTO batch_ids
                FROM (
                    SELECT id FROM materials
                    WHERE id > last_id
                      AND (
                          pg_column_size(search_tsv) > 24576
                          OR length(coalesce(content_text, '')) > 16000
                      )
                    ORDER BY id
                    LIMIT 200
                ) s;
                EXIT WHEN batch_ids IS NULL OR array_length(batch_ids, 1) IS NULL;
                UPDATE materials
                SET search_tsv = materials_build_search_tsv(
                    title, description, vision_summary, discipline, teacher, content_text
                )
                WHERE id = ANY(batch_ids)
                  AND search_tsv IS DISTINCT FROM materials_build_search_tsv(
                    title, description, vision_summary, discipline, teacher, content_text
                  );
                last_id := batch_ids[array_length(batch_ids, 1)];
            END LOOP;
        END $$;
        """
    )

    # 2. Новые горячие индексы (P1-13).
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_approved_created "
        "ON materials (created_at DESC, id DESC) WHERE moderation_status = 'approved'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_approved_inst_subj_created "
        "ON materials (institute_id, subject_id, created_at DESC, id DESC) "
        "WHERE moderation_status = 'approved'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_discipline_trgm "
        "ON materials USING gin (discipline gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_material_with_embed "
        "ON document_chunks (material_id) WHERE embedding IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_teachers_subjects_gin "
        "ON teachers USING gin (subjects_json jsonb_path_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_teachers_full_name_trgm "
        "ON teachers USING gin (full_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_reviews_approved_teacher_date "
        "ON teacher_reviews (teacher_id, review_date DESC) "
        "WHERE moderation_status = 'approved'"
    )

    # 3. Чистка избыточных/шумных индексов (P2-12).
    # ix_reviews_teacher_date и ix_teachers_surname НЕ трогаем (контракты FK/schema_parity).
    op.execute("DROP INDEX IF EXISTS ix_gst_group_subject")
    op.execute("DROP INDEX IF EXISTS ix_teachers_normalized")
    op.execute("DROP INDEX IF EXISTS ix_study_programs_code")
    op.execute("DROP INDEX IF EXISTS ix_teacher_reviews_teacher_id")
    op.execute("DROP INDEX IF EXISTS ix_anon_favorites_user")
    op.execute("DROP INDEX IF EXISTS ix_sources_active")
    op.execute("DROP INDEX IF EXISTS ix_materials_track_key")
    op.execute("DROP INDEX IF EXISTS ix_teacher_reviews_moderation_status")

    # 4. Partial HNSW halfvec(1024) (B-4.3). Строго maintenance_work_mem = '128MB' (db mem_limit=768m!).
    # max_parallel_maintenance_workers = 0 — защита от переполнения /dev/shm (64M в Docker).
    with op.get_context().autocommit_block():
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute("SET maintenance_work_mem = '128MB'")
        op.execute("SET statement_timeout = '0'")
        try:
            op.execute(
                """
                CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chunks_embedding_hv
                ON document_chunks USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops)
                WITH (m = 16, ef_construction = 128)
                WHERE embedding IS NOT NULL
                """
            )
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET maintenance_work_mem")
            op.execute("RESET max_parallel_maintenance_workers")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_chunks_embedding_hv")

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gst_group_subject "
        "ON public.group_subject_teachers USING btree (group_id, subject_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_teachers_normalized "
        "ON public.teachers USING btree (normalized_name)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_teacher_reviews_teacher_id "
        "ON public.teacher_reviews USING btree (teacher_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_anon_favorites_user "
        "ON public.anon_favorites USING btree (user_token_hash)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_sources_active "
        "ON public.web_sources USING btree (is_active)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_track_key "
        "ON public.materials USING btree (track_key)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_teacher_reviews_moderation_status "
        "ON public.teacher_reviews USING btree (moderation_status)"
    )

    op.execute("DROP INDEX IF EXISTS ix_reviews_approved_teacher_date")
    op.execute("DROP INDEX IF EXISTS ix_teachers_full_name_trgm")
    op.execute("DROP INDEX IF EXISTS ix_teachers_subjects_gin")
    op.execute("DROP INDEX IF EXISTS ix_chunks_material_with_embed")
    op.execute("DROP INDEX IF EXISTS ix_materials_discipline_trgm")
    op.execute("DROP INDEX IF EXISTS ix_materials_approved_inst_subj_created")
    op.execute("DROP INDEX IF EXISTS ix_materials_approved_created")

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
