"""Комплексный автотест пакета W0-01 (P0-07, P0-08, P0-09, P1-08).

Запуск:
    docker compose exec -T backend python -m tests.test_w0_01_pii_and_moderation

Проверяет:
* P0-08: анонимный POST /reports не отдаёт auto_action_log / attachment_key /
  storage_key / скрытый duplicate_of; в БД auto_action_log не хранит сырой ПДн,
  при этом админский PATCH /reports/{id} с restore_material=True восстанавливает
  материал из карантина.
* P0-07: vision_summary / vision_title / [Vision: ...] с шифрами групп и
  подписью студента маскируются до записи; журнал посещаемости/оценок уводит
  материал в pending без записи чанков.
* P0-09: uploader_kind='web'/'bot' без тега anonymous-source и материал практики
  со строками студента/преподавателя маскируют шифры, контакты и студента,
  сохраняя ФИО преподавателя.
* P1-08: reprocess / воркер не переводит rejected материал в pending/approved,
  не сбрасывает вручную approved материал в pending и не прячет approved
  медиа-материал при vision_meta=None.
"""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from unittest.mock import patch

import httpx
from sqlalchemy import text

from app import storage, worker
from app.config import settings
from app.db import SessionLocal
from app.services.privacy import REDACTED, sanitize_student_pii, sanitize_text

BASE_URL = "http://127.0.0.1:8000"


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": settings.admin_api_token}


async def _create_material(
    *,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    uploader_kind: str = "scraper",
    moderation_status: str = "approved",
    moderation_note: str | None = None,
    moderated_now: bool = False,
    content_text: str | None = None,
    with_file_bytes: bytes | None = None,
    filename: str = "smoke.txt",
    mime_type: str = "text/plain",
) -> tuple[int, str | None]:
    key: str | None = None
    file_hash: str | None = None
    if with_file_bytes is not None:
        import hashlib

        key = f"tests/w0-01-{uuid.uuid4().hex}-{filename}"
        file_hash = hashlib.sha256(with_file_bytes + uuid.uuid4().bytes).hexdigest()
        storage.upload(key, with_file_bytes, mime_type)

    async with SessionLocal() as db:
        mid = int(
            (
                await db.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, type, tags,
                            score, views, downloads,
                            uploader_kind, status, moderation_status, moderation_note,
                            moderated_at, content_text, search_tsv
                        )
                        VALUES (
                            :t, :d, 'Математика', 'Институт №8', '', 'lecture', :tags,
                            0, 0, 0,
                            :uk, 'ready', :ms, :mn,
                            CASE WHEN :mnow THEN now() ELSE NULL END,
                            :ct, to_tsvector('russian', :tsv)
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "t": title,
                        "d": description,
                        "tags": tags or [],
                        "uk": uploader_kind,
                        "ms": moderation_status,
                        "mn": moderation_note,
                        "mnow": moderated_now,
                        "ct": content_text,
                        "tsv": f"{title} {description}",
                    },
                )
            ).scalar_one()
        )
        if key is not None:
            await db.execute(
                text(
                    """
                    INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash)
                    VALUES (:m, :fn, :k, :s, :mt, :h)
                    """
                ),
                {
                    "m": mid,
                    "fn": filename,
                    "k": key,
                    "s": len(with_file_bytes or b""),
                    "mt": mime_type,
                    "h": file_hash,
                },
            )
        await db.commit()
    return mid, key


async def _material_row(mid: int) -> dict:
    async with SessionLocal() as db:
        row = (
            await db.execute(
                text(
                    """
                    SELECT id, title, description, error_message, content_text,
                           moderation_status, moderation_note, status
                    FROM materials WHERE id = :m
                    """
                ),
                {"m": mid},
            )
        ).mappings().first()
        return dict(row) if row else {}


async def _chunk_texts(mid: int) -> list[str]:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                text("SELECT content FROM document_chunks WHERE material_id = :m ORDER BY id"),
                {"m": mid},
            )
        ).scalars().all()
        return [str(r) for r in rows]


