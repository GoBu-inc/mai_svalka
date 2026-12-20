"""Unit-тесты W2-02a для `scraper`: оригиналы вместо .md и фикс `processing_watchdog`."""
from __future__ import annotations

import contextlib
import hashlib
import io
from dataclasses import replace
from types import SimpleNamespace

from scraper import autoheal, repository
from scraper.adapters import github_mai
from scraper.settings import get_settings
from scraper.tg import harvester
from scraper.tg.harvester import TgPost

_LONG_TEXT = (
    "Теория вероятностей, законы Ньютона, преобразование Фурье и метод Гаусса. "
    "Подробный разбор задач и лабораторных работ для студентов МАИ. " * 12
)


def _gh_ctx():
    return SimpleNamespace(
        settings=get_settings(),
        source_id=1,
        run_id=1,
        config={"classify_with_llm": False},
        ai=None,
        matcher=None,
        institute_map={8: 8},
        subject_map={"Физика": 5},
        subject_institute_map={},
        teacher_index=None,
        group_index=None,
        rare_surnames=set(),
    )


def test_processing_watchdog_limit_and_no_burn_on_error(monkeypatch) -> None:
    assert autoheal.PROCESSING_WATCHDOG_LIMIT == 50

    retries_called: list[list[int]] = []
    monkeypatch.setattr(
        repository,
        "stuck_processing_materials",
        lambda **kwargs: [{"id": 101, "heal_retry_count": 0}, {"id": 102, "heal_retry_count": 0}],
    )
    monkeypatch.setattr(repository, "fail_exhausted_stuck_processing", lambda **kwargs: [])
    monkeypatch.setattr(
        repository, "increment_heal_retry", lambda ids: retries_called.append(list(ids)) or 1
    )

    def _flaky_post(_settings, mid: int) -> None:
        if mid == 101:
            raise RuntimeError("HTTP 503 Service Unavailable")

    monkeypatch.setattr(autoheal, "_post_reprocess", _flaky_post)
    stats = autoheal.run_processing_watchdog(replace(get_settings()))
    assert stats["stuck"] == 2
    assert stats["requeued"] == 1
    assert stats["errors"] == 1
    # Для упавшего 101 счётчик попыток НЕ должен инкрементироваться!
    assert retries_called == [[102]], retries_called


def test_github_mai_sends_original_pdf_without_md_degradation(monkeypatch) -> None:
    fake_pdf = b"%PDF-1.4\n%binary-original-content\n" + _LONG_TEXT.encode("utf-8")
    raw_sha = hashlib.sha256(fake_pdf).hexdigest()

    @contextlib.contextmanager
    def _fake_dl(client, url, settings):
        yield SimpleNamespace(
            url=url,
            filename="lab1.pdf",
            size=len(fake_pdf),
            sha256=raw_sha,
            md5=hashlib.md5(fake_pdf).hexdigest(),
            mime="application/pdf",
            tmp=io.BytesIO(fake_pdf),
        )

    captured: dict = {}
    queued: list[dict] = []
    monkeypatch.setattr(github_mai, "download_attachment", _fake_dl)
    monkeypatch.setattr(github_mai, "read_source_text", lambda data, ext: _LONG_TEXT)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda p: queued.append(p) or 10)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(github_mai, "wait_for_worker_slot", lambda *a, **k: 0)

    def _fake_ingest(_settings, **kwargs):
        captured.update(kwargs)
        captured["bytes"] = kwargs["fileobj"].read()
        return {"material_id": 777}

    monkeypatch.setattr(github_mai, "ingest_file", _fake_ingest)

    stats = github_mai.HarvestStats()
    out = github_mai._process_file(
        _gh_ctx(),
        object(),
        {"path": "labs/lab1.pdf", "size": len(fake_pdf)},
        "owner",
        "repo",
        "main",
        stats,
    )
    assert out == "ingested"
    assert captured["filename"].endswith(".pdf"), captured["filename"]
    assert captured["mime"] == "application/pdf"
    assert captured["bytes"] == fake_pdf
    assert captured["original_sha256"] == raw_sha
    assert captured["quarantine_raw"] is True
    assert queued[0]["mime_type"] == "application/pdf"


def test_tg_harvester_sends_original_docx_and_keeps_md(monkeypatch) -> None:
    fake_docx = b"PK\x03\x04fake-docx-binary" + _LONG_TEXT.encode("utf-8")
    raw_sha = hashlib.sha256(fake_docx).hexdigest()

    captured: dict = {}
    monkeypatch.setattr(harvester, "read_source_text", lambda data, ext: _LONG_TEXT)
    monkeypatch.setattr(harvester.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(harvester.repository, "insert_queue_item", lambda p: 20)
    monkeypatch.setattr(harvester.repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(harvester, "wait_for_worker_slot", lambda *a, **k: 0)

    def _fake_ingest(_settings, **kwargs):
        captured.update(kwargs)
        captured["bytes"] = kwargs["fileobj"].read()
        return {"material_id": 888}

    monkeypatch.setattr(harvester, "ingest_file", _fake_ingest)

    ctx = SimpleNamespace(
        group_index=None,
        subject_index=None,
        teacher_index=None,
        subject_institute_map={},
        institute_map={8: 8},
        subject_map={},
    )
    out_docx = harvester._publish(
        ctx,
        replace(get_settings()),
        handle="mai_study",
        chat_id=-1001,
        post=TgPost(message_id=10, text="Отчёт по физике"),
        context_text="физика, лабораторная",
        data=fake_docx,
        filename="report.docx",
        source_id=1,
        stats=harvester.SyncStats(),
    )
    assert out_docx == "ingested"
    assert captured["filename"].endswith(".docx"), captured["filename"]
    assert "wordprocessingml.document" in captured["mime"]
    assert captured["bytes"] == fake_docx
    assert captured["original_sha256"] == raw_sha
    assert captured["quarantine_raw"] is True

    # Подлинный .md остаётся .md (quarantine_raw=False)
    captured.clear()
    md_data = _LONG_TEXT.encode("utf-8")
    out_md = harvester._publish(
        ctx,
        replace(get_settings()),
        handle="mai_study",
        chat_id=-1001,
        post=TgPost(message_id=11, text="Конспект"),
        context_text="математика",
        data=md_data,
        filename="notes.md",
        source_id=1,
        stats=harvester.SyncStats(),
    )
    assert out_md == "ingested"
    assert captured["filename"].endswith(".md")
    assert captured["mime"] == "text/markdown"
    assert captured["quarantine_raw"] is False
