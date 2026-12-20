"""W2-01 (P1-12): 16 недостающих ведущих FK-индексов и каскады anonymous_users.

Линейная аддитивная миграция от `a4c4e7f0b504`:
- создаёт ведущие индексы для всех 16 ранее неиндексированных FK из Раздела 4.1;
- заменяет `NO ACTION` на 4 FK к `anonymous_users(token_hash)`:
  nullable (`materials.uploader_hash`, `posts.author_hash`, `threads.author_hash`) → `ON DELETE SET NULL`,
  NOT NULL (`votes.token_hash`) → `ON DELETE CASCADE`.

Revision ID: a5c5e8f1b605
Revises: a4c4e7f0b504
Create Date: 2026-12-21 01:10:04
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "a5c5e8f1b605"
down_revision: Union[str, None] = "a4c4e7f0b504"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FK_INDEX_DDLS: tuple[tuple[str, str], ...] = (
    ("ix_votes_material_id", "CREATE INDEX IF NOT EXISTS ix_votes_material_id ON votes (material_id)"),
    (
        "ix_gst_teacher_id",
        "CREATE INDEX IF NOT EXISTS ix_gst_teacher_id ON group_subject_teachers (teacher_id) WHERE teacher_id IS NOT NULL",
    ),
    (
        "ix_teachers_department_id",
        "CREATE INDEX IF NOT EXISTS ix_teachers_department_id ON teachers (department_id) WHERE department_id IS NOT NULL",
    ),
    (
        "ix_queue_material_id",
        "CREATE INDEX IF NOT EXISTS ix_queue_material_id ON scraped_items_queue (material_id) WHERE material_id IS NOT NULL",
    ),
    (
        "ix_queue_run_id",
        "CREATE INDEX IF NOT EXISTS ix_queue_run_id ON scraped_items_queue (run_id) WHERE run_id IS NOT NULL",
    ),
    (
        "ix_knowledge_articles_source_id",
        "CREATE INDEX IF NOT EXISTS ix_knowledge_articles_source_id ON knowledge_articles (source_id) WHERE source_id IS NOT NULL",
    ),
    (
        "ix_anon_profiles_institute_id",
        "CREATE INDEX IF NOT EXISTS ix_anon_profiles_institute_id ON anon_profiles (institute_id) WHERE institute_id IS NOT NULL",
    ),
    (
        "ix_materials_uploader_hash",
        "CREATE INDEX IF NOT EXISTS ix_materials_uploader_hash ON materials (uploader_hash) WHERE uploader_hash IS NOT NULL",
    ),
    (
        "ix_posts_author_hash",
        "CREATE INDEX IF NOT EXISTS ix_posts_author_hash ON posts (author_hash) WHERE author_hash IS NOT NULL",
    ),
    (
        "ix_threads_author_hash",
        "CREATE INDEX IF NOT EXISTS ix_threads_author_hash ON threads (author_hash) WHERE author_hash IS NOT NULL",
    ),
    (
        "ix_tg_messages_queue_item_id",
        "CREATE INDEX IF NOT EXISTS ix_tg_messages_queue_item_id ON telegram_messages (queue_item_id) WHERE queue_item_id IS NOT NULL",
    ),
    (
        "ix_upload_prefs_group_id",
        "CREATE INDEX IF NOT EXISTS ix_upload_prefs_group_id ON upload_prefs (group_id) WHERE group_id IS NOT NULL",
    ),
    (
        "ix_upload_prefs_institute_id",
        "CREATE INDEX IF NOT EXISTS ix_upload_prefs_institute_id ON upload_prefs (institute_id) WHERE institute_id IS NOT NULL",
    ),
    (
        "ix_upload_prefs_subject_id",
        "CREATE INDEX IF NOT EXISTS ix_upload_prefs_subject_id ON upload_prefs (subject_id) WHERE subject_id IS NOT NULL",
    ),
    (
        "ix_web_sources_default_institute_id",
        "CREATE INDEX IF NOT EXISTS ix_web_sources_default_institute_id ON web_sources (default_institute_id) WHERE default_institute_id IS NOT NULL",
    ),
    (
        "ix_web_sources_default_subject_id",
        "CREATE INDEX IF NOT EXISTS ix_web_sources_default_subject_id ON web_sources (default_subject_id) WHERE default_subject_id IS NOT NULL",
    ),
)


def upgrade() -> None:
    for _name, ddl in _FK_INDEX_DDLS:
        op.execute(ddl)

    # Политики ON DELETE для 4 FK на anonymous_users(token_hash)
    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS materials_uploader_hash_fkey,
            ADD CONSTRAINT materials_uploader_hash_fkey
                FOREIGN KEY (uploader_hash) REFERENCES anonymous_users(token_hash)
                ON DELETE SET NULL
        """
    )
    op.execute(
        """
        ALTER TABLE posts
            DROP CONSTRAINT IF EXISTS posts_author_hash_fkey,
            ADD CONSTRAINT posts_author_hash_fkey
                FOREIGN KEY (author_hash) REFERENCES anonymous_users(token_hash)
                ON DELETE SET NULL
        """
    )
    op.execute(
        """
        ALTER TABLE threads
            DROP CONSTRAINT IF EXISTS threads_author_hash_fkey,
            ADD CONSTRAINT threads_author_hash_fkey
                FOREIGN KEY (author_hash) REFERENCES anonymous_users(token_hash)
                ON DELETE SET NULL
        """
    )
    op.execute(
        """
        ALTER TABLE votes
            DROP CONSTRAINT IF EXISTS votes_token_hash_fkey,
            ADD CONSTRAINT votes_token_hash_fkey
                FOREIGN KEY (token_hash) REFERENCES anonymous_users(token_hash)
                ON DELETE CASCADE
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE votes
            DROP CONSTRAINT IF EXISTS votes_token_hash_fkey,
            ADD CONSTRAINT votes_token_hash_fkey
                FOREIGN KEY (token_hash) REFERENCES anonymous_users(token_hash)
        """
    )
    op.execute(
        """
        ALTER TABLE threads
            DROP CONSTRAINT IF EXISTS threads_author_hash_fkey,
            ADD CONSTRAINT threads_author_hash_fkey
                FOREIGN KEY (author_hash) REFERENCES anonymous_users(token_hash)
        """
    )
    op.execute(
        """
        ALTER TABLE posts
            DROP CONSTRAINT IF EXISTS posts_author_hash_fkey,
            ADD CONSTRAINT posts_author_hash_fkey
                FOREIGN KEY (author_hash) REFERENCES anonymous_users(token_hash)
        """
    )
    op.execute(
        """
        ALTER TABLE materials
            DROP CONSTRAINT IF EXISTS materials_uploader_hash_fkey,
            ADD CONSTRAINT materials_uploader_hash_fkey
                FOREIGN KEY (uploader_hash) REFERENCES anonymous_users(token_hash)
        """
    )

    for name, _ddl in reversed(_FK_INDEX_DDLS):
        op.execute(f"DROP INDEX IF EXISTS {name}")
