"""Идемпотентная правка `materials.type` по названию (аудит 12.12.2026, P1-1/P1-2).

Зачем: LLM-классификатор регулярно путал «Реферат …» с курсовой и оставлял
«Лабораторные работы …» в `other`. Правила — `app.services.material_types.
infer_type_from_title()`; здесь только применение к уже залитым строкам.

Запуск (сначала dry-run, потом осознанно `--apply`):

    docker compose exec backend python -m app.seeds.fix_material_types
    docker compose exec backend python -m app.seeds.fix_material_types --apply
    docker compose exec backend python -m app.seeds.fix_material_types --ids 178,179 --apply

Скрипт ничего не удаляет и не меняет названия — только `type`. Повторный запуск
безопасен: если по названию тип не определяется, строка не трогается.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import text

from ..db import SessionLocal
from ..services.material_types import infer_type_from_title

SELECT_SQL = "SELECT id, title, type FROM materials{where} ORDER BY id"
UPDATE_SQL = text("UPDATE materials SET type = :type WHERE id = :id")


async def fix_types(ids: list[int] | None = None, *, apply: bool = False) -> dict:
    """Возвращает статистику переходов `было → стало` для отчёта."""
    where = " WHERE id = ANY(:ids)" if ids else ""
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                text(SELECT_SQL.format(where=where)), {"ids": ids} if ids else {}
            )
        ).mappings().all()

        transitions: dict[str, int] = {}
        planned: list[tuple[int, str, str, str]] = []
        for row in rows:
            target = infer_type_from_title(row["title"])
            current = row["type"] or "other"
            if not target or target == current:
                continue
            planned.append((int(row["id"]), row["title"], current, target))
            key = f"{current} → {target}"
            transitions[key] = transitions.get(key, 0) + 1

        if apply:
            for material_id, _title, _current, target in planned:
                await session.execute(UPDATE_SQL, {"type": target, "id": material_id})
            await session.commit()

    return {
        "scanned": len(rows),
        "planned": len(planned),
        "applied": len(planned) if apply else 0,
        "transitions": transitions,
        "items": planned,
    }


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Правка типов материалов по названию")

    parser.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument(
        "--ids", default="", help="список id через запятую (по умолчанию все материалы)"
    )
    args = parser.parse_args(argv)

    ids = [int(value) for value in args.ids.replace(" ", "").split(",") if value.strip()]
    stats = await fix_types(ids or None, apply=args.apply)

    mode = "ПРИМЕНЕНО" if args.apply else "DRY-RUN (ничего не изменено)"
    print(f"Типы материалов: {mode}")
    print(f"Просмотрено строк: {stats['scanned']}, к правке: {stats['planned']}")
    for transition, count in sorted(stats["transitions"].items()):
        print(f"  {transition}: {count}")
    for material_id, title, current, target in stats["items"][:40]:
        print(f"  #{material_id}: {current} → {target} · {title[:80]}")
    if stats["planned"] > 40:
        print(f"  … и ещё {stats['planned'] - 40}")
    if not args.apply and stats["planned"]:
        print("Повторите с --apply, чтобы записать изменения.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
