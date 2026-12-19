"""Интеграционный тест жалоб/баг-репортов (Фаза 16) на живых PostgreSQL/MinIO/HTTP.

Запуск: `docker compose exec backend python -m tests.test_reports`

Проверяем:
1. EXIF/GPS у скриншота вычищаются перед сохранением в MinIO (`reports/...`);
2. жалоба `pii` → контакты в материале замаскированы, тикет `auto_fixed`, diff в лог;
3. порог ≥2 жалоб от разных `reporter_key` → карантин `pending`, файл в MinIO цел,
   материал пропадает из `/materials`; откат карантина возвращает `approved`;
4. 0 чанков + жалоба `trash` + эвристика шума → карантин (`zero_chunks_noise`);
5. `duplicate` по ID из описания → карантин дубля;
6. `bug_report` → тег подсистемы, без привязки к материалу;
7. HTTP `POST /reports`: создание жалобы и бага, 409 на повторную жалобу,
   429 на 6-е обращение за час;
8. админ-ручки fail-closed без токена.

Тест **сам убирает за собой** материалы, тикеты, объекты MinIO и ключи лимитера.
"""
import asyncio
import json
import io
import uuid

import httpx
import redis.asyncio as redis
from PIL import Image
from sqlalchemy import text

from app import storage
from app.config import settings
from app.db import SessionLocal
from app.models import UserReport
from app.services import reports_service

BASE_URL = "http://localhost:8000"
MARKER = "Смоук-жалоба (reports)"


def _jpeg_with_exif() -> bytes:
    image = Image.new("RGB", (640, 480), (200, 210, 220))
    exif = Image.Exif()
    exif[0x010F] = "TestCamera"
    exif[0x0110] = "ModelX"
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


async def _clear_report_limiters() -> None:
    """Сбрасывает только тестовое пространство ключей лимитера `reports`."""
    client = redis.from_url(settings.redis_url, decode_responses=True)
    try:
        keys = [key async for key in client.scan_iter("rl:ugc:reports:*")]
        if keys:
            await client.delete(*keys)
    except Exception:  # noqa: BLE001 — Redis недоступен: лимитер идёт по памяти
        pass
    finally:
        await client.aclose()


async def _create_material(
    *,
    title: str,
    description: str = "",
    chunks: int = 1,
    object_bytes: bytes | None = None,
) -> tuple[int, str | None]:
    """Создаёт approved-материал (+файл в MinIO, +чанки) и возвращает id и storage_key."""
    key: str | None = None
    if object_bytes is not None:
        key = f"tests/reports-smoke-{uuid.uuid4().hex}.txt"
        storage.upload(key, object_bytes, "text/plain")
    async with SessionLocal() as db:
        row = (
            await db.execute(
                text(
                    "INSERT INTO materials (title, description, discipline, institute, teacher, "
                    "tags, score, views, downloads, status, moderation_status, type, uploader_kind, "
                    "created_at, updated_at) VALUES (:title, :description, '', '', '', '{}', "
                    "0, 0, 0, 'ready', 'approved', 'other', 'test', now(), now()) RETURNING id"
                ),
                {"title": title, "description": description},
            )
        ).mappings().one()
        material_id = int(row["id"])
        if key and object_bytes is not None:
            await db.execute(
                text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, "
                    "mime_type, file_hash) VALUES (:m, 'smoke.txt', :k, :s, 'text/plain', :h)"
                ),
                {
                    "m": material_id,
                    "k": key,
                    "s": len(object_bytes),
                    "h": uuid.uuid4().hex + uuid.uuid4().hex,
                },
            )
        for index in range(max(0, chunks)):
            await db.execute(
                text(
                    "INSERT INTO document_chunks (material_id, content) VALUES (:m, :c)"
                ),
                {"m": material_id, "c": f"текст лекции {index}"},
            )
        await db.commit()
    return material_id, key


async def _new_report(
    *,
    kind: str = "material_report",
    material_id: int | None = None,
    category: str = "trash",
    description: str = "",
    reporter_key: str = "rk:smoke-1",
    page_url: str | None = None,
) -> UserReport:
    async with SessionLocal() as db:
        report = UserReport(
            kind=kind,
            material_id=material_id,
            category=category,
            description=reports_service.sanitize_description(description),
            page_url=page_url,
            reporter_key=reporter_key,
            status="open",
        )
        db.add(report)
        await db.flush()
        await reports_service.triage_report(db, report)
        await db.commit()
        await db.refresh(report)
        return report


