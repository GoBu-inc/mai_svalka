"""Тесты Фазы F.3: адаптеры GitHub/GitLab, Telegram-альбомы/экспорт, Я.Диск и Web.

Офлайн: сеть, Telethon и БД замоканы, DeepSeek не вызывается.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
from bs4 import BeautifulSoup
from PIL import Image

from scraper import crawler_media, full_sync_repos, ssrf
from scraper.adapters import github_ingest, github_mai, github_plan, gitlab_mai
from scraper.adapters.github_readme import (
    build_readme_context_map, context_for_file, is_index_only_readme, is_template_readme,
)
from scraper.adapters.teacher_reviews import TeacherReviewsAdapter
from scraper.extract.image_filters import filter_github_images
from scraper.settings import get_settings
from scraper.tg import backfill_originals, dialogs_export, harvester, harvester_sync, pipeline as tg_pipeline_mod
from scraper.tg import telethon as telethon_mod
from scraper.tg.cloud import yandex as yandex_mod
from scraper.tg.cloud.detect import CloudLink
from scraper.tg.types import KIND_DOCUMENT, KIND_PHOTO, TgDocument, TgMessage, TgTopic, dialog_view


def _settings(tmp_path: Path, **overrides):
    base = replace(
        get_settings(),
        llm_provider="stub",
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="s",
        tg_session_file=str(tmp_path / "none.session"),
        tg_chats_file=str(tmp_path / "tg_chats.txt"),
        tg_staging_dir=str(tmp_path),
        image_hash_path=str(tmp_path / "hashes.json"),
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        tg_delay_min=0.0,
        tg_delay_max=0.0,
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="f3-test-token",
    )
    return replace(base, **overrides) if overrides else base


def _make_zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return buf.getvalue()


def _make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), color=(40, 80, 120)).save(buf, format="JPEG")
    return buf.getvalue()


# --- 1. GitHub / GitLab (ADP-002, ADP-004, SCR-008, CAT-012) ------------------


def test_github_incremental_readme_templates_djvu_and_301(monkeypatch, tmp_path: Path) -> None:
    index_readme = (
        "# Лабораторные работы МАИ\n\n"
        "## Вариант 1 по алгоритмам\n"
        "Подробное задание и исходные тесты: [задание](tasks/lab1.zip).\n"
        "Реализация кода: [код](src/main.py).\n"
    )
    gitlab_tpl = (
        "# Project\n\nAdd your files\n\n"
        "To make it easy for you to get started with GitLab, here's a list of recommended next steps.\n"
        "Integrate with your tools\n" + ("текст заглушки " * 140)
    )
    assert is_template_readme(gitlab_tpl) is True
    assert is_index_only_readme(index_readme) is True
    ctx_map = build_readme_context_map(index_readme)
    assert "Вариант 1 по алгоритмам" in context_for_file(ctx_map, "tasks/lab1.zip")
    assert github_mai.read_source_text(b"AT&TFORMdjvu", ".djvu") == ""

    tree = [
        {"type": "blob", "path": "README.md", "size": len(index_readme.encode("utf-8")), "sha": "sha-readme"},
        {"type": "blob", "path": "titlepage.tex", "size": 5000, "sha": "sha-titul"},
        {"type": "blob", "path": "Add your files.md", "size": 5000, "sha": "sha-add"},
        {"type": "blob", "path": "tasks/lab1.zip", "size": 4000, "sha": "sha-zip"},
        {"type": "blob", "path": "src/main.py", "size": 1200, "sha": "sha-py"},
        {"type": "blob", "path": "docs/doc.djvu", "size": 8000, "sha": "sha-djvu"},
        *[
            {"type": "blob", "path": f"lectures/lec_{i:02d}.md", "size": 3000, "sha": f"sha-lec-{i}"}
            for i in range(1, 90)
        ],
    ]
    assert len(tree) == 95
    selected = github_mai.select_files(tree, {"max_files_per_repo": 0}, repo_name="u/mai-labs", readme_contexts=ctx_map)
    sel_paths = [item["path"] for item in selected]
    assert "titlepage.tex" not in sel_paths and "Add your files.md" not in sel_paths
    assert "README.md" not in sel_paths
    assert "tasks/lab1.zip" in sel_paths and "docs/doc.djvu" in sel_paths
    assert "src/main.py" in sel_paths
    code_entry = next(item for item in selected if item["path"] == "src/main.py")
    assert code_entry["kind"] == "code_file" and str(code_entry["series_key"]).startswith("code:")
    assert code_entry["code_language"] == "python"
    assert not any(p.endswith("code_bundle.zip") for p in sel_paths)
    assert len(sel_paths) > 15

    # Инкрементальный прогон за 2 тика (> 15 файлов без ложного done после 1-го тика).
    ingested_urls: list[str] = []
    ingested_blobs: set[str] = set()
    synced_states: list[dict] = []

    zip_payload = _make_zip_bytes(
        {"README.txt": "Задание по алгоритмам и структурам данных МАИ " * 20}
    )
    lec_payload = ("Теория графов, поиск в глубину и ширину, алгоритмы Дейкстры. " * 20).encode("utf-8")
    djvu_payload = b"AT&TFORM" + b"0" * 1200

    class _FakeGithubApi:
        def __init__(self, *_a, **_k):
            pass

        def get_json(self, url: str, params=None):
            if "/git/trees/" in url:
                return {"sha": "commit-sha-1", "tree": tree}
            return {
                "full_name": "u/mai-labs",
                "default_branch": "main",
                "size": 1000,
                "description": "МАИ М8О алгоритмы",
                "fork": False,
            }

        def readme_head(self, *_a, **_k):
            return index_readme

    @contextlib.contextmanager
    def _fake_download(client, url: str, settings):
        if url.endswith("tasks/lab1.zip"):
            raw, fname, mime = zip_payload, "lab1.zip", "application/zip"
        elif url.endswith("docs/doc.djvu"):
            raw, fname, mime = djvu_payload, "doc.djvu", "image/vnd.djvu"
        elif url.endswith("src/main.py"):
            raw, fname, mime = (b"def dfs():\n    '''MAI lab'''\n    return 1\n" * 15), "main.py", "text/x-python"
        elif url.endswith("README.md"):
            raw, fname, mime = index_readme.encode("utf-8"), "README.md", "text/markdown"
        else:
            raw, fname, mime = lec_payload, url.rsplit("/", 1)[-1], "text/markdown"
        yield SimpleNamespace(
            url=url, filename=fname, size=len(raw),
            sha256=f"sha-{url[-12:]}".ljust(64, "0")[:64],
            md5="m" * 32, mime=mime, tmp=io.BytesIO(raw),
        )

    def _fake_insert_queue(payload: dict) -> int:
        blob = str((payload.get("payload_json") or {}).get("blob_sha") or "")
        if blob:
            ingested_blobs.add(blob)
        return len(ingested_blobs)

    monkeypatch.setattr(github_plan, "GithubApi", _FakeGithubApi)
    monkeypatch.setattr(github_plan, "sync_repo_progress", lambda **kw: synced_states.append(dict(kw)))
    monkeypatch.setattr(github_plan, "save_cache", lambda *a, **k: None)
    monkeypatch.setattr(github_plan.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(github_ingest.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(github_mai, "load_cache", lambda *a, **k: {})
    monkeypatch.setattr(github_mai, "download_attachment", _fake_download)
    monkeypatch.setattr(github_ingest, "download_raw_bytes", lambda *_a, **_k: b"def dfs():\n    '''MAI lab'''\n    return 1\n" * 25)
    monkeypatch.setattr(github_mai, "ingest_file", lambda _s, **kw: ingested_urls.append(kw["source_url"]) or {"material_id": len(ingested_urls)})
    monkeypatch.setattr(github_mai.repository, "list_subjects", lambda: [{"id": 10, "canonical_name": "Алгоритмы", "aliases": ["алгоритмам"]}])
    monkeypatch.setattr(github_mai.repository, "institute_ids_by_number", lambda: {8: 8})
    monkeypatch.setattr(github_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(github_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(github_mai.repository, "create_run", lambda *a, **k: 1)
    monkeypatch.setattr(github_mai.repository, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "update_source_state", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda b: str(b) in ingested_blobs)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", _fake_insert_queue)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    ckpt_path = str(tmp_path / "gh_ckpt.json")
    src = {"id": 7, "config_json": {"seed_repos": ["u/mai-labs"], "search_repositories": False, "classify_with_llm": False}}
    s1 = github_mai.run_github_source(_settings(tmp_path, max_ingest_per_run=50), src, checkpoint=ckpt_path, resume=True, max_files=50)
    assert s1.items_created > 15 or len(ingested_urls) > 15
    assert synced_states[-1]["pending_files_count"] > 0
    assert synced_states[-1]["last_status"] == "partial"

    s2 = github_mai.run_github_source(_settings(tmp_path, max_ingest_per_run=50), src, checkpoint=ckpt_path, resume=True, max_files=50)
    assert synced_states[-1]["pending_files_count"] == 0
    assert synced_states[-1]["last_status"] == "ok"
    assert s2.ingest_failures == 0

    # 301-редирект в fetch_repo_head_shas.
    def _gh_redirect_handler(request: httpx.Request) -> httpx.Response:
        if "/repos/old-org/repo/commits" in str(request.url):
            return httpx.Response(301, headers={"Location": "https://api.github.com/repos/new-org/repo/commits"})
        return httpx.Response(200, json=[{"sha": "deadbeef1234"}])

    monkeypatch.setattr(full_sync_repos.ssrf, "assert_public_url", lambda *a, **k: str(a[0]))
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **_kw: real_client(transport=httpx.MockTransport(_gh_redirect_handler)))
    shas = full_sync_repos.fetch_repo_head_shas(_settings(tmp_path), ["old-org/repo"])
    assert shas == {"old-org/repo": "deadbeef1234"}


def test_gitlab_mai_parses_tree_and_ingests_with_source_url(monkeypatch, tmp_path: Path) -> None:
    lec_body = ("Лекция по сопротивлению материалов МАИ, эпюры моментов и напряжений. " * 20).encode("utf-8")

    def _gl_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/projects/mai%2Fstudy"):
            return httpx.Response(200, json={"default_branch": "main", "description": "МАИ сопр"})
        if "/repository/tree" in url:
            return httpx.Response(
                200,
                json=[
                    {"type": "blob", "path": "README.md", "id": "gl-readme"},
                    {"type": "blob", "path": "lectures/sopromat.md", "id": "gl-lec1"},
                ],
                headers={"X-Next-Page": ""},
            )
        if "README.md/raw" in url:
            return httpx.Response(200, text="# Сопромат МАИ\n[Лекция](lectures/sopromat.md)")
        return httpx.Response(200, content=lec_body)

    monkeypatch.setattr(gitlab_mai, "assert_public_url", lambda *a, **k: str(a[0]))
    monkeypatch.setattr(gitlab_mai, "make_client", lambda *_a, **_k: httpx.Client(transport=httpx.MockTransport(_gl_handler)))
    monkeypatch.setattr(ssrf, "assert_public_url", lambda *a, **k: str(a[0]))
    monkeypatch.setattr(gitlab_mai.time, "sleep", lambda *_a: None)

    captured: list[dict] = []
    monkeypatch.setattr(github_mai, "ingest_file", lambda _s, **kw: captured.append(dict(kw)) or {"material_id": 808})
    monkeypatch.setattr(gitlab_mai.repository, "list_subjects", lambda: [{"id": 12, "canonical_name": "Сопротивление материалов", "aliases": ["sopromat"]}])
    monkeypatch.setattr(gitlab_mai.repository, "institute_ids_by_number", lambda: {1: 1})
    monkeypatch.setattr(gitlab_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(gitlab_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(gitlab_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(gitlab_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(gitlab_mai.repository, "create_run", lambda *a, **k: 2)
    monkeypatch.setattr(gitlab_mai.repository, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(gitlab_mai.repository, "update_source_state", lambda *a, **k: None)
    monkeypatch.setattr(gitlab_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(gitlab_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(gitlab_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(gitlab_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(gitlab_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(gitlab_mai.repository, "insert_queue_item", lambda _p: 901)
    monkeypatch.setattr(gitlab_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    @contextlib.contextmanager
    def _dl_gl(_cli, url: str, _s):
        yield SimpleNamespace(
            url=url, filename="sopromat.md", size=len(lec_body),
            sha256="f" * 64, md5="e" * 32, mime="text/markdown", tmp=io.BytesIO(lec_body),
        )

    monkeypatch.setattr(github_mai, "download_attachment", _dl_gl)

    stats = gitlab_mai.run_gitlab_source(
        _settings(tmp_path),
        {"id": 15, "config_json": {"seed_repos": ["https://gitlab.com/mai/study"], "classify_with_llm": False}},
    )
    assert stats.items_created == 1
    assert captured and captured[0]["source_url"] == "https://gitlab.com/mai/study/-/blob/main/lectures/sopromat.md"


# --- 2. Telegram: альбомы, limit/deduper, cloud-пост, backfill, dialogs_export


def test_tg_albums_limit_cloud_post_and_default_institute(monkeypatch, tmp_path: Path) -> None:
    # 2a. TgPipeline: документный (3 PDF) и смешанный (2 фото + 2 PDF) альбомы.
    jpeg = _make_jpeg_bytes()
    pdf_doc = b"%PDF-1.4\n" + ("Лекция по высшей математике МАИ. " * 25).encode("utf-8")

    class _FakeDownloader:
        async def download_document(self, msg: TgMessage, dest: Path) -> int:
            dest.write_bytes(pdf_doc + f"#{msg.message_id}".encode("ascii"))
            return dest.stat().st_size

        async def download_photo(self, msg: TgMessage, dest: Path) -> int:
            dest.write_bytes(jpeg)
            return len(jpeg)

    ingested_files: list[str] = []
    monkeypatch.setattr(tg_pipeline_mod.repository, "tg_message_seen", lambda *a: False)
    monkeypatch.setattr(tg_pipeline_mod.repository, "find_queue_by_unique_id", lambda *a: False)
    monkeypatch.setattr(tg_pipeline_mod.repository, "find_existing_file", lambda *a: None)
    monkeypatch.setattr(tg_pipeline_mod.repository, "find_queue_by_sha", lambda *a: None)
    monkeypatch.setattr(tg_pipeline_mod.repository, "insert_queue_item", lambda p: len(ingested_files) + 1)
    monkeypatch.setattr(tg_pipeline_mod.repository, "mark_item_ingested", lambda *a: None)
    monkeypatch.setattr(tg_pipeline_mod.repository, "record_tg_message", lambda *a: None)
    monkeypatch.setattr(tg_pipeline_mod.censor_gate, "extract_text_preview", lambda *a, **k: "Лекция по физике МАИ")
    monkeypatch.setattr(
        tg_pipeline_mod, "classify_material",
        lambda *a, **k: {
            "is_educational": True, "confidence": 0.95, "material_type": "конспект",
            "db_type": "lecture", "canonical_subject": "Физика", "subject_id": 2,
            "clean_title": f"Материал {k.get('filename')}",
        },
    )
    monkeypatch.setattr(tg_pipeline_mod, "ingest_file", lambda _s, **kw: ingested_files.append(kw["filename"]) or {"material_id": len(ingested_files)})

    pipe = tg_pipeline_mod.TgPipeline(
        _settings(tmp_path),
        {"id": 1, "name": "МАИ", "chat_ref": "@mai", "default_institute_id": 3},
        downloader=_FakeDownloader(),
        subject_map={"Физика": 2},
        institute_map={3: 3},
        subject_institute_map={},
        staging_base=tmp_path,
    )

    doc_album = [
        TgMessage(
            chat_id=-1001, chat_title="МАИ", message_id=10 + i, grouped_id=500,
            text="Конспект" if i == 0 else "", kind=KIND_DOCUMENT,
            document=TgDocument(name=f"lec{i}.pdf", size=5000, mime="application/pdf", document_id=100 + i),
        )
        for i in range(3)
    ]
    res_docs = asyncio.run(pipe.handle_album(doc_album))
    assert res_docs.status == tg_pipeline_mod.STATUS_INGESTED
    assert len(ingested_files) == 3

    ingested_files.clear()
    mixed_album = [
        TgMessage(chat_id=-1001, chat_title="МАИ", message_id=20, grouped_id=600, text="Билеты", kind=KIND_PHOTO, photo_count=1),
        TgMessage(chat_id=-1001, chat_title="МАИ", message_id=21, grouped_id=600, kind=KIND_PHOTO, photo_count=1),
        TgMessage(
            chat_id=-1001, chat_title="МАИ", message_id=22, grouped_id=600, kind=KIND_DOCUMENT,
            document=TgDocument(name="part1.pdf", size=5000, mime="application/pdf", document_id=201),
        ),
        TgMessage(
            chat_id=-1001, chat_title="МАИ", message_id=23, grouped_id=600, kind=KIND_DOCUMENT,
            document=TgDocument(name="part2.pdf", size=5000, mime="application/pdf", document_id=202),
        ),
    ]
    res_mixed = asyncio.run(pipe.handle_album(mixed_album))
    assert res_mixed.status == tg_pipeline_mod.STATUS_INGESTED
    # 1 склеенный photo-PDF + 2 PDF-документа = 3 материала.
    assert len(ingested_files) == 3

    # 2b. select_post принимает короткий пост с Я.Диск-ссылкой.
    cloud_post = harvester.TgPost(message_id=99, text="Конспект тут https://disk.yandex.ru/d/abc123")
    assert harvester.select_post(cloud_post) == (True, "", "cloud")

    # 2c. harvester_sync: документный альбом, per_channel_limit не заносит граничный unit в deduper,
    #     и default_institute_id пробрасывается в ingest_file.
    chats_file = tmp_path / "chats.txt"
    chats_file.write_text("-100555\n", encoding="utf-8")
    cfg_file = tmp_path / "channels.yaml"
    cfg_file.write_text("approved: []\n", encoding="utf-8")
    ckpt_file = tmp_path / "tg_ckpt.json"

    now = datetime.now(timezone.utc)
    raw_msgs = [
        TgMessage(
            chat_id=-100555, chat_title="М3О чат", message_id=1, grouped_id=700, date=now,
            text="Лабы по физике", kind=KIND_DOCUMENT,
            document=TgDocument(name="doc1.pdf", size=2000, mime="application/pdf", document_id=301, file_unique_id="u1"),
        ),
        TgMessage(
            chat_id=-100555, chat_title="М3О чат", message_id=2, grouped_id=700, date=now,
            kind=KIND_DOCUMENT,
            document=TgDocument(name="doc2.pdf", size=2000, mime="application/pdf", document_id=302, file_unique_id="u2"),
        ),
        TgMessage(
            chat_id=-100555, chat_title="М3О чат", message_id=3, grouped_id=None, date=now,
            text="Ещё файл", kind=KIND_DOCUMENT,
            document=TgDocument(name="boundary.pdf", size=2000, mime="application/pdf", document_id=303, file_unique_id="u3"),
        ),
    ]

    class _SyncGw:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def resolve_chat(self, _ref):
            return SimpleNamespace(id=555, broadcast=False, megagroup=True, forum=False, title="М3О чат", username="")
        async def fetch_history(self, *_a, **_k): return raw_msgs
        async def download_document(self, msg, dest: Path, **_kw) -> int:
            dest.write_bytes(pdf_doc + f"#{msg.message_id}".encode("ascii"))
            return dest.stat().st_size

    harvester_ingested: list[dict] = []
    monkeypatch.setattr(telethon_mod, "TelegramGateway", lambda _s: _SyncGw())
    monkeypatch.setattr(harvester, "TgIndexContext", lambda: SimpleNamespace(group_index=None, subject_index=None, teacher_index=None, subject_institute_map={}, institute_map={3: 3}, subject_map={}))
    monkeypatch.setattr(harvester_sync, "ensure_tg_source", lambda *a, **k: 77)
    monkeypatch.setattr(harvester, "ensure_tg_source", lambda *a, **k: 77)
    monkeypatch.setattr(harvester.repository, "get_source", lambda sid: {"id": sid, "default_institute_id": 3, "default_subject_id": None})
    monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_unique_id", lambda *a: False)
    monkeypatch.setattr(harvester.repository, "insert_queue_item", lambda _p: len(harvester_ingested) + 1)
    monkeypatch.setattr(harvester.repository, "mark_item_ingested", lambda *a: None)
    monkeypatch.setattr(harvester, "read_source_text", lambda *_a: "Лекция по физике, формулы динамики. " * 20)
    monkeypatch.setattr(harvester, "ingest_file", lambda _s, **kw: harvester_ingested.append(dict(kw)) or {"material_id": len(harvester_ingested)})

    rep = asyncio.run(harvester.sync_tg_channels(_settings(tmp_path), max_per_channel=2, config_path=cfg_file, checkpoint_path=ckpt_file, chats_path=chats_file))
    assert rep["ready"] is True
    assert len(harvester_ingested) == 2
    assert all(item["institute_id"] == 3 for item in harvester_ingested)
    saved_ckpt = harvester.load_checkpoint(ckpt_file)
    deduper = harvester.deduper_from_checkpoint(saved_ckpt)
    assert deduper.unique_seen(-100555, "u3") is False
    assert harvester.checkpoint_last_id(saved_ckpt, "-100555") == 2


def test_backfill_originals_retries_read_timeout_and_dialogs_export_excludes_users(monkeypatch, tmp_path: Path) -> None:
    # 2d. backfill_originals не пропускает backend_http_error:ReadTimeout.
    ckpt_file = tmp_path / "bf_ckpt.json"
    backfill_originals._save_checkpoint(
        ckpt_file,
        {"processed": {"101": {"status": "backend_http_error:ReadTimeout", "stage": "all", "ext": "pdf"}}},
    )

    class _BfGw:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def resolve_chat_paced(self, _ref): return SimpleNamespace(id=1)
        async def fetch_message_paced(self, _ent, _mid):
            return SimpleNamespace(document=SimpleNamespace(id=555, size=100))
        async def download_media_paced(self, _msg, dest: Path):
            dest.write_bytes(b"%PDF-1.4\nrestored")

    monkeypatch.setattr(backfill_originals.repository, "count_processing_materials", lambda: 0)
    res_bf = asyncio.run(
        backfill_originals.run_tg_backfill_async(
            _settings(tmp_path),
            candidates=[
                {
                    "material_id": 101, "file_id": 1, "type": "lecture", "title": "Лекция",
                    "size": 10, "orig_filename": "lec.pdf", "orig_ext": "pdf",
                    "tg_chat_id": -1001, "tg_message_id": 5, "tg_document_id": 555, "chat_ref": "-1001",
                }
            ],
            apply=True,
            checkpoint_path=ckpt_file,
            gateway_factory=lambda: _BfGw(),
            http_client=httpx.Client(
                transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"status": "upgraded", "ext": "pdf"}))
            ),
        )
    )
    assert res_bf["counts"].get("upgraded") == 1
    assert "skipped_ckpt:backend_http_error:ReadTimeout" not in res_bf["counts"]

    # 2e. dialog_view отбрасывает User; export_tg_dialogs не включает User и шлёт POST после lock.
    user_dialog = SimpleNamespace(
        is_user=True, is_group=False, is_channel=False,
        entity=SimpleNamespace(id=77, first_name="Иван", last_name="Петров", username="ivan_dm"),
    )
    assert dialog_view(user_dialog) is None

    forum_dlg = dialog_view(
        SimpleNamespace(
            is_user=False, is_group=True, is_channel=True,
            entity=SimpleNamespace(
                id=4242, title="Форум МАИ", username="mai_forum",
                broadcast=False, megagroup=True, forum=True, participants_count=120,
            ),
        )
    )
    assert forum_dlg is not None

    lock_state = {"inside": False, "posted_while_locked": False}
    posted_payload: dict = {}

    class _ExportGw:
        async def __aenter__(self):
            lock_state["inside"] = True
            return self

        async def __aexit__(self, *a):
            lock_state["inside"] = False
            return False

        async def list_dialogs_with_entities(self, limit=0):
            # Предполагаем, что шлюз уже прогнал dialog_view, но даже если попал non-group — фильтр отбросит.
            return [(forum_dlg, SimpleNamespace(id=4242))]

        async def fetch_topics(self, _entity, limit=50):
            return [TgTopic(10, "Матан")]

    def _post_handler(request: httpx.Request) -> httpx.Response:
        if lock_state["inside"]:
            lock_state["posted_while_locked"] = True
        import json as _json
        posted_payload.update(_json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    res_exp = asyncio.run(dialogs_export.export_tg_dialogs(_settings(tmp_path), gateway_factory=lambda: _ExportGw(), http_client=httpx.Client(transport=httpx.MockTransport(_post_handler))))
    assert res_exp["ok"] is True
    assert lock_state["posted_while_locked"] is False
    kinds = {d["kind"] for d in posted_payload["dialogs"]}
    assert "user" not in kinds and kinds == {"megagroup"}
    assert len(posted_payload["dialogs"]) == 2  # сам форум + 1 топик


# --- 3. Я.Диск: папка с 250 элементами + 200 OK на /download (ADP-003) --------


def test_yandex_resolve_folder_250_items_with_200_download() -> None:
    seen_offsets: list[int] = []

    def _yd_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(yandex_mod.API_DOWNLOAD):
            return httpx.Response(200, json={"href": "https://downloader.disk.yandex.ru/file.pdf"})
        offset = int(request.url.params.get("offset", "0") or 0)
        seen_offsets.append(offset)
        count = 200 if offset == 0 else 50
        items = [
            {"type": "file", "name": f"doc_{offset + i:03d}.pdf", "path": f"disk:/Матан/doc_{offset + i:03d}.pdf", "size": 1024, "md5": f"m{offset + i}"}
            for i in range(count)
        ]
        return httpx.Response(200, json={"type": "dir", "_embedded": {"items": items}})

    with httpx.Client(transport=httpx.MockTransport(_yd_handler)) as cli:
        files = yandex_mod.resolve(cli, CloudLink(host="yandex", url="https://disk.yandex.ru/d/folder250", kind="folder"), limit=300, max_files=300)
    assert len(files) == 250
    assert 200 in seen_offsets


# --- 4. Web / teacher_reviews / image_filters (ADP-005, ADP-009) --------------


def test_teacher_reviews_no_photos_and_github_gallery_images(monkeypatch, tmp_path: Path) -> None:
    html = (
        "<html><head><title>Гридин И.В. — отзывы</title></head><body>"
        "<h3>Гридин Иван Васильевич</h3>"
        "<img src='https://mai-sten.online/prepods/03/prepods_308_gridin.jpg' width='400' height='400'/>"
        "<img src='https://mai-sten.online/prepods/03/img1.jpg' width='400' height='400'/>"
        "<img src='https://mai-sten.online/prepods/03/img2.jpg' width='400' height='400'/>"
        "<img src='https://mai-sten.online/prepods/03/img3.jpg' width='400' height='400'/>"
        "<small><b>Автор:</b> Студент · <b>Опубликовано:</b> 2024-05-01</small>"
        "Отличный преподаватель, объясняет физику понятно и справедливо принимает экзамен."
        "</body></html>"
    )
    adapter = TeacherReviewsAdapter(
        {
            "id": 5,
            "base_url": "https://mai-sten.online/prepods/03/gridin/",
            "source_type": "teacher_reviews",
            "adapter_name": "teacher_reviews",
            "config_json": {
                "review_mode": "meta_blocks",
                "page_teacher_selector": "h3",
                "meta_date_regex": r"\d{4}-\d{2}-\d{2}",
            },
        },
        _settings(tmp_path),
    )
    soup = BeautifulSoup(html, "lxml")
    reviews = adapter.extract_reviews(soup, "https://mai-sten.online/prepods/03/gridin/")
    assert len(reviews) == 1 and "Гридин" in reviews[0].teacher_name

    dl_calls = {"n": 0}
    monkeypatch.setattr(
        "scraper.crawler.download_attachment",
        lambda *a, **k: dl_calls.__setitem__("n", dl_calls["n"] + 1),
    )
    ctx = SimpleNamespace(
        settings=_settings(tmp_path),
        source={"id": 5, "source_type": "teacher_reviews", "adapter_name": "teacher_reviews"},
        ingested=0,
        deadline=None,
        stats=SimpleNamespace(items_skipped=0, budget_yield=False),
        image_phash=None,
    )
    page = SimpleNamespace(final_url="https://mai-sten.online/prepods/03/gridin/", title="Гридин", soup=soup)
    crawler_media._handle_page_images(ctx, object(), page, "", adapter=adapter)
    assert dl_calls["n"] == 0

    gallery = filter_github_images(["coursework/images/1.jpg", "coursework/images/2.jpg"])
    assert gallery == ["coursework/images/1.jpg", "coursework/images/2.jpg"]


def test_inspect_archive_zip_bomb_spoofed_header_bounded_memory() -> None:
    """Регрессия: spoofed file_size в ZIP не должен читать весь поток в RAM."""
    import struct
    import tracemalloc
    from scraper.adapters.github_bundling import inspect_archive

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"A" * (20 * 1024 * 1024))
    raw = bytearray(buf.getvalue())
    struct.pack_into("<I", raw, raw.find(b"PK\x03\x04") + 22, 500)
    struct.pack_into("<I", raw, raw.rfind(b"PK\x01\x02") + 24, 500)
    tracemalloc.start()
    try:
        inspect_archive(bytes(raw), ".zip")
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * 1024 * 1024, f"Zip-bomb peak RAM={peak / 1024 / 1024:.2f} MiB >= 5 MiB"


def test_tg_pipeline_ingest_is_anonymous_and_no_tme_leak(monkeypatch, tmp_path: Path) -> None:
    """Регрессия: TgPipeline._ingest не должен передавать t.me/ в source_url/description."""
    class _DocDl:
        async def download_document(self, _msg, dest: Path) -> int:
            dest.write_bytes(b"%PDF-1.4\n" + b"Physics lecture MAI " * 20)
            return dest.stat().st_size
        async def download_photo(self, _msg, _dest: Path) -> int:
            return 0

    captured: list[dict] = []
    for attr, fn in (
        ("tg_message_seen", lambda *a: False), ("find_queue_by_unique_id", lambda *a: False),
        ("find_existing_file", lambda *a: None), ("find_queue_by_sha", lambda *a: None),
        ("insert_queue_item", lambda _p: 1), ("mark_item_ingested", lambda *a: None),
        ("record_tg_message", lambda *a: None),
    ):
        monkeypatch.setattr(tg_pipeline_mod.repository, attr, fn)
    monkeypatch.setattr(tg_pipeline_mod.censor_gate, "extract_text_preview", lambda *a, **k: "Лекция по физике МАИ")
    monkeypatch.setattr(tg_pipeline_mod, "classify_material", lambda *a, **k: {
        "is_educational": True, "confidence": 0.95, "material_type": "конспект",
        "db_type": "lecture", "canonical_subject": "Физика", "subject_id": 2, "clean_title": "Лекция",
    })
    monkeypatch.setattr(tg_pipeline_mod, "ingest_file", lambda _s, **kw: captured.append(dict(kw)) or {"material_id": 1})

    pipe = tg_pipeline_mod.TgPipeline(
        _settings(tmp_path), {"id": 1, "name": "МАИ", "chat_ref": "@mai"},
        downloader=_DocDl(), subject_map={"Физика": 2}, institute_map={1: 1},
        subject_institute_map={}, staging_base=tmp_path,
    )
    msg = TgMessage(
        chat_id=-100123456, chat_title="Чат", message_id=42, text="Конспект", kind=KIND_DOCUMENT,
        document=TgDocument(name="lec.pdf", size=500, mime="application/pdf", document_id=10),
    )
    asyncio.run(pipe.handle(msg))
    assert captured and captured[0].get("is_anonymous_source") is True
    assert "t.me/" not in str(captured[0].get("source_url") or "").lower()
    assert "t.me/" not in str(captured[0].get("description") or "").lower()
