"""Идемпотентная цензура 3 тыс. отзывов `teacher_reviews` (Пакет C, Контур 2).

Запуск (в контейнере `backend`):

    python -m app.seeds.censor_teacher_reviews             # dry-run (по умолчанию)
    python -m app.seeds.censor_teacher_reviews --apply     # записать изменения
    python -m app.seeds.censor_teacher_reviews --show 0    # показать все примеры

Правила:
* `hard_block` (реклама, 18+, угрозы, наркотики, казино, экстремизм) →
  `moderation_status='rejected'` (мягкое скрытие: строка, оценка и дата
  остаются в БД, публичная выдача `GET /teachers/{id}` и досье фильтруют
  `approved`);
* жёсткий блок внутри явной цитаты («…»/«…») отзыв не скрывает — это цитата
  преподавателя/фольклор сайта, а не контент автора (мат внутри всё равно
  маскируется);
* мат в остальном отзыве → `censor_mask` (`[***]`), при этом оценка и полезная
  критика преподавателя сохраняются;
* подозрительные ссылки (`t.me`, сокращатели) отзыв не скрывают: контакты и
  ссылки маскируются `privacy.mask_contacts` на публичной выдаче.

Повторный запуск идемпотентен: уже скрытые (`rejected`) строки пропускаются,
замаскированный текст больше не меняется → повторный dry-run показывает 0.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..services.censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    censor_mask,
    check_text,
    hard_block_subcategory,
)

#: Явные цитаты в отзывах (фольклор/цитаты преподавателей): жёсткий блок
#: внутри кавычек не скрывает содержательный отзыв (мат всё равно маскируется).
_QUOTED_RE = re.compile(
    r"«[^«»]{1,1500}»|\"[^\"]{1,1500}\"|“[^“”]{1,1500}”|„[^„“”]{1,600}[“”]"
)


def _strip_quotes(raw: str) -> str:
    return _QUOTED_RE.sub(" ", str(raw or ""))

ALL_REVIEWS_SQL = (
    "SELECT id, teacher_id, raw_text, moderation_status "
    "FROM teacher_reviews ORDER BY id"
)

HIDE_SQL = (
    "UPDATE teacher_reviews SET moderation_status = 'rejected' "
    "WHERE id = ANY(:ids)"
)
MASK_SQL = "UPDATE teacher_reviews SET raw_text = :new WHERE id = :id"
REFRESH_TEACHER_SQL = """
UPDATE teachers t
SET reviews_count = COALESCE(r.cnt, 0),
    reviews_hash = r.calc,
    updated_at = now()
