"""Автотесты Фазы F.3: «Центр источников», source_url (CAT-012), REC-001 и PII-004.

Совместим с `SKIP_LIVE_DB=1` (ASGI/unit без БД и сети) и живым стендом
(PostgreSQL + MinIO + HTTP). Строго 0 вызовов DeepSeek (`llm_budget:*` дельта = 0).

Запуск:
  docker compose exec -T -e BACKEND_URL=http://127.0.0.1:8000 backend python -m tests.test_f3_sources_center
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_f3_sources_center
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import httpx  # noqa: E402

from app.config import settings  # noqa: E402
from app.routers import ingest as ingest_router  # noqa: E402
from app.routers import materials as materials_router  # noqa: E402
from app.schemas_sources import (  # noqa: E402
    DiscoveredPageOut,
    RepoSyncInternalIn,
    TgDialogsInternalSyncIn,
)
from app.services import (  # noqa: E402
    legacy_backup_gc,
    material_download_service,
    source_center_service,
    source_commands,
    source_registration,
)

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
FORBIDDEN_ML = frozenset({"torch", "onnxruntime", "sentence_transformers", "transformers", "pymupdf", "fitz"})


def test_no_ml_imports_and_source_url_helpers() -> None:
    bad = sorted(FORBIDDEN_ML & {m.split(".")[0] for m in sys.modules})
    assert not bad, f"Загружены запрещённые модули: {bad}"

    # CAT-012: HTTP source_url сохраняется даже при anonymous=True, TG-ссылки обнуляются.
    assert (
        ingest_router._sanitize_ingest_source_url(
            "https://github.com/u/mai-labs/blob/main/lab1.md", anonymous=True
        )
        == "https://github.com/u/mai-labs/blob/main/lab1.md"
    )
    assert (
        ingest_router._sanitize_ingest_source_url("https://t.me/mai_chat/10", anonymous=True)
        is None
    )
    assert ingest_router._sanitize_ingest_source_url("", anonymous=True) is None

    # Вычисляемые tg_link для @username и приватных -100... (+ топик форума).
    assert source_center_service.compute_tg_link("mai_study", -100111222333) == "https://t.me/mai_study"
    assert source_center_service.compute_tg_link(None, -100111222333) == "https://t.me/c/111222333/1"
    assert source_center_service.compute_tg_link(None, -100111222333, 42) == "https://t.me/c/111222333/42"

    # _to_out пробрасывает HTTP source_url и скрывает t.me/.
    now = datetime.now(timezone.utc)
    fake_mat = SimpleNamespace(
        id=1, title="Лаба 1", description="Открытый студенческий архив МАИ",
        discipline="ООП", institute="Институт №8", course=2, semester=None,
        teacher="", type="lab", tags=["scraper", "anonymous-source"],
        score=0, views=0, downloads=0, created_at=now, updated_at=now,
        institute_id=8, subject_id=1, teacher_id=None, status="ready",
        source_kind="digital", page_count=None, title_source="heuristic",
        vision_summary=None, chunk_count=0, indexing_notice_code=None,
        source_url="https://github.com/u/mai-labs/blob/main/lab1.md", files=[],
    )
    out_gh = materials_router._to_out(fake_mat)  # type: ignore[arg-type]
    assert out_gh.source_url == "https://github.com/u/mai-labs/blob/main/lab1.md"

    fake_mat.source_url = "https://t.me/private_chat/99"
    assert materials_router._to_out(fake_mat).source_url is None  # type: ignore[arg-type]


def test_unit_asgi_sources_center_and_pii004() -> None:
    from app.db import get_db
    from app.main import app
    from app.repositories import materials_repo, scraper_admin_repo

    class _DummyDb:
        async def rollback(self) -> None: pass
        async def commit(self) -> None: pass
        async def flush(self) -> None: pass
        def add(self, _obj) -> None: pass

    async def _fake_get_db():
        yield _DummyDb()

    old_admin = settings.admin_api_token
    old_ingest = settings.scraper_ingest_token
    settings.admin_api_token = "f3-admin-token-123456"
    settings.scraper_ingest_token = "f3-ingest-token-123456"
    app.dependency_overrides[get_db] = _fake_get_db

    now = datetime.now(timezone.utc)
    src_pub = SimpleNamespace(
        id=10, name="TG: @mai_notes", base_url="https://t.me/mai_notes",
        source_type="telegram", adapter_name="telethon", crawl_interval_hours=24,
        max_pages=100, allowed_domains=[], config_json={}, is_active=True,
        last_crawled_at=now, last_status="ok", last_error=None,
        chat_ref="@mai_notes", tg_chat_id=-100999888777, history_limit=300,
        display_title="Конспекты МАИ", tg_username="mai_notes", tg_topic_id=None,
        empty_runs_count=0, last_new_item_at=now,
    )
    src_priv = SimpleNamespace(
        id=11, name="TG: Закрытый чат", base_url="",
        source_type="telegram", adapter_name="telethon", crawl_interval_hours=24,
        max_pages=100, allowed_domains=[], config_json={}, is_active=True,
        last_crawled_at=now, last_status="ok", last_error=None,
        chat_ref="-1001234567890", tg_chat_id=-1001234567890, history_limit=300,
        display_title="Закрытый чат И8", tg_username=None, tg_topic_id=77,
        empty_runs_count=0, last_new_item_at=now,
    )
    repo_obj = SimpleNamespace(
        id=5, source_id=1, provider="gitlab", full_name="mai/sopromat",
        html_url="https://gitlab.com/mai/sopromat", default_branch="main",
        last_commit_sha="abc123", last_status="ok", last_error=None,
        files_total=12, files_ingested=12, pending_files_count=0,
        institute_number=1, is_seed=False, is_active=True, last_crawled_at=now,
    )
    dlg_obj = SimpleNamespace(
        id=21, tg_chat_id=-100555444333, topic_id=0, title="М8О Учебный чат",
        topic_title=None, kind="megagroup", tg_username=None,
        participants_count=85, is_forum=False, is_enabled=False,
        source_id=None, synced_at=now,
    )
    disc_obj = SimpleNamespace(
        id=31, source_type="gitlab", identifier="mai/sopromat",
        title="Сопромат МАИ", url="https://gitlab.com/mai/sopromat",
        discovered_from="web:ddg", preview_meta={"files": 4},
        score=80, status="candidate", created_at=now, decided_at=None, decided_by=None,
    )

    admin_hdr = {"X-Admin-Token": settings.admin_api_token}
    ingest_hdr = {"X-Ingest-Token": settings.scraper_ingest_token}
    enqueued_jobs: list[dict] = []

    async def _fake_enqueue(job: dict) -> bool:
        enqueued_jobs.append(dict(job))
        return True

    async def _fake_add_gh(db, raw: str, **_k):
        return {"ok": True, "kind": "github", "value": raw, "source_id": 1, "added": True, "queued": True, "message": "ok"}

    async def _fake_add_gl(db, raw: str, **_k):
        return {"ok": True, "kind": "gitlab", "value": raw, "source_id": 1, "added": True, "queued": True, "message": "ok"}

    class _FakeResp:
        def __init__(self, body: bytes):
            self._buf = io.BytesIO(body)
            self.headers = {"Content-Length": str(len(body))}
        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)
        def close(self) -> None: pass
        def release_conn(self) -> None: pass

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1) Auth guards.
            assert (await client.get("/scraper/repositories")).status_code in (401, 403)
            assert (await client.get("/scraper/tg-dialogs")).status_code in (401, 403)
            assert (await client.post("/internal/scraper/tg-dialogs", json={"dialogs": []})).status_code in (401, 403)

            # 2) GET /scraper/sources -> tg_link, display_title, items_collected, materials_published.
            r_src = await client.get("/scraper/sources", headers=admin_hdr)
            assert r_src.status_code == 200, r_src.text
            sources = r_src.json()
            assert sources[0]["tg_link"] == "https://t.me/mai_notes"
            assert sources[0]["items_collected"] == 15 and sources[0]["materials_published"] == 11
            assert sources[1]["tg_link"] == "https://t.me/c/1234567890/77"
            assert sources[1]["display_title"] == "Закрытый чат И8"

            # 3) /scraper/repositories* + /scraper/sources/add-github совместимость.
            r_repos = await client.get("/scraper/repositories", headers=admin_hdr)
            assert r_repos.status_code == 200 and r_repos.json()["total"] == 1
            r_add_repo = await client.post(
                "/scraper/repositories",
                json={"value": "https://gitlab.com/mai/sopromat"},
                headers=admin_hdr,
            )
            assert r_add_repo.status_code == 200 and r_add_repo.json()["provider"] == "gitlab"
            r_patch_repo = await client.patch(
                "/scraper/repositories/5", json={"is_active": False}, headers=admin_hdr
            )
            assert r_patch_repo.status_code == 200 and r_patch_repo.json()["is_active"] is False
            r_run_repo = await client.post("/scraper/repositories/5/run", headers=admin_hdr)
            assert r_run_repo.status_code == 200 and r_run_repo.json()["queued"] is True
            assert enqueued_jobs[-1]["kind"] == "gitlab"

            r_add_gh = await client.post(
                "/scraper/sources/add-github",
                json={"value": "u/mai-labs"},
                headers=admin_hdr,
            )
            assert r_add_gh.status_code == 200 and r_add_gh.json()["ok"] is True

            # 4) /scraper/tg-dialogs*
            r_dlgs = await client.get("/scraper/tg-dialogs", headers=admin_hdr)
            assert r_dlgs.status_code == 200
            dlgs_body = r_dlgs.json()
            assert dlgs_body["total"] == 1
            assert dlgs_body["items"][0]["tg_link"] == "https://t.me/c/555444333/1"
            r_ref = await client.post("/scraper/tg-dialogs/refresh", headers=admin_hdr)
            assert r_ref.status_code == 200 and r_ref.json()["ok"] is True
            assert enqueued_jobs[-1] == {"kind": "tg_dialogs_refresh"}
            r_en = await client.post(
                "/scraper/tg-dialogs/enable",
                json={"dialog_ids": [21], "default_institute_id": 8, "trigger_sync": True},
                headers=admin_hdr,
            )
            assert r_en.status_code == 200 and r_en.json()["enabled"] == 1
            r_dis = await client.post(
                "/scraper/tg-dialogs/disable",
                json={"dialog_ids": [21]},
                headers=admin_hdr,
            )
            assert r_dis.status_code == 200 and r_dis.json()["disabled"] == 1

            # 5) /scraper/discovered/page + /scraper/discovered + gitlab.
            r_disc_p = await client.get("/scraper/discovered/page", headers=admin_hdr)
            assert r_disc_p.status_code == 200
            parsed_page = DiscoveredPageOut.model_validate(r_disc_p.json())
            assert parsed_page.total == 1 and parsed_page.items[0].source_type == "gitlab"
            r_disc_old = await client.get("/scraper/discovered", headers=admin_hdr)
            assert r_disc_old.status_code == 200 and isinstance(r_disc_old.json(), list)

            # 6) POST /internal/scraper/tg-dialogs: kind='user' -> HTTP 422, valid -> 200 OK.
            r_bad_user = await client.post(
                "/internal/scraper/tg-dialogs",
                json={
                    "dialogs": [
                        {
                            "tg_chat_id": 777,
                            "topic_id": 0,
                            "title": "Иван Петров",
                            "kind": "user",
                        }
                    ]
                },
                headers=ingest_hdr,
            )
            assert r_bad_user.status_code == 422, r_bad_user.text
            r_ok_dlg = await client.post(
                "/internal/scraper/tg-dialogs",
                json={
                    "dialogs": [
                        {
                            "tg_chat_id": -100555444333,
                            "topic_id": 0,
                            "title": "М8О Учебный чат",
                            "kind": "megagroup",
                            "participants_count": 85,
                        }
                    ]
                },
                headers=ingest_hdr,
            )
            assert r_ok_dlg.status_code == 200 and r_ok_dlg.json()["ok"] is True

            # 7) POST /internal/scraper/repositories/sync -> 200 OK.
            r_repo_sync = await client.post(
                "/internal/scraper/repositories/sync",
                json={
                    "repositories": [
                        {
                            "provider": "gitlab",
                            "full_name": "mai/sopromat",
                            "last_status": "ok",
                            "files_total": 12,
                            "files_ingested": 12,
                            "pending_files_count": 0,
                        }
                    ]
                },
                headers=ingest_hdr,
            )
            assert r_repo_sync.status_code == 200 and r_repo_sync.json()["ok"] is True

            # 8) LEGACY_BACKUP_GC_ENABLED=false -> skipped_disabled=True, dry_run=False.
            with mock.patch.object(legacy_backup_gc.settings, "legacy_backup_gc_enabled", False):
                r_gc = await client.post(
                    "/internal/maintenance/cleanup-legacy-backups",
                    json={"dry_run": False, "min_age_days": 14, "limit": 50},
                    headers=ingest_hdr,
                )
                assert r_gc.status_code == 200
                gc_data = r_gc.json()
                assert gc_data["skipped_disabled"] is True
                assert gc_data["dry_run"] is False
                assert gc_data["enqueued_deletes"] == 0

            # 9) PII-004: legacy PDF -> 403/404 для анонима, 200 для админа.
            r_anon_dl = await client.get("/materials/files/500/download")
            assert r_anon_dl.status_code in (403, 404)
            r_adm_dl = await client.get("/materials/files/500/download", headers=admin_hdr)
            assert r_adm_dl.status_code == 200 and r_adm_dl.content.startswith(b"%PDF-1.4")

    legacy_file = SimpleNamespace(
        id=500, material_id=50, filename="scan.pdf", storage_key="legacy/scan.pdf",
        mime_type="application/pdf", sanitization_status="legacy",
    )
    legacy_mat = SimpleNamespace(
        id=50, title="Скан лекции", discipline="Физика", type="lecture",
        tags=["scraper", "anonymous-source"], moderation_status="approved",
    )

    patches = (
        mock.patch.object(scraper_admin_repo, "list_sources", return_value=[(src_pub, 15, 11), (src_priv, 2, 1)]),
        mock.patch.object(scraper_admin_repo, "list_tracked_repos", return_value=([(repo_obj, 4)], 1, {"all": 1, "github": 0, "gitlab": 1})),
        mock.patch.object(scraper_admin_repo, "get_tracked_repo_by_name", return_value=repo_obj),
        mock.patch.object(scraper_admin_repo, "get_repo_published_counts", return_value={5: 4}),
        mock.patch.object(scraper_admin_repo, "get_tracked_repo", return_value=repo_obj),
        mock.patch.object(scraper_admin_repo, "commit_and_refresh", side_effect=lambda _db, o: o),
        mock.patch.object(scraper_admin_repo, "list_tg_dialogs", return_value=([dlg_obj], 1, now)),
        mock.patch.object(scraper_admin_repo, "get_institute", return_value=SimpleNamespace(id=8)),
        mock.patch.object(scraper_admin_repo, "get_tg_dialogs_by_ids", return_value=[dlg_obj]),
        mock.patch.object(scraper_admin_repo, "find_tg_web_source", return_value=src_priv),
        mock.patch.object(scraper_admin_repo, "get_source", return_value=src_priv),
        mock.patch.object(scraper_admin_repo, "list_discovered_page", return_value=([disc_obj], 1, {"candidate": 1, "approved": 0, "rejected": 0, "all": 1})),
        mock.patch.object(scraper_admin_repo, "list_discovered", return_value=[disc_obj]),
        mock.patch.object(scraper_admin_repo, "upsert_tg_dialogs_batch", return_value=1),
        mock.patch.object(scraper_admin_repo, "upsert_tracked_repo_sync_batch", return_value=1),
        mock.patch.object(source_registration, "enqueue_sync_request", side_effect=_fake_enqueue),
        mock.patch.object(source_commands, "add_github_source", side_effect=_fake_add_gh),
        mock.patch.object(source_commands, "add_gitlab_source", side_effect=_fake_add_gl),
        mock.patch.object(source_commands, "flush_post_commit_actions", return_value=None),
        mock.patch.object(source_center_service, "_sync_tg_source_files", return_value=None),
        mock.patch.object(materials_repo, "get_file_with_material_by_id", return_value=(legacy_file, legacy_mat)),
        mock.patch.object(materials_repo, "close_session", return_value=None),
        mock.patch.object(material_download_service, "stat_minio_object", return_value=SimpleNamespace(size=12, etag="etag1")),
        mock.patch.object(material_download_service, "open_minio_object", return_value=_FakeResp(b"%PDF-1.4\nok!")),
        mock.patch.object(material_download_service, "increment_downloads", return_value=None),
    )
    try:
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            asyncio.run(_run())
    finally:
        app.dependency_overrides.pop(get_db, None)
        settings.admin_api_token = old_admin
        settings.scraper_ingest_token = old_ingest


def test_live_e2e_sources_center_and_schemas() -> None:
    schema = TgDialogsInternalSyncIn.model_json_schema()
    kind_enum = schema["$defs"]["TgDialogInternalItem"]["properties"]["kind"]["enum"]
    assert "user" not in kind_enum and set(kind_enum) == {"channel", "megagroup", "group"}
    assert "gitlab" in str(RepoSyncInternalIn.model_json_schema())

    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_e2e_sources_center: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import create_engine, text
    from app.redis_client import get_sync_redis

    sync_url = (settings.database_direct_url or settings.database_url).replace(
        "postgresql+asyncpg://", "postgresql+psycopg2://"
    )
    try:
        engine = create_engine(sync_url, future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP live_e2e_sources_center: БД недоступна ({type(exc).__name__})")
        return

    admin_token = str(settings.admin_api_token or "").strip()
    ingest_token = str(settings.scraper_ingest_token or "").strip()
    if not admin_token or not ingest_token:
        print("  SKIP live_e2e_sources_center: не заданы ADMIN_API_TOKEN / SCRAPER_INGEST_TOKEN")
        return

    with httpx.Client(base_url=API_BASE, timeout=15.0) as hc:
        if hc.get("/health/ready").status_code != 200:
            print("  SKIP live_e2e_sources_center: /health/ready != 200")
            return

    r_cli = get_sync_redis(decode_responses=True)
    budget_before = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
    tag = uuid.uuid4().hex[:10]
    admin_hdr = {"X-Admin-Token": admin_token}
    ingest_hdr = {"X-Ingest-Token": ingest_token}
    test_chat_id = -100999000000 - int(tag[:6], 16)
    test_disc_ident = f"f3test/{tag}"
    try:
        with httpx.Client(base_url=API_BASE, timeout=15.0) as hc:
            assert hc.get("/scraper/sources", headers=admin_hdr).status_code == 200
            assert hc.get("/scraper/repositories", headers=admin_hdr).status_code == 200
            assert hc.get("/scraper/tg-dialogs", headers=admin_hdr).status_code == 200
            assert hc.get("/scraper/discovered/page", headers=admin_hdr).status_code == 200
            assert hc.get("/scraper/discovered", headers=admin_hdr).status_code == 200

            # 422 на kind='user' в живом backend.
            r_user = hc.post(
                "/internal/scraper/tg-dialogs",
                json={"dialogs": [{"tg_chat_id": 123, "topic_id": 0, "title": "DM", "kind": "user"}]},
                headers=ingest_hdr,
            )
            assert r_user.status_code == 422

            # Upsert + очистка тестового диалога.
            r_dlg = hc.post(
                "/internal/scraper/tg-dialogs",
                json={
                    "dialogs": [
                        {
                            "tg_chat_id": test_chat_id,
                            "topic_id": 0,
                            "title": f"F3 Live Chat {tag}",
                            "kind": "megagroup",
                            "participants_count": 10,
                        }
                    ]
                },
                headers=ingest_hdr,
            )
            assert r_dlg.status_code == 200, r_dlg.text

            # Проверка gitlab в discovered_sources.
            r_disc = hc.post(
                "/scraper/discovered",
                json={
                    "source_type": "gitlab",
                    "identifier": test_disc_ident,
                    "title": f"GitLab {tag}",
                    "url": f"https://gitlab.com/{test_disc_ident}",
                    "score": 55,
                },
                headers=admin_hdr,
            )
            assert r_disc.status_code in (200, 201), r_disc.text

            # Проверка LEGACY_BACKUP_GC_ENABLED=false на живом backend.
            if settings.legacy_backup_gc_enabled is False:
                r_gc = hc.post(
                    "/internal/maintenance/cleanup-legacy-backups",
                    json={"dry_run": False, "min_age_days": 14, "limit": 10},
                    headers=ingest_hdr,
                )
                assert r_gc.status_code == 200 and r_gc.json()["skipped_disabled"] is True

        budget_after = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
        assert budget_after == budget_before, f"Дельта llm_budget != 0: {budget_before} -> {budget_after}"
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM tg_dialog_candidates WHERE tg_chat_id = :cid"), {"cid": test_chat_id})
            conn.execute(text("DELETE FROM discovered_sources WHERE identifier = :ident"), {"ident": test_disc_ident})


def main() -> int:
    tests = [
        ("no_ml_imports_and_source_url_helpers", test_no_ml_imports_and_source_url_helpers),
        ("unit_asgi_sources_center_and_pii004", test_unit_asgi_sources_center_and_pii004),
        ("live_e2e_sources_center_and_schemas", test_live_e2e_sources_center_and_schemas),
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(tests) - failed}/{len(tests)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
