"""Фаза F.3 (M2): Центр источников (tracked_repositories, tg_dialog_candidates), source_url и поля бота.

Revision ID: c8d9e0f1a223
Revises: b7c8d9e0f112
Create Date: 2026-12-27 01:20:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c8d9e0f1a223"
down_revision: Union[str, None] = "b7c8d9e0f112"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. materials.source_url + backfill строго для не-telethon HTTP-источников.
    op.add_column("materials", sa.Column("source_url", sa.String(length=1000), nullable=True))
    op.execute(
        """
        UPDATE materials m
        SET source_url = LEFT(q.url, 1000)
        FROM scraped_items_queue q
        JOIN web_sources s ON s.id = q.source_id
        WHERE q.material_id = m.id
          AND m.source_url IS NULL
          AND s.adapter_name <> 'telethon'
          AND q.url ~ '^https?://'
        """
    )

    # 2. material_files.telegram_file_id (резерв под L2-кэш бота в Фазе F.5).
    op.add_column(
        "material_files",
        sa.Column("telegram_file_id", sa.String(length=256), nullable=True),
    )

    # 3. web_sources.{display_title, tg_username, tg_topic_id} + backfill.
    op.add_column("web_sources", sa.Column("display_title", sa.String(length=300), nullable=True))
    op.add_column("web_sources", sa.Column("tg_username", sa.String(length=100), nullable=True))
    op.add_column("web_sources", sa.Column("tg_topic_id", sa.Integer(), nullable=True))
    op.execute(
        r"""
        UPDATE web_sources
        SET
            tg_username = CASE
                WHEN source_type = 'telegram' THEN NULLIF(
                    CASE
                        WHEN lower(COALESCE(
                            NULLIF(substring(COALESCE(chat_ref, '') from '^@([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(chat_ref, '') from 't\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(chat_ref, '') from 'telegram\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(base_url, '') from 't\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(base_url, '') from 'telegram\.me/([A-Za-z0-9_]+)'), ''),
                            ''
                        )) IN ('joinchat', 'c', 's') THEN ''
                        ELSE LEFT(COALESCE(
                            NULLIF(substring(COALESCE(chat_ref, '') from '^@([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(chat_ref, '') from 't\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(chat_ref, '') from 'telegram\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(base_url, '') from 't\.me/([A-Za-z0-9_]+)'), ''),
                            NULLIF(substring(COALESCE(base_url, '') from 'telegram\.me/([A-Za-z0-9_]+)'), ''),
                            ''
                        ), 100)
                    END,
                    ''
                )
                ELSE tg_username
            END,
            display_title = COALESCE(
                display_title,
                LEFT(
                    CASE
                        WHEN source_type = 'telegram' THEN COALESCE(
                            NULLIF(btrim(regexp_replace(name, '^TG\x3a\s*@?', '')), ''),
                            name
                        )
                        ELSE name
                    END,
                    300
                )
            )
        """
    )

    # 4. Таблица tracked_repositories + backfill из seed_repos, discovered_sources и scraped_items_queue.
    op.create_table(
        "tracked_repositories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("web_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("html_url", sa.String(length=600), nullable=False),
        sa.Column("default_branch", sa.String(length=100), nullable=True),
        sa.Column("last_commit_sha", sa.String(length=64), nullable=True),
        sa.Column("etag", sa.String(length=300), nullable=True),
        sa.Column("last_status", sa.String(length=24), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("files_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_ingested", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pending_files_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("institute_number", sa.SmallInteger(), nullable=True),
        sa.Column("is_seed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_crawled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("provider IN ('github', 'gitlab')", name="ck_tracked_repos_provider"),
    )
    op.create_index("ix_tracked_repos_source_id", "tracked_repositories", ["source_id"], unique=False)
    op.execute(
        "CREATE UNIQUE INDEX uq_tracked_repos_provider_name "
        "ON tracked_repositories (provider, lower(full_name))"
    )

    op.execute(
        r"""
        INSERT INTO tracked_repositories (source_id, provider, full_name, html_url, is_seed, is_active)
        SELECT
            s.id,
            'github',
            LEFT(btrim(elem), 255),
            LEFT('https://github.com/' || btrim(elem), 600),
            true,
            s.is_active
        FROM web_sources s
        CROSS JOIN LATERAL jsonb_array_elements_text(s.config_json->'seed_repos') AS elem
        WHERE s.adapter_name = 'github_mai'
          AND jsonb_typeof(s.config_json->'seed_repos') = 'array'
          AND btrim(elem) ~ '^[^/?#]+/[^/?#]+$'
        ON CONFLICT (provider, lower(full_name)) DO NOTHING
        """
    )
    op.execute(
        r"""
        WITH gh_source AS (
            SELECT id, is_active
            FROM web_sources
            WHERE adapter_name = 'github_mai'
            ORDER BY id
            LIMIT 1
        ),
        parsed AS (
            SELECT DISTINCT ON (lower(repo_name))
                repo_name
            FROM (
                SELECT COALESCE(
                    NULLIF(substring(COALESCE(url, '') from '^https?://github\.com/([^/?#]+/[^/?#]+)'), ''),
                    identifier
                ) AS repo_name
                FROM discovered_sources
                WHERE source_type = 'github' AND status = 'approved'
            ) t
            WHERE repo_name ~ '^[^/?#]+/[^/?#]+$'
            ORDER BY lower(repo_name), repo_name
        )
        INSERT INTO tracked_repositories (source_id, provider, full_name, html_url, is_seed, is_active)
        SELECT
            gs.id,
            'github',
            LEFT(p.repo_name, 255),
            LEFT('https://github.com/' || p.repo_name, 600),
            false,
            gs.is_active
        FROM parsed p
        CROSS JOIN gh_source gs
        ON CONFLICT (provider, lower(full_name)) DO NOTHING
        """
    )
    op.execute(
        r"""
        WITH gh_source AS (
            SELECT id, is_active
            FROM web_sources
            WHERE adapter_name = 'github_mai'
            ORDER BY id
            LIMIT 1
        ),
        parsed AS (
            SELECT DISTINCT ON (lower(repo_name))
                repo_name
            FROM (
                SELECT CASE
                    WHEN url ~ '^https?://raw\.githubusercontent\.com/' THEN substring(
                        url from '^https?://raw\.githubusercontent\.com/([^/?#]+/[^/?#]+)'
                    )
                    ELSE substring(
                        url from '^https?://github\.com/([^/?#]+/[^/?#]+)'
                    )
                END AS repo_name
                FROM scraped_items_queue
                WHERE url ~ '^https?://raw\.githubusercontent\.com/'
                   OR url ~ '^https?://github\.com/'
            ) t
            WHERE repo_name ~ '^[^/?#]+/[^/?#]+$'
            ORDER BY lower(repo_name), repo_name
        )
        INSERT INTO tracked_repositories (source_id, provider, full_name, html_url, is_seed, is_active)
        SELECT
            gs.id,
            'github',
            LEFT(p.repo_name, 255),
            LEFT('https://github.com/' || p.repo_name, 600),
            false,
            gs.is_active
        FROM parsed p
        CROSS JOIN gh_source gs
        ON CONFLICT (provider, lower(full_name)) DO NOTHING
        """
    )

    # 5. Таблица tg_dialog_candidates.
    op.create_table(
        "tg_dialog_candidates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tg_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("topic_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("topic_title", sa.String(length=300), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("tg_username", sa.String(length=100), nullable=True),
        sa.Column("participants_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_forum", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "source_id",
            sa.Integer(),
            sa.ForeignKey("web_sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "synced_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "kind IN ('channel', 'megagroup', 'group')",
            name="ck_tg_dialog_candidates_kind",
        ),
    )
    op.create_index(
        "ix_tg_dialog_candidates_source_id", "tg_dialog_candidates", ["source_id"], unique=False
    )
    op.create_index(
        "uq_tg_dialog_chat_topic",
        "tg_dialog_candidates",
        ["tg_chat_id", "topic_id"],
        unique=True,
    )

    # 6. Расширение ck_discovered_source_type ('gitlab').
    op.execute("ALTER TABLE discovered_sources DROP CONSTRAINT IF EXISTS ck_discovered_source_type")
    op.execute(
        "ALTER TABLE discovered_sources ADD CONSTRAINT ck_discovered_source_type "
        "CHECK (source_type IN ('telegram', 'github', 'gitlab', 'website', 'cloud_folder'))"
    )

    # 7. Восстановление ведущего FK-индекса на material_applicability(program_id).
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_mat_app_program_id "
        "ON material_applicability (program_id) WHERE program_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_mat_app_program_id")
    op.execute("DELETE FROM discovered_sources WHERE source_type = 'gitlab'")
    op.execute("ALTER TABLE discovered_sources DROP CONSTRAINT IF EXISTS ck_discovered_source_type")
    op.execute(
        "ALTER TABLE discovered_sources ADD CONSTRAINT ck_discovered_source_type "
        "CHECK (source_type IN ('telegram', 'github', 'website', 'cloud_folder'))"
    )

    op.drop_index("uq_tg_dialog_chat_topic", table_name="tg_dialog_candidates")
    op.drop_index("ix_tg_dialog_candidates_source_id", table_name="tg_dialog_candidates")
    op.drop_table("tg_dialog_candidates")

    op.execute("DROP INDEX IF EXISTS uq_tracked_repos_provider_name")
    op.drop_index("ix_tracked_repos_source_id", table_name="tracked_repositories")
    op.drop_table("tracked_repositories")

    op.drop_column("web_sources", "tg_topic_id")
    op.drop_column("web_sources", "tg_username")
    op.drop_column("web_sources", "display_title")

    op.drop_column("material_files", "telegram_file_id")
    op.drop_column("materials", "source_url")