async def _cleanup(material_ids: list[int], report_ids: list[int], storage_keys: list[str]) -> None:
    for key in storage_keys:
        if key:
            storage.remove(key)
    async with SessionLocal() as db:
        if report_ids:
            await db.execute(
                text("DELETE FROM user_reports WHERE id = ANY(:ids)"),
                {"ids": report_ids},
            )
        if material_ids:
            await db.execute(
                text("DELETE FROM user_reports WHERE material_id = ANY(:ids)"),
                {"ids": material_ids},
            )
            await db.execute(
                text("DELETE FROM document_chunks WHERE material_id = ANY(:ids)"),
                {"ids": material_ids},
            )
            await db.execute(
                text("DELETE FROM material_files WHERE material_id = ANY(:ids)"),
                {"ids": material_ids},
            )
            await db.execute(
                text("DELETE FROM material_phashes WHERE material_id = ANY(:ids)"),
                {"ids": material_ids},
            )
            await db.execute(
                text("DELETE FROM materials WHERE id = ANY(:ids)"),
                {"ids": material_ids},
            )
        await db.commit()


def _test_privacy_unit(checks: dict[str, bool]) -> None:
    codes = [
        "М4О-102Б-23",
        "М40-108БВ",
        "М40-103.БВ-25",
        "М30-14.55В-25",
        "М30-111БВ-25",
        "М30-111Б",
        "1МО-105Б",
        "8О-307Б",
        "М7О-307С-18",
        "М14О-101Б-26",
    ]
    cleaned_codes = [sanitize_student_pii(c) for c in codes]
    checks["group_codes_full_redact"] = all(c == REDACTED for c in cleaned_codes)

    practice_sample = (
        "Студент____ гр. М7О-307С-18\n"
        "Профессор Иванов И.И. М8О-307Б\n"
        "Email: demo_student@example.com\n"
        "Выполнил(а): Петров П.П.\n"
        "Теорема Гаусса и закон Фарадея."
    )
    cleaned_practice = sanitize_student_pii(practice_sample)
    checks["practice_masks_student_and_group"] = (
        "М7О-307С-18" not in cleaned_practice
        and "М8О-307Б" not in cleaned_practice
        and "demo_student@example.com" not in cleaned_practice
        and "Петров П.П." not in cleaned_practice
    )
    checks["practice_keeps_teacher_and_science"] = (
        "Профессор Иванов И.И." in cleaned_practice
        and "Теорема Гаусса" in cleaned_practice
    )

    strict_teacher = sanitize_text("Профессор Иванов И.И. М8О-307Б", strict=True)
    checks["strict_teacher_keeps_name_masks_group"] = (
        "Профессор Иванов И.И." in strict_teacher and "М8О-307Б" not in strict_teacher
    )

    # Проверка, что шифр без суффикса не съедает следующее слово, а физ. обозначения не тронуты.
    checks["group_boundaries_and_physics_safe"] = (
        sanitize_student_pii("Т3О-205 для студентов") == f"{REDACTED} для студентов"
        and sanitize_student_pii("8О – 307Б") == REDACTED
        and sanitize_student_pii("7О—307С-18") == REDACTED
        and sanitize_student_pii("8О-307б-23") == REDACTED
        and sanitize_student_pii("Напряжение 3В - 220 В, O-10, В-25, 220В")
        == "Напряжение 3В - 220 В, O-10, В-25, 220В"
    )

    # Длинные строки Vision (>80 симв.) со штампом ЕСКД и титульником в sanitize_text(strict=True) + идемпотентность.
    long_vision = (
        "Фрагмент основной надписи (штампа) чертежа по ЕСКД, группа М8О-307Б. "
        "В таблице подписей указаны фамилии Сидоров и Козлов с подписями и датой 11.11. "
        "Титульный лист работы №2, студент группы М4О-102Б-23 Сидорова и результаты расчёта."
    )
    once = sanitize_text(long_vision, strict=True)
    twice = sanitize_text(once, strict=True)
    checks["vision_long_signatures_and_idempotency"] = (
        "Сидоров" not in once
        and "Козлов" not in once
        and "Сидорова" not in once
        and once == twice
    )


