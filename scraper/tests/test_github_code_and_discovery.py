"""Тесты Milestone 4C: GitHub/GitLab код, README cloud links, .zip unpack, Discovery и отзывы."""
from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
from bs4 import BeautifulSoup

from scraper import crawler_media, discovery, discovery_github, scheduler, tg_discovery, web_discovery
from scraper.adapters import github_cloud, github_consts, github_ingest, github_mai, github_plan, github_readme, github_scoring
from scraper.adapters.teacher_reviews import TeacherReviewsAdapter
from scraper.settings import get_settings
from scraper.tg import harvester, harvester_publish
from scraper.tg.cloud import yandex as yandex_mod
from scraper.tg.cloud.detect import CloudLink
from scraper.tg.harvester_posts import TgPost


def _settings(tmp_path: Path):
    return replace(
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
        ingest_token="m4c-test-token",
    )


def _zip_bytes(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in files.items():
            zf.writestr(name, body if isinstance(body, bytes) else body.encode("utf-8"))
    return buf.getvalue()


def test_github_consts_and_readme_exclusion() -> None:
    for ext in (".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sh"):
        assert ext in github_consts.CODE_EXTS
    assert github_consts.FILES_PER_REPO_PER_RUN == 80

    # И корневой, и вложенный README любой длины исключаются из select_files!
    tree = [
        {"type": "blob", "path": "README.md", "size": 25_000, "sha": "r1"},
        {"type": "blob", "path": "labs/lab1/README.md", "size": 12_000, "sha": "r2"},
        {"type": "blob", "path": "labs/lab1/README.txt", "size": 5_000, "sha": "r3"},
        {"type": "blob", "path": "labs/lab1/main.ts", "size": 900, "sha": "c1"},
        {"type": "blob", "path": "labs/lab1/helper.tsx", "size": 800, "sha": "c2"},
        {"type": "blob", "path": "solo/algo.kt", "size": 500, "sha": "c3"},
    ]
    selected = github_scoring.select_files(tree, {"max_files_per_repo": 0}, repo_name="u/mai-oop-labs")
    paths = [item["path"] for item in selected]
    assert "README.md" not in paths
    assert "labs/lab1/README.md" not in paths
    assert "labs/lab1/README.txt" not in paths
    assert "labs/lab1/main.ts" in paths
    assert "labs/lab1/helper.tsx" in paths
    assert "solo/algo.kt" in paths
    assert not any(p.endswith("code_bundle.zip") for p in paths)

    ts_item = next(item for item in selected if item["path"] == "labs/lab1/main.ts")
    tsx_item = next(item for item in selected if item["path"] == "labs/lab1/helper.tsx")
    assert ts_item["kind"] == "code_file"
    assert ts_item["series_key"] == tsx_item["series_key"]
    assert ts_item["series_key"].startswith("code:")
    assert ts_item["variant_label"] == "labs/lab1/main.ts"
    assert ts_item["code_language"] == "typescript"


def test_readme_extract_external_cloud_links_and_download(monkeypatch, tmp_path: Path) -> None:
    nested_readme = (
        "# Лабораторные работы М8О\n\n"
        "## Материалы на облаке\n"
        "Архив методичек: [Яндекс.Диск](http://disk.yandex.ru/d/MaiFolder123)\n"
        "Папка с исходниками: https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn\n"
        "Одиночный файл: <a href=\"https://drive.google.com/file/d/99887766/view\">PDF</a>\n"
    )
    links = github_readme.extract_external_cloud_links(nested_readme, readme_path="sem3/README.md")
    urls = {item["url"] for item in links}
    assert "http://disk.yandex.ru/d/MaiFolder123" in urls
    assert "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn" in urls
    assert "https://drive.google.com/file/d/99887766/view" in urls
    gdrive_folder = next(item for item in links if "folders/" in item["url"])
    assert gdrive_folder["kind"] == "cloud_folder"
    assert "sem3" in gdrive_folder["context"]
    assert "Материалы на облаке" in gdrive_folder["context"]

    # Скачивание из cloud_folder с контекстом readme_ctx и сохранением кода.
    ingested: list[dict] = []
    monkeypatch.setattr(github_mai, "ingest_file", lambda _s, **kw: ingested.append(dict(kw)) or {"material_id": len(ingested)})
    monkeypatch.setattr(github_mai.repository, "list_subjects", lambda: [{"id": 5, "canonical_name": "Программирование", "aliases": ["программирование", "oop"]}])
    monkeypatch.setattr(github_mai.repository, "institute_ids_by_number", lambda: {8: 8})
    monkeypatch.setattr(github_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(github_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda _p: len(ingested) + 1)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    monkeypatch.setattr(
        github_cloud,
        "cloud_resolve",
        lambda _cli, link, **_k: [
            SimpleNamespace(
                host=link.host,
                url=f"{link.url}/lab1.cpp",
                filename_hint="lab1.cpp",
                folder_path="/ООП/Лабы",
                sha256="",
                md5="",
            )
        ],
    )

    def _fake_cloud_dl(_cli, cf, dest_dir: Path, **_k):
        p = dest_dir / cf.filename_hint
        p.write_text("#include <iostream>\n// Лабораторная работа МАИ по ООП\nint main() { return 0; }\n" * 3, encoding="utf-8")
        return SimpleNamespace(
            path=str(p),
            filename=cf.filename_hint,
            sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
            md5=hashlib.md5(p.read_bytes()).hexdigest(),
            size=p.stat().st_size,
            mime="text/x-c++",
        )

    monkeypatch.setattr(github_cloud, "cloud_download", _fake_cloud_dl)

    ctx = github_ingest._RunContext(_settings(tmp_path), {"classify_with_llm": False}, source_id=1, run_id=1)
    stats = github_plan.HarvestStats()
    count = github_cloud.process_readme_cloud_links(
        ctx, None, [gdrive_folder], owner="secret_student_handle", name="mai-oop", stats=stats
    )
    assert count == 1
    assert len(ingested) == 1
    assert ingested[0]["code_language"] == "cpp"
    assert str(ingested[0]["series_key"]).startswith("cloud:")
    assert "secret_student_handle" not in str(ingested[0]["title"])
    assert "secret_student_handle" not in str(ingested[0]["variant_label"] or "")


def test_github_individual_code_no_zip_bundle_and_no_owner_leak(monkeypatch, tmp_path: Path) -> None:
    ingested: list[dict] = []
    monkeypatch.setattr(github_mai, "ingest_file", lambda _s, **kw: ingested.append(dict(kw)) or {"material_id": len(ingested)})
    monkeypatch.setattr(github_mai.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(github_mai.repository, "institute_ids_by_number", lambda: {8: 8})
    monkeypatch.setattr(github_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(github_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda _p: len(ingested) + 1)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    code_bytes = (
        b"// Author: private_ivan_mai\n"
        b"export function solveDijkstra(n: number): number {\n"
        b"  return n * 2;\n"
        b"}\n"
    )

    @contextlib.contextmanager
    def _fake_dl(_cli, url: str, _s):
        yield SimpleNamespace(
            url=url,
            filename="dijkstra.ts",
            size=len(code_bytes),
            sha256=hashlib.sha256(code_bytes).hexdigest(),
            md5=hashlib.md5(code_bytes).hexdigest(),
            mime="text/typescript",
            tmp=io.BytesIO(code_bytes),
        )

    monkeypatch.setattr(github_mai, "download_attachment", _fake_dl)
    ctx = github_ingest._RunContext(_settings(tmp_path), {"classify_with_llm": False}, source_id=1, run_id=1)
    stats = github_plan.HarvestStats()
    item = {
        "path": "private_ivan_mai/lab3/dijkstra.ts",
        "dir": "private_ivan_mai/lab3",
        "size": len(code_bytes),
        "sha": "blob-ts-1",
        "kind": "code_file",
        "series_key": "code:0123456789abcdef",
        "variant_label": "private_ivan_mai/lab3/dijkstra.ts",
        "code_language": "typescript",
    }
    outcome = github_ingest._process_file(
        ctx, None, item, "private_ivan_mai", "mai-labs", "main", stats
    )
    assert outcome == "ingested"
    assert len(ingested) == 1
    row = ingested[0]
    assert row["series_key"] == "code:0123456789abcdef"
    assert row["code_language"] == "typescript"
    assert "private_ivan_mai" not in str(row["variant_label"])
    assert "private_ivan_mai" not in str(row["filename"])
    assert "private_ivan_mai" not in str(row["title"])
    assert row["filename"].endswith(".ts")


def test_zip_unpack_wiring_github_crawler_and_tg(monkeypatch, tmp_path: Path) -> None:
    report_body = "\n".join(
        f"Пункт {i}: Лабораторная работа МАИ по алгоритмам и структурам данных, разбор графов {i * 17}."
        for i in range(1, 35)
    )
    archive_data = _zip_bytes(
        {
            "lab2/main.py": "def solve():\n    return 42\n" * 4,
            "lab2/report.txt": report_body,
        }
    )

    # 1. github_ingest: .zip распаковывается под единым series_key.
    gh_ingested: list[dict] = []
    monkeypatch.setattr(github_mai, "ingest_file", lambda _s, **kw: gh_ingested.append(dict(kw)) or {"material_id": len(gh_ingested)})
    monkeypatch.setattr(github_mai.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(github_mai.repository, "institute_ids_by_number", lambda: {8: 8})
    monkeypatch.setattr(github_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(github_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_existing_file_by_original_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda _p: len(gh_ingested) + 1)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    @contextlib.contextmanager
    def _fake_zip_dl(_cli, url: str, _s):
        yield SimpleNamespace(
            url=url,
            filename="lab2.zip",
            size=len(archive_data),
            sha256=hashlib.sha256(archive_data).hexdigest(),
            md5=hashlib.md5(archive_data).hexdigest(),
            mime="application/zip",
            tmp=io.BytesIO(archive_data),
        )

    monkeypatch.setattr(github_mai, "download_attachment", _fake_zip_dl)
    ctx = github_ingest._RunContext(_settings(tmp_path), {"classify_with_llm": False}, source_id=1, run_id=1)
    stats = github_plan.HarvestStats()
    out = github_ingest._process_file(
        ctx, None, {"path": "tasks/lab2.zip", "sha": "zip-sha-1", "size": len(archive_data)},
        "student_x", "mai-labs", "main", stats,
    )
    assert out == "ingested"
    assert len(gh_ingested) == 2
    assert len({r["series_key"] for r in gh_ingested}) == 1
    assert str(gh_ingested[0]["series_key"]).startswith("zip:")
    assert not any(r["filename"].endswith(".zip") for r in gh_ingested)

    # 2. crawler_media: .zip распаковывается.
    cr_ingested: list[dict] = []
    from scraper import crawler
    from scraper.pipeline import materials as mat_mod

    @contextlib.contextmanager
    def _cr_dl(*_a, **_k):
        yield SimpleNamespace(
            url="https://mai.ru/files/lab2.zip",
            filename="lab2.zip",
            size=len(archive_data),
            sha256=hashlib.sha256(archive_data).hexdigest(),
            md5=hashlib.md5(archive_data).hexdigest(),
            mime="application/zip",
            tmp=io.BytesIO(archive_data),
        )

    monkeypatch.setattr(crawler, "download_attachment", _cr_dl)
    monkeypatch.setattr(crawler.repository, "find_existing_file", lambda *a: None)
    monkeypatch.setattr(crawler.repository, "find_queue_by_sha", lambda *a: None)
    monkeypatch.setattr(crawler.repository, "insert_queue_item", lambda _p: len(cr_ingested) + 10)
    monkeypatch.setattr(crawler.repository, "mark_item_ingested", lambda *a: None)
    monkeypatch.setattr(crawler, "classify_material", lambda *a, **k: {
        "is_educational": True, "confidence": 0.9, "material_type": "лаба",
        "db_type": "lab", "canonical_subject": "Алгоритмы", "clean_title": "Лаба 2", "auto_approve": True,
    })
    monkeypatch.setattr(mat_mod, "ingest_file", lambda _s, **kw: cr_ingested.append(dict(kw)) or {"material_id": len(cr_ingested)})

    cr_ctx = SimpleNamespace(
        settings=_settings(tmp_path),
        source_id=1,
        run_id=1,
        ingested=0,
        deadline=None,
        anonymize_student=True,
        skip_admin_documents=False,
        matcher=SimpleNamespace(),
        ai=SimpleNamespace(),
        subject_map={"Алгоритмы": 10},
        robots=None,
        stats=crawler.RunStats(),
        resolve_institute_id=lambda _c: 8,
    )
    cand = SimpleNamespace(url="https://mai.ru/files/lab2.zip", page_url="https://mai.ru/labs", anchor_text="Лаба 2", filename="lab2.zip")
    crawler_media._handle_file(cr_ctx, None, cand, SimpleNamespace(title="Лабы МАИ"), "текст")
    assert len(cr_ingested) == 2
    assert len({r["series_key"] for r in cr_ingested}) == 1
    assert str(cr_ingested[0]["series_key"]).startswith("zip:")

    # 3. tg/harvester_publish: .zip распаковывается под единым series_key.
    tg_ingested: list[dict] = []
    from scraper.tg import harvester

    monkeypatch.setattr(harvester, "ingest_file", lambda _s, **kw: tg_ingested.append(dict(kw)) or {"material_id": len(tg_ingested)})
    monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a: None)
    monkeypatch.setattr(harvester.repository, "find_existing_file_by_original_sha", lambda *a: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a: None)
    monkeypatch.setattr(harvester.repository, "insert_queue_item", lambda _p: len(tg_ingested) + 20)
    monkeypatch.setattr(harvester.repository, "mark_item_ingested", lambda *a: None)

    tg_ctx = SimpleNamespace(group_index=None, subject_index=None, teacher_index=None, subject_institute_map={}, institute_map={8: 8}, subject_map={})
    tg_stats = harvester.SyncStats()
    post = TgPost(message_id=77, text="Лаба 2 М8О", document_name="lab2.zip", file_unique_id="u-zip")
    tg_out = harvester_publish._publish(
        tg_ctx,
        _settings(tmp_path),
        handle="mai_labs",
        chat_id=-100999,
        post=post,
        context_text="Лаба 2",
        data=archive_data,
        filename="lab2.zip",
        source_id=1,
        stats=tg_stats,
    )
    assert tg_out == "ingested"
    assert len(tg_ingested) == 2
    assert len({r["series_key"] for r in tg_ingested}) == 1
    assert str(tg_ingested[0]["series_key"]).startswith("zip:")


def test_github_plan_handles_truncated_tree_and_skips_skip_dirs() -> None:
    class _TruncApi:
        def get_json(self, url: str, params=None):
            if url.endswith("/git/trees/main") and (params or {}).get("recursive") == "1":
                return {
                    "sha": "root-sha",
                    "truncated": True,
                    "tree": [{"type": "blob", "path": "README.md", "size": 500, "sha": "r0"}],
                }
            if url.endswith("/git/trees/root-sha"):
                return {
                    "tree": [
                        {"type": "tree", "path": "node_modules", "sha": "nm-sha"},
                        {"type": "tree", "path": ".git", "sha": "git-sha"},
                        {"type": "tree", "path": "labs", "sha": "labs-sha"},
                        {"type": "blob", "path": "notes.md", "size": 1000, "sha": "n1"},
                    ]
                }
            if url.endswith("/git/trees/labs-sha"):
                return {
                    "tree": [
                        {"type": "blob", "path": "lab1.cpp", "size": 600, "sha": "l1"},
                    ]
                }
            raise AssertionError(f"Unexpected traversal into skipped dir: {url}")

    items, root_sha = github_plan.fetch_full_repo_tree(_TruncApi(), "u/mai-repo", "main")
    assert root_sha == "root-sha"
    paths = {i["path"] for i in items}
    assert "labs/lab1.cpp" in paths
    assert "notes.md" in paths
    assert not any("node_modules" in p or ".git" in p for p in paths)


def test_yandex_allows_code_exts() -> None:
    for ext in (".py", ".cpp", ".ts", ".tsx", ".kt", ".cs", ".sh"):
        assert ext in yandex_mod.EDU_EXTENSIONS
    def _yd(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(yandex_mod.API_DOWNLOAD):
            return httpx.Response(200, json={"href": "https://downloader.disk.yandex.ru/main.ts"})
        return httpx.Response(
            200,
            json={
                "type": "dir",
                "_embedded": {
                    "items": [
                        {"type": "file", "name": "main.ts", "path": "disk:/code/main.ts", "size": 600, "md5": "m1"},
                        {"type": "file", "name": "app.kt", "path": "disk:/code/app.kt", "size": 500, "md5": "m2"},
                    ]
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_yd)) as cli:
        files = yandex_mod.resolve(cli, CloudLink(host="yandex", url="https://disk.yandex.ru/d/code1", kind="folder"))
    assert [f.filename_hint for f in files] == ["main.ts", "app.kt"]


def test_discovery_github_passes_real_files_and_sample_files(monkeypatch) -> None:
    tree_blobs = [{"type": "blob", "path": f"labs/lab_{i:02d}.cpp"} for i in range(25)]

    class _FakeApi:
        remaining = 100

        def get_json(self, url: str, params=None):
            if "/git/trees/" in url:
                return {"tree": tree_blobs}
            return None

    repos = [
        {
            "full_name": "student/mai-oop-3",
            "description": "Лабы ООП МАИ",
            "default_branch": "main",
            "stargazers_count": 3,
            "size": 120,
        }
    ]
    captured: list[dict] = []
    monkeypatch.setattr(
        discovery,
        "propose_candidate",
        lambda kind, ident, **kw: captured.append({"kind": kind, "ident": ident, **kw}) or {"status": "created"},
    )
    discovery_github.propose_github_candidates(repos, dry_run=False, api=_FakeApi())
    assert len(captured) == 1
    meta = captured[0]["preview_meta"]
    assert meta["files"] == 25
    assert len(meta["sample_files"]) == 20
    assert meta["sample_files"][0] == "labs/lab_00.cpp"


def test_ddg_202_retries_and_30m_cooldown(monkeypatch, tmp_path: Path) -> None:
    # 1. На 202 делает 3 попытки (при 3-й 200 -> ok!).
    calls: list[tuple[str, dict]] = []

    class _Retry202Client:
        def get(self, url, params=None, **_k):
            calls.append((str(url), dict(params or {})))
            if len(calls) < 3:
                return httpx.Response(202, text="challenge", request=httpx.Request("GET", url))
            return httpx.Response(
                200,
                text='<a class="result-link" href="https://mai.ru/study">МАИ</a>',
                request=httpx.Request("GET", url),
            )

    res, status = web_discovery.search_duckduckgo(_Retry202Client(), "лабы МАИ", sleep=lambda _s: None, retry_pause=0.1)
    assert status == "ok" and len(calls) == 3 and res[0]["url"] == "https://mai.ru/study"

    # 2. При стойком 202 -> rate_limited_202 -> reason=duckduckgo_http_202 -> cooldown 30 минут (не 6 часов!).
    class _Always202Client:
        def get(self, url, params=None, **_k):
            return httpx.Response(202, text="", request=httpx.Request("GET", url))

    res2, status2 = web_discovery.search_duckduckgo(_Always202Client(), "лабы МАИ", sleep=lambda _s: None, retry_pause=0.0)
    assert res2 == [] and status2 == "rate_limited_202"

    state_path = tmp_path / "scheduler_state.json"
    cfg = SimpleNamespace(
        web_discovery_enabled=True,
        web_discovery_interval_hours=24,
        web_discovery_cooldown_hours=6,
        web_discovery_max_queries=5,
        web_discovery_gitlab_enabled=False,
        scheduler_state=str(state_path),
    )
    monkeypatch.setattr(
        web_discovery,
        "run_web_discovery",
        lambda _s, **_k: {"status": "rate_limited", "reason": "duckduckgo_http_202", "queries": 0, "proposed_count": 0},
    )
    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    scheduler.maybe_run_web_discovery(cfg, now=t0)
    st = scheduler.read_state(state_path)
    cd = scheduler.parse_iso_datetime(st["web_discovery_cooldown_until"])
    assert cd is not None and abs((cd - (t0 + timedelta(minutes=30))).total_seconds()) < 2


def test_tg_discovery_snowball_queries_and_rabot_allowed() -> None:
    # 1. `работ` больше не блокирует учебные каналы.
    assert tg_discovery.blacklist_hit("Студенческие работы МАИ, конспекты и лабы") == ""
    assert "лабы МАИ" in tg_discovery.TG_DISCOVERY_QUERIES
    assert "инжграф" in tg_discovery.TG_DISCOVERY_QUERIES
    assert "сопромат" in tg_discovery.TG_DISCOVERY_QUERIES
    assert "И14 МАИ" in tg_discovery.TG_DISCOVERY_QUERIES

    # 2. Snowball извлекает t.me/... ссылки, @упоминания и пересылки.
    msgs = [
        SimpleNamespace(text="См. конспекты в https://t.me/mai_phys_notes и @mai_math_archive", fwd_from=None),
        SimpleNamespace(text="Переслано", fwd_from=SimpleNamespace(username="mai_sopromat_chat")),
    ]
    handles = tg_discovery.extract_snowball_handles(msgs, normalize_handle=lambda s: s.strip().lstrip("@").lower())
    assert handles == ["mai_phys_notes", "mai_math_archive", "mai_sopromat_chat"]


def test_reviews_studzona_and_maisten_fixtures_no_false_warnings(caplog, tmp_path: Path) -> None:
    # 1. Studzona: карточка с отзывами (текущие селекторы + fallback), пустая карточка (0 отзывов), список без WARNING!
    stud_adapter = TeacherReviewsAdapter(
        {
            "id": 11,
            "base_url": "https://studzona.com/",
            "adapter_name": "teacher_reviews",
            "config_json": {
                "list_urls": ["https://studzona.com/teacher/univer/1199"],
                "detail_link_regex": r"^/teacher/\d+$",
                "page_teacher_selector": "h1",
                "selectors": {"review_container": "div.ks-review", "text": ".ks-text", "date": ".ks-review-meta"},
                "meta_date_regex": r"(19|20)\d{2}",
            },
        },
        _settings(tmp_path),
    )
    stud_card_html = (
        "<html><body><h1>Малик Анатолий Махтеевич</h1>"
        "<div id='ks-reviews'><div class='box-blue ks-review'>"
        "<div class='ks-review-meta'><b>Студент МАИ</b> · весна 2007</div>"
        "<div class='ks-text'>Строг, но справедлив. Хороший преподаватель</div>"
        "</div></div></body></html>"
    )
    stud_empty_html = (
        "<html><body><h1>Оконечников Анатолий Сергеевич</h1>"
        "<h2 class='new_title'><span class='blue'>Отзывы о преподавателе (0)</span></h2>"
        "</body></html>"
    )
    stud_list_html = "<html><body><h1>МАИ</h1><a href='/teacher/3258'>Малик</a></body></html>"

    with caplog.at_level(logging.WARNING, logger="scraper.adapter.reviews"):
        assert len(stud_adapter.extract_reviews(BeautifulSoup(stud_card_html, "lxml"), "https://studzona.com/teacher/3258")) == 1
        assert stud_adapter.extract_reviews(BeautifulSoup(stud_empty_html, "lxml"), "https://studzona.com/teacher/56683") == []
        assert stud_adapter.extract_reviews(BeautifulSoup(stud_list_html, "lxml"), "https://studzona.com/teacher/univer/1199") == []

    # 2. mai-sten.online: индексная страница /prepods/03/ и пустая карточка без WARNING!
    ms_adapter = TeacherReviewsAdapter(
        {
            "id": 10,
            "base_url": "https://mai-sten.online/",
            "adapter_name": "teacher_reviews",
            "config_json": {
                "list_urls": ["https://mai-sten.online/prepods/03/"],
                "detail_link_regex": r"^/prepods/\d+/[a-z0-9_-]+$",
                "review_mode": "meta_blocks",
                "page_teacher_selector": "big font b",
                "page_teacher_name_order": "surname_last",
                "page_department_selector": "small font",
                "department_code_regex": r"Кафедра:\s*(\d{2,3})",
                "meta_date_regex": r"(19|20)\d{2}",
                "min_text_chars": 40,
            },
        },
        _settings(tmp_path),
    )
    ms_list_html = (
        "<html><body><big><font><b>Факультет № 3 «Системы управления»</b></font></big>"
        "<a href='/prepods/03/belov/'>Белов Александр Анатольевич</a></body></html>"
    )
    ms_empty_card_html = (
        "<html><body><big><font><b>Иван Петрович Сидоров</b></font></big>"
        "<small><font><b>Кафедра:</b> 304</font></small></body></html>"
    )
    ms_card_html = (
        "<html><body><big><font><b>Александр Анатольевич Белов</b></font></big>"
        "<small><font><b>Кафедра:</b> 309</font></small>"
        "<small><font><b>Автор:</b> Студент<br/><b>Опубликовано:</b> 2022 г.</font></small>"
        "Вёл лабораторные работы, всё понятно объяснял и спокойно принимал защиту."
        "</body></html>"
    )
    with caplog.at_level(logging.WARNING, logger="scraper.adapter.reviews"):
        assert ms_adapter.extract_reviews(BeautifulSoup(ms_list_html, "lxml"), "https://mai-sten.online/prepods/03/") == []
        assert ms_adapter.extract_reviews(BeautifulSoup(ms_empty_card_html, "lxml"), "https://mai-sten.online/prepods/03/sidorov/") == []
        revs = ms_adapter.extract_reviews(BeautifulSoup(ms_card_html, "lxml"), "https://mai-sten.online/prepods/03/belov/")
        assert len(revs) == 1 and revs[0].teacher_name == "Белов Александр Анатольевич" and revs[0].department_code == "309"

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
