"""Пакет C: статусы модерации форума (`threads`/`posts`) и отзывов (`teacher_reviews`).

Revision ID: e5c2a9f7d1b3
Revises: c7d2e9f4a1b8

Что добавляется:
* `threads.moderation_status` и `posts.moderation_status`
  (`pending|approved|rejected`, default `approved` для исторических строк):
  публичная выдача форума показывает только `approved`, подозрительные
  сообщения со ссылками попадают в `pending` до решения админа;
* `teacher_reviews.moderation_status` (`approved` по умолчанию,
  `rejected` = скрытый отзыв с запрещённым контентом; публичная выдача
  `GET /teachers/{id}` и досье фильтруют `rejected`).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5c2a9f7d1b3"
down_revision: Union[str, None] = "c7d2e9f4a1b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATUS_CHECK = "moderation_status IN ('pending', 'approved', 'rejected')"


def upgrade() -> None:
    for table, index_name in (
        ("threads", "ix_threads_moderation_status"),
        ("posts", "ix_posts_moderation_status"),
        ("teacher_reviews", "ix_teacher_reviews_moderation_status"),
    ):
        op.add_column(
            table,
            sa.Column(
                "moderation_status",
                sa.String(length=16),
                nullable=False,
                server_default="approved",
            ),
        )
        op.create_check_constraint(f"ck_{table}_moderation_status", table, _STATUS_CHECK)
        op.create_index(index_name, table, ["moderation_status"], unique=False)


def downgrade() -> None:
    for table, index_name in (
        ("teacher_reviews", "ix_teacher_reviews_moderation_status"),
        ("posts", "ix_posts_moderation_status"),
        ("threads", "ix_threads_moderation_status"),
    ):
        op.drop_index(index_name, table_name=table)
        op.drop_constraint(f"ck_{table}_moderation_status", table, type_="check")
        op.drop_column(table, "moderation_status")
