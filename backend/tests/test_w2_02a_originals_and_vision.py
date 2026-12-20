"""Интеграционные и юнит-тесты W2-02a: Content-Disposition, preview, extractors, Vision и quarantine-raw→clean.

Запуск: `docker compose exec -T backend python -m tests.test_w2_02a_originals_and_vision`
Live-DB/MinIO/HTTP проверки пропускаются с `SKIP` в no-DB окружении CI.
Ни один тест НЕ вызывает живой DeepSeek (`llm_budget` дельта == 0) и НЕ тянет `torch`.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import types
import uuid
import zipfile
from types import SimpleNamespace
from urllib.parse import unquote

import httpx
from sqlalchemy import text

from app.config import settings
from app.services import downloads, extractors, vision

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")


def _import_worker_light():
    if "app.ai_service" not in sys.modules:
        stub = types.ModuleType("app.ai_service")
        stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
        stub.get_embeddings = lambda *a, **k: []  # type: ignore[attr-defined]
        sys.modules["app.ai_service"] = stub
    import app.worker as worker_mod

    return worker_mod


def test_public_download_filename_and_disposition() -> None:
    anon_mat = SimpleNamespace(
        id=2686,
        title="Метрология и стандартизация (PDF) [Фото, 3 стр.]",
        discipline="Метрология",
        type="lecture",
        tags=["scraper", "anonymous-source"],
    )
    anon_file = SimpleNamespace(
        id=10,
        filename="Смирнов_М8О-307Б-22_приватный.pdf",
        original_ext="pdf",
        mime_type="application/pdf",
    )
    name, ext = downloads.build_public_download_filename(anon_mat, anon_file)
    assert ext == "pdf"
    assert "Смирнов" not in name and "М8О-307Б-22" not in name
    assert "[Фото" not in name and "(PDF)" not in name
    assert "Метрология и стандартизация.pdf" == name

    disp = downloads.content_disposition(name, inline=False)
    assert disp.startswith("attachment; ")
    assert 'filename="' in disp and "filename*=UTF-8''" in disp
    encoded = disp.rsplit("UTF-8''", 1)[-1]
    assert unquote(encoded) == name

    # Защита от Windows reserved (CON) и path traversal / CRLF
    win_mat = SimpleNamespace(id=77, title="CON\r\n../evil", discipline="", type="other", tags=[])
    win_file = SimpleNamespace(id=11, filename="x.txt", original_ext="txt", mime_type="text/plain")
    wname, wext = downloads.build_public_download_filename(win_mat, win_file)
    assert wext == "txt"
    assert "\r" not in wname and "\n" not in wname and ".." not in wname and "/" not in wname
    assert wname.upper().startswith("CON_") or not wname.upper().startswith("CON.")


def test_extended_extractors() -> None:
    # PPTX
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    pptx_buf = io.BytesIO()
    with zipfile.ZipFile(pptx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ppt/presentation.xml", f'<p:presentation xmlns:p="{p_ns}"/>')
        zf.writestr(
            "ppt/slides/slide2.xml",
            f'<p:sld xmlns:p="{p_ns}" xmlns:a="{a_ns}"><a:p><a:r><a:t>Слайд два</a:t></a:r></a:p></p:sld>',
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            f'<p:sld xmlns:p="{p_ns}" xmlns:a="{a_ns}"><a:p><a:r><a:t>Слайд один</a:t></a:r></a:p></p:sld>',
        )
    pptx_bytes = pptx_buf.getvalue()
    assert extractors.detect_kind("deck.pptx", None, pptx_bytes) == extractors.KIND_PPTX
    pptx_txt, _ = extractors.extract_text(extractors.KIND_PPTX, pptx_bytes)
    assert "--- Страница 1 ---" in pptx_txt and "--- Страница 2 ---" in pptx_txt
    assert pptx_txt.index("Слайд один") < pptx_txt.index("Слайд два")

    # XLSX
    x_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    xlsx_buf = io.BytesIO()
    with zipfile.ZipFile(xlsx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", f'<workbook xmlns="{x_ns}"/>')
        zf.writestr("xl/sharedStrings.xml", f'<sst xmlns="{x_ns}"><si><t>Таблица расчётов</t></si></sst>')
        zf.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{x_ns}"><sheetData><row><c t="inlineStr"><is><t>Ячейка</t></is></c></row></sheetData></worksheet>')
    xlsx_bytes = xlsx_buf.getvalue()
    assert extractors.detect_kind("calc.xlsx", None, xlsx_bytes) == extractors.KIND_XLSX
    xlsx_txt, _ = extractors.extract_text(extractors.KIND_XLSX, xlsx_bytes)
    assert "Таблица расчётов" in xlsx_txt and "Ячейка" in xlsx_txt

    # IPYNB
    nb_bytes = json.dumps(
        {
            "cells": [
                {"cell_type": "markdown", "source": ["# Лаба по численным методам"]},
                {"cell_type": "code", "source": ["print(42)"]},
            ]
        }
    ).encode("utf-8")
    assert extractors.detect_kind("nb.ipynb", None, nb_bytes) == extractors.KIND_IPYNB
    nb_txt, _ = extractors.extract_text(extractors.KIND_IPYNB, nb_bytes)
    assert "численным методам" in nb_txt and "print(42)" in nb_txt

    # TEX и PY
    tex_txt, _ = extractors.extract_text(extractors.KIND_TEX, b"\\section{Fourier}")
    py_txt, _ = extractors.extract_text(extractors.KIND_CODE, b"def foo():\n    return 1\n")
    assert "Fourier" in tex_txt and "def foo" in py_txt


def test_vision_error_classification_and_noisy_ocr_guard() -> None:
    from app.llm_client import LLMUnavailable

    img = [b"\xff\xd8\xff\xd9"]
    assert vision.describe_pages_detailed([]).error_kind == "no_images"

    def _raise_quota(*a, **k):
        raise LLMUnavailable("дневной лимит Vision исчерпан: vision_calls", provider="deepseek")

    def _raise_transient(*a, **k):
        raise LLMUnavailable("DeepSeek HTTP 503", provider="deepseek", status=503)

    def _raise_disabled(*a, **k):
        raise LLMUnavailable("DeepSeek HTTP 401", provider="deepseek", status=401)

    r_q = vision.describe_pages_detailed(img, call=_raise_quota)
    assert r_q.error_kind == "quota_exhausted" and r_q.retryable is False
    r_t = vision.describe_pages_detailed(img, call=_raise_transient)
    assert r_t.error_kind == "transient" and r_t.retryable is True
    r_d = vision.describe_pages_detailed(img, call=_raise_disabled)
    assert r_d.error_kind == "disabled" and r_d.retryable is False
    r_j = vision.describe_pages_detailed(img, call=lambda *a, **k: "not-json")
    assert r_j.error_kind == "bad_json" and r_j.retryable is False

    # В worker._process: transient → VisionTransientError, quota_exhausted + noisy OCR → 0 чанков
    worker = _import_worker_light()
    assert worker._is_transient_worker_error(vision.VisionTransientError("503")) is True

    indexed: list = []
    mod_calls: list = []
    saved_attrs = (
        worker.update_status,
        worker._material_tags,
        worker._material_context,
        worker._download,
        worker._resolve_file_record,
        worker._resolve_file_info,
        worker._vision_for_material,
        worker._set_moderation_status,
        worker._index_text,
        worker.extractors.detect_kind,
        worker.image_ocr.extract_image_text,
    )
    try:
        worker.update_status = lambda *a, **k: None
        worker._material_tags = lambda mid: ["scraper", "photo-material"]
        worker._material_context = lambda mid: {"title": "Скан", "moderation_status": "pending"}
        worker._download = lambda key: b"fake-img"
        worker._resolve_file_record = lambda mid, key: None
        worker._resolve_file_info = lambda mid, key: (1, 1)
        worker._set_moderation_status = lambda mid, st, note=None, **k: mod_calls.append((st, note))
        worker._index_text = lambda *a, **k: indexed.append(True)
        worker.extractors.detect_kind = lambda *a, **k: extractors.KIND_IMAGE
        worker.image_ocr.extract_image_text = lambda *a, **k: ("ПЕ ми 3 tere т) а б в", None)

        # 1) transient при reraise_transient=True → бросает VisionTransientError
        def _fake_vis_tr(mid, data, kind, txt, ctx, **kw):
            if kw.get("status_out") is not None:
                kw["status_out"].update({"error_kind": "transient", "detail": "HTTP 503", "retryable": True})
            return None

        worker._vision_for_material = _fake_vis_tr
        raised = False
        try:
            worker._process(101, "tests/s.jpg", reraise_transient=True)
        except vision.VisionTransientError:
            raised = True
        assert raised is True, "transient ошибка Vision должна уходить в Celery retry"

        # 2) quota_exhausted + шумный OCR → без индексации чанков и с точной меткой
        def _fake_vis_q(mid, data, kind, txt, ctx, **kw):
            if kw.get("status_out") is not None:
                kw["status_out"].update({"error_kind": "quota_exhausted", "detail": "limit", "retryable": False})
            return None

        worker._vision_for_material = _fake_vis_q
        worker._process(102, "tests/s2.jpg", reraise_transient=True)
        assert indexed == [], "при сбое Vision на шумном OCR чанки не должны создаваться"
        assert any("quota_exhausted" in str(n or "") for _, n in mod_calls), mod_calls
    finally:
        (
            worker.update_status,
            worker._material_tags,
            worker._material_context,
            worker._download,
            worker._resolve_file_record,
            worker._resolve_file_info,
            worker._vision_for_material,
            worker._set_moderation_status,
            worker._index_text,
            worker.extractors.detect_kind,
            worker.image_ocr.extract_image_text,
        ) = saved_attrs


async def _live_db_and_e2e_checks() -> None:
    from app import storage
    from app.db import SessionLocal

    # Проверяем доступность живой БД/HTTP; в no-DB CI делаем аккуратный SKIP.
    try:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: БД недоступна ({type(exc).__name__})")
        return

    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=15.0) as client:
            h = await client.get("/health/ready")
            if h.status_code != 200:
                print(f"SKIP live_db_checks: API /health/ready -> {h.status_code}")
                return
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: HTTP API недоступен ({type(exc).__name__})")
        return

    from app.services import binary_sanitizer

    fitz = binary_sanitizer._import_pymupdf()
    worker = _import_worker_light()

    raw_key = f"quarantine-raw/w202a-{uuid.uuid4().hex}.pdf"
    created_mid: int | None = None
    extra_keys: list[str] = [raw_key]
    try:
        # 1. Синтетический PDF с ПДн + учёным
        doc = fitz.open()
        page = doc.new_page()
        font_kwargs = {}
        if os.path.isfile("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            font_kwargs = {"fontname": "dejavu", "fontfile": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"}
        page.insert_text((50, 72), "Теория вероятностей и метод Гаусса", fontsize=12, **font_kwargs)
        page.insert_text((50, 100), "Закон Ома, преобразование Фурье и теорема Байеса", fontsize=12, **font_kwargs)
        page.insert_text((50, 128), "Лекция: случайные величины, дисперсия и математическое ожидание", fontsize=12, **font_kwargs)
        page.insert_text((50, 156), "Студент Иванов Иван, группа М8О-307Б-22", fontsize=12, **font_kwargs)
        page.insert_text((50, 184), "Телефон +7 999 555 44 33, email secret@gmail.com", fontsize=12, **font_kwargs)
        pdf_bytes = doc.tobytes()
        doc.close()

        storage.upload(raw_key, pdf_bytes, "application/pdf")
        orig_sha = hashlib.sha256(pdf_bytes).hexdigest()

        async with SessionLocal() as db:
            row = (
                await db.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, type, tags,
                            score, views, downloads, status, moderation_status, moderation_note,
                            uploader_kind, created_at, updated_at
                        )
                        VALUES (
                            'W2-02a E2E Тест вероятностей', 'Открытый студенческий архив МАИ',
                            'Теория вероятностей', 'Институт №8', '', 'lecture',
                            ARRAY['scraper', 'anonymous-source'], 0, 0, 0,
                            'processing', 'approved', NULL, 'scraper', now(), now()
                        )
                        RETURNING id
                        """
                    )
                )
            ).scalar_one()
            created_mid = int(row)
            fid = int(
                (
                    await db.execute(
                        text(
                            """
                            INSERT INTO material_files (
                                material_id, filename, storage_key, raw_storage_key,
                                size, mime_type, file_hash, original_sha256, original_ext,
                                sanitization_status, preview_status, preview_pages
                            )
                            VALUES (
                                :mid, 'Иванов_М8О-307Б-22.pdf', :raw_key, :raw_key,
                                :sz, 'application/pdf', :h, :h, 'pdf',
                                'pending', 'pending', 0
                            )
                            RETURNING id
                            """
                        ),
                        {
                            "mid": created_mid,
                            "raw_key": raw_key,
                            "sz": len(pdf_bytes),
                            "h": orig_sha,
                        },
                    )
                ).scalar_one()
            )
            await db.commit()

        # 2. До очистки: скачивание и превью ОБЯЗАНЫ отдавать 404 (fail-closed)
        async with httpx.AsyncClient(base_url=API_BASE, timeout=15.0) as client:
            r_dl_id = await client.get(f"/materials/files/{fid}/download")
            assert r_dl_id.status_code == 404, f"pending raw не должен отдаваться: {r_dl_id.status_code}"
            r_dl_key = await client.get(f"/materials/download/{raw_key}")
            assert r_dl_key.status_code == 404, f"quarantine-raw key не должен отдаваться: {r_dl_key.status_code}"
            r_prev = await client.get(f"/materials/{created_mid}/files/{fid}/preview/1")
            assert r_prev.status_code == 404, f"preview pending не должен отдаваться: {r_prev.status_code}"

        # 3. Запускаем _process с замоканным get_embeddings, LLM и Vision (0 GPU/torch, 0 DeepSeek)
        saved_emb = worker.get_embeddings
        saved_llm = worker.extract_metadata_sync
        saved_vis = worker._vision_for_material
        try:
            worker.get_embeddings = lambda batch: [[0.01] * 1024 for _ in batch]
            worker.extract_metadata_sync = lambda *a, **k: {}
            worker._vision_for_material = lambda *a, **kw: None
            await asyncio.to_thread(worker._process, created_mid, raw_key)
        finally:
            worker.get_embeddings = saved_emb
            worker.extract_metadata_sync = saved_llm
            worker._vision_for_material = saved_vis

        # 4. Проверяем состояние БД после очистки
        async with SessionLocal() as db:
            frow = (
                await db.execute(
                    text(
                        "SELECT storage_key, raw_storage_key, sanitization_status, "
                        "preview_status, preview_pages FROM material_files WHERE id = :fid"
                    ),
                    {"fid": fid},
                )
            ).mappings().one()
        clean_key = str(frow["storage_key"])
        extra_keys.append(clean_key)
        for pno in range(1, int(frow["preview_pages"] or 0) + 1):
            extra_keys.append(f"preview/{fid}/p{pno}.webp")

        assert clean_key.startswith("clean/"), clean_key
        assert frow["raw_storage_key"] is None, frow
        assert frow["sanitization_status"] == "clean", frow
        assert frow["preview_status"] == "ready" and int(frow["preview_pages"]) >= 1, frow

        # 5. Проверяем публичную выдачу очищенного файла и WebP-превью
        async with httpx.AsyncClient(base_url=API_BASE, timeout=15.0) as client:
            r_ok = await client.get(f"/materials/files/{fid}/download")
            assert r_ok.status_code == 200, r_ok.status_code
            assert r_ok.headers.get("x-content-type-options") == "nosniff"
            disp = r_ok.headers.get("content-disposition", "")
            assert "filename*=UTF-8''" in disp and "Иванов" not in unquote(disp), disp

            r_p1 = await client.get(f"/materials/{created_mid}/files/{fid}/preview/1")
            assert r_p1.status_code == 200, r_p1.status_code
            assert r_p1.headers.get("content-type", "").startswith("image/webp")
            assert r_p1.headers.get("x-content-type-options") == "nosniff"
            assert r_p1.content[:4] == b"RIFF" and r_p1.content[8:12] == b"WEBP"

            # Проверка скрытия сырого имени в GET /materials/{id}
            r_card = await client.get(f"/materials/{created_mid}")
            assert r_card.status_code == 200
            fcard = r_card.json()["files"][0]
            assert "Иванов" not in fcard["filename"] and "М8О-307Б-22" not in fcard["filename"]
            assert fcard["url"] == f"/api/materials/files/{fid}/download"
            assert "raw_storage_key" not in fcard and "sanitization_note" not in fcard

        # 6. Проверяем, что outbox-событие на удаление raw создано и отработало
        raw_exists = True
        try:
            storage.client().stat_object(settings.minio_bucket, raw_key)
        except Exception:  # noqa: BLE001
            raw_exists = False
        assert raw_exists is False, "старый объект в quarantine-raw/ должен быть удалён через Outbox"
    finally:
        for k in set(extra_keys):
            try:
                storage.remove(k)
            except Exception:  # noqa: BLE001
                pass
        if created_mid is not None:
            async with SessionLocal() as db:
                await db.execute(
                    text("DELETE FROM outbox_events WHERE (payload->>'material_id')::int = :m"),
                    {"m": created_mid},
                )
                await db.execute(text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": created_mid})
                await db.execute(text("DELETE FROM material_files WHERE material_id = :m"), {"m": created_mid})
                await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": created_mid})
                await db.commit()


def main() -> int:
    tests = [
        ("public_download_filename_and_disposition", test_public_download_filename_and_disposition),
        ("extended_extractors", test_extended_extractors),
        ("vision_error_classification_and_noisy_ocr_guard", test_vision_error_classification_and_noisy_ocr_guard),
    ]
    ok = True
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            ok = False
    try:
        asyncio.run(_live_db_and_e2e_checks())
        print("OK   live_db_and_e2e_checks")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL live_db_and_e2e_checks: {type(exc).__name__}: {exc}")
        ok = False
    if "torch" in sys.modules:
        print("FAIL no_torch: torch попал в sys.modules")
        ok = False
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(tests) + 1} групп)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
