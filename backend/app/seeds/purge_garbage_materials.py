"""Удаление мусорных материалов и их чанков из RAG (аудит 12.12.2026).

Найдено в БД: материалы #145 и #146 — не учебный контент, а частотный словарь
словоформ («00047055 проверка * ПРОВЕРКА», «00008796 пехота *  »). Они попадали
в `document_chunks` (726 + 726 чанков) и засоряли ответы ИИ.

`materials.status` ограничен CHECK-ом (`processing|ready|failed`), статуса
`rejected` в схеме нет — поэтому выбранные строки **удаляются** вместе с
каскадом (`material_files`, `document_chunks`, `votes`) и объектами в MinIO.

Запуск (сначала dry-run, потом `--apply`):

    docker compose exec backend python -m app.seeds.purge_garbage_materials --ids 145,146
    docker compose exec backend python -m app.seeds.purge_garbage_materials --ids 145,146 --apply

Скрипт отказывается работать без явного `--ids`: «Учебный материал» — это ещё и
законный анонимный заголовок студенческих архивов, удалять по названию нельзя.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import text

from .. import storage
from ..config import settings
from ..db import SessionLocal

PREVIEW_SQL = text(
    "SELECT m.id, m.title, m.status, "
    "(SELECT count(*) FROM document_chunks c WHERE c.material_id = m.id) AS chunks, "
    "(SELECT count(*) FROM material_files f WHERE f.material_id = m.id) AS files "
    "FROM materials m WHERE m.id = ANY(:ids) ORDER BY m.id"
)
KEYS_SQL = text(
    "SELECT storage_key FROM material_files WHERE material_id = ANY(:ids)"
)
DELETE_SQL = text("DELETE FROM materials WHERE id = ANY(:ids)")


async def purge(ids: list[int], *, apply: bool = False) -> dict:
    async with SessionLocal() as session:
        preview = (
            await session.execute(PREVIEW_SQL, {"ids": ids})
        ).mappings().all()
        keys = (await session.execute(KEYS_SQL, {"ids": ids})).scalars().all()

        removed_objects = 0
        if apply:
            if keys:
                try:
                    bucket = storage.client()
                    for key in keys:
                        bucket.remove_object(settings.minio_bucket, key)
                        removed_objects += 1
                except Exception as exc:  # noqa: BLE001 — MinIO не должен блокировать чистку БД
                    print(f"WARNING: объекты в MinIO удалены не все: {exc}")
            await session.execute(DELETE_SQL, {"ids": ids})
            await session.commit()

    return {
        "found": [dict(row) for row in preview],
        "objects": len(keys),
        "removed_objects": removed_objects,
        "deleted": len(preview) if apply else 0,
    }


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Удаление мусорных материалов из RAG")
    parser.add_argument("--ids", required=True, help="id материалов через запятую")
    parser.add_argument("--apply", action="store_true", help="удалить (иначе dry-run)")
    args = parser.parse_args(argv)

    ids = [int(value) for value in args.ids.replace(" ", "").split(",") if value.strip()]
    if not ids:
        parser.error("--ids пуст")

    stats = await purge(ids, apply=args.apply)
    mode = "УДАЛЕНО" if args.apply else "DRY-RUN (ничего не изменено)"
    print(f"Чистка мусорных материалов: {mode}")
    for row in stats["found"]:
        print(
            f"  #{row['id']} · {row['status']} · чанков {row['chunks']}, "
            f"файлов {row['files']} · {str(row['title'])[:70]}"
        )
    if not stats["found"]:
        print("  Материалы не найдены — возможно, уже удалены.")
    print(f"Объектов в MinIO: {stats['objects']}, удалено объектов: {stats['removed_objects']}")
    if not args.apply and stats["found"]:
        print("Повторите с --apply, чтобы удалить строки, чанки и объекты.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
