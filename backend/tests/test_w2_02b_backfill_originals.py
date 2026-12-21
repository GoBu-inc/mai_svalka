"""Автотесты W2-02b: fail-safe апгрейд `.md` → оригинал, откат, защита DeepSeek и зачистка `(PDF)`.

Запуск: `docker compose exec -T backend python -m tests.test_w2_02b_backfill_originals`
В no-DB окружении CI live-проверки аккуратно пропускаются с `SKIP`.
Ни один тест НЕ вызывает DeepSeek (`llm_budget` дельта == 0) и НЕ тянет `torch`.
"""
from __future__ import annotations

import hashlib
import os
import sys
import types
import uuid
from unittest import mock

import httpx
from sqlalchemy import create_engine, text

from app.config import settings
from app.services import original_upgrade

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")


def _import_worker_light():
    if "app.ai_service" not in sys.modules:
        stub = types.ModuleType("app.ai_service")
        stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
        stub.get_embeddings = lambda *a, **k: []  # type: ignore[attr-defined]
        sys.modules["app.ai_service"] = stub
    import app.worker as worker_mod

    return worker_mod


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _make_sample_pdf(*, with_text: bool = True, encrypted: bool = False) -> bytes:
    from app.services import binary_sanitizer

    fitz = binary_sanitizer._import_pymupdf()
    doc = fitz.open()
    page = doc.new_page()
    if with_text:
        font_kwargs = {}
        if os.path.isfile("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            font_kwargs = {
                "fontname": "dejavu",
                "fontfile": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            }
        page.insert_text((50, 72), "Метрология, стандартизация и сертификация", fontsize=12, **font_kwargs)
        page.insert_text((50, 100), "Закон Ома, метод Гаусса, преобразование Фурье и теорема Байеса", fontsize=12, **font_kwargs)
        page.insert_text((50, 128), "Погрешности измерений, случайные величины и доверительный интервал", fontsize=12, **font_kwargs)
        page.insert_text((50, 156), "Студент Петров Сергей, группа М8О-307Б-22", fontsize=12, **font_kwargs)
        page.insert_text((50, 184), "Телефон +7 999 123 45 67, email user@gmail.com", fontsize=12, **font_kwargs)
    if encrypted:
        data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner123", user_pw="user123")
    else:
        data = doc.tobytes()
    doc.close()
    return data


def test_strip_false_format_suffix() -> None:
    assert original_upgrade.strip_false_format_suffix("Метрология и стандартизация (PDF)") == "Метрология и стандартизация"
    assert original_upgrade.strip_false_format_suffix("Курсовая работа (PDF, 1 курс)") == "Курсовая работа (1 курс)"
    assert original_upgrade.strip_false_format_suffix("Лабораторная работа (MD, №24)") == "Лабораторная работа (№24)"
    assert original_upgrade.strip_false_format_suffix("Курсовая работа · Базы данных (MD, 1 курс)") == "Курсовая работа · Базы данных (1 курс)"
    assert original_upgrade.strip_false_format_suffix("Лекции по матанализу") == "Лекции по матанализу"
    assert original_upgrade.has_false_format_suffix("Метрология и стандартизация (PDF)") is True
    assert original_upgrade.has_false_format_suffix("Лекции по матанализу") is False


