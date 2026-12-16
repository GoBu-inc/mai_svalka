"""Пакет E: уникальность `document_chunks(material_id, md5(content))`.

Найдено живым аудитом: при soft-time-limit/повторной доставке задачи Celery два
прогона индексации одного материала успевали вставить одинаковые чанки
(материал 2254 — 15 дублей). Уникальный индекс + `ON CONFLICT DO NOTHING`
в `worker._index_text` делают индексацию идемпотентной; миграция сначала
удаляет уже накопившиеся дубли (оставляет строку с эмбеддингом, иначе min(id)).

Revision ID: e9a4b6c2f1d3
Revises: d8f3a1c5e7b2
Create Date: 2026-12-16 20:30:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "e9a4b6c2f1d3"
down_revision: Union[str, None] = "d8f3a1c5e7b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM document_chunks dc
        USING (
            SELECT material_id, md5(content) AS content_md5, content,
                   (array_agg(id ORDER BY (embedding IS NULL), id))[1] AS keep_id
            FROM document_chunks
            GROUP BY material_id, md5(content), content
            HAVING count(*) > 1
        ) dup
        WHERE dc.material_id = dup.material_id
          AND md5(dc.content) = dup.content_md5
          AND dc.content = dup.content
          AND dc.id <> dup.keep_id
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_document_chunks_material_content_md5 "
        "ON document_chunks (material_id, md5(content))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_document_chunks_material_content_md5")
