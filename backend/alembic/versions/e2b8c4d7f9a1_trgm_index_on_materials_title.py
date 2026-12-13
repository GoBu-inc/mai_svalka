"""trgm index on materials.title (+ pg_trgm extension)

Revision ID: e2b8c4d7f9a1
Revises: a7c4e1f8b2d6
Create Date: 2026-12-13 14:10:00.000000

Фаза 10 (M-6): поиск по каталогу опирается на индексируемый `search_tsv` плюс
один `ILIKE` по `title`. Без `pg_trgm` такой `ILIKE '%слово%'` всегда seq-scan;
GIN-индекс `gin_trgm_ops` держит поиск быстрым и на 2–3+ тыс. материалов.
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2b8c4d7f9a1"
down_revision: Union[str, None] = "a7c4e1f8b2d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_title_trgm "
        "ON materials USING gin (title gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_materials_teacher_trgm "
        "ON materials USING gin (teacher gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_materials_teacher_trgm")
    op.execute("DROP INDEX IF EXISTS ix_materials_title_trgm")
