"""Офлайн-тесты пакета W0-02b: P0-06 (tg/harvester.py) и P1-23 (все конвейеры скрапера).

Проверки выполняются полностью без сети, Telegram, GitHub, Я.Диска, БД и MinIO:
1) `harvester.py`: отсутствие `UnboundLocalError` при цензуре документа, блокировка
   `hard_block`/мата внутри тела (`clean_text`/`raw_text`), перевод в `pending`
   (`auto_approve=False`) при `ACTION_PENDING` (`bit.ly` / `t.me/+invite`) только в теле.
2) `crawler.py`: отсев грязных вложений до скачивания, блокировка по телу, `pending`
   на `spam_links`.
3) `github_mai.py`: отсев грязного пути/`repo_description` до скачивания, отсев
   `hard_block` в теле с `0` `ingest_file` и `0` `ingest_failures`, маскирование
   одиночного мата `[***]` в комментарии кода, `pending` на `spam_links`.
4) `yandex_disk.py`: отсев до скачивания, отсев грязного тела (текст/PDF) до
   `ingest_file`, `pending` на `spam_links`, анонимизация валидного файла
   (`is_anonymous_source=True`, `source_url=""`, очищенные `title`/`filename`/`description`).
5) `pipeline/staged.py`: блокировка `hard_block` (и мата без `manual_override`) с
   переводом в `rejected` и удалением staging-файла; пропуск мата при `manual_override`.
6) `pipeline/articles.py`: отклонение `hard_block`/`bit.ly`, маскирование `[***]`
   при одиночном мате в теле, пропуск легитимной статьи МАИ.
7) `pipeline/materials.py`: pre-HTTP блокировка и штатная обработка HTTP `422`
   с `"censored:hard_block:..."`.
8) `pipeline/censor_gate.py`, `tg/pipeline.py` и проверка отсутствия ML/`fitz`/`pymupdf`.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx

from scraper import censorship, crawler
from scraper.adapters import github_mai, yandex_disk
from scraper.adapters.base import ArticleItem, FileCandidate
from scraper.classify_index import GroupIndex, SubjectIndex, TeacherIndex
from scraper.pipeline import articles, censor_gate, materials, staged
from scraper.settings import get_settings
from scraper.tg import harvester, staging
from scraper.tg import pipeline as tg_pipeline_mod
from scraper.tg.cloud.base import CloudFile, DownloadedCloud
from scraper.tg.types import KIND_DOCUMENT, TgDocument, TgMessage

LONG_EDU_BODY = (
    "Теория вероятностей и математическая статистика. "
    "Формула полной вероятности, теорема Байеса, распределение Пуассона и "
    "центральная предельная теорема. Разбор экзаменационных задач и билетов. "
) * 10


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


def _harvester_ctx() -> SimpleNamespace:
    subjects = [
        {"id": 4, "canonical_name": "Теория вероятностей", "aliases": ["тервер"]},
    ]
    return SimpleNamespace(
        subject_index=SubjectIndex(subjects),
        subject_map={"Теория вероятностей": 4},
        teacher_index=TeacherIndex([]),
        group_index=GroupIndex([]),
        institute_map={8: 8},
        subject_institute_map={},
    )


def _harvester_settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(max_processing_materials=1, tg_staging_dir=str(tmp_path))


# --- 1. harvester.py (P0-06) --------------------------------------------------


def test_harvester_publish_no_unbound_local_error(monkeypatch, tmp_path: Path) -> None:
    queued: list[dict] = []
    ingested: list[dict] = []
    monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(
        harvester.repository,
        "insert_queue_item",
        lambda payload: queued.append(dict(payload)) or 11,
    )
    monkeypatch.setattr(
        harvester,
        "ingest_file",
        lambda *a, **k: ingested.append(dict(k)) or {"material_id": 1},
    )

    stats = harvester.SyncStats()
    post = harvester.TgPost(message_id=101, text="казино 1xbet промокод заходите")
    outcome = harvester._publish(
        _harvester_ctx(),
        _harvester_settings(tmp_path),
        handle="mai_study",
        chat_id=-1001,
        post=post,
        context_text="",
        data=LONG_EDU_BODY.encode("utf-8"),
        filename="Лекция_тервер.md",
        source_id=3,
        stats=stats,
    )

    assert outcome == "skipped"
    assert not ingested
    assert len(queued) == 1
    assert queued[0]["moderation_status"] == "rejected"
    assert queued[0]["moderation_note"].startswith("censored:")
    assert queued[0]["filename"].endswith(".md")


def test_harvester_publish_blocks_hard_and_profanity_in_body(monkeypatch, tmp_path: Path) -> None:
    for bad_snippet in ("казино 1xbet промокод", "в тексте есть бллять мат"):
        queued: list[dict] = []
        ingested: list[dict] = []
        monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a, **k: None)
        monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a, **k: None)
        monkeypatch.setattr(
            harvester.repository,
            "insert_queue_item",
            lambda payload: queued.append(dict(payload)) or 12,
        )
        monkeypatch.setattr(
            harvester,
            "ingest_file",
            lambda *a, **k: ingested.append(dict(k)) or {"material_id": 1},
        )

        stats = harvester.SyncStats()
        post = harvester.TgPost(message_id=102, text="Лекции по теории вероятностей")
        body = f"{LONG_EDU_BODY}\n{bad_snippet}\n"
        outcome = harvester._publish(
            _harvester_ctx(),
            _harvester_settings(tmp_path),
            handle="mai_study",
            chat_id=-1001,
            post=post,
            context_text="",
            data=body.encode("utf-8"),
            filename="Лекция_1.md",
            source_id=3,
            stats=stats,
        )

        assert outcome == "skipped", bad_snippet
        assert not ingested, bad_snippet
        assert queued and queued[0]["moderation_status"] == "rejected", bad_snippet
        assert queued[0]["moderation_note"].startswith("censored:"), bad_snippet


def test_harvester_publish_spam_links_in_body_sets_pending(monkeypatch, tmp_path: Path) -> None:
    for link in ("https://bit.ly/abc123", "https://t.me/+InviteLink123"):
        queued: list[dict] = []
        ingested: list[dict] = []
        monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a, **k: None)
        monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a, **k: None)
        monkeypatch.setattr(
            harvester.repository,
            "insert_queue_item",
            lambda payload: queued.append(dict(payload)) or 13,
        )
        monkeypatch.setattr(
            harvester,
            "ingest_file",
            lambda *a, **k: ingested.append(dict(k)) or {"material_id": 1},
        )

        stats = harvester.SyncStats()
        post = harvester.TgPost(message_id=103, text="Лекции по теории вероятностей")
        body = f"{LONG_EDU_BODY}\nДополнительно: {link}\n"
        outcome = harvester._publish(
            _harvester_ctx(),
            _harvester_settings(tmp_path),
            handle="mai_study",
            chat_id=-1001,
            post=post,
            context_text="",
            data=body.encode("utf-8"),
            filename="Лекция_2.md",
            source_id=3,
            stats=stats,
        )

        assert outcome == "pending", link
        assert not ingested, link
        assert len(queued) == 1, link
        assert queued[0]["moderation_status"] == "pending", link
        assert queued[0]["ai_classification"]["auto_approve"] is False, link
        assert queued[0]["ai_classification"].get("censored_pending") == "spam_links", link


# --- 2. crawler.py (P1-23) ----------------------------------------------------


def _crawler_ctx(*, anonymize: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(max_ingest_per_run=10, max_processing_materials=1),
        source_id=7,
        run_id=1,
        stats=crawler.RunStats(),
        ai=None,
        matcher=None,
        subject_map={"Физика": 2},
        respect_robots=False,
        robots=None,
        ignored_robot_paths=[],
        skip_admin_documents=True,
        anonymize_student=anonymize,
        ingested=0,
        resolve_institute_id=lambda cls: 8,
    )


def test_crawler_handle_file_censorship(monkeypatch) -> None:
    # A) Грязное имя/анкор → отсев до download_attachment.
    downloaded_called = {"n": 0}
    monkeypatch.setattr(
        crawler,
        "download_attachment",
        lambda *a, **k: downloaded_called.__setitem__("n", downloaded_called["n"] + 1),
    )
    ctx_a = _crawler_ctx()
    crawler._handle_file(
        ctx_a,
        object(),
        FileCandidate(
            url="https://mai.ru/files/casino_1xbet.pdf",
            filename="casino_1xbet.pdf",
            anchor_text="казино 1xbet бонус",
            page_url="https://mai.ru/study",
        ),
        SimpleNamespace(title="Учебный раздел"),
        "",
    )
    assert downloaded_called["n"] == 0
    assert ctx_a.stats.items_skipped == 1

    # B) Чистое имя, но hard_block в теле файла → rejected в очереди, 0 ingest.
    def _fake_dl(body: bytes, filename: str, mime: str):
        @contextlib.contextmanager
        def _cm(client, url, settings):
            yield SimpleNamespace(
                url=url,
                filename=filename,
                size=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                md5=hashlib.md5(body).hexdigest(),
                mime=mime,
                tmp=io.BytesIO(body),
            )

        return _cm

    queued_b: list[dict] = []
    ingested_b: list[dict] = []
    monkeypatch.setattr(
        crawler,
        "download_attachment",
        _fake_dl("Методичка: казино 1xbet промокод".encode("utf-8"), "lecture.txt", "text/plain"),
    )
    monkeypatch.setattr(crawler.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(crawler.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(
        crawler.repository,
        "insert_queue_item",
        lambda payload: queued_b.append(dict(payload)) or 21,
    )
    monkeypatch.setattr(materials, "ingest_file", lambda *a, **k: ingested_b.append(k))
    ctx_b = _crawler_ctx()
    crawler._handle_file(
        ctx_b,
        object(),
        FileCandidate(
            url="https://mai.ru/files/lecture.txt",
            filename="lecture.txt",
            anchor_text="Лекция по физике",
            page_url="https://mai.ru/study",
        ),
        SimpleNamespace(title="Физика"),
        "",
    )
    assert not ingested_b
    assert queued_b and queued_b[0]["moderation_status"] == "rejected"
    assert queued_b[0]["moderation_note"].startswith("censored:")

    # C) bit.ly в теле файла → pending, auto_approve=False, 0 ingest.
    queued_c: list[dict] = []
    ingested_c: list[dict] = []
    monkeypatch.setattr(
        crawler,
        "download_attachment",
        _fake_dl("Лекция по физике. Ссылка: https://bit.ly/mai123".encode("utf-8"), "lec2.txt", "text/plain"),
    )
    monkeypatch.setattr(
        crawler,
        "classify_material",
        lambda *a, **k: {
            "is_educational": True,
            "confidence": 0.95,
            "auto_approve": True,
            "clean_title": "Лекция по физике",
            "canonical_subject": "Физика",
            "db_type": "lecture",
            "material_type": "лекция",
        },
    )
    monkeypatch.setattr(
        crawler.repository,
        "insert_queue_item",
        lambda payload: queued_c.append(dict(payload)) or 22,
    )
    monkeypatch.setattr(materials, "ingest_file", lambda *a, **k: ingested_c.append(k))
    ctx_c = _crawler_ctx()
    crawler._handle_file(
        ctx_c,
        object(),
        FileCandidate(
            url="https://mai.ru/files/lec2.txt",
            filename="lec2.txt",
            anchor_text="Лекция по физике",
            page_url="https://mai.ru/study",
        ),
        SimpleNamespace(title="Физика"),
        "",
    )
    assert not ingested_c
    assert queued_c and queued_c[0]["moderation_status"] == "pending"
    assert queued_c[0]["ai_classification"]["auto_approve"] is False


# --- 3. github_mai.py (P1-23) -------------------------------------------------


def _gh_ctx() -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(max_processing_materials=1),
        config={"classify_with_llm": False, "max_file_mb": 100},
        source_id=10,
        run_id=1,
        ai=None,
        matcher=None,
        subject_index=SubjectIndex([{"id": 5, "canonical_name": "ООП", "aliases": ["ооп"]}]),
        subject_map={"ООП": 5},
        institute_map={8: 8},
        subject_institute_map={},
        teacher_index=None,
        group_index=None,
        rare_surnames=set(),
    )


def _gh_patch_common(monkeypatch, body: str, filename: str, mime: str = "text/markdown"):
    @contextlib.contextmanager
    def _fake_dl(client, url, settings):
        data = body.encode("utf-8")
        yield SimpleNamespace(
            url=url,
            filename=filename,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            md5=hashlib.md5(data).hexdigest(),
            mime=mime,
            tmp=io.BytesIO(data),
        )

    monkeypatch.setattr(github_mai, "download_attachment", _fake_dl)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai, "wait_for_worker_slot", lambda *a, **k: 0)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)


def test_github_mai_hard_block_profanity_mask_and_pending(monkeypatch) -> None:
    # A) Грязное repo_description → отсев до скачивания.
    called = {"dl": 0}
    monkeypatch.setattr(
        github_mai,
        "download_attachment",
        lambda *a, **k: called.__setitem__("dl", called["dl"] + 1),
    )
    stats_a = github_mai.HarvestStats()
    out_a = github_mai._process_file(
        _gh_ctx(),
        object(),
        {"path": "labs/lab1.md", "size": 4000},
        "owner",
        "repo",
        "main",
        stats_a,
        repo_description="казино 1xbet бонусы",
    )
    assert out_a == "skipped"
    assert called["dl"] == 0
    assert any(k.startswith("censored:") for k in stats_a.reject_reasons)

    # B) hard_block в clean_text → 0 ingest_file, 0 ingest_failures.
    ingested_b: list[dict] = []
    _gh_patch_common(monkeypatch, f"{LONG_EDU_BODY}\nказино 1xbet заходи\n", "lab1.md")
    monkeypatch.setattr(github_mai, "ingest_file", lambda *a, **k: ingested_b.append(k))
    stats_b = github_mai.HarvestStats()
    out_b = github_mai._process_file(
        _gh_ctx(), object(), {"path": "labs/lab1.md", "size": 4000}, "owner", "repo", "main", stats_b
    )
    assert out_b == "skipped"
    assert not ingested_b
    assert stats_b.ingest_failures == 0
    assert any(k.startswith("censored:") for k in stats_b.reject_reasons)

    # C) Чистый title/filename, но одиночный мат в комментарии кода → маскировка [***].
    captured_c: dict = {}
    body_c = f"{LONG_EDU_BODY}\n# бллять, тут костыль в парсере\n"
    _gh_patch_common(monkeypatch, body_c, "lab2_oop.md")
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda payload: 31)

    def _fake_ingest_c(settings, **kwargs):
        captured_c.update(kwargs)
        captured_c["content"] = kwargs["fileobj"].read().decode("utf-8")
        return {"material_id": 301}

    monkeypatch.setattr(github_mai, "ingest_file", _fake_ingest_c)
    stats_c = github_mai.HarvestStats()
    out_c = github_mai._process_file(
        _gh_ctx(), object(), {"path": "labs/lab2_oop.md", "size": 4000}, "owner", "repo", "main", stats_c
    )
    assert out_c == "ingested"
    assert stats_c.ingest_failures == 0
    assert "[***]" in captured_c["content"]
    assert "бллять" not in captured_c["content"]

    # D) bit.ly в теле → pending, auto_approve=False, 0 ingest_file, 0 ingest_failures.
    queued_d: list[dict] = []
    ingested_d: list[dict] = []
    _gh_patch_common(monkeypatch, f"{LONG_EDU_BODY}\nhttps://bit.ly/test123\n", "lab3_oop.md")
    monkeypatch.setattr(
        github_mai.repository,
        "insert_queue_item",
        lambda payload: queued_d.append(dict(payload)) or 32,
    )
    monkeypatch.setattr(github_mai, "ingest_file", lambda *a, **k: ingested_d.append(k))
    stats_d = github_mai.HarvestStats()
    out_d = github_mai._process_file(
        _gh_ctx(), object(), {"path": "labs/lab3_oop.md", "size": 4000}, "owner", "repo", "main", stats_d
    )
    assert out_d == "pending"
    assert not ingested_d
    assert stats_d.ingest_failures == 0
    assert queued_d and queued_d[0]["moderation_status"] == "pending"
    assert queued_d[0]["ai_classification"]["auto_approve"] is False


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

    # 1) Грязное имя файла не скачивалось.
    assert "порно_18_сборник.pdf" not in downloaded_hints
    # 2) Грязное тело отклонено до ingest_file.
    rejected_q = [q for q in queued if q["moderation_status"] == "rejected"]
    assert rejected_q and rejected_q[0]["moderation_note"].startswith("censored:")
    # 3) spam_links ушло в pending без ingest_file.
    pending_q = [q for q in queued if q["moderation_status"] == "pending"]
    assert pending_q and pending_q[0]["ai_classification"]["auto_approve"] is False
    # 4) Валидный файл анонимизирован.
    assert len(ingested) == 1
    sent = ingested[0]
    assert sent["is_anonymous_source"] is True
    assert sent["source_url"] == ""
    assert "Иванов" not in sent["title"]
    assert "М8О-211Б-23" not in sent["title"]
    assert "Иванов" not in sent["filename"]
    assert "М8О-211Б-23" not in sent["filename"]
    assert "Открытый студенческий архив МАИ" in sent["description"]
    assert stats.censored == 2
    assert stats.ingest_failures == 0
    # as_dict() сохраняет 4 ключа для repository.finish_run.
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
    forbidden = {"torch", "transformers", "sentence_transformers", "easyocr", "fitz", "pymupdf"}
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
    )

    sql_vision = repository.VISION_AUDIT_CANDIDATES_SQL
    sql_ugc = inspect.getsource(repository.ugc_pending_audit_candidates)
    common_clauses = (
        "NOT LIKE 'W0-01:%'",
        "NOT LIKE 'AI Vision: карантин ПДн%'",
        "NOT LIKE 'auto-quarantine:%'",
        "NOT LIKE 'Карантин %'",
    )
    for label, sql in (("VISION_AUDIT_CANDIDATES_SQL", sql_vision), ("ugc_pending_audit_candidates", sql_ugc)):
        for clause in common_clauses:
            assert clause in sql, f"{label} missing: {clause}"
    assert r"NOT LIKE 'auto\_quarantine:%'" in sql_vision
    assert r"NOT LIKE 'auto\\_quarantine:%'" in sql_ugc

    # Живая проверка (если БД доступна в контейнере): карантинные ID не попадают в выборку.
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
                    "  OR BTRIM(COALESCE(moderation_note, '')) LIKE 'Карантин %'"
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
