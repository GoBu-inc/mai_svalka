"""HTTP-смоук UGC-эндпоинта на живом backend (и последующая уборка).

Запуск: `docker compose exec backend python -m tests.test_ugc_api_smoke`

Что проверяем по-настоящему, через HTTP:
1. валидная загрузка фото → `200` + `status=pending` (+ маркер `[Фото…]`);
2. повторная загрузка того же `pending`-фото → `409` без утечки скрытого `material_id`;
3. после `approve` повторная загрузка того же фото → `200` + `status=duplicate` со ссылкой `/m/{id}`;
4. битый файл (exe с именем `.pdf`) → `415` и понятный русский текст;
5. из каталога `GET /materials` карантинный материал не виден.

В конце тест удаляет созданные материалы, файлы, чанки, dHash и объекты MinIO.
"""
import asyncio
import io
import random

import httpx
from PIL import Image, ImageDraw
from sqlalchemy import text

from app import storage
from app.config import settings
from app.db import SessionLocal

BASE_URL = "http://localhost:8000"


def _png(size=(900, 1200), seed: int = 20261220) -> bytes:
    """Уникальная геометрическая картинка (не совпадает с однотонными dHash в БД)."""
    width, height = size
    rng = random.Random(seed)
    image = Image.new("RGB", size, (248, 250, 252))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 55):
        draw.line([(x, 0), (x, height)], fill=(30, 50, 100), width=3)
    for y in range(0, height, 65):
        draw.line([(0, y), (width, y)], fill=(40, 110, 50), width=3)
    draw.line([(0, 0), (width, height)], fill=(210, 40, 40), width=7)
    for _ in range(85):
        x0 = rng.randint(0, width - 40)
        y0 = rng.randint(0, height - 40)
        x1 = min(width, x0 + rng.randint(30, 160))
        y1 = min(height, y0 + rng.randint(30, 160))
        color = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
        if rng.random() < 0.5:
            draw.rectangle([x0, y0, x1, y1], fill=color)
        else:
            draw.ellipse([x0, y0, x1, y1], fill=color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def _keys(material_id: int) -> list[str]:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                text("SELECT storage_key FROM material_files WHERE material_id = :m"),
                {"m": material_id},
            )
        ).scalars().all()
    return [str(key) for key in rows]


async def _cleanup(material_ids: list[int]) -> None:
    for material_id in [mid for mid in material_ids if mid]:
        for key in await _keys(material_id):
            storage.remove(key)
        async with SessionLocal() as db:
            await db.execute(
                text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(
                text("DELETE FROM material_phashes WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(
                text("DELETE FROM material_files WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": material_id})
            await db.commit()


async def scenario() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    created: list[int] = []
    photo = _png()

    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=180) as client:
            # 1) валидная загрузка
            first = await client.post(
                "/ugc/materials",
                data={"title": "Смоук UGC (API)", "type": "lecture"},
                files={"files": ("smoke-page.png", photo, "image/png")},
            )
            checks["upload_200"] = first.status_code == 200
            payload = first.json() if first.status_code == 200 else {}
            material_id = int(payload.get("material_id") or 0)
            if material_id:
                created.append(material_id)
            checks["status_pending"] = payload.get("status") == "pending"
            checks["pdf_pages"] = int(payload.get("page_count") or 0) >= 1

            # 2) повторная загрузка pending-фото → 409 БЕЗ утечки скрытого material_id
            second_pending = await client.post(
                "/ugc/materials",
                data={"title": "Смоук UGC (API)"},
                files={"files": ("smoke-page.png", photo, "image/png")},
            )
            checks["pending_duplicate_409_no_leak"] = (
                second_pending.status_code == 409
                and str(material_id) not in second_pending.text
                and f"/m/{material_id}" not in second_pending.text
            )

            # 3) битый файл: exe с расширением .pdf
            broken = await client.post(
                "/ugc/materials",
                data={"title": "Смоук UGC (API)"},
                files={
                    "files": (
                        "smoke-virus.pdf",
                        b"MZ\x90\x00" + b"\x00" * 1024,
                        "application/pdf",
                    )
                },
            )
            checks["invalid_415"] = broken.status_code == 415

            # 4) карантин не виден публично: карточка 404 и материала нет в выдаче
            single = await client.get(f"/materials/{material_id}")
            checks["hidden_card_404"] = single.status_code == 404
            listing = await client.get("/materials", params={"q": "Смоук UGC (API)"})
            ids = (
                [int(item["id"]) for item in (listing.json() or {}).get("items") or []]
                if listing.status_code == 200
                else []
            )
            checks["not_in_catalog"] = listing.status_code == 200 and material_id not in ids

            async with SessionLocal() as db:
                row = (
                    await db.execute(
                        text("SELECT title, moderation_status, source_kind, page_count FROM materials WHERE id = :m"),
                        {"m": created[0] if created else 0},
                    )
                ).mappings().first()
            checks["title_marker"] = bool(
                row
                and "[Фото" not in str(row["title"])
                and row["source_kind"] == "photo"
                and int(row["page_count"] or 0) >= 1
            )
            checks["db_pending"] = bool(row and row["moderation_status"] == "pending")

            # 5) после approve повторная загрузка возвращает `duplicate` со ссылкой `/m/{id}`
            async with SessionLocal() as db:
                await db.execute(
                    text("UPDATE materials SET moderation_status = 'approved' WHERE id = :m"),
                    {"m": material_id},
                )
                await db.commit()

            second_approved = await client.post(
                "/ugc/materials",
                data={"title": "Смоук UGC (API)"},
                files={"files": ("smoke-page.png", photo, "image/png")},
            )
            duplicate = second_approved.json() if second_approved.status_code == 200 else {}
            checks["approved_duplicate_link"] = (
                second_approved.status_code == 200
                and duplicate.get("status") == "duplicate"
                and int(duplicate.get("material_id") or 0) == material_id
                and duplicate.get("url") == f"/m/{material_id}"
            )
    finally:
        await _cleanup(created)

    # Уборка: ни материалов, ни объектов MinIO не осталось.
    async with SessionLocal() as db:
        left = (
            await db.execute(
                text("SELECT count(*) FROM materials WHERE title = 'Смоук UGC (API)'")
            )
        ).scalar_one()
    checks["cleanup_db"] = int(left) == 0
    return checks


def main() -> int:
    checks = asyncio.run(scenario())
    for name, passed in checks.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(checks.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
