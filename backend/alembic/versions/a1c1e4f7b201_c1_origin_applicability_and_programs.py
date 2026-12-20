"""W2-01 (M1): origin-колонки, material_applicability, study_programs, CHECK-ограничения.

Линейная аддитивная миграция от `f3a8c1d7e2b9`:
- `materials`: nullable `origin_institute_id`, `origin_department_id`,
  `origin_teacher_id`, `origin_group_code`, `centroid_embedding halfvec(1024)`,
  частичные индексы на новые FK;
- очистка невалидных `materials.course`, `materials.semester`, отрицательных
  `views`/`downloads`/`material_files.size` (с логированием до UPDATE) и добавление
  CHECK-ограничений;
- `study_programs`: FK `institute_id`, `department_id`, `program_embedding halfvec(1024)`,
  `sync_status`, `synced_at`, индексы и удаление префиксного дубля `ix_study_programs_code`;
- `study_groups`: FK `program_id` + частичный индекс;
- `subjects`: `scope_kind` + CHECK;
- новые таблицы `material_applicability` (`UNIQUE NULLS NOT DISTINCT`, частичные индексы)
  и `study_program_subjects` (частичный HNSW `halfvec_cosine_ops`).

Revision ID: a1c1e4f7b201
Revises: f3a8c1d7e2b9
Create Date: 2026-12-21 01:10:00
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1c1e4f7b201"
down_revision: Union[str, None] = "f3a8c1d7e2b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()

    # 1. materials: origin_* и centroid_embedding
    op.execute(
        """
        ALTER TABLE materials
            ADD COLUMN IF NOT EXISTS origin_institute_id INTEGER NULL
                CONSTRAINT fk_materials_origin_institute_id
                REFERENCES institutes(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS origin_department_id INTEGER NULL
                CONSTRAINT fk_materials_origin_department_id
                REFERENCES departments(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS origin_teacher_id INTEGER NULL
                CONSTRAINT fk_materials_origin_teacher_id
                REFERENCES teachers(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS origin_group_code VARCHAR(40) NULL,
            ADD COLUMN IF NOT EXISTS centroid_embedding halfvec(1024) NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_materials_origin_department_id
            ON materials (origin_department_id)
            WHERE origin_department_id IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_materials_origin_teacher_id
            ON materials (origin_teacher_id)
            WHERE origin_teacher_id IS NOT NULL
        """
    )

    # 2. Очистка невалидных значений ДО добавления CHECK (с аудитом в лог миграции)
    bad_courses = bind.execute(
        sa.text(
            "SELECT id, course FROM materials "
            "WHERE course IS NOT NULL AND course NOT BETWEEN 1 AND 6 "
            "ORDER BY id"
        )
    ).fetchall()
    if bad_courses:
        logger.info(
            "M1: найдены невалидные materials.course (будут сброшены в NULL): %s",
            [(int(r[0]), int(r[1])) for r in bad_courses],
        )
    res_course = bind.execute(
        sa.text(
            "UPDATE materials SET course = NULL "
            "WHERE course IS NOT NULL AND course NOT BETWEEN 1 AND 6"
        )
    )
    logger.info("M1: очищено materials.course → NULL: %d строк", int(res_course.rowcount or 0))

    res_sem = bind.execute(
        sa.text(
            "UPDATE materials SET semester = NULL "
            "WHERE semester IS NOT NULL AND semester NOT BETWEEN 1 AND 12"
        )
    )
    logger.info("M1: очищено materials.semester → NULL: %d строк", int(res_sem.rowcount or 0))

    res_views = bind.execute(sa.text("UPDATE materials SET views = 0 WHERE views < 0"))
    logger.info("M1: исправлено materials.views < 0 → 0: %d строк", int(res_views.rowcount or 0))

    res_dl = bind.execute(sa.text("UPDATE materials SET downloads = 0 WHERE downloads < 0"))
    logger.info(
        "M1: исправлено materials.downloads < 0 → 0: %d строк", int(res_dl.rowcount or 0)
    )

    res_sz = bind.execute(sa.text("UPDATE material_files SET size = 0 WHERE size < 0"))
    logger.info(
        "M1: исправлено material_files.size < 0 → 0: %d строк", int(res_sz.rowcount or 0)
    )

    # 3. CHECK-ограничения на materials и material_files
    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS ck_materials_course,
            ADD CONSTRAINT ck_materials_course
                CHECK (course IS NULL OR (course BETWEEN 1 AND 6)),
            DROP CONSTRAINT IF EXISTS ck_materials_semester,
            ADD CONSTRAINT ck_materials_semester
                CHECK (semester IS NULL OR (semester BETWEEN 1 AND 12)),
            DROP CONSTRAINT IF EXISTS ck_materials_views_nonneg,
            ADD CONSTRAINT ck_materials_views_nonneg
                CHECK (views >= 0),
            DROP CONSTRAINT IF EXISTS ck_materials_downloads_nonneg,
            ADD CONSTRAINT ck_materials_downloads_nonneg
                CHECK (downloads >= 0)
        """
    )
    op.execute(
        """
        ALTER TABLE material_files
            DROP CONSTRAINT IF EXISTS ck_material_files_size_nonneg,
            ADD CONSTRAINT ck_material_files_size_nonneg
                CHECK (size >= 0)
        """
    )

    # 4. study_programs: связь с деревом знаний и удаление дубля ix_study_programs_code
    op.execute(
        """
        ALTER TABLE study_programs
            ADD COLUMN IF NOT EXISTS institute_id INTEGER NULL
                CONSTRAINT fk_study_programs_institute_id
                REFERENCES institutes(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS department_id INTEGER NULL
                CONSTRAINT fk_study_programs_department_id
                REFERENCES departments(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS program_embedding halfvec(1024) NULL,
            ADD COLUMN IF NOT EXISTS sync_status VARCHAR(16) NOT NULL DEFAULT 'pending',
            ADD COLUMN IF NOT EXISTS synced_at TIMESTAMPTZ NULL
        """
    )
    op.execute(
        """
        ALTER TABLE study_programs
            DROP CONSTRAINT IF EXISTS ck_study_programs_sync_status,
            ADD CONSTRAINT ck_study_programs_sync_status
                CHECK (sync_status IN ('pending', 'parsed', 'partial', 'no_docs', 'error'))
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_study_programs_institute ON study_programs (institute_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_study_programs_department ON study_programs (department_id)"
    )
    op.execute("DROP INDEX IF EXISTS ix_study_programs_code")

    # 5. study_groups.program_id
    op.execute(
        """
        ALTER TABLE study_groups
            ADD COLUMN IF NOT EXISTS program_id INTEGER NULL
                CONSTRAINT fk_study_groups_program_id
                REFERENCES study_programs(id) ON DELETE SET NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_study_groups_program_id
            ON study_groups (program_id)
            WHERE program_id IS NOT NULL
        """
    )

    # 6. subjects.scope_kind
    op.execute(
        """
        ALTER TABLE subjects
            ADD COLUMN IF NOT EXISTS scope_kind VARCHAR(20) NOT NULL DEFAULT 'unknown'
        """
    )
    op.execute(
        """
        ALTER TABLE subjects
            DROP CONSTRAINT IF EXISTS ck_subjects_scope_kind,
            ADD CONSTRAINT ck_subjects_scope_kind
                CHECK (scope_kind IN ('unknown', 'narrow_dept', 'multi_institute', 'university_core'))
        """
    )

    # 7. Новая таблица material_applicability (Проект C.1 §1.2)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS material_applicability (
            id              BIGSERIAL PRIMARY KEY,
            material_id     INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
            scope_type      VARCHAR(16) NOT NULL,
            institute_id    INTEGER NULL REFERENCES institutes(id) ON DELETE CASCADE,
            department_id   INTEGER NULL REFERENCES departments(id) ON DELETE CASCADE,
            program_id      INTEGER NULL REFERENCES study_programs(id) ON DELETE CASCADE,
            group_id        INTEGER NULL REFERENCES study_groups(id) ON DELETE CASCADE,
            match_kind      VARCHAR(28) NOT NULL,
            relevance_score REAL NOT NULL,
            source          VARCHAR(24) NOT NULL,
            computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_mat_app_scope_type
                CHECK (scope_type IN ('group', 'program', 'department', 'institute', 'general_mai')),
            CONSTRAINT ck_mat_app_match_kind
                CHECK (match_kind IN (
                    'exact_teacher',
                    'same_department',
                    'same_program',
                    'cross_institute_similar',
                    'general_mai'
                )),
            CONSTRAINT ck_mat_app_relevance_score
                CHECK (relevance_score >= 0.0 AND relevance_score <= 1.0),
            CONSTRAINT ck_mat_app_source
                CHECK (source IN ('origin', 'gst_rule', 'program_bge', 'manual_admin')),
            CONSTRAINT ck_mat_app_scope_target CHECK (
                (scope_type = 'institute'   AND institute_id  IS NOT NULL AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR
                (scope_type = 'department'  AND department_id IS NOT NULL AND institute_id  IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR
                (scope_type = 'program'     AND program_id    IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND group_id IS NULL) OR
                (scope_type = 'group'       AND group_id      IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND program_id IS NULL) OR
                (scope_type = 'general_mai' AND institute_id  IS NULL     AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL)
            )
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_mat_app_target_kind
            ON material_applicability (
                material_id, scope_type, institute_id, department_id, program_id, group_id, match_kind
            )
            NULLS NOT DISTINCT
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_inst_score
            ON material_applicability (institute_id, relevance_score DESC, material_id)
            WHERE scope_type = 'institute'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_dept_score
            ON material_applicability (department_id, relevance_score DESC, material_id)
            WHERE scope_type = 'department'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_prog_score
            ON material_applicability (program_id, relevance_score DESC, material_id)
            WHERE scope_type = 'program'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_group_score
            ON material_applicability (group_id, relevance_score DESC, material_id)
            WHERE scope_type = 'group'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_general
            ON material_applicability (material_id, relevance_score DESC)
            WHERE scope_type = 'general_mai'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_mat_app_source
            ON material_applicability (source, material_id)
        """
    )

    # 8. Новая таблица study_program_subjects (Проект C.1 §2.1)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS study_program_subjects (
            program_id           INTEGER NOT NULL REFERENCES study_programs(id) ON DELETE CASCADE,
            subject_id           INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            annotation_excerpt   TEXT NULL,
            annotation_embedding halfvec(1024) NULL,
            source_kind          VARCHAR(16) NOT NULL,
            source_url           VARCHAR(600) NULL,
            source_sha256        CHAR(64) NULL,
            is_core_general      BOOLEAN NOT NULL DEFAULT false,
            updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (program_id, subject_id),
            CONSTRAINT ck_sps_source_kind
                CHECK (source_kind IN ('annotation_pdf', 'ep_pdf', 'gst_inferred'))
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_sps_subject_id
            ON study_program_subjects (subject_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_sps_embed_hnsw
            ON study_program_subjects USING hnsw (annotation_embedding halfvec_cosine_ops)
            WITH (m = 16, ef_construction = 64)
            WHERE annotation_embedding IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS study_program_subjects")
    op.execute("DROP TABLE IF EXISTS material_applicability")

    op.execute(
        """
        ALTER TABLE subjects
            DROP CONSTRAINT IF EXISTS ck_subjects_scope_kind,
            DROP COLUMN IF EXISTS scope_kind
        """
    )

    op.execute("DROP INDEX IF EXISTS ix_study_groups_program_id")
    op.execute(
        """
        ALTER TABLE study_groups
            DROP CONSTRAINT IF EXISTS fk_study_groups_program_id,
            DROP COLUMN IF EXISTS program_id
        """
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_study_programs_code ON study_programs (code)"
    )
    op.execute("DROP INDEX IF EXISTS ix_study_programs_department")
    op.execute("DROP INDEX IF EXISTS ix_study_programs_institute")
    op.execute(
        """
        ALTER TABLE study_programs
            DROP CONSTRAINT IF EXISTS ck_study_programs_sync_status,
            DROP CONSTRAINT IF EXISTS fk_study_programs_department_id,
            DROP CONSTRAINT IF EXISTS fk_study_programs_institute_id,
            DROP COLUMN IF EXISTS synced_at,
            DROP COLUMN IF EXISTS sync_status,
            DROP COLUMN IF EXISTS program_embedding,
            DROP COLUMN IF EXISTS department_id,
            DROP COLUMN IF EXISTS institute_id
        """
    )

    op.execute(
        """
        ALTER TABLE material_files
            DROP CONSTRAINT IF EXISTS ck_material_files_size_nonneg
        """
    )
    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS ck_materials_downloads_nonneg,
            DROP CONSTRAINT IF EXISTS ck_materials_views_nonneg,
            DROP CONSTRAINT IF EXISTS ck_materials_semester,
            DROP CONSTRAINT IF EXISTS ck_materials_course
        """
    )
    op.execute("DROP INDEX IF EXISTS ix_materials_origin_teacher_id")
    op.execute("DROP INDEX IF EXISTS ix_materials_origin_department_id")
    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS fk_materials_origin_teacher_id,
            DROP CONSTRAINT IF EXISTS fk_materials_origin_department_id,
            DROP CONSTRAINT IF EXISTS fk_materials_origin_institute_id,
            DROP COLUMN IF EXISTS centroid_embedding,
            DROP COLUMN IF EXISTS origin_group_code,
            DROP COLUMN IF EXISTS origin_teacher_id,
            DROP COLUMN IF EXISTS origin_department_id,
            DROP COLUMN IF EXISTS origin_institute_id
        """
    )
