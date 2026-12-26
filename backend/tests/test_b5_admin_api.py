"""Автотесты Трека B.5: админ-ручки `/admin/overview` и `/admin/outbox/*`.

Совместим с `SKIP_LIVE_DB=1` (лёгкий CI без `torch`/БД) и живым стендом
(PostgreSQL + Redis + HTTP). Строго 0 вызовов DeepSeek (`llm_budget:*` дельта = 0).

Запуск:
  docker compose exec -T -e BACKEND_URL=http://127.0.0.1:8000 backend python -m tests.test_b5_admin_api
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_b5_admin_api
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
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
from app.services import admin_ops_service as svc  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
FORBIDDEN_ML = frozenset({"torch", "onnxruntime", "sentence_transformers", "transformers"})


def test_no_ml_imports_cors_and_status_filter() -> None:
    bad = sorted(FORBIDDEN_ML & {m.split(".")[0] for m in sys.modules})
    assert not bad, f"Загружены запрещённые ML-модули: {bad}"

    main_src = (BACKEND_DIR / "app" / "main.py").read_text(encoding="utf-8")
    assert '"X-Admin-Token"' in main_src, "CORS allow_headers должен разрешать X-Admin-Token"

    assert svc.normalize_outbox_status_filter("all") is None
    assert svc.normalize_outbox_status_filter("dead") == "dead"
    assert svc.normalize_outbox_status_filter("pending") == "pending"
    assert svc.normalize_outbox_status_filter("claimed") == "claimed"
    assert svc.normalize_outbox_status_filter("processing") == "claimed"
    assert svc.normalize_outbox_status_filter("done") == "done"

    try:
        svc.normalize_outbox_status_filter("bogus")
        raise AssertionError("Ожидался ValueError для неизвестного статуса outbox")
    except ValueError:
        pass


def _fake_outbox_row(
    *,
    event_id: int,
    status: str,
    attempts: int = 0,
    last_error: str | None = None,
    dedup_key: str | None = None,
) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=event_id,
        event_type="delete_minio_object",
        status=status,
        attempts=attempts,
        dedup_key=dedup_key,
        last_error=last_error,
        payload={"storage_key": f"clean/fake/{event_id}.pdf", "reason": "unit"},
        available_at=now,
        claimed_at=None,
        locked_by=None,
        created_at=now,
        updated_at=now,
    )


def test_unit_asgi_auth_overview_and_outbox_contracts() -> None:
    from app import llm_budget
    from app.db import get_db
    from app.main import app
    from app.repositories import admin_ops_repo, moderation_repo

    class _DummyDb:
        async def rollback(self) -> None:
            pass

    async def _fake_get_db():
        yield _DummyDb()

    old_admin = settings.admin_api_token
    settings.admin_api_token = "b5-unit-admin-token-987654"
    app.dependency_overrides[get_db] = _fake_get_db

    fake_counts = {
        "pending_moderation": 3,
        "open_reports": 2,
        "outbox_pending": 1,
        "outbox_claimed": 0,
        "outbox_dead": 4,
        "takedown_hashes_total": 5,
    }
    fake_snap = {
        "date": "2026-12-26",
        "text_calls": 12,
        "vision_calls": 2,
        "yuan": 0.045,
        "prompt_tokens": 10000,
        "completion_tokens": 2000,
        "prompt_cache_hit_tokens": 6000,
        "live_calls": 3,
        "live_prompt_tokens": 5000,
        "live_prompt_cache_hit_tokens": 3000,
        "live_completion_tokens": 800,
        "live_yuan": 0.012,
    }
    dead_row = _fake_outbox_row(event_id=77, status="dead", attempts=8, last_error="S3 timeout")
    pending_row = _fake_outbox_row(event_id=77, status="pending", attempts=0, last_error=None)

    async def _mock_list(_db, *, status, limit, offset):
        assert limit >= 1 and offset >= 0
        counts = {"pending": 1, "claimed": 0, "done": 10, "dead": 1}
        if status == "dead":
            return counts, [dead_row], 1
        return counts, [], 0

    async def _mock_retry(_db, event_id: int):
        if event_id == 77:
            return "ok", pending_row
        if event_id == 88:
            return "already_done", _fake_outbox_row(event_id=88, status="done")
        if event_id == 89:
            return "dedup_conflict", dead_row
        return "not_found", None

    async def _mock_retry_all(_db, *, limit: int):
        assert 1 <= limit <= 200
        return [77], 1

    seen_mod_offset: list[int] = []

    async def _mock_mod_queue(_db, *, status: str, limit: int, offset: int = 0):
        seen_mod_offset.append(offset)
        return []

    valid_hdr = {"X-Admin-Token": settings.admin_api_token}
    wrong_hdr = {"X-Admin-Token": "wrong-token"}

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for hdr in ({}, wrong_hdr):
                for method, path in (
                    ("GET", "/admin/overview"),
                    ("GET", "/admin/outbox"),
                    ("POST", "/admin/outbox/77/retry"),
                    ("POST", "/admin/outbox/retry-all-dead"),
                ):
                    resp = await client.request(method, path, headers=hdr)
                    assert resp.status_code in (401, 403), (method, path, resp.status_code)

            r_ov = await client.get("/admin/overview", headers=valid_hdr)
            assert r_ov.status_code == 200, r_ov.text
            ov = r_ov.json()
            assert ov["pending_moderation"] == 3
            assert ov["open_reports"] == 2
            assert ov["outbox_dead"] == 4
            assert ov["takedown_hashes_total"] == 5
            lb = ov["llm_budget"]
            assert lb["text_calls"] == 12 and lb["vision_calls"] == 2
            assert lb["prompt_tokens"] == 10000 and lb["completion_tokens"] == 2000
            assert lb["prompt_cache_hit_tokens"] == 6000
            assert lb["max_text_calls_per_day"] == int(settings.llm_max_calls_per_day)
            assert lb["max_vision_calls_per_day"] == int(settings.vision_max_calls_per_day)
            assert lb["max_daily_yuan"] == float(settings.llm_max_daily_yuan)
            assert abs(lb["cache_hit_rate"] - 0.6) < 0.001

            r_bad_st = await client.get("/admin/outbox", params={"status": "nope"}, headers=valid_hdr)
            assert r_bad_st.status_code == 400

            r_ob = await client.get("/admin/outbox", params={"status": "dead"}, headers=valid_hdr)
            assert r_ob.status_code == 200, r_ob.text
            ob = r_ob.json()
            assert ob["total"] == 1 and ob["counts_by_status"]["dead"] == 1
            assert ob["items"][0]["id"] == 77 and ob["items"][0]["last_error"] == "S3 timeout"

            r_proc = await client.get("/admin/outbox", params={"status": "processing"}, headers=valid_hdr)
            assert r_proc.status_code == 200

            r_ok = await client.post("/admin/outbox/77/retry", headers=valid_hdr)
            assert r_ok.status_code == 200, r_ok.text
            body_ok = r_ok.json()
            assert body_ok["status"] == "pending" and body_ok["attempts"] == 0 and body_ok["last_error"] is None

            assert (await client.post("/admin/outbox/88/retry", headers=valid_hdr)).status_code == 409
            assert (await client.post("/admin/outbox/89/retry", headers=valid_hdr)).status_code == 409
            assert (await client.post("/admin/outbox/999/retry", headers=valid_hdr)).status_code == 404

            r_all = await client.post(
                "/admin/outbox/retry-all-dead", json={"limit": 50}, headers=valid_hdr
            )
            assert r_all.status_code == 200 and r_all.json() == {
                "retried": 1,
                "skipped_conflict": 1,
                "event_ids": [77],
            }
            assert (
                await client.post(
                    "/admin/outbox/retry-all-dead", json={"limit": 500}, headers=valid_hdr
                )
            ).status_code == 422

            r_mod = await client.get(
                "/moderation/queue",
                params={"status": "pending", "limit": 20, "offset": 15},
                headers=valid_hdr,
            )
            assert r_mod.status_code == 200 and seen_mod_offset == [15]

            vision_snap = {**fake_snap, "vision_calls": int(settings.vision_max_calls_per_day)}
            with mock.patch.object(llm_budget, "snapshot", return_value=vision_snap):
                r_vis = await client.get("/admin/overview", headers=valid_hdr)
                assert r_vis.status_code == 200
                assert r_vis.json()["llm_budget"]["blocked"] is True
                assert "VISION_MAX_CALLS_PER_DAY" in str(r_vis.json()["llm_budget"]["block_reason"])

    try:
        with (
            mock.patch.object(admin_ops_repo, "get_overview_counts", return_value=fake_counts),
            mock.patch.object(admin_ops_repo, "list_outbox_events", side_effect=_mock_list),
            mock.patch.object(admin_ops_repo, "retry_outbox_event", side_effect=_mock_retry),
            mock.patch.object(admin_ops_repo, "retry_all_dead_events", side_effect=_mock_retry_all),
            mock.patch.object(moderation_repo, "list_queue", side_effect=_mock_mod_queue),
            mock.patch.object(llm_budget, "snapshot", return_value=fake_snap),
            mock.patch.object(svc, "notify_outbox", return_value=None),
        ):
            asyncio.run(_run())
    finally:
        app.dependency_overrides.pop(get_db, None)
        settings.admin_api_token = old_admin


def test_live_e2e_admin_overview_and_outbox_retry() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_e2e_admin_overview_and_outbox_retry: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import create_engine, text
    from app.redis_client import get_sync_redis

    sync_url = (
        settings.database_direct_url or settings.database_url
    ).replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    try:
        engine = create_engine(sync_url, future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP live_e2e_admin_overview_and_outbox_retry: БД недоступна ({type(exc).__name__})")
        return

    admin_token = str(settings.admin_api_token or "").strip()
    if not admin_token:
        print("  SKIP live_e2e_admin_overview_and_outbox_retry: ADMIN_API_TOKEN не задан")
        return

    with httpx.Client(base_url=API_BASE, timeout=20.0) as hc:
        if hc.get("/health/ready").status_code != 200:
            print("  SKIP live_e2e_admin_overview_and_outbox_retry: /health/ready != 200")
            return

    r_cli = get_sync_redis(decode_responses=True)
    budget_before = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
    tag = uuid.uuid4().hex[:10]
    admin_hdr = {"X-Admin-Token": admin_token}
    wrong_hdr = {"X-Admin-Token": f"wrong-{tag}"}
    created_event_ids: list[int] = []
    created_mat_id: int | None = None
    created_rpt_id: int | None = None
    rpt_sha = ""

    try:
        with httpx.Client(base_url=API_BASE, timeout=20.0) as hc:
            # 1) Без токена и с неверным токеном -> 403.
            for hdr in ({}, wrong_hdr):
                assert hc.get("/admin/overview", headers=hdr).status_code in (401, 403)
                assert hc.get("/admin/outbox", headers=hdr).status_code in (401, 403)
                assert hc.post("/admin/outbox/999999999/retry", headers=hdr).status_code in (401, 403)
                assert hc.post("/admin/outbox/retry-all-dead", headers=hdr).status_code in (401, 403)

            # 2) Валидный токен: GET /admin/overview -> 200 + llm_budget.
            r_ov = hc.get("/admin/overview", headers=admin_hdr)
            assert r_ov.status_code == 200, r_ov.text
            ov = r_ov.json()
            for field in (
                "pending_moderation", "open_reports", "outbox_pending",
                "outbox_claimed", "outbox_dead", "takedown_hashes_total", "llm_budget",
            ):
                assert field in ov, f"Нет поля {field} в /admin/overview"
            for bfield in (
                "text_calls", "vision_calls", "yuan", "prompt_tokens", "completion_tokens",
                "prompt_cache_hit_tokens", "max_text_calls_per_day",
                "max_vision_calls_per_day", "max_daily_yuan",
            ):
                assert bfield in ov["llm_budget"], f"Нет поля llm_budget.{bfield}"

            # 3) Синтетические записи OutboxEvent: dead, done и пара конфликтующих по dedup_key.
            future_avail = datetime.now(timezone.utc) + timedelta(hours=1)
            conflict_dk = f"b5-conflict-{tag}"
            ins_ob = text(
                "INSERT INTO outbox_events (event_type, payload, dedup_key, status, attempts, available_at, last_error) "
                "VALUES ('delete_minio_object', CAST(:p AS jsonb), :dk, :st, :att, :av, :err) RETURNING id"
            )
            now_utc = datetime.now(timezone.utc)
            with engine.begin() as conn:
                dead_id = int(conn.execute(ins_ob, {"p": f'{{"storage_key": "test-b5-noop/{tag}/1.txt"}}', "dk": f"b5-dead-{tag}", "st": "dead", "att": 8, "av": now_utc, "err": "synthetic dead error"}).scalar_one())
                done_id = int(conn.execute(ins_ob, {"p": f'{{"storage_key": "test-b5-noop/{tag}/2.txt"}}', "dk": f"b5-done-{tag}", "st": "done", "att": 1, "av": now_utc, "err": None}).scalar_one())
                active_id = int(conn.execute(ins_ob, {"p": f'{{"storage_key": "test-b5-noop/{tag}/3.txt"}}', "dk": conflict_dk, "st": "pending", "att": 0, "av": future_avail, "err": None}).scalar_one())
                dead_conflict_id = int(conn.execute(ins_ob, {"p": f'{{"storage_key": "test-b5-noop/{tag}/4.txt"}}', "dk": conflict_dk, "st": "dead", "att": 8, "av": now_utc, "err": "dup err"}).scalar_one())
                created_event_ids.extend([dead_id, done_id, active_id, dead_conflict_id])

            # 4) GET /admin/outbox?status=dead видит dead_id.
            r_dead = hc.get("/admin/outbox", params={"status": "dead", "limit": 50}, headers=admin_hdr)
            assert r_dead.status_code == 200, r_dead.text
            dead_data = r_dead.json()
            assert dead_id in [int(item["id"]) for item in dead_data["items"]]
            assert dead_data["counts_by_status"]["dead"] >= 2

            # 5) POST /admin/outbox/{dead_id}/retry -> pending, attempts=0, last_error=None.
            r_retry = hc.post(f"/admin/outbox/{dead_id}/retry", headers=admin_hdr)
            assert r_retry.status_code == 200, r_retry.text
            retried = r_retry.json()
            assert retried["id"] == dead_id and retried["status"] == "pending"
            assert retried["attempts"] == 0 and retried["last_error"] is None and retried["available_at"]

            # 6) done -> 409, conflict dedup_key -> 409, несуществующий -> 404, retry-all-dead -> 200.
            assert hc.post(f"/admin/outbox/{done_id}/retry", headers=admin_hdr).status_code == 409
            assert hc.post(f"/admin/outbox/{dead_conflict_id}/retry", headers=admin_hdr).status_code == 409
            assert hc.post("/admin/outbox/999999999/retry", headers=admin_hdr).status_code == 404
            r_all = hc.post("/admin/outbox/retry-all-dead", json={"limit": 200}, headers=admin_hdr)
            assert r_all.status_code == 200 and r_all.json()["skipped_conflict"] >= 1

            # 7) Регрессия PATCH /reports/{id}: add_to_takedown_hashes без delete_material (не 500) + 400 на конфликты.
            from app.services import takedown_service as td
            rpt_sha = td.compute_file_sha256(f"b5-report-{tag}".encode("utf-8"))
            with engine.begin() as conn:
                created_mat_id = int(conn.execute(text(
                    "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                    "VALUES (:t, 'b5 report check', '', '', '', 'other', ARRAY['scraper'], 0, 0, 0, 'ready', 'approved', 'scraper', now(), now()) RETURNING id"
                ), {"t": f"B5 RPT {tag}"}).scalar_one())
                conn.execute(text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash, sanitization_status, preview_status, preview_pages) "
                    "VALUES (:m, 'b5.txt', :sk, 16, 'text/plain', :fh, 'clean', 'none', 0)"
                ), {"m": created_mat_id, "sk": f"clean/b5_rpt_{tag}/b5.txt", "fh": rpt_sha})
                created_rpt_id = int(conn.execute(text(
                    "INSERT INTO user_reports (kind, material_id, category, description, reporter_key, status) "
                    "VALUES ('material_report', :m, 'other', 'b5 check', :rk, 'open') RETURNING id"
                ), {"m": created_mat_id, "rk": f"rk:b5-{tag}"}).scalar_one())
            assert hc.patch(f"/reports/{created_rpt_id}", json={"status": "resolved", "delete_material": True, "quarantine_material": True}, headers=admin_hdr).status_code == 400
            assert hc.patch(f"/reports/{created_rpt_id}", json={"status": "resolved", "restore_material": True, "add_to_takedown_hashes": True}, headers=admin_hdr).status_code == 400
            r_rpt_ok = hc.patch(f"/reports/{created_rpt_id}", json={"status": "resolved", "resolution_note": "", "add_to_takedown_hashes": True, "delete_material": False}, headers=admin_hdr)
            assert r_rpt_ok.status_code == 200, r_rpt_ok.text
            assert (r_rpt_ok.json().get("auto_action_log") or {}).get("resolution", {}).get("takedown_hashes_added", 0) >= 1

        budget_after = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
        assert budget_after == budget_before, f"Дельта llm_budget != 0: {budget_before} -> {budget_after}"
    finally:
        with engine.begin() as conn:
            if created_event_ids:
                conn.execute(text("DELETE FROM outbox_events WHERE id = ANY(:ids)"), {"ids": created_event_ids})
            if rpt_sha:
                conn.execute(text("DELETE FROM takedown_hashes WHERE sha256 = :s"), {"s": rpt_sha})
            if created_rpt_id is not None:
                conn.execute(text("DELETE FROM user_reports WHERE id = :r"), {"r": created_rpt_id})
            if created_mat_id is not None:
                conn.execute(text("DELETE FROM materials WHERE id = :m"), {"m": created_mat_id})


def main() -> int:
    tests = [
        ("no_ml_imports_cors_and_status_filter", test_no_ml_imports_cors_and_status_filter),
        ("unit_asgi_auth_overview_and_outbox_contracts", test_unit_asgi_auth_overview_and_outbox_contracts),
        ("live_e2e_admin_overview_and_outbox_retry", test_live_e2e_admin_overview_and_outbox_retry),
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