def test_worker_skips_llm_and_vision_on_upgraded_clean_reindex() -> None:
    worker = _import_worker_light()
    vision_called: list[bool] = []
    meta_called: list[bool] = []
    naming_called: list[bool] = []
    indexed_kwargs: list[dict] = []

    saved = (
        worker.update_status,
        worker._material_tags,
        worker._material_context,
        worker._download,
        worker._resolve_file_record,
        worker._resolve_file_info,
        worker._vision_for_material,
        worker.extract_metadata_sync,
        worker.material_naming.suggest_names,
        worker._index_text,
        worker.extractors.detect_kind,
        worker.image_ocr.extract_pdf_text,
    )
    try:
        worker.update_status = lambda *a, **k: None
        worker._material_tags = lambda mid: ["scraper", "anonymous-source"]
        worker._material_context = lambda mid: {
            "title": "Учебный материал",
            "description": "Открытый студенческий архив МАИ",
            "moderation_status": "approved",
            "uploader_kind": "scraper",
        }
        worker._download = lambda key: b"%PDF-1.4\nfake"
        worker._resolve_file_record = lambda mid, key: {
            "id": 10,
            "filename": "clean.pdf",
            "storage_key": key,
            "raw_storage_key": None,
            "sanitization_status": "clean",
            "original_ext": "pdf",
        }
        worker._resolve_file_info = lambda mid, key: (10, 1)
        worker._vision_for_material = lambda *a, **k: vision_called.append(True) or None
        worker.extract_metadata_sync = lambda *a, **k: meta_called.append(True) or {}
        worker.material_naming.suggest_names = lambda *a, **k: naming_called.append(True)
        worker.extractors.detect_kind = lambda *a, **k: worker.extractors.KIND_PDF
        worker.image_ocr.extract_pdf_text = lambda *a, **k: ("Достаточно длинный учебный текст по физике и матанализу " * 10, None)

        def _fake_index_text(*a, **kw):
            indexed_kwargs.append(kw)

        worker._index_text = _fake_index_text
        worker._process(999, "clean/abc/material_999_10.pdf")

        assert vision_called == [], "Vision не должен вызываться для approved clean PDF после апгрейда"
        assert meta_called == [], "LLM extract_metadata не должен вызываться"
        assert naming_called == [], "LLM suggest_names не должен вызываться"
        assert len(indexed_kwargs) == 1
        assert indexed_kwargs[0].get("skip_metadata_llm") is True
        assert indexed_kwargs[0].get("skip_naming_llm") is True
    finally:
        (
            worker.update_status,
            worker._material_tags,
            worker._material_context,
            worker._download,
            worker._resolve_file_record,
            worker._resolve_file_info,
            worker._vision_for_material,
            worker.extract_metadata_sync,
            worker.material_naming.suggest_names,
            worker._index_text,
            worker.extractors.detect_kind,
            worker.image_ocr.extract_pdf_text,
        ) = saved


def test_upgrade_fail_safe_guards_unit() -> None:
    fake_mat = {
        "id": 42,
        "title": "Тест (PDF)",
        "description": "",
        "discipline": "Физика",
        "teacher": "",
        "type": "lecture",
        "tags": ["scraper", "anonymous-source"],
        "uploader_kind": "scraper",
        "moderation_status": "approved",
        "content_text": "Длинный старый текст " * 30,
    }
    fake_file = {
        "id": 420,
        "material_id": 42,
        "filename": "old.md",
        "storage_key": "legacy/old.md",
        "raw_storage_key": None,
        "legacy_storage_key": None,
        "size": 500,
        "mime_type": "text/markdown",
        "file_hash": "a" * 64,
        "original_sha256": None,
        "original_ext": "md",
        "sanitization_status": "legacy",
        "preview_status": "none",
        "preview_pages": 0,
    }
    fake_engine = object()
    with mock.patch.object(original_upgrade, "_fetch_target", return_value=(fake_mat, fake_file)):
        # 1. sha_mismatch
        r_sha = original_upgrade.upgrade_material_file(
            42, b"hello", "doc.pdf", "pdf", expected_sha256="0" * 64, engine=fake_engine  # type: ignore[arg-type]
        )
        assert r_sha.status == "sha_mismatch", r_sha

        # 2. legacy .doc / .rar
        r_doc = original_upgrade.upgrade_material_file(
            42, b"data", "old.doc", "doc", engine=fake_engine  # type: ignore[arg-type]
        )
        assert r_doc.status == "unrecoverable_legacy", r_doc
        r_rar = original_upgrade.upgrade_material_file(
            42, b"data", "old.rar", "rar", engine=fake_engine  # type: ignore[arg-type]
        )
        assert r_rar.status == "unrecoverable_legacy", r_rar

        # 3. sanitizer fail-closed
        bad_san = original_upgrade.binary_sanitizer.SanitizeResult(
            ok=False, status="failed", clean_bytes=None, ext="pdf", mime_type="application/pdf", note="encrypted"
        )
        with mock.patch.object(original_upgrade.binary_sanitizer.BinarySanitizer, "sanitize", return_value=bad_san):
            r_fail = original_upgrade.upgrade_material_file(
                42, b"%PDF-1.4\nenc", "enc.pdf", "pdf", engine=fake_engine  # type: ignore[arg-type]
            )
        assert r_fail.status == "sanitizer_failed" and r_fail.note == "encrypted", r_fail

        # 4. no_text_layer_skipped (старый >= 200 симв., новый PDF < 100 симв.)
        ok_san = original_upgrade.binary_sanitizer.SanitizeResult(
            ok=True, status="clean", clean_bytes=b"%PDF-1.4\nempty", ext="pdf", mime_type="application/pdf"
        )
        with (
            mock.patch.object(original_upgrade.binary_sanitizer.BinarySanitizer, "sanitize", return_value=ok_san),
            mock.patch.object(original_upgrade.extractors, "detect_kind", return_value="pdf"),
            mock.patch.object(original_upgrade.extractors, "extract_text", return_value=("мало", None)),
        ):
            r_notext = original_upgrade.upgrade_material_file(
                42, b"%PDF-1.4\nempty", "scan.pdf", "pdf", engine=fake_engine  # type: ignore[arg-type]
            )
        assert r_notext.status == "no_text_layer_skipped", r_notext


