"""Офлайн-тесты пакета W0-02b (часть 1/2): `tg/harvester.py`, `crawler.py`, `github_mai.py`.

Проверки выполняются полностью без сети, Telegram, GitHub, БД и MinIO:
1) `harvester.py`: отсутствие `UnboundLocalError` при цензуре документа, блокировка
   `hard_block`/мата внутри тела (`clean_text`/`raw_text`), перевод в `pending`
   (`auto_approve=False`) при `ACTION_PENDING` (`bit.ly` / `t.me/+invite`) только в теле.
2) `crawler.py`: отсев грязных вложений до скачивания, блокировка по телу, `pending`
   на `spam_links`.
3) `github_mai.py`: отсев грязного пути/`repo_description` до скачивания, отсев
   `hard_block` в теле с `0` `ingest_file` и `0` `ingest_failures`, маскирование
   одиночного мата `[***]` в комментарии кода, `pending` на `spam_links`.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace

from scraper import crawler
from scraper.adapters import github_mai
from scraper.adapters.base import FileCandidate
from scraper.classify_index import GroupIndex, SubjectIndex, TeacherIndex
from scraper.pipeline import materials
from scraper.tg import harvester

LONG_EDU_BODY = (
    "Теория вероятностей и математическая статистика. "
    "Формула полной вероятности, теорема Байеса, распределение Пуассона и "
    "центральная предельная теорема. Разбор экзаменационных задач и билетов. "
) * 10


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
