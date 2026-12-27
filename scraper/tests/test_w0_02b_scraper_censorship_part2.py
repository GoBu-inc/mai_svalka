"""Офлайн-тесты пакета W0-02b (часть 2/2): Я.Диск, конвейеры, импорты и карантин.

Проверки выполняются полностью без сети, Telegram, GitHub, Я.Диска, БД и MinIO:
4) `yandex_disk.py`: отсев до скачивания, отсев грязного тела (текст/PDF) до
   `ingest_file`, `pending` на `spam_links`, анонимизация валидного файла.
5) `pipeline/staged.py`: блокировка `hard_block` (и мата без `manual_override`).
6) `pipeline/articles.py`: отклонение `hard_block`/`bit.ly`, маскирование `[***]`.
7) `pipeline/materials.py`: pre-HTTP блокировка и обработка HTTP `422`.
8) `pipeline/censor_gate.py`, `tg/pipeline.py` и проверка отсутствия ML/`fitz`/`pymupdf`.
9) Исключение заблокированного карантина (вкл. `"reports maintenance:"`) из автоаудита.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import httpx

from scraper import censorship
from scraper.adapters import yandex_disk
from scraper.adapters.base import ArticleItem
from scraper.pipeline import articles, censor_gate, materials, staged
from scraper.settings import get_settings
from scraper.tg import pipeline as tg_pipeline_mod
from scraper.tg.cloud.base import CloudFile, DownloadedCloud
from scraper.tg.types import KIND_DOCUMENT, TgDocument, TgMessage


def _make_docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


# --- 4. yandex_disk.py (P1-23 + анонимизация) ---------------------------------


def test_yandex_disk_censorship_and_anonymization(monkeypatch, tmp_path: Path) -> None:
    from scraper import repository
    from scraper.tg import cloud as cloud_pkg
    from scraper.tg.cloud import yandex as yandex_mod

    clean_file = tmp_path / "lr3.txt"
    clean_file.write_text("Лабораторная работа по ООП. Наследование и полиморфизм.", encoding="utf-8")
    dirty_file = tmp_path / "dirty.txt"
    dirty_file.write_text("Секретный спам: казино 1xbet промокод", encoding="utf-8")
    link_file = tmp_path / "link.txt"
    link_file.write_text("Учебный конспект. Подробности https://bit.ly/xyz", encoding="utf-8")

    cloud_files = [
        CloudFile(
            host="yandex",
            url="https://downloader.disk.yandex.ru/1",
            filename_hint="порно_18_сборник.pdf",
            folder_path="/Архив",
            md5="m1",
            sha256="1" * 64,
        ),
        CloudFile(
            host="yandex",
            url="https://downloader.disk.yandex.ru/2",
            filename_hint="конспект.txt",
            folder_path="/Архив",
            md5="m2",
            sha256="2" * 64,
        ),
        CloudFile(
            host="yandex",
            url="https://downloader.disk.yandex.ru/3",
            filename_hint="ссылка.txt",
            folder_path="/Архив",
            md5="m3",
            sha256="3" * 64,
        ),
        CloudFile(
            host="yandex",
            url="https://downloader.disk.yandex.ru/4",
            filename_hint="ЛР3_Иванов_Иван_Иванович_М8О-211Б-23.txt",
            folder_path="/М8О-211Б-23/ООП",
            md5="m4",
            sha256="4" * 64,
        ),
    ]

    downloaded_hints: list[str] = []

    def _fake_download(client, cf, dest_dir, **kwargs):
        downloaded_hints.append(cf.filename_hint)
        if cf.md5 == "m2":
            p = dirty_file
        elif cf.md5 == "m3":
            p = link_file
        else:
            p = clean_file
        return DownloadedCloud(
            url=cf.url,
            filename=cf.filename_hint,
            path=str(p),
            size=p.stat().st_size,
            sha256=cf.sha256,
            md5=cf.md5,
            mime="text/plain",
        )

    queued: list[dict] = []
    ingested: list[dict] = []
    monkeypatch.setattr(yandex_mod, "resolve_folder", lambda *a, **k: (cloud_files, {"total_files": 4, "folders": 1}))
    monkeypatch.setattr(cloud_pkg, "download", _fake_download)
    monkeypatch.setattr("scraper.ssrf.assert_public_url", lambda *a, **k: None)
    monkeypatch.setattr(repository, "create_run", lambda *a, **k: 1)
    monkeypatch.setattr(repository, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(repository, "update_source_state", lambda *a, **k: None)
    monkeypatch.setattr(repository, "list_subjects", lambda: [{"id": 5, "canonical_name": "ООП", "aliases": ["ооп"]}])
    monkeypatch.setattr(repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(
        repository,
        "insert_queue_item",
        lambda payload: queued.append(dict(payload)) or len(queued),
    )
    monkeypatch.setattr(repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(materials, "wait_for_worker_slot", lambda *a, **k: 0)
    monkeypatch.setattr(
        materials,
        "ingest_file",
        lambda *a, **k: ingested.append(dict(k)) or {"material_id": 501},
    )

    settings = replace(get_settings(), max_ingest_per_run=10)
    stats = yandex_disk.run_yandex_source(
        settings,
        {
            "id": 99,
            "name": "Студенческий Я.Диск",
            "base_url": "https://disk.yandex.ru/d/test-folder",
            "config_json": {"max_files_per_run": 10},
        },
        dry_run=False,
    )

    assert "порно_18_сборник.pdf" not in downloaded_hints
    rejected_q = [q for q in queued if q["moderation_status"] == "rejected"]
    assert rejected_q and rejected_q[0]["moderation_note"].startswith("censored:")
    pending_q = [q for q in queued if q["moderation_status"] == "pending"]
    assert pending_q and pending_q[0]["ai_classification"]["auto_approve"] is False
    assert len(ingested) == 1
    sent = ingested[0]
    assert sent["is_anonymous_source"] is True
    assert sent["source_url"] == "https://disk.yandex.ru/d/test-folder"
    assert "Иванов" not in sent["title"]
    assert "М8О-211Б-23" not in sent["title"]
    assert "Иванов" not in sent["filename"]
    assert "М8О-211Б-23" not in sent["filename"]
    assert "Открытый студенческий архив МАИ" in sent["description"]
    assert stats.censored == 2
    assert stats.ingest_failures == 0
    assert set(stats.as_dict().keys()) == {
        "pages_scanned",
        "pages_changed",
        "items_created",
        "items_skipped",
    }


# --- 5. pipeline/staged.py (P1-23) --------------------------------------------


def test_staged_rejects_hard_block_and_respects_manual_override(monkeypatch, tmp_path: Path) -> None:
    rel_hard = "incoming/aa/hard.txt"
    p_hard = tmp_path / rel_hard
    p_hard.parent.mkdir(parents=True, exist_ok=True)
    p_hard.write_text("казино 1xbet промокод", encoding="utf-8")

    rel_prof = "incoming/bb/prof.txt"
    p_prof = tmp_path / rel_prof
    p_prof.parent.mkdir(parents=True, exist_ok=True)
    p_prof.write_text("бллять, конспект по матану", encoding="utf-8")

    rel_prof_ok = "incoming/cc/prof_ok.txt"
    p_prof_ok = tmp_path / rel_prof_ok
    p_prof_ok.parent.mkdir(parents=True, exist_ok=True)
    p_prof_ok.write_text("бллять, конспект по матану", encoding="utf-8")

    items = [
        {
            "id": 1,
            "title": "Лекция 1",
            "filename": "hard.txt",
            "mime_type": "text/plain",
            "file_sha256": "a" * 64,
            "payload_json": {"staging_path": rel_hard},
            "ai_classification": {"manual_override": {"canonical_subject": "Физика"}},
        },
        {
            "id": 2,
            "title": "Лекция 2",
            "filename": "prof.txt",
            "mime_type": "text/plain",
            "file_sha256": "b" * 64,
            "payload_json": {"staging_path": rel_prof},
            "ai_classification": {},
        },
        {
            "id": 3,
            "title": "Лекция 3",
            "filename": "prof_ok.txt",
            "mime_type": "text/plain",
            "file_sha256": "c" * 64,
            "payload_json": {"staging_path": rel_prof_ok},
            "ai_classification": {"manual_override": {"canonical_subject": "Физика"}},
        },
    ]

    statuses: list[tuple[int, str, str | None]] = []
    ingested_ids: list[str] = []
    monkeypatch.setattr(staged.repository, "approved_staged_items", lambda limit=3: items)
    monkeypatch.setattr(
        staged.repository,
        "set_moderation_status",
        lambda iid, status, note=None: statuses.append((iid, status, note)),
    )
    monkeypatch.setattr(staged.repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(
        staged,
        "ingest_file",
        lambda *a, **k: ingested_ids.append(k["sha256"]) or {"material_id": 777},
    )

    settings = replace(get_settings(), tg_staging_dir=str(tmp_path), tg_staging_max_mb=100)
    done = staged.ingest_approved_staged(settings, limit=10)

    assert done == 1
    assert ingested_ids == ["c" * 64]
    assert (1, "rejected", "censored:gambling_spam") in statuses
    assert (2, "rejected", "censored:profanity") in statuses
    assert not p_hard.exists()
    assert not p_prof.exists()
    assert not p_prof_ok.exists()


# --- 6. pipeline/articles.py (P1-23) ------------------------------------------


def test_articles_censorship_and_mask(monkeypatch) -> None:
    saved: list[dict] = []
    monkeypatch.setattr(
        articles.repository,
        "upsert_article",
        lambda **kwargs: saved.append(kwargs) or True,
    )

    assert not articles.save_article(
        ArticleItem(url="https://mai.ru/1", title="казино 1xbet", markdown="Обычный текст"), 1
    )
    assert not articles.save_article(
        ArticleItem(url="https://mai.ru/2", title="Конспект", markdown="Ссылка https://bit.ly/x"), 1
    )
    assert not articles.save_article(
        ArticleItem(url="https://mai.ru/3", title="Конспект", markdown="Купить мефедрон 24/7"), 1
    )
    assert len(saved) == 0

    assert articles.save_article(
        ArticleItem(url="https://mai.ru/4", title="Шпаргалка", markdown="Ох бллять сложный билет"), 1
    )
    assert len(saved) == 1
    assert "[***]" in saved[0]["content_md"]
    assert "бллять" not in saved[0]["content_md"]
    expected_hash = hashlib.sha256(saved[0]["content_md"].encode("utf-8")).hexdigest()
    assert saved[0]["content_hash"] == expected_hash

    benign_md = "Темы курса: криптография, вебкамера в лабе OpenCV и анал. геометрия."
    assert articles.save_article(
        ArticleItem(url="https://mai.ru/5", title="Программа курса МАИ", markdown=benign_md), 1
    )
    assert len(saved) == 2
    assert saved[1]["content_md"] == benign_md


# --- 7. pipeline/materials.py (P1-23) -----------------------------------------


def test_materials_pre_http_and_422_censored(monkeypatch) -> None:
    http_called = {"n": 0}

    def _no_http(*a, **k):
        http_called["n"] += 1
        raise AssertionError("HTTP не должен вызываться при pre-check блокировке")

    monkeypatch.setattr(materials.httpx, "Client", _no_http)
    res_pre = materials.ingest_file(
        get_settings(),
        fileobj=io.BytesIO(b"data"),
        filename="file.txt",
        mime="text/plain",
        title="казино 1xbet",
        description="описание",
        discipline="Физика",
        institute="",
        course=1,
        teacher="",
        db_type="lecture",
        source_url="",
        sha256="a" * 64,
    )
    assert http_called["n"] == 0
    assert res_pre is not None and res_pre["censored"] is True and res_pre["material_id"] is None

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "censored:gambling_spam:ru_kazino"})

    monkeypatch.undo()
    real_client = httpx.Client
    monkeypatch.setattr(
        materials.httpx,
        "Client",
        lambda *a, **k: real_client(transport=httpx.MockTransport(_handler)),
    )
    res_422 = materials.ingest_file(
        get_settings(),
        fileobj=io.BytesIO(b"clean text"),
        filename="file.txt",
        mime="text/plain",
        title="Конспект по физике",
        description="Открытый студенческий архив МАИ",
        discipline="Физика",
        institute="",
        course=1,
        teacher="",
        db_type="lecture",
        source_url="",
        sha256="b" * 64,
    )
    assert res_422 is not None
    assert res_422["censored"] is True
    assert res_422["material_id"] is None
    assert res_422["status_code"] == 422
    assert res_422["category"] == "gambling_spam"


# --- 8. censor_gate, tg/pipeline и изоляция импортов -------------------------


def test_censor_gate_extract_preview(monkeypatch, tmp_path: Path) -> None:
    stream = io.BytesIO("привет мир".encode("utf-8"))
    stream.seek(5)
    assert censor_gate.extract_text_preview(stream, filename="note.txt") == "привет мир"
    assert stream.tell() == 5

    docx_path = tmp_path / "doc.docx"
    docx_path.write_bytes(_make_docx("Конспект по математике"))
    assert "Конспект по математике" in censor_gate.extract_text_preview(docx_path)

    monkeypatch.setattr(censor_gate.privacy, "pdf_text", lambda raw: "PDF содержимое")
    assert censor_gate.extract_text_preview(b"%PDF-1.4", filename="a.pdf") == "PDF содержимое"

    assert censor_gate.extract_text_preview(b"\x00\x01\x02", filename="raw.bin") == ""


def test_tg_pipeline_censorship(monkeypatch, tmp_path: Path) -> None:
    queued: list[dict] = []
    monkeypatch.setattr(tg_pipeline_mod.repository, "insert_queue_item", lambda p: queued.append(dict(p)) or 1)
    monkeypatch.setattr(tg_pipeline_mod.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(tg_pipeline_mod.repository, "find_queue_by_sha", lambda *a, **k: None)

    settings = replace(
        get_settings(),
        tg_staging_dir=str(tmp_path),
        tg_cloud_enabled=False,
        tg_auto_approve_confidence=0.8,
        tg_reject_below=0.45,
    )
    pipe = tg_pipeline_mod.TgPipeline(
        settings,
        {"id": 1, "name": "МАИ", "chat_ref": "@mai"},
        subject_map={"Физика": 2},
        institute_map={},
        subject_institute_map={},
        staging_base=tmp_path,
    )

    bad_path = tmp_path / "bad.txt"
    bad_path.write_text("казино 1xbet промокод", encoding="utf-8")
    head = TgMessage(
        chat_id=1,
        chat_title="МАИ",
        message_id=1,
        kind=KIND_DOCUMENT,
        document=TgDocument(name="bad.txt", size=bad_path.stat().st_size, mime="text/plain"),
        text="Конспект по физике",
    )
    cand = tg_pipeline_mod._Candidate(
        path=bad_path,
        filename="bad.txt",
        mime="text/plain",
        size=bad_path.stat().st_size,
        sha256="1" * 64,
        md5="2" * 32,
        title_hint="Конспект",
    )
    res = asyncio.run(pipe._process_candidate(head, cand))
    assert res.status == "rejected"
    assert res.reason.startswith("censored:")
    assert not bad_path.exists()
    assert queued and queued[0]["moderation_status"] == "rejected"


def test_w0_02b_no_ml_or_fitz_imports() -> None:
    forbidden = {"torch", "transformers", "sentence_transformers", "easyocr", "fitz", "pymupdf", "numpy"}
    loaded = {name.split(".")[0] for name in sys.modules}
    assert not (forbidden & loaded), sorted(forbidden & loaded)
    assert not any(name.startswith("app.") for name in sys.modules)
    assert censorship.check_text("https://mai.ru/study").action == censorship.ACTION_ALLOW


# --- 9. Исключение заблокированного карантина из выборок автоаудита -----------


def test_audit_queries_exclude_locked_quarantine() -> None:
    import inspect

    import pytest

    from scraper import repository

    assert repository.LOCKED_QUARANTINE_NOTE_PREFIXES == (
        "W0-01:",
        "AI Vision: карантин ПДн",
        "auto-quarantine:",
        "auto_quarantine:",
        "Карантин ",
        "reports maintenance:",
    )

    sql_vision = repository.VISION_AUDIT_CANDIDATES_SQL
    sql_ugc = inspect.getsource(repository.ugc_pending_audit_candidates)
    common_clauses = (
        "NOT LIKE 'W0-01:%'",
        "NOT LIKE 'AI Vision: карантин ПДн%'",
        "NOT LIKE 'auto-quarantine:%'",
        "NOT LIKE 'Карантин %'",
        "NOT LIKE 'reports maintenance:%'",
    )
    for label, sql in (("VISION_AUDIT_CANDIDATES_SQL", sql_vision), ("ugc_pending_audit_candidates", sql_ugc)):
        for clause in common_clauses:
            assert clause in sql, f"{label} missing: {clause}"
    assert r"NOT LIKE 'auto\_quarantine:%'" in sql_vision
    assert r"NOT LIKE 'auto\\_quarantine:%'" in sql_ugc

    try:
        from sqlalchemy import text

        from scraper.db import session

        with session() as db:
            locked_rows = db.execute(
                text(
                    "SELECT id FROM materials "
                    "WHERE moderation_status = 'pending' AND ("
                    "  BTRIM(COALESCE(moderation_note, '')) LIKE 'W0-01:%' "
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'AI Vision: карантин ПДн%' "
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'auto-quarantine:%' "
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'auto\\_quarantine:%' "
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'Карантин %' "
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'reports maintenance:%'"
                    ")"
                )
            ).all()
        locked_ids = {int(row[0]) for row in locked_rows} | {1536, 2432, 2461}
        vision_ids = {int(row["id"]) for row in repository.vision_audit_candidates(200)}
        ugc_ids = {int(row["id"]) for row in repository.ugc_pending_audit_candidates(200)}
    except Exception as exc:  # noqa: BLE001 — интеграционная часть опциональна вне контейнера
        pytest.skip(f"БД недоступна для живой проверки карантина: {exc}")

    assert not (locked_ids & vision_ids), sorted(locked_ids & vision_ids)
    assert not (locked_ids & ugc_ids), sorted(locked_ids & ugc_ids)
