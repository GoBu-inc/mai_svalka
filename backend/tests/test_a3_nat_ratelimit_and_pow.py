"""Автотесты Трека A.3: NAT-устойчивый двухуровневый rate-limit и self-hosted SHA-256 PoW.

Совместим с режимом без БД (`SKIP_LIVE_DB=1`, лёгкий CI без torch/aiogram) и
живым стендом (`http://127.0.0.1:8000` + Redis + PostgreSQL). 0 вызовов DeepSeek.

Запуск:
  docker compose exec -T backend python -m tests.test_a3_nat_ratelimit_and_pow
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_a3_nat_ratelimit_and_pow
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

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
from fastapi import FastAPI  # noqa: E402

from app.config import settings  # noqa: E402
from app.redis_client import close_async_redis, get_sync_redis  # noqa: E402
from app.services import pow_service, reports_service, tg_identity  # noqa: E402
from app.services.rate_limit import MinuteRateLimiter, RateLimiter  # noqa: E402
from app.services.ugc_limits import SlidingWindowLimiter  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


class _BrokenRedis:
    """Заглушка упавшего Redis для проверки in-memory LRU fallback."""

    def eval(self, *args, **kwargs):
        raise RuntimeError("redis down")

    def set(self, *args, **kwargs):
        raise RuntimeError("redis down")


def _redis_available() -> bool:
    if os.getenv("SKIP_LIVE_DB") == "1":
        return False
    url = str(settings.redis_url or "").strip()
    if not url.startswith(("redis://", "rediss://")):
        return False
    try:
        return bool(get_sync_redis(url, decode_responses=True).ping())
    except Exception:  # noqa: BLE001
        return False


def _delete_redis_patterns(patterns: list[str]) -> None:
    try:
        client = get_sync_redis(settings.redis_url, decode_responses=True)
        for pattern in patterns:
            keys = list(client.scan_iter(match=pattern, count=200)) if "*" in pattern else [pattern]
            if keys:
                client.delete(*keys)
    except Exception:  # noqa: BLE001
        pass


def _make_req(
    *,
    ip: str = "198.51.100.10",
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
) -> SimpleNamespace:
    hdrs = {"x-forwarded-for": ip, **(headers or {})}
    return SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.5"), headers=hdrs, cookies=dict(cookies or {})
    )


def _sign_init_data(bot_token: str, user_id: int, auth_date: int) -> str:
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    pairs = {
        "auth_date": str(auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "A3Test"}, separators=(",", ":")),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    pairs["hash"] = hmac.new(secret_key, check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(pairs)


# --- 1. Stateless `tg_verified` cookie и resolve_rate_limit_identity ---------


def test_stateless_tg_verified_cookie_and_identity() -> None:
    saved = (
        settings.anon_token_hmac_secret,
        settings.bot_ingest_token,
        settings.scraper_ingest_token,
        settings.allow_bot_token_fallback,
        settings.app_env,
    )
    try:
        settings.anon_token_hmac_secret = "a3-unit-hmac-secret-0123456789abcdef"
        settings.bot_ingest_token = "a3-unit-bot-token-111111111111"
        settings.scraper_ingest_token = "a3-unit-scraper-token-222222222222"
        settings.allow_bot_token_fallback = False
        settings.app_env = "prod"

        now, uid = 1_800_000_000, 777_123_456
        cookie = tg_identity.sign_tg_verified_cookie(uid, ttl_seconds=3600, now=now)
        assert cookie is not None
        parts = cookie.split(".")
        assert len(parts) == 4 and parts[0] == "v1" and parts[1] == str(uid)
        assert int(parts[2]) == now + 3600 and len(parts[3]) == 64

        assert tg_identity.verify_tg_verified_cookie(cookie, now=now + 100) == uid
        ident_cookie = tg_identity.resolve_rate_limit_identity(
            _make_req(ip="198.51.100.20", cookies={tg_identity.TG_VERIFIED_COOKIE: cookie}),
            now=now + 100,
        )
        assert ident_cookie.tier == "verified_tg" and ident_cookie.is_verified_tg is True
        assert ident_cookie.subject_key == f"tg:{uid}" and ident_cookie.tg_user_id == uid
        assert ident_cookie.ip == "198.51.100.20"

        tampered_sig = cookie[:-4] + ("0000" if not cookie.endswith("0000") else "1111")
        for label, bad_cookie, ts in (
            ("expired_exact", cookie, now + 3600),
            ("expired_past", cookie, now + 3601),
            ("tampered_sig", tampered_sig, now + 10),
            ("tampered_uid", f"v1.{uid + 1}.{parts[2]}.{parts[3]}", now + 10),
            ("tampered_exp", f"v1.{uid}.{int(parts[2]) + 9999}.{parts[3]}", now + 10),
            ("bad_version", f"v2.{uid}.{parts[2]}.{parts[3]}", now + 10),
            ("ws_in_uid", f"v1. {uid} .{parts[2]}.{parts[3]}", now + 10),
            ("garbage", "not-a-valid-cookie", now + 10),
            ("empty", "", now + 10),
        ):
            assert tg_identity.verify_tg_verified_cookie(bad_cookie, now=ts) is None, label
            bad_ident = tg_identity.resolve_rate_limit_identity(
                _make_req(cookies={tg_identity.TG_VERIFIED_COOKIE: bad_cookie}), now=ts
            )
            assert bad_ident.tier == "anon_web" and bad_ident.is_verified_tg is False, label

        assert tg_identity.sign_tg_verified_cookie(uid, secret="") is None
        assert tg_identity.sign_tg_verified_cookie(uid, secret="change-me") is None
        assert tg_identity.verify_tg_verified_cookie(cookie, now=now + 10, secret="") is None
        settings.anon_token_hmac_secret = ""
        assert tg_identity.sign_tg_verified_cookie(uid, now=now) is None
        assert tg_identity.verify_tg_verified_cookie(cookie, now=now + 10) is None
        settings.anon_token_hmac_secret = "a3-unit-hmac-secret-0123456789abcdef"

        ident_bot = tg_identity.resolve_rate_limit_identity(
            _make_req(
                ip="198.18.1.42",
                headers={"X-Bot-Token": "a3-unit-bot-token-111111111111", "X-TG-User-Id": "555001"},
            ),
            now=now,
        )
        assert ident_bot.tier == "verified_tg" and ident_bot.subject_key == "tg:555001"
        assert ident_bot.tg_user_id == 555001 and ident_bot.is_verified_tg is True

        for label, bad_hdrs in (
            ("no_bot_token", {"X-TG-User-Id": "555001"}),
            ("wrong_bot_token", {"X-Bot-Token": "wrong", "X-TG-User-Id": "555001"}),
            ("scraper_as_bot", {"X-Bot-Token": "a3-unit-scraper-token-222222222222", "X-TG-User-Id": "555001"}),
            ("non_numeric_uid", {"X-Bot-Token": "a3-unit-bot-token-111111111111", "X-TG-User-Id": "abc"}),
            ("zero_uid", {"X-Bot-Token": "a3-unit-bot-token-111111111111", "X-TG-User-Id": "0"}),
            ("negative_uid", {"X-Bot-Token": "a3-unit-bot-token-111111111111", "X-TG-User-Id": "-42"}),
            ("unicode_digits", {"X-Bot-Token": "a3-unit-bot-token-111111111111", "X-TG-User-Id": "١٢٣"}),
        ):
            ident_bad = tg_identity.resolve_rate_limit_identity(_make_req(headers=bad_hdrs), now=now)
            assert ident_bad.tier == "anon_web" and not ident_bad.is_verified_tg, label

        # verified_tg в reporter_key_for не обходится ротацией anon_token и не коллидирует с anon_web.
        rk_tg_a = reports_service.reporter_key_for(
            _make_req(ip="198.51.100.20", cookies={tg_identity.TG_VERIFIED_COOKIE: cookie, "anon_token": "fake-1"}),
            "198.51.100.20",
        )
        rk_tg_b = reports_service.reporter_key_for(
            _make_req(ip="198.51.100.20", cookies={tg_identity.TG_VERIFIED_COOKIE: cookie, "anon_token": "fake-2"}),
            "198.51.100.20",
        )
        rk_anon_spoof = reports_service.reporter_key_for(
            _make_req(ip="203.0.113.5", cookies={"anon_token": f"tg:{uid}"}),
            "203.0.113.5",
        )
        assert rk_tg_a == rk_tg_b and rk_tg_a != rk_anon_spoof, (rk_tg_a, rk_tg_b, rk_anon_spoof)
    finally:
        (
            settings.anon_token_hmac_secret,
            settings.bot_ingest_token,
            settings.scraper_ingest_token,
            settings.allow_bot_token_fallback,
            settings.app_env,
        ) = saved


# --- 2 & 3. NAT-сценарий (10 разных verified_tg с одного IP) и изоляция ------


async def _run_nat_and_isolation_suite(*, use_redis: bool) -> None:
    ns = f"a3nat_{uuid.uuid4().hex[:8]}"
    client_arg = None if use_redis else _BrokenRedis()
    dorm_ip, flood_ip = "198.51.100.77", "198.51.100.88"

    rl = RateLimiter(per_token=10, per_ip=5, per_day=500, client=client_arg, namespace=f"{ns}_ai", nat_ip_multiplier=8)
    mrl = MinuteRateLimiter(per_ip_per_minute=5, per_user_per_minute=10, client=client_arg, namespace=f"{ns}_search", nat_ip_multiplier=8)
    swl = SlidingWindowLimiter(per_window=5, window_seconds=600, per_day=20, client=client_arg, namespace=f"{ns}_ugc", nat_ip_multiplier=8)

    try:
        # 10 разных verified_tg пользователей с одного IP: сумма 10 > anon per_ip (5), все проходят.
        for uid in range(1, 11):
            assert (await rl.check(token=f"tg:{uid}", ip=dorm_ip, verified_tg=True)).allowed
            assert (await mrl.check(ip=dorm_ip, subject_key=f"tg:{uid}", verified_tg=True)).allowed
            assert (await swl.check([f"tg:{uid}"], ip=dorm_ip, verified_tg=True)).allowed

        # 11-й запрос от того же user_id честно получает 429 (и 6-й в окне SlidingWindow).
        for _ in range(2, 11):
            assert (await rl.check(token="tg:1", ip=dorm_ip, verified_tg=True)).allowed
            assert (await mrl.check(ip=dorm_ip, subject_key="tg:1", verified_tg=True)).allowed
        d_rl_11 = await rl.check(token="tg:1", ip=dorm_ip, verified_tg=True)
        assert not d_rl_11.allowed and d_rl_11.reason == "token_hour" and d_rl_11.retry_after > 0
        d_mrl_11 = await mrl.check(ip=dorm_ip, subject_key="tg:1", verified_tg=True)
        assert not d_mrl_11.allowed and d_mrl_11.reason == "user_minute" and d_mrl_11.retry_after > 0

        for _ in range(2, 6):
            assert (await swl.check(["tg:1"], ip=dorm_ip, verified_tg=True)).allowed
        d_swl_6 = await swl.check(["tg:1"], ip=dorm_ip, verified_tg=True)
        assert not d_swl_6.allowed and d_swl_6.reason == "window" and d_swl_6.retry_after > 0

        # Изоляция NAT-потолка: anon_web флуд с flood_ip до 429 НЕ блокирует verified_tg!
        for i in range(5):
            assert (await rl.check(token=f"anon-{i}", ip=flood_ip, verified_tg=False)).allowed
            assert (await mrl.check(ip=flood_ip, verified_tg=False)).allowed
            assert (await swl.check([f"user:anon-{i}"], ip=flood_ip, verified_tg=False)).allowed
        assert not (await rl.check(token="anon-6", ip=flood_ip, verified_tg=False)).allowed
        assert not (await mrl.check(ip=flood_ip, verified_tg=False)).allowed
        assert not (await swl.check(["user:anon-6"], ip=flood_ip, verified_tg=False)).allowed

        # Cross-tier DoS защита: anon_web с поддельной cookie `tg:999` НЕ сжигает квоту verified_tg `tg:999`!
        for _ in range(10):
            await rl.check(token="tg:999", ip="203.0.113.99", verified_tg=False)
        assert (await rl.check(token="tg:999", ip=flood_ip, verified_tg=True)).allowed
        assert (await mrl.check(ip=flood_ip, subject_key="tg:999", verified_tg=True)).allowed
        assert (await swl.check(["tg:999"], ip=flood_ip, verified_tg=True)).allowed
    finally:
        if use_redis:
            await close_async_redis(current_loop_only=True)
            _delete_redis_patterns([f"rl:{ns}_ai:*", f"rl:{ns}_search:*", f"rl:ugc:{ns}_ugc:*"])


def test_nat_scenario_and_isolation() -> None:
    asyncio.run(_run_nat_and_isolation_suite(use_redis=False))
    if _redis_available():
        asyncio.run(_run_nat_and_isolation_suite(use_redis=True))
    else:
        print("SKIP live_redis_nat_scenario: Redis недоступен или SKIP_LIVE_DB=1")


# --- 4. PoW: генерация, решение, replay, TTL, подпись, bypass и 428 ---------


def test_pow_service_and_write_guards() -> None:
    saved = (
        settings.anon_token_hmac_secret,
        settings.bot_ingest_token,
        settings.pow_write_enabled,
        settings.pow_difficulty_bits,
        settings.pow_challenge_ttl_seconds,
        settings.app_env,
    )
    used_signatures: list[str] = []
    try:
        settings.anon_token_hmac_secret = "a3-pow-secret-0123456789abcdef0123"
        settings.bot_ingest_token = "a3-pow-bot-token-999999999999"
        settings.pow_write_enabled = True
        settings.pow_difficulty_bits = 12
        settings.pow_challenge_ttl_seconds = 300
        settings.app_env = "prod"

        now = 1_800_000_000
        assert pow_service.has_leading_zero_bits(bytes([0, 0, 0x3F]) + b"\xff" * 29, 18) is True
        assert pow_service.has_leading_zero_bits(bytes([0, 0, 0x40]) + b"\x00" * 29, 18) is False

        anon_req = _make_req(ip="198.51.100.30")
        ch = pow_service.issue_pow_challenge(anon_req, now=now)
        assert ch["enabled"] is True and ch["required"] is True and ch["algorithm"] == "SHA-256"
        assert ch["difficulty_bits"] == 12 and ch["expires_at"] == now + 300 and len(ch["signature"]) == 64

        tg_cookie = tg_identity.sign_tg_verified_cookie(424242, ttl_seconds=3600, now=now)
        assert tg_cookie is not None
        tg_req = _make_req(ip="198.51.100.30", cookies={tg_identity.TG_VERIFIED_COOKIE: tg_cookie})
        ch_tg = pow_service.issue_pow_challenge(tg_req, now=now)
        assert ch_tg["enabled"] is True and ch_tg["required"] is False and ch_tg["signature"] == ""

        nonce = pow_service.solve_pow_sync(ch["salt"], ch["difficulty_bits"])
        digest = hashlib.sha256(f"{ch['salt']}:{nonce}".encode("utf-8")).digest()
        assert pow_service.has_leading_zero_bits(digest, ch["difficulty_bits"])

        sol_header = pow_service.encode_pow_solution(
            salt=ch["salt"],
            nonce=nonce,
            expires_at=ch["expires_at"],
            difficulty_bits=ch["difficulty_bits"],
            signature=ch["signature"],
        )
        used_signatures.append(ch["signature"])

        # Строгий base64: urlsafe с 4×('-'/'_') принимается, мусорные символы и смешанный алфавит отвергаются.
        u_raw = json.dumps(
            {"salt": "~~~~????>>>>0", "nonce": 7, "expires_at": now + 300, "difficulty_bits": 12, "signature": "a" * 64},
            separators=(",", ":"),
        ).encode("utf-8")
        u_b64 = base64.urlsafe_b64encode(u_raw).decode("ascii")
        assert (u_b64.count("-") + u_b64.count("_")) >= 4 and pow_service.decode_pow_header(u_b64) is not None
        assert pow_service.decode_pow_header("!!!" + sol_header[:8] + "$$$" + sol_header[8:] + "###") is None
        assert pow_service.decode_pow_header(u_b64.replace("-", "+", 1)) is None

        async def _check_replay(use_redis: bool) -> None:
            store = pow_service.PowReplayStore(client=None if use_redis else _BrokenRedis())
            ok_req = _make_req(headers={pow_service.POW_HEADER: sol_header})
            try:
                # Конкурентный replay-штурм: строго 1 проходит, остальные получают 428.
                async def _try_once() -> str:
                    try:
                        await pow_service.verify_pow_header(ok_req, now=now + 5, replay_store=store)
                        return "ok"
                    except pow_service.PowRequiredError as exc:
                        assert exc.status_code == 428 and exc.code == "pow_required"
                        return "428"

                race = await asyncio.gather(*[_try_once() for _ in range(15)])
                assert race.count("ok") == 1 and race.count("428") == 14, race

                bad_nonce = (
                    nonce + 1
                    if not pow_service.has_leading_zero_bits(
                        hashlib.sha256(f"{ch['salt']}:{nonce + 1}".encode()).digest(),
                        ch["difficulty_bits"],
                    )
                    else nonce + 2
                )
                for bad_label, bad_hdr in (
                    ("missing", None),
                    ("garbage_b64", "!!!not-base64!!!"),
                    (
                        "bad_signature",
                        pow_service.encode_pow_solution(
                            salt=ch["salt"], nonce=nonce, expires_at=ch["expires_at"],
                            difficulty_bits=ch["difficulty_bits"], signature="0" * 64,
                        ),
                    ),
                    (
                        "bad_nonce",
                        pow_service.encode_pow_solution(
                            salt=ch["salt"], nonce=bad_nonce, expires_at=ch["expires_at"],
                            difficulty_bits=ch["difficulty_bits"], signature=ch["signature"],
                        ),
                    ),
                ):
                    bad_req = _make_req(headers={pow_service.POW_HEADER: bad_hdr} if bad_hdr else {})
                    try:
                        await pow_service.verify_pow_header(bad_req, now=now + 5, replay_store=store)
                        raise AssertionError(f"Expected 428 for {bad_label}")
                    except pow_service.PowRequiredError as exc:
                        assert exc.status_code == 428 and exc.code == "pow_required", bad_label

                ch_exp = pow_service.issue_pow_challenge(anon_req, now=now)
                hdr_exp = pow_service.encode_pow_solution(
                    salt=ch_exp["salt"],
                    nonce=pow_service.solve_pow_sync(ch_exp["salt"], ch_exp["difficulty_bits"]),
                    expires_at=ch_exp["expires_at"],
                    difficulty_bits=ch_exp["difficulty_bits"],
                    signature=ch_exp["signature"],
                )
                try:
                    await pow_service.verify_pow_header(
                        _make_req(headers={pow_service.POW_HEADER: hdr_exp}),
                        now=ch_exp["expires_at"] + 1,
                        replay_store=store,
                    )
                    raise AssertionError("Expired PoW must fail with 428")
                except pow_service.PowRequiredError as exc:
                    assert exc.status_code == 428 and exc.code == "pow_required"

                assert await pow_service.verify_pow_header(tg_req, now=now + 5, replay_store=store) is True
                bot_req = _make_req(
                    headers={"X-Bot-Token": "a3-pow-bot-token-999999999999", "X-TG-User-Id": "424242"}
                )
                assert await pow_service.verify_pow_header(bot_req, now=now + 5, replay_store=store) is True
            finally:
                if use_redis:
                    await close_async_redis(current_loop_only=True)

        asyncio.run(_check_replay(use_redis=False))
        if _redis_available():
            asyncio.run(_check_replay(use_redis=True))

        from app.db import get_db
        from app.main import app

        async def _check_asgi_routes() -> None:
            class _NoDb:
                async def execute(self, *a, **k):
                    raise AssertionError("DB must not be touched when PoW returns 428")

                async def get(self, *a, **k):
                    raise AssertionError("DB.get must not be touched when PoW returns 428")

            orig_override = app.dependency_overrides.get(get_db)

            async def _override_db():
                yield _NoDb()

            app.dependency_overrides[get_db] = _override_db
            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as cl:
                    write_calls = [
                        ("POST", "/threads", {"json": {"title": "Тест", "category": "free", "first_post": "Текст"}}),
                        ("POST", "/threads/1/posts", {"json": {"content": "Ответ"}}),
                        ("POST", "/teachers/1/reviews", {"json": {"rating": 5, "text": "Отличный преподаватель"}}),
                        ("POST", "/ugc/materials", {"data": {"title": "Тест"}}),
                        ("POST", "/reports", {"json": {"kind": "bug_report", "category": "ui_bug", "description": "Баг"}}),
                    ]
                    for method, path, kwargs in write_calls:
                        resp = await cl.request(method, path, **kwargs)
                        assert resp.status_code == 428, (path, resp.status_code, resp.text)
                        body = resp.json()
                        assert body.get("code") == "pow_required", (path, body)
                        assert isinstance(body.get("detail"), str) and body["detail"].strip(), (path, body)
                        assert resp.headers.get("x-pow-required") == "1", path

                    valid_cookie = tg_identity.sign_tg_verified_cookie(919191, ttl_seconds=3600)
                    assert valid_cookie is not None
                    r_tg = await cl.post(
                        "/reports",
                        json={"kind": "invalid_kind", "category": "ui_bug", "description": "Баг"},
                        cookies={tg_identity.TG_VERIFIED_COOKIE: valid_cookie},
                    )
                    assert r_tg.status_code == 422, f"verified_tg must bypass 428, got {r_tg.status_code}"

                    r_int = await cl.post("/internal/ugc/materials", data={"title": "Bot"})
                    assert r_int.status_code == 403, f"/internal/ugc/materials must bypass PoW, got {r_int.status_code}"
            finally:
                if orig_override is None:
                    app.dependency_overrides.pop(get_db, None)
                else:
                    app.dependency_overrides[get_db] = orig_override

        asyncio.run(_check_asgi_routes())
    finally:
        settings.anon_token_hmac_secret, settings.bot_ingest_token, settings.pow_write_enabled, settings.pow_difficulty_bits, settings.pow_challenge_ttl_seconds, settings.app_env = saved
        if used_signatures:
            _delete_redis_patterns([f"pow:used:{sig[:32]}" for sig in used_signatures])


# --- 5. 0 SQL на cache-hit /search/ai и Live HTTP проверки -------------------


def test_zero_sql_cache_hit_with_verified_tg() -> None:
    """Подтверждает 0 SQL на cache-hit `/search/ai` для `verified_tg` (cookie и X-Bot-Token)."""
    from app.db import get_db
    from app.routers import search as search_router
    from app.services import ai_cache, ai_search_service
    from app.services.chunk_filters import build_search_filters

    class _MemRedis:
        def __init__(self) -> None:
            self.store: dict[str, str] = {}

        async def get(self, key: str):
            return self.store.get(key)

        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
            if nx and key in self.store:
                return False
            self.store[key] = str(value)
            return True

        async def mget(self, *keys: str):
            return [self.store.get(k) for k in keys]

    saved = (settings.anon_token_hmac_secret, settings.bot_ingest_token, ai_search_service.redis_client, ai_cache.redis_client, search_router.ai_rate_limiter)
    try:
        settings.anon_token_hmac_secret = "a3-zero-sql-secret-0123456789"
        settings.bot_ingest_token = "a3-zero-sql-bot-token-0123456789"
        fake_redis = _MemRedis()
        ai_search_service.redis_client = fake_redis
        ai_cache.redis_client = fake_redis
        search_router.ai_rate_limiter = RateLimiter(
            per_token=10, per_ip=60, per_day=300, client=_BrokenRedis(), namespace="a3_0sql"
        )

        q = "Что такое ряд Фурье?"
        fake_redis.store[ai_cache.EPOCH_KEY] = "7"
        fake_redis.store[ai_cache.DB_VERSIONS_CACHE_KEY] = json.dumps({"lib": "100:1", "dossier": "50:1"})
        cache_key = ai_cache.build_ai_cache_key(
            q, build_search_filters().key(), epoch="7", library_ver="100:1", dossier_ver="50:1", profile_suffix=":p0"
        )
        fake_redis.store[cache_key] = json.dumps({
            "answer": "Кэшированный ответ A.3 (0 LLM, 0 SQL).",
            "llm_provider": None, "sources": [], "source_items": [],
            "teachers": [], "knowledge_articles": [], "applied_context": {},
            "requested_context": {}, "context_fallback": "none",
            "citations_valid": [], "citations_stripped": [], "debug_context": [],
        })

        sql_calls: list[str] = []

        class _ForbidDb:
            async def execute(self, stmt, *_a, **_k):
                sql_calls.append(str(stmt))
                raise AssertionError(f"0 SQL violated on /search/ai cache-hit: {stmt}")

        async def _override_db():
            yield _ForbidDb()

        mini = FastAPI()
        mini.include_router(search_router.router)
        mini.dependency_overrides[get_db] = _override_db
        tg_cookie = tg_identity.sign_tg_verified_cookie(112233, ttl_seconds=3600)
        assert tg_cookie is not None

        async def _run() -> None:
            transport = httpx.ASGITransport(app=mini)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as cl:
                r1 = await cl.get("/search/ai", params={"q": q}, cookies={tg_identity.TG_VERIFIED_COOKIE: tg_cookie}, headers={"X-Forwarded-For": "198.51.100.99"})
                assert r1.status_code == 200 and "Кэшированный ответ A.3" in r1.json()["answer"]
                r2 = await cl.get("/search/ai", params={"q": q}, headers={"X-Forwarded-For": "198.18.2.3", "X-Bot-Token": "a3-zero-sql-bot-token-0123456789", "X-TG-User-Id": "112233"})
                assert r2.status_code == 200 and "Кэшированный ответ A.3" in r2.json()["answer"]
                # Без anon_token cookie действует лимит nocookie:<ip> (10/ч), а не 60/ч.
                assert search_router._ai_rate_token(_make_req(ip="203.0.113.7"), tg_identity.resolve_rate_limit_identity(_make_req(ip="203.0.113.7"))) == "nocookie:203.0.113.7"
                for idx in range(11):
                    rn = await cl.get("/search/ai", params={"q": q}, headers={"X-Forwarded-For": "203.0.113.7", "User-Agent": f"ua-{idx}"})
                    assert rn.status_code == (200 if idx < 10 else 429), (idx, rn.status_code)
                assert sql_calls == [], sql_calls

        asyncio.run(_run())
        from app.auth import is_https_request
        orig_https = (settings.cookie_secure, settings.public_web_url, settings.trusted_proxies)
        try:
            settings.cookie_secure, settings.public_web_url, settings.trusted_proxies = False, "http://localhost", "172.18.0.5"
            assert not is_https_request(SimpleNamespace(client=SimpleNamespace(host="198.51.100.1"), headers={"x-forwarded-proto": "https"}))
            assert is_https_request(_make_req(headers={"X-Forwarded-Proto": "https"}))
            settings.cookie_secure = True
            assert is_https_request(_make_req())
        finally:
            settings.cookie_secure, settings.public_web_url, settings.trusted_proxies = orig_https
    finally:
        settings.anon_token_hmac_secret, settings.bot_ingest_token, ai_search_service.redis_client, ai_cache.redis_client, search_router.ai_rate_limiter = saved


def test_live_http_pow_and_tma_tg_verified() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("SKIP live_http_pow_and_tma_tg_verified: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import text

    from app.auth import COOKIE, _hash
    from app.db import SessionLocal
    from app.services.tg_identity import TG_VERIFIED_COOKIE, legacy_tg_anon_token, tg_anon_token
    from app.services.tma_auth import resolve_webapp_secret_bytes

    test_ip, test_uid = "198.19.99.201", 999_888_777_555
    new_token = tg_anon_token(test_uid)
    new_hash, legacy_hash = _hash(new_token), _hash(legacy_tg_anon_token(test_uid))

    try:
        r_ch = httpx.get(f"{API_BASE}/auth/pow-challenge", headers={"X-Forwarded-For": test_ip}, timeout=10.0)
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_http_pow_and_tma_tg_verified: backend недоступен ({exc})")
        return

    try:
        assert r_ch.status_code == 200, (r_ch.status_code, r_ch.text[:200])
        assert "no-store" in (r_ch.headers.get("cache-control") or "").lower()
        ch_body = r_ch.json()
        for key in ("enabled", "required", "algorithm", "salt", "challenge", "difficulty_bits", "expires_at", "signature"):
            assert key in ch_body, (key, ch_body)
        assert ch_body["algorithm"] == "SHA-256"

        bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        if bot_token and resolve_webapp_secret_bytes() is not None:
            try:
                r_tma = httpx.post(f"{API_BASE}/auth/telegram-webapp", json={"init_data": _sign_init_data(bot_token, test_uid, int(time.time()))}, headers={"X-Forwarded-For": test_ip}, timeout=10.0)
                assert r_tma.status_code == 200 and r_tma.cookies.get(COOKIE) == new_token
                verified_val = r_tma.cookies.get(TG_VERIFIED_COOKIE)
                assert verified_val and tg_identity.verify_tg_verified_cookie(verified_val) == test_uid

                set_cookies = [h.lower() for h in r_tma.headers.get_list("set-cookie")]
                tg_hdr = next((h for h in set_cookies if h.startswith(f"{TG_VERIFIED_COOKIE}=")), "")
                assert "httponly" in tg_hdr and "samesite=lax" in tg_hdr and "secure" not in tg_hdr, tg_hdr
                r_tma_s = httpx.post(f"{API_BASE}/auth/telegram-webapp", json={"init_data": _sign_init_data(bot_token, test_uid, int(time.time()) + 1)}, headers={"X-Forwarded-Proto": "https"}, timeout=10.0)
                if r_tma_s.status_code == 200:
                    tg_hdr_s = next((h.lower() for h in r_tma_s.headers.get_list("set-cookie") if h.lower().startswith(f"{TG_VERIFIED_COOKIE}=")), "")
                    assert "samesite=none" in tg_hdr_s and "secure" in tg_hdr_s, tg_hdr_s

                r_ch_tg = httpx.get(f"{API_BASE}/auth/pow-challenge", cookies={TG_VERIFIED_COOKIE: verified_val}, headers={"X-Forwarded-For": test_ip}, timeout=10.0)
                assert r_ch_tg.status_code == 200 and r_ch_tg.json()["required"] is False
            finally:
                async def _cleanup_db() -> None:
                    async with SessionLocal() as db:
                        for table, col in (("anon_favorites", "user_token_hash"), ("anon_profiles", "user_token_hash"), ("anonymous_users", "token_hash")):
                            await db.execute(text(f"DELETE FROM {table} WHERE {col} = ANY(:hs)"), {"hs": [new_hash, legacy_hash]})
                        await db.commit()

                asyncio.run(_cleanup_db())
        else:
            print("SKIP live_tma_tg_verified: TELEGRAM_BOT_TOKEN/TG_WEBAPP_DATA_SECRET не задан")
    finally:
        uid_key = hashlib.sha256(f"tg:{test_uid}".encode()).hexdigest()[:16]
        _delete_redis_patterns([f"rl:pow:ipm:{test_ip}:*", f"rl:pow:tgip:{test_ip}:*", f"rl:pow:usr:{uid_key}:*"])


def main() -> int:
    tests = [("stateless_tg_verified_cookie_and_identity", test_stateless_tg_verified_cookie_and_identity), ("nat_scenario_and_isolation", test_nat_scenario_and_isolation), ("pow_service_and_write_guards", test_pow_service_and_write_guards), ("zero_sql_cache_hit_with_verified_tg", test_zero_sql_cache_hit_with_verified_tg), ("live_http_pow_and_tma_tg_verified", test_live_http_pow_and_tma_tg_verified)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(tests) - failed}/{len(tests)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
