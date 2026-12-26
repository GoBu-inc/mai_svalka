"""Тесты Фазы F.1: безопасность, валидация ввода, auth/TMA, SSRF, upload_prefs и API (API-001..012, PEN-001..006, TGB-CODE-013..018).

Автономный сьют (работает через `python -m tests.test_f1_security_and_input` и `pytest`, 0 вызовов DeepSeek).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, HTTPException
from starlette.responses import JSONResponse

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import auth, deps, schemas  # noqa: E402
from app.config import settings  # noqa: E402
from app.middleware_safety import NulAndSurrogateRejectMiddleware  # noqa: E402
from app.repositories import bot_state_repo  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.routers import bot_state as bot_state_router  # noqa: E402
from app.routers import search as search_router  # noqa: E402
from app.services import rate_limit, ssrf_guard, tg_identity, upload_prefs  # noqa: E402
from app.services.like_utils import escape_like  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _sign_tma(bot_token: str, uid: int, auth_date: int) -> str:
    user_json = json.dumps({"id": uid, "first_name": "F1"}, separators=(",", ":"))
    fields = {"auth_date": str(auth_date), "query_id": f"q-{uid}-{auth_date}", "user": user_json}
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": sig})


def test_bot_state_503_and_storage_lru() -> None:
    from redis.exceptions import RedisError
    from app.bot_routers import storage as bot_storage

    class _BoomRedis:
        async def get(self, _k): raise RedisError("down")
        async def setex(self, _k, _t, _v): raise RedisError("down")
        async def delete(self, _k): raise RedisError("down")

    async def _run() -> None:
        with patch.object(bot_state_repo, "get_async_redis", return_value=_BoomRedis()):
            for coro in (
                bot_state_router.get_bot_state("fsm:1:2:3:state"),
                bot_state_router.put_bot_state("fsm:1:2:3:state", bot_state_router.BotStatePutIn(value="a")),
                bot_state_router.delete_bot_state("fsm:1:2:3:state"),
            ):
                try:
                    await coro
                    raise AssertionError("Ожидался HTTP 503")
                except HTTPException as exc:
                    assert exc.status_code == 503

    asyncio.run(_run())
    assert bot_storage._MAX_LOCAL_FALLBACK <= 2000
    assert "trust_env=False" in (BACKEND_DIR / "app" / "bot_routers" / "storage.py").read_text(encoding="utf-8")


def test_middleware_nul_surrogate_and_int32_overflow() -> None:
    mini = FastAPI()
    mini.add_middleware(NulAndSurrogateRejectMiddleware)

    @mini.post("/echo")
    async def _echo(body: schemas.ThreadCreate):
        return JSONResponse({"ok": True, "title": body.title})

    @mini.get("/items/{item_id}")
    async def _item(item_id: schemas.PositiveInt32):
        return {"id": item_id}

    async def _run() -> None:
        transport = httpx.ASGITransport(app=mini)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as cl:
            r_nul_q = await cl.get("/items/1", params={"q": "a\x00b"})
            assert r_nul_q.status_code == 400
            r_nul_p = await cl.get("/items/1%00")
            assert r_nul_p.status_code == 400
            r_surr = await cl.post(
                "/echo",
                content=b'{"title":"bad\\ud800title","category":"free","first_post":"ok"}',
                headers={"Content-Type": "application/json"},
            )
            assert r_surr.status_code == 400
            r_nul_json = await cl.post("/echo", json={"title": "x\x00y", "category": "free", "first_post": "ok"})
            assert r_nul_json.status_code == 400
            r_over = await cl.get("/items/2147483648")
            assert r_over.status_code == 422
            r_huge = await cl.get(f"/items/{10**20}")
            assert r_huge.status_code == 422
            r_ok = await cl.get("/items/42")
            assert r_ok.status_code == 200

    asyncio.run(_run())


def test_xff_spoofing_hmac_admin_and_tg_uid() -> None:
    orig_tp = settings.trusted_proxies
    try:
        settings.trusted_proxies = "127.0.0.1"
        req_bad = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"x-forwarded-for": "evil;;host, not-an-ip"},
            cookies={},
        )
        assert rate_limit.client_ip(req_bad) == "127.0.0.1"
        req_ok = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"x-forwarded-for": "203.0.113.5, 198.51.100.9"},
            cookies={},
        )
        assert rate_limit.client_ip(req_ok) == "198.51.100.9"
    finally:
        settings.trusted_proxies = orig_tp

    orig_env, orig_sec, orig_adm = settings.app_env, settings.anon_token_hmac_secret, settings.admin_api_token
    try:
        settings.app_env, settings.anon_token_hmac_secret = "prod", ""
        raised = False
        try:
            tg_identity.resolve_hmac_secret()
        except RuntimeError:
            raised = True
        assert raised, "resolve_hmac_secret() должен падать в prod без секрета"

        settings.admin_api_token = "  adm-secret-123  "
        assert deps.is_admin_token("adm-secret-123")
        assert not deps.is_admin_token("   ")
        asyncio.run(deps.require_admin(x_admin_token="adm-secret-123"))
    finally:
        settings.app_env, settings.anon_token_hmac_secret, settings.admin_api_token = orig_env, orig_sec, orig_adm

    async def _bad_uid(raw: str | None) -> int:
        try:
            await deps.require_tg_user_id(x_tg_user_id=raw)
            return 200
        except HTTPException as exc:
            return exc.status_code

    for bad in (None, "", "0", "-1", "abc", "١٢٣", "9223372036854775808", "0123"):
        assert asyncio.run(_bad_uid(bad)) == 422, bad
    assert asyncio.run(_bad_uid("123456789")) == 200


def test_tma_samesite_replay_and_search_quota_order() -> None:
    from app.services.tma_auth import derive_webapp_secret_hex

    bot_token = "123456:f1-bot-token-for-tma-test"
    orig = (settings.cookie_secure, settings.public_web_url, settings.trusted_proxies, settings.tg_webapp_data_secret, settings.anon_token_hmac_secret)
    try:
        settings.anon_token_hmac_secret = "f1-sec-hmac-0123456789abcdef012345"
        settings.tg_webapp_data_secret = derive_webapp_secret_hex(bot_token)
        settings.cookie_secure = True
        settings.public_web_url = "https://example.org"

        from app.db import get_db
        from app.repositories import auth_repo

        mini = FastAPI()
        mini.include_router(auth_router.tma_router)
        mini.include_router(search_router.router)

        async def _fake_db():
            yield object()

        mini.dependency_overrides[get_db] = _fake_db
        init_data = _sign_tma(bot_token, 555777999, int(time.time()))

        async def _run() -> None:
            with (
                patch.object(auth_repo, "upsert_anon_user_if_missing", AsyncMock(return_value=None)),
                patch.object(auth_repo, "get_anon_user", AsyncMock(return_value=SimpleNamespace(is_banned=False))),
                patch.object(auth_router, "_migrate_legacy_tg_identity", AsyncMock(return_value=None)),
                patch.object(auth_router, "consume_tma_init_data_replay", AsyncMock(side_effect=[True, False])),
                patch.object(auth_router.auth_tma_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
            ):
                transport = httpx.ASGITransport(app=mini)
                async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as cl:
                    r1 = await cl.post("/auth/telegram-webapp", json={"init_data": init_data})
                    assert r1.status_code == 200
                    sc = " ".join(h.lower() for h in r1.headers.get_list("set-cookie"))
                    assert "samesite=none" in sc and "secure" in sc, sc
                    r2 = await cl.post("/auth/telegram-webapp", json={"init_data": init_data})
                    assert r2.status_code == 401

                    # Невалидный material_type отсекается ДО ai_rate_limiter.check().
                    with patch.object(search_router.ai_rate_limiter, "check", AsyncMock()) as rl_mock:
                        r_bad_mt = await cl.get("/search/ai", params={"q": "интеграл", "material_type": "bogus_type"})
                        assert r_bad_mt.status_code == 400
                        assert rl_mock.await_count == 0

        asyncio.run(_run())
    finally:
        (settings.cookie_secure, settings.public_web_url, settings.trusted_proxies, settings.tg_webapp_data_secret, settings.anon_token_hmac_secret) = orig


def test_ssrf_core_and_guard_vectors() -> None:
    for bad in (
        "http://127.0.0.1:8000/",
        "http://localhost/admin",
        "http://user:pass@example.com/",
        "http://2130706433/",
        "http://100.64.0.1/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fc00::1]/",
        "http://db:5432/",
        "ftp://example.com/file",
    ):
        failed = False
        try:
            ssrf_guard.assert_public_url_sync(bad, resolve_fn=lambda _h, _p=None: ("93.184.216.34",))
        except ssrf_guard.SsrfError:
            failed = True
        assert failed, f"SSRF должен блокировать {bad}"

    # Редирект на 127.0.0.1 должен блокироваться safe_fetch_with_redirects.
    async def _check_redirect() -> None:
        class _FakeClient:
            async def request(self, _m, _u, **_k):
                return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})

        blocked = False
        try:
            await ssrf_guard.safe_fetch_with_redirects(
                _FakeClient(), "https://example.com/start", method="GET",
                resolve_fn=lambda host, _p=None: ("127.0.0.1",) if host == "127.0.0.1" else ("93.184.216.34",),
            )
        except ssrf_guard.SsrfError:
            blocked = True
        assert blocked, "safe_fetch_with_redirects должен блокировать редирект на 127.0.0.1"

    asyncio.run(_check_redirect())
    assert escape_like(r"100%_test\a") == r"100\%\_test\\a"


def test_upload_prefs_partial_merge_and_live_endpoints() -> None:
    # Проверка схемы MaterialListOut.description и урезанного описания.
    assert "description" in schemas.MaterialListOut.model_fields
    assert search_router._preview_description("  Привет,   мир!  ", limit=50) == "Привет, мир!"

    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_upload_prefs_and_endpoints: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import text
    from app.db import SessionLocal

    uid = 999_888_777_444
    orig_hmac = settings.anon_token_hmac_secret
    settings.anon_token_hmac_secret = settings.anon_token_hmac_secret or "f1-live-hmac-0123456789abcdef"
    canon_k = upload_prefs.canonical_tg_owner_key(uid)
    legacy_k = tg_identity.legacy_tg_owner_key(uid)
    hmac_k = tg_identity.tg_owner_key(uid)
    try:
        async def _db_prefs() -> None:
            async with SessionLocal() as db:
                subj_id = (await db.execute(text("SELECT id FROM subjects ORDER BY id LIMIT 1"))).scalar_one_or_none()
                grp_id = (await db.execute(text("SELECT id FROM study_groups ORDER BY id LIMIT 1"))).scalar_one_or_none()
                inst_id = (await db.execute(text("SELECT id FROM institutes ORDER BY id LIMIT 1"))).scalar_one_or_none()
                try:
                    await db.execute(
                        text(
                            "INSERT INTO upload_prefs (owner_key, institute_id, subject_id, skip_prompts) "
                            "VALUES (:k, :i, :s, true) "
                            "ON CONFLICT (owner_key) DO UPDATE SET institute_id=:i, subject_id=:s, skip_prompts=true"
                        ),
                        {"k": hmac_k, "i": inst_id, "s": subj_id},
                    )
                    await db.commit()
                    merged = await upload_prefs.save_prefs_tg(db, uid, group_id=grp_id, fields_set={"group_id"})
                    assert merged is not None and merged["owner_key"] == canon_k
                    assert merged["institute_id"] == inst_id and merged["subject_id"] == subj_id and merged["group_id"] == grp_id
                finally:
                    await db.rollback()
                    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key = ANY(:ks)"), {"ks": [canon_k, legacy_k, hmac_k]})
                    await db.commit()

        asyncio.run(_db_prefs())
    finally:
        settings.anon_token_hmac_secret = orig_hmac

    try:
        r_grp = httpx.get(f"{API_BASE}/structure/groups", params={"offset": 1, "limit": 5}, timeout=10.0)
        if r_grp.status_code == 200:
            body = r_grp.json()
            assert body.get("offset") == 1 and body.get("limit") == 5 and "has_more" in body
        r_over = httpx.get(f"{API_BASE}/materials/2147483648", timeout=10.0)
        assert r_over.status_code == 422
    except httpx.ConnectError:
        print("  SKIP live_http_checks: backend недоступен")


def test_reports_and_structure_offset_regressions() -> None:
    from app.services import reports_service, text_safety

    # Регрессия: multipart POST /reports с \ud800 в client_meta/description не должен падать DataError 500.
    meta = reports_service.sanitize_client_meta('{"user_agent": "Mozilla \\ud800"}')
    assert not text_safety.has_unsafe_chars(str(meta.get("user_agent") or ""))
    desc = reports_service.sanitize_description("Баг \ud800 описание")
    assert not text_safety.has_unsafe_chars(desc)

    if os.getenv("SKIP_LIVE_DB") == "1":
        return

    # Регрессия Поправка 5.4: при offset >= total > 0 поле total не должно обнуляться.
    try:
        r1 = httpx.get(f"{API_BASE}/structure/groups", params={"limit": 1}, timeout=10.0)
        if r1.status_code == 200 and r1.json().get("total", 0) > 0:
            expected_total = r1.json()["total"]
            r_far = httpx.get(
                f"{API_BASE}/structure/groups",
                params={"offset": 999999, "limit": 1},
                timeout=10.0,
            )
            assert r_far.status_code == 200
            far_body = r_far.json()
            assert far_body["items"] == []
            assert far_body["total"] == expected_total, (
                f"Ожидался total={expected_total} при пустой странице offset=999999, получено {far_body['total']}"
            )
    except httpx.ConnectError:
        print("  SKIP live_structure_offset_check: backend недоступен")


CHECKS = [
    ("bot_state_503_and_storage_lru", test_bot_state_503_and_storage_lru),
    ("middleware_nul_surrogate_and_int32_overflow", test_middleware_nul_surrogate_and_int32_overflow),
    ("xff_spoofing_hmac_admin_and_tg_uid", test_xff_spoofing_hmac_admin_and_tg_uid),
    ("tma_samesite_replay_and_search_quota_order", test_tma_samesite_replay_and_search_quota_order),
    ("ssrf_core_and_guard_vectors", test_ssrf_core_and_guard_vectors),
    ("upload_prefs_partial_merge_and_live_endpoints", test_upload_prefs_partial_merge_and_live_endpoints),
    ("reports_and_structure_offset_regressions", test_reports_and_structure_offset_regressions),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
