"""W2-01 (M3): проекция subject_teachers и частичный индекс ix_materials_origin_inst_subj.

Линейная аддитивная миграция от `a2c2e5f8b302`.

Revision ID: a3c3e6f9b403
Revises: a2c2e5f8b302
Create Date: 2026-12-21 01:10:02
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "a3c3e6f9b403"
down_revision: Union[str, None] = "a2c2e5f8b302"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subject_teachers (
            subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (subject_id, teacher_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_subject_teachers_teacher_id
            ON subject_teachers (teacher_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_materials_origin_inst_subj
            ON materials (origin_institute_id, subject_id)
            WHERE moderation_status = 'approved'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_materials_origin_inst_subj")
    op.execute("DROP TABLE IF EXISTS subject_teachers")
