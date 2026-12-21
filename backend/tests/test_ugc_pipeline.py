"""Интеграционный тест UGC-пайплайна на живых PostgreSQL и MinIO.

Запуск: `docker compose exec backend python -m tests.test_ugc_pipeline`

Проверяем весь путь: фото → детерминированный PDF → `pending` → дубль по dHash
→ отказ на битом файле → скрытие из каталога → approve → reject с удалением
объекта MinIO → предпочтения «больше не спрашивать».

Тест **сам убирает за собой**: материалы, `material_files`, чанки, dHash,
`upload_prefs` и объекты MinIO.
"""
import asyncio
import io
import random

from PIL import Image, ImageDraw
from sqlalchemy import text

from app import storage
from app.config import settings
from app.db import SessionLocal
from app.routers.moderation import approve_material, reject_material
from app.services import ugc_pipeline
from app.services.upload_prefs import delete_prefs, get_prefs, owner_key_web, save_prefs
from app.services.ugc_pipeline import UgcFile
from app.services.ugc_validation import UgcRejected


def _png(size=(900, 1200), seed: int = 20261216) -> bytes:
    """Уникальная геометрическая картинка (НЕ однотонный фон).

    Фаза 24 (Пакет B2): однотонный PNG 900×1200 `#f0f0f0` имел тот же dHash,
    что и реальный материал #845, и `ingest_ugc` возвращал `duplicate` вместо
    `pending`. Сетка + диагонали + детерминированные случайные фигуры дают
    заведомо иной перцептивный хэш (при этом картинка детерминирована по seed).
    """
    width, height = size
    rng = random.Random(seed)
    image = Image.new("RGB", size, (250, 250, 250))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 60):
        draw.line([(x, 0), (x, height)], fill=(20, 40, 90), width=3)
    for y in range(0, height, 75):
        draw.line([(0, y), (width, y)], fill=(20, 90, 40), width=3)
    draw.line([(0, 0), (width, height)], fill=(200, 30, 30), width=8)
    draw.line([(width, 0), (0, height)], fill=(30, 30, 200), width=8)
    for _ in range(90):
        x0 = rng.randint(0, width - 40)
        y0 = rng.randint(0, height - 40)
        x1 = min(width, x0 + rng.randint(30, 170))
        y1 = min(height, y0 + rng.randint(30, 170))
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
    """Полная уборка тестовых артефактов (БД + MinIO)."""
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
        async with SessionLocal() as db:
            first = await ugc_pipeline.ingest_ugc(
                db,
                title="Смоук-конспект UGC",
                description="Проверка единого UGC-пайплайна",
                type_="lecture",
                files=[UgcFile("page-1.png", photo, "image/png")],
                uploader_kind="test",
            )
        material_id = int(first.material_id or 0)
        if material_id:
            created.append(material_id)
        checks["status_pending"] = first.status == "pending"
        checks["pdf_pages"] = int(first.page_count or 0) >= 1

        async with SessionLocal() as db:
            row = (
                await db.execute(
                    text("SELECT title, moderation_status, tags, source_kind, page_count FROM materials WHERE id = :m"),
                    {"m": material_id},
                )
            ).mappings().one()
        checks["title_marker"] = (
            "[Фото" not in str(row["title"])
            and row["source_kind"] == "photo"
            and int(row["page_count"] or 0) >= 1
        )
        checks["photo_tag"] = "photo-material" in list(row["tags"] or [])
        checks["moderation_pending"] = row["moderation_status"] == "pending"

        # W1-03 (P2-16): повторная загрузка файла, находящегося в `pending`,
        # отклоняется с 409 БЕЗ утечки скрытого `material_id`.
        async with SessionLocal() as db:
            try:
                await ugc_pipeline.ingest_ugc(
                    db,
                    title="Смоук-конспект UGC",
                    files=[UgcFile("page-1-again.png", photo, "image/png")],
                    uploader_kind="test",
                )
                checks["pending_duplicate_blocked_no_leak"] = False
            except UgcRejected as exc:
                checks["pending_duplicate_blocked_no_leak"] = (
                    exc.status_code == 409
                    and str(material_id) not in exc.detail
                    and f"/m/{material_id}" not in exc.detail
                )

        async with SessionLocal() as db:
            try:
                await ugc_pipeline.ingest_ugc(
                    db,
                    title="Не документ",
                    files=[
                        UgcFile("virus.pdf", b"MZ\x90\x00" + b"\x00" * 512, "application/pdf")
                    ],
                    uploader_kind="test",
                )
                checks["invalid_rejected"] = False
            except UgcRejected as exc:
                checks["invalid_rejected"] = exc.status_code == 415

        async with SessionLocal() as db:
            visible = (
                await db.execute(
                    text(
                        "SELECT count(*) FROM materials "
                        "WHERE id = :m AND moderation_status = 'approved'"
                    ),
                    {"m": material_id},
                )
            ).scalar_one()
        checks["hidden_from_catalog"] = int(visible) == 0

        async with SessionLocal() as db:
            await approve_material(material_id, "смоук", db)
            status = (
                await db.execute(
                    text("SELECT moderation_status FROM materials WHERE id = :m"),
                    {"m": material_id},
                )
            ).scalar_one()
        checks["approved"] = status == "approved"

        # После approve тот же файл возвращает штатный `duplicate` со ссылкой `/m/{id}`.
        async with SessionLocal() as db:
            duplicate = await ugc_pipeline.ingest_ugc(
                db,
                title="Смоук-конспект UGC",
                files=[UgcFile("page-1-again.png", photo, "image/png")],
                uploader_kind="test",
            )
        dup_payload = duplicate.as_dict()
        checks["duplicate_by_dhash"] = (
            duplicate.status == "duplicate"
            and int(duplicate.material_id or 0) == material_id
            and dup_payload.get("url") == f"/m/{material_id}"
        )

        keys = await _keys(material_id)
        async with SessionLocal() as db:
            payload = await reject_material(material_id, "смоук-отказ", db)
        checks["reject_removed_objects"] = (
            len(keys) > 0 and int(payload.get("removed_objects") or 0) == len(keys)
        )

        remaining = 0
        for key in keys:
            try:
                storage.client().stat_object(settings.minio_bucket, key)
                remaining += 1
            except Exception:  # noqa: BLE001 — объекта нет, это и проверяем
                continue
        checks["minio_clean"] = remaining == 0

        owner = owner_key_web("smoke-token-hash")
        async with SessionLocal() as db:
            saved = await save_prefs(db, owner, institute_id=8, skip_prompts=True)
            loaded = await get_prefs(db, owner)
            await delete_prefs(db, owner)
            after = await get_prefs(db, owner)
        checks["prefs_roundtrip"] = bool(
            saved
            and loaded
            and int(loaded.get("institute_id") or 0) == 8
            and loaded.get("skip_prompts")
            and after is None
        )
    finally:
        await _cleanup(created)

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
