"""W2-01 (M2): таблицы subject_aliases и subject_redirects (Проект C.2).

Линейная аддитивная миграция от `a1c1e4f7b201`. Legacy-поле `subjects.aliases`
сохраняется без изменений на переходный период.

Revision ID: a2c2e5f8b302
Revises: a1c1e4f7b201
Create Date: 2026-12-21 01:10:01
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "a2c2e5f8b302"
down_revision: Union[str, None] = "a1c1e4f7b201"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subject_aliases (
            id          BIGSERIAL PRIMARY KEY,
            subject_id  INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            alias       VARCHAR(255) NOT NULL,
            alias_norm  VARCHAR(255) NOT NULL,
            alias_type  VARCHAR(20) NOT NULL,
            priority    SMALLINT NOT NULL DEFAULT 100,
            created_by  VARCHAR(64) NOT NULL DEFAULT 'seed',
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_subject_aliases_type
                CHECK (alias_type IN ('slang', 'abbr', 'official_variant', 'typo')),
            CONSTRAINT ck_subject_aliases_priority
                CHECK (priority BETWEEN 0 AND 1000)
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_subject_aliases_norm
            ON subject_aliases (alias_norm)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_subject_aliases_norm_trgm
            ON subject_aliases USING gin (alias_norm gin_trgm_ops)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_subject_aliases_subject_id
            ON subject_aliases (subject_id, priority DESC)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subject_redirects (
            old_subject_id       INTEGER PRIMARY KEY,
            canonical_subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            old_name             VARCHAR(255) NULL,
            merged_at            TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_subject_redirects_canonical
            ON subject_redirects (canonical_subject_id)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS subject_redirects")
    op.execute("DROP TABLE IF EXISTS subject_aliases")