async def _material_row(material_id: int) -> dict:
    async with SessionLocal() as db:
        return dict(
            (
                await db.execute(
                    text(
                        "SELECT title, description, moderation_status, moderation_note "
                        "FROM materials WHERE id = :m"
                    ),
                    {"m": material_id},
                )
            ).mappings().one()
        )


async def _report_ids(material_ids: list[int]) -> list[int]:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id FROM user_reports WHERE material_id = ANY(:ids) "
                    "OR description ILIKE '%смоук-жалоба%' "
                    "OR page_url ILIKE '%smoke%' "
                    "OR reporter_key LIKE 'rk:smoke%' "
                    "OR reporter_key LIKE 'rk:test%'"
                ),
                {"ids": material_ids or [0]},
            )
        ).scalars().all()
    return [int(value) for value in rows]


async def _cleanup(material_ids: list[int], attachment_keys: list[str]) -> None:
    report_ids = await _report_ids(material_ids)
    if report_ids:
        async with SessionLocal() as db:
            extra_keys = (
                await db.execute(
                    text(
                        "SELECT attachment_key FROM user_reports "
                        "WHERE id = ANY(:ids) AND attachment_key IS NOT NULL"
                    ),
                    {"ids": report_ids},
                )
            ).scalars().all()
            attachment_keys.extend(str(key) for key in extra_keys if key)
    for key in attachment_keys:
        storage.remove(key)
    for material_id in [mid for mid in material_ids if mid]:
        async with SessionLocal() as db:
            keys = (
                await db.execute(
                    text(
                        "SELECT storage_key FROM material_files WHERE material_id = :m"
                    ),
                    {"m": material_id},
                )
            ).scalars().all()
        for key in keys:
            storage.remove(str(key))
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
            await db.commit()
    # Материалы удаляем после тикетов, чтобы не сработал лишний SET NULL.
    if report_ids:
        async with SessionLocal() as db:
            await db.execute(
                text("DELETE FROM user_reports WHERE id = ANY(:ids)"), {"ids": report_ids}
            )
            await db.commit()
    for material_id in [mid for mid in material_ids if mid]:
        async with SessionLocal() as db:
            await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": material_id})
            await db.commit()
    await _clear_report_limiters()