FROM (
    SELECT count(*) AS cnt,
           md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
    FROM teacher_reviews
    WHERE teacher_id = :tid
      AND moderation_status = 'approved'
) r
WHERE t.id = :tid
"""
STATUS_SQL = (
    "SELECT moderation_status, count(*) FROM teacher_reviews GROUP BY 1 ORDER BY 1"
)


async def collect(
    db: AsyncSession,
) -> tuple[
    list[tuple[int, int, str, str, str]],
    list[tuple[int, int, str, str]],
    int,
    int,
]:
    """Возвращает `(hide, mask, skipped_rejected, total)`."""
    rows = (await db.execute(text(ALL_REVIEWS_SQL))).all()
    hide: list[tuple[int, int, str, str, str]] = []
    mask: list[tuple[int, int, str, str]] = []
    skipped_rejected = 0
    for row in rows:
        if str(row.moderation_status or "approved") == "rejected":
            skipped_rejected += 1
            continue
        raw = str(row.raw_text or "")
        verdict = check_text(raw, mask_profanity=True)
        if verdict.action == ACTION_REJECT:
            outside = check_text(_strip_quotes(raw), mask_profanity=True)
            if outside.action == ACTION_REJECT:
                category = hard_block_subcategory(verdict)
                hide.append(
                    (int(row.id), int(row.teacher_id), verdict.action, category, raw)
                )
                continue
            # Жёсткий блок только внутри явной цитаты — не скрываем, но мат прячем.
            masked = censor_mask(raw)
            if masked != raw:
                mask.append((int(row.id), int(row.teacher_id), raw, masked))
            continue
        if verdict.action == ACTION_PENDING:
            # Подозрительные ссылки в отзывах: контакты/ссылки и так маскируются
            # `privacy.mask_contacts` на публичной выдаче, отзыв не скрываем.
            continue
        if verdict.action == "mask" and verdict.cleaned_text != raw:
            mask.append((int(row.id), int(row.teacher_id), raw, verdict.cleaned_text))
    return hide, mask, skipped_rejected, len(rows)


async def apply(
    db: AsyncSession,
    hide: list[tuple[int, int, str, str, str]],
    mask: list[tuple[int, int, str, str]],
) -> tuple[int, int]:
    """Применяет скрытие и маскирование; возвращает `(hidden, masked)`."""
    hidden = 0
    masked = 0
    if hide:
        ids = [item[0] for item in hide]
        result = await db.execute(text(HIDE_SQL), {"ids": ids})
        hidden = int(result.rowcount or 0)
    for review_id, _teacher_id, _old, new in mask:
        result = await db.execute(text(MASK_SQL), {"new": new, "id": review_id})
        masked += int(result.rowcount or 0)
    teacher_ids = sorted({item[1] for item in hide} | {item[1] for item in mask})
    for teacher_id in teacher_ids:
        await db.execute(text(REFRESH_TEACHER_SQL), {"tid": teacher_id})
    await db.commit()
    return hidden, masked


async def _status_counts(db: AsyncSession) -> dict[str, int]:
    rows = (await db.execute(text(STATUS_SQL))).all()
    return {str(name): int(count) for name, count in rows}


def _limit(items: list, show: int) -> int:
    return len(items) if show <= 0 else min(show, len(items))


def _print_examples(
    hide: list[tuple[int, int, str, str, str]],
    mask: list[tuple[int, int, str, str]],
    show: int,
) -> None:
    for review_id, teacher_id, _action, category, raw in hide[:_limit(hide, show)]:
        verdict = check_text(raw, mask_profanity=True)
        rules = [(item.rule, item.fragment) for item in verdict.matches[:5]]
        print(f"  [HIDE #{review_id} teacher={teacher_id} {category}] rules={rules}")
        print(f"    текст: {raw[:200]!r}")
    for review_id, teacher_id, old, new in mask[:_limit(mask, show)]:
        verdict = check_text(old, mask_profanity=True)
        rules = [(item.rule, item.fragment) for item in verdict.matches[:5]]
        print(f"  [MASK #{review_id} teacher={teacher_id}] rules={rules}")
        print(f"    было:  {old[:200]!r}")
        print(f"    стало: {new[:200]!r}")


async def _run(args) -> int:
    async with SessionLocal() as db:
        before = await _status_counts(db)
        hide, mask, skipped_rejected, total = await collect(db)
        categories = Counter(item[3] for item in hide)
        print(f"teacher_reviews всего: {total}; уже скрыто (rejected): {skipped_rejected}")
        print(f"статусы до: {before}")
        print(
            f"к скрытию (rejected): {len(hide)} {dict(categories)}; "
            f"к маскированию мата: {len(mask)}"
        )
        _print_examples(hide, mask, int(args.show))
        if not hide and not mask:
            print("изменений нет (идемпотентно)")
            return 0
        if not args.apply:
            print("dry-run: изменения не записаны (добавьте --apply)")
            return 0
        hidden, masked = await apply(db, hide, mask)
        after = await _status_counts(db)
        print(f"применено: скрыто {hidden}, замаскировано {masked}")
        print(f"статусы после: {after}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Цензура teacher_reviews (Пакет C)")
    parser.add_argument("--apply", action="store_true", help="записать изменения")
    parser.add_argument(
        "--show", type=int, default=100, help="сколько примеров печатать (0 — все)"
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

