"""Идемпотентная чистка `teacher_reviews.raw_text` от контактов и ПДн (Фаза 24 / F.2 `PII-011`).

Запуск (в контейнере `backend`):

    python -m app.seeds.sanitize_teacher_reviews            # dry-run
    python -m app.seeds.sanitize_teacher_reviews --apply    # записать

Что делает: отбирает отзывы по `SQL_CONTACT_PATTERN` и групповым/телефонным паттернам,
прогоняет через `sanitize_review_text` + `mask_contacts` и показывает diff в dry-run.
Повторный запуск ничего не меняет (идемпотентно).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..services.privacy import mask_contacts
from ..services.public_sanitize import sanitize_review_text

try:
    from mai_common.privacy_core import SQL_CONTACT_PATTERN
except ImportError:
    SQL_CONTACT_PATTERN = (
        r"(@[A-Za-z0-9_]{3,}|t\.me/|vk\.com/"
        r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|\+7[ (]?\d{3})"
    )

#: Группы, шифры МАИ и телефоны на 8-... (`PII-011`).
GROUP_PII_PATTERN = (
    r"(?:групп\w*\s+\d{3}|гр\.?\s*\d{3}"
    r"|[МMТTНH][0-9ОOоЗ3]{1,2}[ОOо0ВBвЗ3][-–—]\d{2,3}"
    r"|(?:^|[^0-9])8[\s\-()]?\d{3}[\s\-()]?\d{3})"
)

#: SQL-префильтр: контакты, ссылки, шифры групп и телефоны (`PII-011`).
REVIEW_PII_SQL = (
    "SELECT id, teacher_id, raw_text FROM teacher_reviews "
    "WHERE raw_text ~* :sql_contact_pattern "
    "OR raw_text ~* :group_pattern "
    "ORDER BY id"
)


async def collect(db: AsyncSession) -> list[tuple[int, int, str, str]]:
    """(review_id, teacher_id, old_text, new_text) для изменяемых отзывов."""
    rows = (
        await db.execute(
            text(REVIEW_PII_SQL),
            {
                "sql_contact_pattern": SQL_CONTACT_PATTERN,
                "group_pattern": GROUP_PII_PATTERN,
            },
        )
    ).all()
    changes: list[tuple[int, int, str, str]] = []
    for row in rows:
        old = row.raw_text or ""
        new = mask_contacts(sanitize_review_text(old))
        if new != old:
            changes.append((int(row.id), int(row.teacher_id), old, new))
    return changes


async def apply(db: AsyncSession, changes: list[tuple[int, int, str, str]]) -> int:
    """UPDATE только изменившихся записей (идемпотентно)."""
    for review_id, _teacher_id, _old, new in changes:
        await db.execute(
            text("UPDATE teacher_reviews SET raw_text = :new WHERE id = :id"),
            {"new": new, "id": review_id},
        )
    await db.commit()
    return len(changes)


async def _run(args) -> int:
    async with SessionLocal() as db:
        changes = await collect(db)
        print(f"teacher_reviews с контактами: требуют правок {len(changes)}")
        for review_id, teacher_id, old, new in changes[: args.show]:
            print(f"  [#{review_id} teacher={teacher_id}]")
            print(f"    было:  {old[:120]!r}")
            print(f"    стало: {new[:120]!r}")
        if not changes:
            return 0
        if not args.apply:
            print("dry-run: изменения не записаны (добавьте --apply)")
            return 0
        updated = await apply(db, changes)
        print(f"применено: обновлено отзывов {updated}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Санитайз teacher_reviews.raw_text")
    parser.add_argument("--apply", action="store_true", help="записать изменения (иначе dry-run)")
    parser.add_argument("--show", type=int, default=20, help="сколько примеров печатать")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