def _live_db_and_http_checks() -> None:
    try:
        engine = create_engine(_sync_db_url(), future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: БД недоступна ({type(exc).__name__})")
        return

    try:
        with httpx.Client(base_url=API_BASE, timeout=15.0) as client:
            if client.get("/health/ready").status_code != 200:
                print("SKIP live_db_checks: API /health/ready != 200")
                return
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: API недоступен ({type(exc).__name__})")
        return

    from app import storage

    tag = uuid.uuid4().hex[:10]
    old_md_1 = f"legacy/w202b_1_{tag}.md"
    old_md_2 = f"legacy/w202b_2_{tag}.md"
    old_md_bytes = ("Метрология и стандартизация. Закон Ома, метод Гаусса, погрешности измерений. " * 12).encode("utf-8")
    md1_sha = hashlib.sha256(old_md_bytes).hexdigest()
    md2_bytes = old_md_bytes + b"\nsecond"
    md2_sha = hashlib.sha256(md2_bytes).hexdigest()

    pdf_clean_src = _make_sample_pdf(with_text=True, encrypted=False)
    pdf_enc_src = _make_sample_pdf(with_text=True, encrypted=True)
    pdf_sha = hashlib.sha256(pdf_clean_src).hexdigest()

    mid1: int | None = None
    mid2: int | None = None
    extra_keys: list[str] = [old_md_1, old_md_2]
    try:
        storage.upload(old_md_1, old_md_bytes, "text/markdown")
        storage.upload(old_md_2, md2_bytes, "text/markdown")

        with engine.begin() as conn:
            mid1 = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, type, tags,
                            score, views, downloads, status, moderation_status, uploader_kind,
                            content_text, created_at, updated_at
                        )
                        VALUES (
                            'W2-02b Тест метрологии (PDF)', 'Открытый студенческий архив МАИ',
                            'Метрология', 'Институт №8', '', 'lecture',
                            ARRAY['scraper', 'anonymous-source'], 0, 0, 0,
                            'ready', 'approved', 'scraper', :ct, now(), now()
                        )
                        RETURNING id
                        """
                    ),
                    {"ct": old_md_bytes.decode("utf-8")},
                ).scalar_one()
            )
            fid1 = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO material_files (
                            material_id, filename, storage_key, size, mime_type, file_hash,
                            original_ext, sanitization_status, preview_status, preview_pages
                        )
                        VALUES (
                            :mid, 'legacy1.md', :key, :sz, 'text/markdown', :h,
                            'md', 'legacy', 'none', 0
                        )
                        RETURNING id
                        """
                    ),
                    {"mid": mid1, "key": old_md_1, "sz": len(old_md_bytes), "h": md1_sha},
                ).scalar_one()
            )
            mid2 = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO materials (
                            title, description, discipline, institute, teacher, type, tags,
                            score, views, downloads, status, moderation_status, uploader_kind,
                            content_text, created_at, updated_at
                        )
                        VALUES (
                            'W2-02b Дубль тест', 'Открытый студенческий архив МАИ',
                            'Метрология', 'Институт №8', '', 'lecture',
                            ARRAY['scraper', 'anonymous-source'], 0, 0, 0,
                            'ready', 'approved', 'scraper', :ct, now(), now()
                        )
                        RETURNING id
                        """
                    ),
                    {"ct": md2_bytes.decode("utf-8")},
                ).scalar_one()
            )
            fid2 = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO material_files (
                            material_id, filename, storage_key, size, mime_type, file_hash,
                            original_ext, sanitization_status, preview_status, preview_pages
                        )
                        VALUES (
                            :mid, 'legacy2.md', :key, :sz, 'text/markdown', :h,
                            'md', 'legacy', 'none', 0
                        )
                        RETURNING id
                        """
                    ),
                    {"mid": mid2, "key": old_md_2, "sz": len(md2_bytes), "h": md2_sha},
                ).scalar_one()
            )

        # 1. sha_mismatch не ломает живой .md
        r_bad_sha = original_upgrade.upgrade_material_file(
            mid1, pdf_clean_src, "doc.pdf", "pdf", expected_sha256="f" * 64, enqueue_reindex=False, engine=engine
        )
        assert r_bad_sha.status == "sha_mismatch", r_bad_sha

        # 2. Зашифрованный PDF → fail-closed, .md и approved сохранены
        r_enc = original_upgrade.upgrade_material_file(
            mid1, pdf_enc_src, "enc.pdf", "pdf", enqueue_reindex=False, engine=engine
        )
        assert r_enc.status == "sanitizer_failed", r_enc
        with engine.connect() as conn:
            chk = conn.execute(
                text(
                    "SELECT m.moderation_status, m.title, mf.storage_key "
                    "FROM materials m JOIN material_files mf ON mf.material_id=m.id WHERE m.id=:mid"
                ),
                {"mid": mid1},
            ).mappings().one()
            assert chk["moderation_status"] == "approved"
            assert chk["storage_key"] == old_md_1
            assert "(PDF)" in chk["title"]

        # 3. Успешный апгрейд через HTTP internal endpoint (enqueue_reindex=0, 0 DeepSeek)
        with httpx.Client(base_url=API_BASE, timeout=30.0) as client:
            resp = client.post(
                f"/internal/materials/{mid1}/upgrade-original",
                headers={"X-Ingest-Token": settings.scraper_ingest_token},
                data={
                    "original_ext": "pdf",
                    "original_sha256": pdf_sha,
                    "enqueue_reindex": "0",
                },
                files={"file": ("Петров_М8О-307Б-22.pdf", pdf_clean_src, "application/pdf")},
            )
            assert resp.status_code == 200, f"{resp.status_code}: {resp.text}"
            body = resp.json()
            assert body["status"] == "upgraded", body
            assert body["material_id"] == mid1 and body["file_id"] == fid1
            assert body["ext"] == "pdf" and body["preview_status"] == "ready" and body["preview_pages"] >= 1

        with engine.connect() as conn:
            m_row = conn.execute(
                text("SELECT title, moderation_status, search_tsv IS NOT NULL AS has_tsv FROM materials WHERE id=:mid"),
                {"mid": mid1},
            ).mappings().one()
            f_row = conn.execute(
                text(
                    "SELECT storage_key, legacy_storage_key, filename, mime_type, "
                    "sanitization_status, preview_status, preview_pages FROM material_files WHERE id=:fid"
                ),
                {"fid": fid1},
            ).mappings().one()
        clean_key = str(f_row["storage_key"])
        extra_keys.append(clean_key)
        for pno in range(1, int(f_row["preview_pages"]) + 1):
            extra_keys.append(f"preview/{fid1}/p{pno}.webp")

        assert m_row["moderation_status"] == "approved"
        assert m_row["title"] == "W2-02b Тест метрологии", m_row["title"]
        assert m_row["has_tsv"] is True
        assert clean_key.startswith("clean/"), clean_key
        assert f_row["legacy_storage_key"] == old_md_1
        assert f_row["mime_type"] == "application/pdf"
        assert f_row["sanitization_status"] == "clean"
        assert "Петров" not in f_row["filename"] and "М8О-307Б-22" not in f_row["filename"]

        # 4. Проверяем живую выдачу PDF и WebP-превью
        with httpx.Client(base_url=API_BASE, timeout=15.0) as client:
            r_prev = client.get(f"/materials/{mid1}/files/{fid1}/preview/1")
            assert r_prev.status_code == 200 and r_prev.headers.get("content-type", "").startswith("image/webp")
            r_dl = client.get(f"/materials/files/{fid1}/download")
            assert r_dl.status_code == 200 and r_dl.headers.get("content-type", "").startswith("application/pdf")
            assert r_dl.headers.get("x-content-type-options") == "nosniff"
            assert "Петров" not in r_dl.headers.get("content-disposition", "")

        # 5. Коллизия UNIQUE(material_files.file_hash) → duplicate_clean_hash без UniqueViolation
        r_dup = original_upgrade.upgrade_material_file(
            mid2, pdf_clean_src, "dup.pdf", "pdf", enqueue_reindex=False, engine=engine
        )
        assert r_dup.status == "duplicate_clean_hash", r_dup
        assert r_dup.duplicate_of == mid1, r_dup
        with engine.connect() as conn:
            f2 = conn.execute(
                text("SELECT storage_key, mime_type FROM material_files WHERE id=:fid"),
                {"fid": fid2},
            ).mappings().one()
            assert f2["storage_key"] == old_md_2 and f2["mime_type"] == "text/markdown"

        # 6. Откат по legacy_storage_key
        rb = original_upgrade.rollback_upgraded_file(mid1, enqueue_reindex=False, engine=engine)
        assert rb["status"] == "rolled_back", rb
        with engine.connect() as conn:
            f1_after = conn.execute(
                text(
                    "SELECT storage_key, legacy_storage_key, mime_type, sanitization_status, "
                    "preview_status, preview_pages FROM material_files WHERE id=:fid"
                ),
                {"fid": fid1},
            ).mappings().one()
            assert f1_after["storage_key"] == old_md_1
            assert f1_after["legacy_storage_key"] is None
            assert f1_after["mime_type"] == "text/markdown"
            assert f1_after["sanitization_status"] == "legacy"
            assert f1_after["preview_status"] == "none" and f1_after["preview_pages"] == 0

        # clean/ и preview/ должны быть удалены через Outbox
        still_exists = True
        try:
            storage.client().stat_object(settings.minio_bucket, clean_key)
        except Exception:  # noqa: BLE001
            still_exists = False
        assert still_exists is False, "clean_key должен быть удалён после rollback"

        # 7. Живой инвариант БД: 0 approved .md с (PDF) в заголовке
        if os.environ.get("W2_02B_PRE_BACKFILL") != "1":
            with engine.connect() as conn:
                false_pdf_cnt = int(
                    conn.execute(
                        text(
                            """
                            SELECT count(*) FROM materials m
                            JOIN material_files mf ON mf.material_id = m.id
                            WHERE m.moderation_status = 'approved'
                              AND (mf.mime_type = 'text/markdown' OR lower(mf.filename) LIKE '%.md')
                              AND m.title ~* '\\(PDF\\)'
                            """
                        )
                    ).scalar()
                    or 0
                )
            assert false_pdf_cnt == 0, f"Найдены approved .md материалы с ложным (PDF): {false_pdf_cnt}"
    finally:
        for k in set(extra_keys):
            try:
                storage.remove(k)
            except Exception:  # noqa: BLE001
                pass
        with engine.begin() as conn:
            for mid in (mid1, mid2):
                if mid is not None:
                    conn.execute(
                        text("DELETE FROM outbox_events WHERE (payload->>'material_id')::int = :m"),
                        {"m": mid},
                    )
                    conn.execute(text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": mid})
                    conn.execute(text("DELETE FROM material_files WHERE material_id = :m"), {"m": mid})
                    conn.execute(text("DELETE FROM materials WHERE id = :m"), {"m": mid})
        engine.dispose()


def main() -> int:
    tests = [
        ("strip_false_format_suffix", test_strip_false_format_suffix),
        ("worker_skips_llm_and_vision_on_upgraded_clean_reindex", test_worker_skips_llm_and_vision_on_upgraded_clean_reindex),
        ("upgrade_fail_safe_guards_unit", test_upgrade_fail_safe_guards_unit),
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
        _live_db_and_http_checks()
        print("OK   live_db_and_http_checks")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL live_db_and_http_checks: {type(exc).__name__}: {exc}")
        ok = False
    if "torch" in sys.modules:
        print("FAIL no_torch: torch попал в sys.modules")
        ok = False
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(tests) + 1} групп)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
