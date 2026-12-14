"""UGC: карантинная модерация, дедуп по dHash и «больше не спрашивать»

Revision ID: f2b7c9d1a4e6
Revises: e2b8c4d7f9a1
Create Date: 2026-12-14

Что добавляется:
* `materials.moderation_status` (`pending|approved|rejected`) с
  `server_default='approved'` — все 1015 исторических материалов и всё, что
  приходит от `scraper`, остаются опубликованными, а студенческие загрузки
  попадают в карантин (`pending`) до решения админа;
* `moderation_note` / `moderated_at` / `uploader_kind` — причина отказа, время
  решения и источник загрузки (`web`/`bot`/`scraper`);
* индекс `(moderation_status, created_at)` — очередь модерации и публичный
  каталог без seq scan;
* `material_phashes` — 64-битный dHash (hex) для перцептивного дедупа фото;
* `upload_prefs` — институт/группа/предмет по умолчанию и флаг `skip_prompts`
  для режима «Больше не спрашивать» (web и Telegram-бот).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f2b7c9d1a4e6"
down_revision: Union[str, None] = "e2b8c4d7f9a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- materials: карантинная модерация -----------------------------------
    op.add_column(
        "materials",
        sa.Column(
            "moderation_status",
            sa.String(length=20),
            nullable=False,
            server_default="approved",
        ),
    )
    op.add_column("materials", sa.Column("moderation_note", sa.Text(), nullable=True))
    op.add_column(
        "materials",
        sa.Column("moderated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("materials", sa.Column("uploader_kind", sa.String(length=20), nullable=True))
    op.create_check_constraint(
        "ck_materials_moderation_status",
        "materials",
        "moderation_status IN ('pending', 'approved', 'rejected')",
    )
    op.create_index(
        "ix_materials_moderation",
        "materials",
        ["moderation_status", "created_at"],
        unique=False,
    )

    # --- перцептивный дедуп фото --------------------------------------------
    op.create_table(
        "material_phashes",
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("phash", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("material_id"),
    )

    # --- «Больше не спрашивать» ---------------------------------------------
    op.create_table(
        "upload_prefs",
        sa.Column("owner_key", sa.String(length=80), nullable=False),
        sa.Column("institute_id", sa.Integer(), nullable=True),
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("skip_prompts", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["institute_id"], ["institutes.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["group_id"], ["study_groups.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("owner_key"),
    )


def downgrade() -> None:
    op.drop_table("upload_prefs")
    op.drop_table("material_phashes")
    op.drop_index("ix_materials_moderation", table_name="materials")
    op.drop_constraint("ck_materials_moderation_status", "materials", type_="check")
    op.drop_column("materials", "uploader_kind")
    op.drop_column("materials", "moderated_at")
    op.drop_column("materials", "moderation_note")
    op.drop_column("materials", "moderation_status")