async def _test_reports_p0_08(
    checks: dict[str, bool],
    material_ids: list[int],
    report_ids: list[int],
    storage_keys: list[str],
) -> None:
    # 1) PII report: ответ анонимного POST не содержит внутренних полей, а БД не хранит сырой ПДн.
    pii_marker = "w001_secret@example.com"
    pii_mid, pii_key = await _create_material(
        title="W0-01-TEST Конспект по физике",
        description=f"Контакт автора {pii_marker} +79991112233",
        with_file_bytes=b"W0-01-TEST physics content",
    )
    material_ids.append(pii_mid)
    if pii_key:
        storage_keys.append(pii_key)

    # 2) Trash/broken_file с отсутствующим объектом в MinIO → карантин (и проверим restore).
    broken_mid, _ = await _create_material(
        title="W0-01-TEST Битый файл",
        description="Описание без ПДн",
        with_file_bytes=None,
    )
    material_ids.append(broken_mid)
    missing_key = f"tests/w0-01-missing-{uuid.uuid4().hex}.pdf"
    async with SessionLocal() as db:
        await db.execute(
            text(
                """
                INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash)
                VALUES (:m, 'broken.pdf', :k, 1234, 'application/pdf', :h)
                """
            ),
            {"m": broken_mid, "k": missing_key, "h": uuid.uuid4().hex},
        )
        await db.commit()

    # 3) Duplicate на pending-материал: не должен подтверждаться и светить hidden ID.
    pending_target, pt_key = await _create_material(
        title="W0-01-TEST Скрытый pending",
        moderation_status="pending",
        with_file_bytes=b"W0-01-TEST duplicate payload bytes 12345",
    )
    material_ids.append(pending_target)
    if pt_key:
        storage_keys.append(pt_key)

    dup_candidate, dc_key = await _create_material(
        title="W0-01-TEST Кандидат дубля",
        moderation_status="approved",
        with_file_bytes=b"W0-01-TEST duplicate candidate bytes 67890",
    )
    material_ids.append(dup_candidate)
    if dc_key:
        storage_keys.append(dc_key)

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15.0) as client:
        r_pii = await client.post(
            "/reports",
            json={
                "kind": "material_report",
                "material_id": pii_mid,
                "category": "pii",
                "description": "W0-01-TEST найдена почта",
            },
            headers={"X-Forwarded-For": "10.200.1.1"},
        )
        assert r_pii.status_code == 200, r_pii.text
        body_pii = r_pii.json()
        report_ids.append(int(body_pii["id"]))

        r_broken = await client.post(
            "/reports",
            json={
                "kind": "material_report",
                "material_id": broken_mid,
                "category": "broken_file",
                "description": "W0-01-TEST не открывается",
            },
            headers={"X-Forwarded-For": "10.200.1.2"},
        )
        assert r_broken.status_code == 200, r_broken.text
        body_broken = r_broken.json()
        report_ids.append(int(body_broken["id"]))

        r_dup = await client.post(
            "/reports",
            json={
                "kind": "material_report",
                "material_id": dup_candidate,
                "category": "duplicate",
                "description": f"W0-01-TEST дубль материала #{pending_target}",
            },
            headers={"X-Forwarded-For": "10.200.1.3"},
        )
        assert r_dup.status_code == 200, r_dup.text
        body_dup = r_dup.json()
        report_ids.append(int(body_dup["id"]))

        forbidden_keys = {"auto_action", "auto_action_log", "attachment_key", "storage_key"}
        checks["reports_public_no_internal_keys"] = all(
            not (forbidden_keys & set(b.keys())) for b in (body_pii, body_broken, body_dup)
        )
        checks["reports_public_no_pending_dup_confirm"] = (
            body_dup.get("status") != "auto_quarantined"
            and str(pending_target) not in json.dumps(body_dup, ensure_ascii=False)
        )

        # Проверяем auto_action_log в БД через админский GET /reports.
        admin_list = await client.get("/reports?limit=20", headers=_admin_headers())
        assert admin_list.status_code == 200, admin_list.text
        by_id = {int(item["id"]): item for item in admin_list.json()}
        pii_log_str = json.dumps(by_id[body_pii["id"]].get("auto_action_log") or {}, ensure_ascii=False)
        broken_log_str = json.dumps(by_id[body_broken["id"]].get("auto_action_log") or {}, ensure_ascii=False)
        checks["reports_pii_log_no_raw_pii"] = (
            pii_marker not in pii_log_str and "+79991112233" not in pii_log_str
        )
        checks["reports_broken_log_no_storage_key"] = missing_key not in broken_log_str

        # Восстановление из карантина через админский PATCH /reports/{id}.
        restore = await client.patch(
            f"/reports/{body_broken['id']}",
            json={
                "status": "resolved",
                "resolution_note": "W0-01-TEST восстановлено",
                "restore_material": True,
            },
            headers=_admin_headers(),
        )
        assert restore.status_code == 200, restore.text
        restored_row = await _material_row(broken_mid)
        checks["reports_restore_material_works"] = restored_row.get("moderation_status") == "approved"


