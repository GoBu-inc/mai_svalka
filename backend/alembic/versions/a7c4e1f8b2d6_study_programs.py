"""study programs reference table

Revision ID: a7c4e1f8b2d6
Revises: f3a7c1d9e5b2
Create Date: 2026-12-13 18:00:00.000000

Фаза 7D-1: справочник образовательных программ МАИ
(`https://mai.ru/sveden/education/obrazovanie_5/`, 1 960 строк).

* `study_programs` — код, название, уровень, форма обучения и прямые ссылки
  на PDF (`Description_*`, `EP_*`, `Annotations_*`, `EGr_*`) в jsonb-массивах;
* уникальный ключ `(code, name, level, form)` — идемпотентный upsert из
  `python -m scraper sync-sveden-programs`;
* никакие PDF не скачиваются: таблица хранит только карту документов.

Миграция только создаёт таблицу — данные заливает CLI-синхронизатор.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a7c4e1f8b2d6"
down_revision: Union[str, None] = "f3a7c1d9e5b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "study_programs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=400), nullable=False),
        sa.Column("level", sa.String(length=120), nullable=False),
        sa.Column("form", sa.String(length=60), nullable=False),
        sa.Column("description_url", sa.String(length=600), nullable=True),
        sa.Column(
            "curriculum_urls",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "annotations_urls",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("schedule_graph_url", sa.String(length=600), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("code", "name", "level", "form", name="uq_study_programs_key"),
    )
    op.create_index("ix_study_programs_code", "study_programs", ["code"])
    op.create_index("ix_study_programs_level", "study_programs", ["level"])


def downgrade() -> None:
    op.drop_index("ix_study_programs_level", table_name="study_programs")
    op.drop_index("ix_study_programs_code", table_name="study_programs")
    op.drop_table("study_programs")
