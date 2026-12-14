"""Фаза 18: поля двухуровневого автохила у материалов.

* `heal_retry_count` — счётчик попыток быстрого автохила (0..3, CHECK);
* `markup_quality` — признак качества разметки (`clean` | `dirty` | `unknown`);
* индекс `(markup_quality, heal_retry_count)` для выборки грязных записей.

Revision ID: c7d2e9f4a1b8
Revises: b4e8d2f6a1c3
"""
from alembic import op
import sqlalchemy as sa

revision = "c7d2e9f4a1b8"
down_revision = "b4e8d2f6a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "materials",
        sa.Column(
            "heal_retry_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "materials",
        sa.Column(
            "markup_quality",
            sa.String(length=16),
            nullable=False,
            server_default="unknown",
        ),
    )
    op.create_check_constraint(
        "ck_materials_heal_retry",
        "materials",
        "heal_retry_count >= 0 AND heal_retry_count <= 3",
    )
    op.create_check_constraint(
        "ck_materials_markup_quality",
        "materials",
        "markup_quality IN ('clean', 'dirty', 'unknown')",
    )
    op.create_index(
        "ix_materials_autoheal",
        "materials",
        ["markup_quality", "heal_retry_count"],
    )
    # Уже размеченные и готовые материалы не гоняем через LLM повторно.
    op.execute(
        "UPDATE materials SET markup_quality = 'clean' "
        "WHERE status = 'ready' AND subject_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_index("ix_materials_autoheal", table_name="materials")
    op.drop_constraint("ck_materials_markup_quality", "materials", type_="check")
    op.drop_constraint("ck_materials_heal_retry", "materials", type_="check")
    op.drop_column("materials", "markup_quality")
    op.drop_column("materials", "heal_retry_count")