async def _test_worker_p0_07_p0_09_p1_08(
    checks: dict[str, bool],
    material_ids: list[int],
    storage_keys: list[str],
) -> None:
    # --- P0-07a: Vision с шифрами групп и подписью студента --------------------
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 128
    mid_vis, key_vis = await _create_material(
        title="W0-01-TEST Скан конспекта",
        tags=["photo-material"],
        uploader_kind="scraper",
        moderation_status="pending",
        with_file_bytes=png_bytes,
        filename="scan.png",
        mime_type="image/png",
    )
    material_ids.append(mid_vis)
    if key_vis:
        storage_keys.append(key_vis)

    fake_vision_pii = {
        "is_educational": True,
        "title": "Лабораторная работа М30-111БВ-25",
        "summary": "Выполнил студент группы М40-108БВ М40-103.БВ-25 1МО-105Б. Петров И.И. Закон Ома.",
        "subject": "Физика",
        "confidence": 0.9,
    }
    with (
        patch.object(worker.image_ocr, "extract_image_text", return_value=("Закон Ома для участка цепи.", "")),
        patch.object(worker, "_vision_for_material", return_value=fake_vision_pii),
        patch.object(worker, "get_embeddings", side_effect=lambda batch: [[0.0] * 1024 for _ in batch]),
        patch.object(worker, "extract_metadata_sync", return_value={}),
    ):
        worker._process(mid_vis, key_vis)

    row_vis = await _material_row(mid_vis)
    chunks_vis = " ".join(await _chunk_texts(mid_vis))
    blob_vis = f"{row_vis.get('description') or ''} {row_vis.get('error_message') or ''} {row_vis.get('content_text') or ''} {chunks_vis}"
    checks["vision_masks_group_codes"] = all(
        code not in blob_vis for code in ("М30-111БВ-25", "М40-108БВ", "М40-103.БВ-25", "1МО-105Б")
    )

    # --- P0-07b: Vision определил журнал посещаемости → pending без чанков ----
    mid_jrn, key_jrn = await _create_material(
        title="W0-01-TEST Фото таблицы",
        tags=["photo-material"],
        uploader_kind="scraper",
        moderation_status="pending",
        with_file_bytes=png_bytes,
        filename="journal.png",
        mime_type="image/png",
    )
    material_ids.append(mid_jrn)
    if key_jrn:
        storage_keys.append(key_jrn)

    fake_journal = {
        "is_educational": True,
        "title": "Журнал группы М8О-307Б",
        "summary": "Рукописный журнал группы М8О-307Б с отметками посещаемости студентов.",
        "confidence": 0.9,
    }
    with (
        patch.object(worker.image_ocr, "extract_image_text", return_value=("", "")),
        patch.object(worker, "_vision_for_material", return_value=fake_journal),
    ):
        worker._process(mid_jrn, key_jrn)

    row_jrn = await _material_row(mid_jrn)
    checks["vision_journal_quarantined_no_chunks"] = (
        row_jrn.get("moderation_status") == "pending"
        and "журнал" in str(row_jrn.get("moderation_note") or "").lower()
        and len(await _chunk_texts(mid_jrn)) == 0
    )

    # --- P0-09: uploader_kind='web' без тега anonymous-source ------------------
    txt_bytes = (
        "Студент____ гр. М7О-307С-18\n"
        "Профессор Иванов И.И. М8О-307Б\n"
        "Почта: ugc_w001@example.com\n"
        "Лекция по дифференциальным уравнениям первого порядка.\n"
    ).encode("utf-8")
    mid_web, key_web = await _create_material(
        title="W0-01-TEST UGC web материал",
        tags=["ugc"],
        uploader_kind="web",
        moderation_status="pending",
        with_file_bytes=txt_bytes,
        filename="ugc.txt",
    )
    material_ids.append(mid_web)
    if key_web:
        storage_keys.append(key_web)

    with (
        patch.object(worker, "get_embeddings", side_effect=lambda batch: [[0.0] * 1024 for _ in batch]),
        patch.object(worker, "extract_metadata_sync", return_value={}),
    ):
        worker._process(mid_web, key_web)

    row_web = await _material_row(mid_web)
    chunks_web = " ".join(await _chunk_texts(mid_web))
    blob_web = f"{row_web.get('content_text') or ''} {chunks_web}"
    checks["ugc_web_masks_pii_keeps_teacher"] = (
        "М7О-307С-18" not in blob_web
        and "М8О-307Б" not in blob_web
        and "ugc_w001@example.com" not in blob_web
        and "Профессор Иванов И.И." in blob_web
    )

    # --- P1-08: rejected не меняется, ручной approved не сбрасывается ----------
    mid_rej, key_rej = await _create_material(
        title="W0-01-TEST Отклонённый материал",
        moderation_status="rejected",
        moderation_note="Отклонено модератором",
        moderated_now=True,
        with_file_bytes=b"W0-01-TEST rejected content text",
    )
    material_ids.append(mid_rej)
    if key_rej:
        storage_keys.append(key_rej)

    worker._process(mid_rej, key_rej)
    row_rej = await _material_row(mid_rej)
    checks["p1_08_rejected_untouched"] = (
        row_rej.get("moderation_status") == "rejected"
        and len(await _chunk_texts(mid_rej)) == 0
    )

    mid_app, key_app = await _create_material(
        title="W0-01-TEST Вручную одобренное фото",
        tags=["photo-material"],
        moderation_status="approved",
        moderation_note="Одобрено модератором",
        moderated_now=True,
        with_file_bytes=png_bytes,
        filename="approved.png",
        mime_type="image/png",
    )
    material_ids.append(mid_app)
    if key_app:
        storage_keys.append(key_app)

    with (
        patch.object(worker.image_ocr, "extract_image_text", return_value=("Учебный текст на изображении.", "")),
        patch.object(worker, "_vision_for_material", return_value=None),
        patch.object(worker, "get_embeddings", side_effect=lambda batch: [[0.0] * 1024 for _ in batch]),
        patch.object(worker, "extract_metadata_sync", return_value={}),
    ):
        worker._process(mid_app, key_app)

    row_app = await _material_row(mid_app)
    checks["p1_08_approved_media_stays_approved"] = (
        row_app.get("moderation_status") == "approved"
    )

    # Вручную одобренный материал не отклоняется даже при is_educational=False от Vision.
    with (
        patch.object(worker.image_ocr, "extract_image_text", return_value=("Учебный текст.", "")),
        patch.object(
            worker,
            "_vision_for_material",
            return_value={"is_educational": False, "reject_reason": "ложная обложка"},
        ),
        patch.object(worker, "get_embeddings", side_effect=lambda batch: [[0.0] * 1024 for _ in batch]),
        patch.object(worker, "extract_metadata_sync", return_value={}),
    ):
        worker._process(mid_app, key_app)
    row_app_after = await _material_row(mid_app)
    checks["p1_08_manual_approved_not_auto_rejected"] = (
        row_app_after.get("moderation_status") == "approved"
        and row_app_after.get("moderation_note") == "Одобрено модератором"
    )

    # Карантин ПДн ('W0-01: карантин ПДн') не снимается фоновым reprocess/Vision.
    mid_q, key_q = await _create_material(
        title="W0-01-TEST Закарантиненный скан",
        tags=["photo-material", "anonymous-source"],
        moderation_status="pending",
        moderation_note="W0-01: карантин ПДн",
        with_file_bytes=png_bytes,
        filename="quarantined.png",
        mime_type="image/png",
    )
    material_ids.append(mid_q)
    if key_q:
        storage_keys.append(key_q)

    with patch.object(
        worker,
        "_vision_for_material",
        return_value={"is_educational": True, "title": "Чертёж", "summary": "Схема", "confidence": 0.95},
    ):
        worker._process(mid_q, key_q)
    row_q = await _material_row(mid_q)
    checks["p0_07_pii_quarantine_locked_against_autoheal"] = (
        row_q.get("moderation_status") == "pending"
        and row_q.get("moderation_note") == "W0-01: карантин ПДн"
    )


async def _main() -> int:
    checks: dict[str, bool] = {}
    material_ids: list[int] = []
    report_ids: list[int] = []
    storage_keys: list[str] = []

    try:
        _test_privacy_unit(checks)
        await _test_reports_p0_08(checks, material_ids, report_ids, storage_keys)
        await _test_worker_p0_07_p0_09_p1_08(checks, material_ids, storage_keys)
    finally:
        await _cleanup(material_ids, report_ids, storage_keys)

    failed = [name for name, ok in checks.items() if not ok]
    for name, ok in checks.items():
        print(f"  [{'OK' if ok else 'FAIL'}] {name}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks) - len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