async def scenario() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    created: list[int] = []
    attachments: list[str] = []

    await _clear_report_limiters()
    try:
        # --- 1) EXIF чистится, объект в MinIO ---------------------------------
        raw = _jpeg_with_exif()
        original_exif = Image.open(io.BytesIO(raw)).getexif()
        checks["exif_present_in_source"] = bool(original_exif.get(0x010F))
        key = await reports_service.save_attachment(raw, "shot.jpg")
        attachments.append(key)
        stored = storage.client().get_object(settings.minio_bucket, key).read()
        stored_image = Image.open(io.BytesIO(stored))
        checks["attachment_prefix"] = key.startswith("reports/")
        checks["attachment_exif_stripped"] = not stored_image.getexif()

        # --- 2) pii → авто-маскировка и auto_fixed -----------------------------
        a_id, _ = await _create_material(
            title=f"{MARKER} PII",
            description="Связь: +7 (916) 123-45-67, почта student@example.com",
        )
        created.append(a_id)
        pii_report = await _new_report(
            material_id=a_id,
            category="pii",
            description="в описании телефон",
            reporter_key="rk:test-pii",
        )
        row_a = await _material_row(a_id)
        log = pii_report.auto_action_log or {}
        checks["pii_auto_fixed"] = pii_report.status == "auto_fixed"
        checks["pii_masked"] = (
            "student@example.com" not in row_a["description"]
            and "+7 (916) 123-45-67" not in row_a["description"]
            and "[скрыто]" in row_a["description"]
        )
        log_json = json.dumps(log, ensure_ascii=False)
        checks["pii_log_no_raw_pii"] = (
            log.get("action") == "pii_masked"
            and "description" in (log.get("fields_masked") or [])
            and "student@example.com" not in log_json
            and "+7 (916) 123-45-67" not in log_json
        )

        # --- 3) trash: порог ≥2 разных reporter_key → карантин + откат ---------
        b_id, b_key = await _create_material(
            title=f"{MARKER} Физика лекции",
            description="Конспект лекций по физике",
            chunks=1,
            object_bytes=b"minio file must survive quarantine",
        )
        created.append(b_id)
        first = await _new_report(
            material_id=b_id, category="trash", reporter_key="rk:smoke-1"
        )
        row_b1 = await _material_row(b_id)
        checks["trash_single_report_open"] = (
            first.status == "open" and row_b1["moderation_status"] == "approved"
        )
        second = await _new_report(
            material_id=b_id, category="trash", reporter_key="rk:smoke-2"
        )
        row_b2 = await _material_row(b_id)
        checks["trash_threshold_quarantined"] = (
            second.status == "auto_quarantined" and row_b2["moderation_status"] == "pending"
        )
        checks["quarantine_log_old_status"] = (
            (second.auto_action_log or {}).get("old_moderation_status") == "approved"
        )
        minio_intact = True
        try:
            storage.client().stat_object(settings.minio_bucket, b_key or "")
        except Exception:  # noqa: BLE001
            minio_intact = False
        checks["minio_file_intact"] = minio_intact

        # Каталог/карточка: материал скрыт публично.
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=40) as client:
            listing = await client.get("/materials", params={"q": f"{MARKER} Физика лекции"})
            visible_ids = (
                [int(item["id"]) for item in (listing.json() or {}).get("items") or []]
                if listing.status_code == 200
                else []
            )
            card = await client.get(f"/materials/{b_id}")
        checks["hidden_from_catalog"] = listing.status_code == 200 and b_id not in visible_ids
        checks["hidden_card_404"] = card.status_code == 404

        # Откат карантина.
        async with SessionLocal() as db:
            restored = await db.get(UserReport, second.id)
            await reports_service.resolve_report(
                db,
                restored,
                status="resolved",
                note="смоук: вернуть из карантина",
                restore_material=True,
            )
            await db.commit()
            await db.refresh(restored)
        row_b3 = await _material_row(b_id)
        checks["restore_material_approved"] = (
            restored.status == "resolved" and row_b3["moderation_status"] == "approved"
        )

        # --- 4) 0 чанков + trash + шум → карантин по эвристике ----------------
        c_id, _ = await _create_material(title="scan_04", description="", chunks=0)
        created.append(c_id)
        noise_report = await _new_report(
            material_id=c_id, category="trash", reporter_key="rk:smoke-3"
        )
        row_c = await _material_row(c_id)
        checks["zero_chunk_noise_quarantined"] = (
            noise_report.status == "auto_quarantined"
            and row_c["moderation_status"] == "pending"
            and (noise_report.auto_action_log or {}).get("trigger") == "zero_chunks_noise"
        )

        # --- 5) duplicate по ID из описания ------------------------------------
        d_id, _ = await _create_material(title=f"{MARKER} Оригинал", chunks=1)
        e_id, _ = await _create_material(title=f"{MARKER} Копия", chunks=1)
        created.extend([d_id, e_id])
        dup_report = await _new_report(
            material_id=e_id,
            category="duplicate",
            description=f"Это дубль материала /m/{d_id}",
            reporter_key="rk:smoke-4",
        )
        row_d = await _material_row(d_id)
        row_e = await _material_row(e_id)
        checks["duplicate_quarantined"] = (
            dup_report.status == "auto_quarantined"
            and row_e["moderation_status"] == "pending"
            and row_d["moderation_status"] == "approved"
            and (dup_report.auto_action_log or {}).get("duplicate_of") == d_id
        )

        # --- 6) bug_report: тег подсистемы -------------------------------------
        bug = await _new_report(
            kind="bug_report",
            category="search_bug",
            description="Смоук-жалоба: фильтр не сбрасывается",
            reporter_key="rk:test-bug",
            page_url="http://localhost:5173/library?q=test",
        )
        bug_log = bug.auto_action_log or {}
        checks["bug_tagged"] = (
            bug.status == "open"
            and bug.material_id is None
            and bug_log.get("action") == "bug_tagged"
            and bug_log.get("subsystem") == "search"
        )

        # --- 7) HTTP: создание жалобы/бага, 409, 429 ---------------------------
        f_id, _ = await _create_material(title=f"{MARKER} HTTP", chunks=1)
        created.append(f_id)
        await _clear_report_limiters()
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=40) as client:
            bug_response = await client.post(
                "/reports",
                json={
                    "kind": "bug_report",
                    "category": "ui_bug",
                    "description": "Смоук-жалоба: кнопка съехала на /library",
                    "page_url": "http://localhost:5173/library?smoke=1",
                    "client_meta": {
                        "viewport": {"width": 1440, "height": 900},
                        "user_agent": "smoke-agent",
                        "console_errors": ["TypeError: smoke"],
                        "secret_field": "must be dropped",
                    },
                },
                cookies={"anon_token": "smoke-http-bug"},
            )
            bug_payload = bug_response.json() if bug_response.status_code == 200 else {}
            checks["http_bug_200"] = (
                bug_response.status_code == 200
                and bug_payload.get("kind") == "bug_report"
                and bug_payload.get("status") == "open"
            )

            first_report = await client.post(
                "/reports",
                json={
                    "kind": "material_report",
                    "category": "wrong_meta",
                    "description": "Смоук-жалоба: не тот предмет, звоните +7 900 111-22-33",
                    "material_id": f_id,
                },
                cookies={"anon_token": "smoke-http-user"},
            )
            first_payload = first_report.json() if first_report.status_code == 200 else {}
            checks["http_report_200"] = (
                first_report.status_code == 200
                and first_payload.get("kind") == "material_report"
                and first_payload.get("status") == "open"
            )

            duplicate = await client.post(
                "/reports",
                json={
                    "kind": "material_report",
                    "category": "wrong_meta",
                    "description": "Смоук-жалоба: повтор",
                    "material_id": f_id,
                },
                cookies={"anon_token": "smoke-http-user"},
            )
            checks["http_duplicate_409"] = duplicate.status_code == 409

            # 6-е обращение за час одним ключом → 429 + Retry-After.
            await _clear_report_limiters()
            statuses = []
            for index in range(6):
                response = await client.post(
                    "/reports",
                    json={
                        "kind": "bug_report",
                        "category": "other",
                        "description": f"Смоук-жалоба лимита #{index}",
                        "page_url": "http://localhost:5173/smoke",
                    },
                    cookies={"anon_token": "smoke-http-limit"},
                )
                statuses.append(response.status_code)
                if response.status_code == 429:
                    checks["http_rate_limit_retry_after"] = bool(
                        response.headers.get("Retry-After")
                    )
            checks["http_rate_limit_429"] = statuses[:5] == [200] * 5 and statuses[5] == 429

            # Админ-ручки fail-closed без токена.
            no_token = await client.get("/reports")
            checks["admin_list_403_without_token"] = no_token.status_code == 403
            no_token_export = await client.get("/reports/export.md")
            checks["admin_export_403_without_token"] = no_token_export.status_code == 403

        # Проверяем, что client_meta почищен и ПДн в описании замаскированы.
        async with SessionLocal() as db:
            stored = (
                await db.execute(
                    text("SELECT description, client_meta FROM user_reports WHERE id = :id"),
                    {"id": int(bug_payload.get("id") or 0)},
                )
            ).mappings().first()
            report_row = (
                await db.execute(
                    text("SELECT description FROM user_reports WHERE id = :id"),
                    {"id": int(first_payload.get("id") or 0)},
                )
            ).mappings().first()
        checks["client_meta_sanitized"] = bool(
            stored
            and "secret_field" not in (stored["client_meta"] or {})
            and (stored["client_meta"] or {}).get("console_errors") == ["TypeError: smoke"]
        )
        checks["http_description_masked"] = bool(
            report_row and "+7 900 111-22-33" not in str(report_row["description"])
        )
    finally:
        await _cleanup(created, attachments)

    # Уборка: тестовых записей и ключей лимитера не осталось.
    left_reports = await _report_ids(created)
    async with SessionLocal() as db:
        left_materials = (
            await db.execute(
                text("SELECT count(*) FROM materials WHERE id = ANY(:ids)"),
                {"ids": created or [0]},
            )
        ).scalar_one()
    checks["cleanup_db"] = len(left_reports) == 0 and int(left_materials) == 0

    client = redis.from_url(settings.redis_url, decode_responses=True)
    try:
        left_keys = [key async for key in client.scan_iter("rl:ugc:reports:*")]
    finally:
        await client.aclose()
    checks["cleanup_redis"] = len(left_keys) == 0
    return checks


def main() -> int:
    checks = asyncio.run(scenario())
    for name, passed in checks.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(checks.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


def test_reports_scenario() -> None:
    checks = asyncio.run(scenario())
    failed = [name for name, passed in checks.items() if not passed]
    assert not failed, failed


if __name__ == "__main__":
    raise SystemExit(main())
