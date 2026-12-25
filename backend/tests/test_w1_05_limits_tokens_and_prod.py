"""Автотесты пакета W1-05 (вехи B-3.1, B-3.2; P1-02, P1-26, P1-36, P2-10, P2-11, P2-17, P2-19, P3-04).

Совместим с лёгким CI (без torch, без сети к api.deepseek.com, с SKIP для
live Redis/PG и проверок корня репозитория при их отсутствии).

Запуск:
  docker compose exec -T backend python -m tests.test_w1_05_limits_tokens_and_prod
  python -m tests.test_w1_05_limits_tokens_and_prod   # с хоста (проверяет prod compose + backup.sh)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
from fastapi import HTTPException
from pydantic import ValidationError

from app import auth, deps, llm_budget, llm_client
from app.config import settings
from app.redis_client import close_async_redis, get_sync_redis
from app.schemas import VoteIn
from app.services import tg_identity, upload_prefs
from app.services.rate_limit import MinuteRateLimiter, RateLimiter, client_ip
from app.services.throttle import ChatThrottle
from app.services.ugc_limits import SlidingWindowLimiter
from mai_common.llm_budget_core import (
    budget_key,
    msk_day,
    read_budget_file,
    reserve_call_in_file,
)


class _BrokenRedis:
    def eval(self, *args, **kwargs):
        raise RuntimeError("redis down")

    def pipeline(self, *args, **kwargs):
        raise RuntimeError("redis down")

    def __getattr__(self, name):  # noqa: ANN001
        raise RuntimeError("redis down")


def _repo_root() -> pathlib.Path | None:
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "docker-compose.prod.yml").is_file() and (parent / "scripts" / "backup.sh").is_file():
            return parent
    return None


def _redis_available() -> bool:
    url = str(settings.redis_url or "").strip()
    if not url.startswith(("redis://", "rediss://")):
        return False
    try:
        client = get_sync_redis(url, decode_responses=True)
        return bool(client.ping())
    except Exception:  # noqa: BLE001
        return False


def _pg_available() -> bool:
    try:
        from sqlalchemy import create_engine, text

        url = settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        finally:
            eng.dispose()
    except Exception:  # noqa: BLE001
        return False


def _delete_redis_keys(patterns_or_keys: list[str]) -> None:
    try:
        client = get_sync_redis(settings.redis_url, decode_responses=True)
        for item in patterns_or_keys:
            if "*" in item:
                keys = list(client.scan_iter(match=item, count=200))
                if keys:
                    client.delete(*keys)
            else:
                client.delete(item)
    except Exception:  # noqa: BLE001
        pass


# --- 1. B-3.1: атомарный RateLimiter / MinuteRateLimiter / SlidingWindow + eviction ---


def test_atomic_rate_limiters_and_eviction() -> bool:
    # 1a. In-memory eviction (LRU/max_entries) для всех 4 лимитеров.
    rl = RateLimiter(per_token=5, per_ip=50, per_day=100, client=_BrokenRedis(), max_entries=10)
    mrl = MinuteRateLimiter(per_ip_per_minute=5, client=_BrokenRedis(), max_entries=10)
    swl = SlidingWindowLimiter(per_window=5, window_seconds=600, per_day=20, client=_BrokenRedis(), max_entries=10)
    ct = ChatThrottle(per_minute=5, max_entries=10)

    async def _fill_mem() -> None:
        for i in range(50):
            await rl.check(token=f"t{i}", ip=f"10.1.0.{i}")
            await mrl.check(ip=f"10.2.0.{i}")
            await swl.check([f"user:u{i}"])
            ct.check(f"chat-{i}")

    asyncio.run(_fill_mem())
    assert len(rl._memory) <= 10, f"RateLimiter memory leaked: {len(rl._memory)}"
    assert len(mrl._memory) <= 10, f"MinuteRateLimiter memory leaked: {len(mrl._memory)}"
    assert len(swl._memory) <= 10, f"SlidingWindowLimiter memory leaked: {len(swl._memory)}"
    assert len(ct._hits) <= 10, f"ChatThrottle memory leaked: {len(ct._hits)}"

    # 1b. client_ip: all-trusted XFF → peer (не parts[0]); 198.18.* проходит.
    req_all_trusted = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.5"),
        headers={"x-forwarded-for": "10.0.0.1, 172.18.0.9"},
    )
    assert client_ip(req_all_trusted) == "172.18.0.5", "all-trusted XFF must return peer"
    req_bot_pseudo = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.5"),
        headers={"x-forwarded-for": "198.18.12.34"},
    )
    assert client_ip(req_bot_pseudo) == "198.18.12.34", "bot pseudo-IP must pass"

    # 1c. Конкурентный тест на живом Redis (50 параллельных → ровно 10 пущено, 40 отказов).
    if not _redis_available():
        print("SKIP live_atomic_rate_limit: Redis недоступен")
        return True

    ns = f"w105test_{uuid.uuid4().hex[:8]}"
    lim = RateLimiter(per_token=10, per_ip=100, per_day=100, namespace=ns)
    mlim = MinuteRateLimiter(per_ip_per_minute=7, namespace=f"{ns}_m")
    slim = SlidingWindowLimiter(per_window=6, window_seconds=600, per_day=100, namespace=f"{ns}_s")
    try:
        async def _race():
            try:
                rl_res = await asyncio.gather(
                    *[lim.check(token="same-tok", ip="198.19.1.1") for _ in range(50)]
                )
                m_res = await asyncio.gather(
                    *[mlim.check(ip="198.19.1.2") for _ in range(25)]
                )
                s_res = await asyncio.gather(
                    *[slim.check(["user:race-u1"]) for _ in range(25)]
                )
                return rl_res, m_res, s_res
            finally:
                await close_async_redis(current_loop_only=True)

        rl_res, m_res, s_res = asyncio.run(_race())
        rl_ok = sum(1 for d in rl_res if d.allowed)
        rl_deny = sum(1 for d in rl_res if not d.allowed and d.reason == "token_hour" and d.retry_after > 0)
        assert rl_ok == 10 and rl_deny == 40, f"RateLimiter race: ok={rl_ok}, deny={rl_deny}"

        m_ok = sum(1 for d in m_res if d.allowed)
        m_deny = sum(1 for d in m_res if not d.allowed and d.reason == "ip_minute" and d.retry_after > 0)
        assert m_ok == 7 and m_deny == 18, f"MinuteRateLimiter race: ok={m_ok}, deny={m_deny}"

        s_ok = sum(1 for d in s_res if d.allowed)
        s_deny = sum(1 for d in s_res if not d.allowed and d.reason == "window" and d.retry_after > 0)
        assert s_ok == 6 and s_deny == 19, f"SlidingWindowLimiter race: ok={s_ok}, deny={s_deny}"
    finally:
        _delete_redis_keys([f"rl:{ns}:*", f"rl:{ns}_m:*", f"rl:ugc:{ns}_s:*"])
    return True


# --- 2. B-3.2: атомарный llm_budget (Lua + flock), общий breaker, live_* ---


def test_atomic_llm_budget_breaker_and_live_usage() -> bool:
    # 2a. Файловый fallback с flock под конкуренцией потоков.
    with tempfile.TemporaryDirectory() as tmp:
        fake_cfg = SimpleNamespace(
            redis_url="",
            llm_budget_state=str(pathlib.Path(tmp) / "llm_budget.json"),
            llm_max_calls_per_day=5,
            vision_max_calls_per_day=5,
            llm_max_daily_yuan=10.0,
            worker_llm_provider="deepseek",
        )
        day = msk_day()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _i: reserve_call_in_file(fake_cfg, day, "text"), range(20)))
        allowed = sum(1 for ok, _r, _e in results if ok)
        assert allowed == 5, f"flock reserve_call_in_file allowed={allowed}, expected 5"
        snap = read_budget_file(fake_cfg, day)
        assert snap["text_calls"] == 5

    # 2b. Общий Redis circuit-breaker + Vision + live tracking (БЕЗ реальных запросов к DeepSeek).
    if not _redis_available():
        print("SKIP live_llm_budget_redis: Redis недоступен")
        return True

    rclient = get_sync_redis(settings.redis_url, decode_responses=True)
    orig_settings = llm_client.settings
    orig_sync_client = llm_client.httpx.Client
    orig_async_client = llm_client.httpx.AsyncClient
    orig_use_sync = llm_client.use_sync_http_client
    orig_use_async = llm_client.use_async_http_client
    day = msk_day()
    saved_budget: dict[str, tuple[str, int]] = {}
    budget_metrics = (
        "text_calls", "vision_calls", "prompt_tokens", "prompt_cache_hit_tokens",
        "completion_tokens", "yuan",
        "live_calls", "live_prompt_tokens", "live_prompt_cache_hit_tokens",
        "live_completion_tokens", "live_yuan",
    )
    saved_cb = (rclient.get("llm_cb:deepseek:until"), rclient.ttl("llm_cb:deepseek:until"))
    for metric in budget_metrics:
        k = budget_key(day, metric)
        val = rclient.get(k)
        if val is not None:
            saved_budget[k] = (val, rclient.ttl(k))

    try:
        # 2b-i. Изолированный конкурентный reserve_call в потоках через отдельный день.
        test_day = "2099-12-31"
        orig_msk_day = llm_budget.msk_day
        llm_budget.msk_day = lambda now=None: test_day
        tmp_cfg = SimpleNamespace(
            redis_url=settings.redis_url,
            llm_budget_state="/tmp/w1_05_unused_budget.json",
            llm_max_calls_per_day=5,
            vision_max_calls_per_day=5,
            llm_max_daily_yuan=10.0,
            worker_llm_provider="deepseek",
            deepseek_price_cache_hit_per_m=0.1,
            deepseek_price_input_per_m=1.0,
            deepseek_price_output_per_m=4.0,
        )
        try:
            rclient.delete(*[budget_key(test_day, m) for m in budget_metrics])
            with ThreadPoolExecutor(max_workers=10) as pool:
                res = list(pool.map(lambda _i: llm_budget.reserve_call(tmp_cfg, "text"), range(20)))
            ok_cnt = sum(1 for ok, _r in res if ok)
            assert ok_cnt == 5, f"Redis Lua reserve_call race: ok={ok_cnt}, expected 5"
            assert rclient.ttl(budget_key(test_day, "text_calls")) > 0

            # 2b-ii. record_live_usage пишет live_* с TTL > 0 и не меняет фоновые счётчики.
            llm_budget.record_live_usage(
                tmp_cfg,
                {"prompt_tokens": 200, "prompt_cache_hit_tokens": 100, "completion_tokens": 50},
                kind="text",
            )
            snap_live = llm_budget.snapshot(tmp_cfg)
            assert snap_live["live_calls"] == 1
            assert snap_live["live_prompt_tokens"] == 200
            assert snap_live["live_yuan"] > 0
            assert snap_live["vision_calls"] == 0
            assert rclient.ttl(budget_key(test_day, "live_yuan")) > 0
            assert rclient.ttl(budget_key(test_day, "live_calls")) > 0

            # 2b-iii. Vision уважает активный Redis breaker и взводит его при 402.
            fake_calls = {"sync": 0, "async": 0}

            class _FakeSyncClient:
                def __init__(self, status=200):
                    self.status = status

                def post(self, url, json=None, headers=None, **kwargs):
                    fake_calls["sync"] += 1
                    return httpx.Response(
                        self.status,
                        json={
                            "choices": [{"message": {"content": '{"title":"t","is_educational":true}'}}],
                            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                        },
                    )

            class _FakeAsyncClient:
                def post_resp(self):
                    fake_calls["async"] += 1
                    return httpx.Response(
                        200,
                        json={
                            "choices": [{"message": {"content": "ok-live"}}],
                            "usage": {"prompt_tokens": 150, "prompt_cache_hit_tokens": 50, "completion_tokens": 25},
                        },
                    )

                async def post(self, url, json=None, headers=None, **kwargs):
                    return self.post_resp()

            from contextlib import asynccontextmanager, contextmanager

            @contextmanager
            def _mock_sync(name, client_cls=None, timeout=None, **kw):
                yield _FakeSyncClient(status=402), True

            @asynccontextmanager
            async def _mock_async(name, client_cls=None, timeout=None, **kw):
                yield _FakeAsyncClient(), True

            llm_client.settings = SimpleNamespace(
                redis_url=settings.redis_url,
                llm_provider="deepseek",
                deepseek_api_key="fake-test-key",
                deepseek_base_url="https://fake.invalid",
                deepseek_model="deepseek-flash",
                deepseek_timeout=5.0,
                deepseek_autoheal_reasoning_effort="none",
                deepseek_chat_reasoning_effort="low",
                llm_cooldown_seconds=120.0,
                llm_max_output_tokens=400,
                llm_max_calls_per_day=0,
                vision_max_calls_per_day=10,
                llm_max_daily_yuan=0.0,
                llm_budget_state="/tmp/w1_05_unused_budget.json",
                worker_llm_provider="deepseek",
                deepseek_price_cache_hit_per_m=0.1,
                deepseek_price_input_per_m=1.0,
                deepseek_price_output_per_m=4.0,
            )
            llm_client.use_sync_http_client = _mock_sync
            llm_client.use_async_http_client = _mock_async
            llm_client.reset_runtime_state()

            # 1-й вызов Vision получает 402 → взводит Redis breaker.
            raised = False
            try:
                llm_client.deepseek_vision_sync("sys", "usr", ["AAAA"], retries=1)
            except llm_client.LLMUnavailable:
                raised = True
            assert raised and fake_calls["sync"] == 1
            assert rclient.get("llm_cb:deepseek:until") is not None
            assert llm_client.breaker_remaining("deepseek") > 60

            # 2-й вызов Vision при активном breaker: 0 сетевых вызовов и 0 новой квоты vision_calls.
            before_v = int(rclient.get(budget_key(test_day, "vision_calls")) or 0)
            raised2 = False
            try:
                llm_client.deepseek_vision_sync("sys", "usr", ["AAAA"], retries=1)
            except llm_client.LLMUnavailable as exc:
                raised2 = "паузе" in str(exc) or "breaker" in str(exc)
            after_v = int(rclient.get(budget_key(test_day, "vision_calls")) or 0)
            assert raised2 and fake_calls["sync"] == 1 and after_v == before_v

            # Живой deepseek_chat(background=False) при исчерпанном фоновом стоп-кране не блокируется и пишет live_*.
            llm_client.settings.llm_max_calls_per_day = 1
            rclient.set(budget_key(test_day, "text_calls"), "10", ex=300)
            before_live = int(rclient.get(budget_key(test_day, "live_calls")) or 0)
            answer = asyncio.run(llm_client.deepseek_chat([{"role": "user", "content": "hi"}], background=False, retries=1))
            assert answer == "ok-live"
            after_live = int(rclient.get(budget_key(test_day, "live_calls")) or 0)
            assert after_live == before_live + 1
        finally:
            llm_budget.msk_day = orig_msk_day
            rclient.delete(*[budget_key(test_day, m) for m in budget_metrics])
    finally:
        llm_client.settings = orig_settings
        llm_client.httpx.Client = orig_sync_client
        llm_client.httpx.AsyncClient = orig_async_client
        llm_client.use_sync_http_client = orig_use_sync
        llm_client.use_async_http_client = orig_use_async
        if saved_cb[0] is not None and saved_cb[1] and saved_cb[1] > 0:
            rclient.set("llm_cb:deepseek:until", saved_cb[0], ex=saved_cb[1])
        else:
            rclient.delete("llm_cb:deepseek:until")
        for k, (val, ttl) in saved_budget.items():
            if ttl and ttl > 0:
                rclient.set(k, val, ex=ttl)
    return True


# --- 3. P1-26: HMAC anon_token/owner_key_tg, разделение BOT_INGEST_TOKEN, миграция ---


def test_hmac_tokens_and_bot_token_separation() -> bool:
    orig_hmac = settings.anon_token_hmac_secret
    orig_bot = settings.bot_ingest_token
    orig_scraper = settings.scraper_ingest_token
    orig_fb = settings.allow_bot_token_fallback
    try:
        settings.anon_token_hmac_secret = "unit-test-hmac-secret-0123456789"
        settings.bot_ingest_token = "unit-bot-token-unique-111111"
        settings.scraper_ingest_token = "unit-scraper-token-unique-222222"
        settings.allow_bot_token_fallback = False

        uid = 999888777
        new_tok = tg_identity.tg_anon_token(uid)
        old_tok = tg_identity.legacy_tg_anon_token(uid)
        assert new_tok.startswith("tg") and len(new_tok) == 42
        assert new_tok != old_tok, "HMAC token must differ from legacy unsalted sha256"
        assert new_tok != "tg" + hashlib.sha256(f"telegram-bot:{uid}".encode()).hexdigest()[:40]

        new_owner = tg_identity.tg_owner_key(uid)
        old_owner = tg_identity.legacy_tg_owner_key(uid)
        assert new_owner and old_owner and new_owner != old_owner

        # Смена секрета меняет производный токен.
        settings.anon_token_hmac_secret = "another-secret-value-9876543210"
        assert tg_identity.tg_anon_token(uid) != new_tok
        settings.anon_token_hmac_secret = "unit-test-hmac-secret-0123456789"

        # Строгое разделение BOT_INGEST_TOKEN и SCRAPER_INGEST_TOKEN.
        def _check_bot(hdr: str | None) -> int:
            try:
                asyncio.run(deps.require_bot_token(x_bot_token=hdr))
                return 200
            except HTTPException as exc:
                return exc.status_code

        assert _check_bot("unit-bot-token-unique-111111") == 200
        assert _check_bot("unit-scraper-token-unique-222222") == 403
        assert _check_bot(None) == 403

        # Совпадение токенов или пустой BOT_INGEST_TOKEN → 503.
        settings.bot_ingest_token = "unit-scraper-token-unique-222222"
        assert _check_bot("unit-scraper-token-unique-222222") == 503
        settings.bot_ingest_token = ""
        assert _check_bot("unit-scraper-token-unique-222222") == 503

        # Возвращаем раздельные токены для теста миграции в БД.
        settings.bot_ingest_token = "unit-bot-token-unique-111111"
        if not _pg_available():
            print("SKIP live_tg_hmac_migration: PostgreSQL недоступен")
            return True

        async def _migration_test() -> None:
            from sqlalchemy import text
            from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
            from starlette.responses import Response

            eng = create_async_engine(settings.database_url)
            legacy_raw = tg_identity.legacy_tg_anon_token(uid)
            legacy_h = auth._hash(legacy_raw)
            new_raw = tg_identity.tg_anon_token(uid)
            new_h = auth._hash(new_raw)
            legacy_pk = tg_identity.legacy_tg_owner_key(uid)
            new_pk = tg_identity.tg_owner_key(uid)
            try:
                async with AsyncSession(eng) as db:
                    # Создаём legacy-данные.
                    await db.execute(
                        text(
                            "INSERT INTO anonymous_users (token_hash, reputation, is_banned) "
                            "VALUES (:h, 0, false) ON CONFLICT DO NOTHING"
                        ),
                        {"h": legacy_h},
                    )
                    await db.execute(
                        text(
                            "INSERT INTO anon_profiles (user_token_hash, course) VALUES (:h, 3) "
                            "ON CONFLICT (user_token_hash) DO UPDATE SET course = 3"
                        ),
                        {"h": legacy_h},
                    )
                    await db.execute(
                        text(
                            "INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id) "
                            "VALUES (:h, 'material', 1) ON CONFLICT DO NOTHING"
                        ),
                        {"h": legacy_h},
                    )
                    await db.execute(
                        text(
                            "INSERT INTO upload_prefs (owner_key, skip_prompts) VALUES (:k, true) "
                            "ON CONFLICT (owner_key) DO UPDATE SET skip_prompts = true"
                        ),
                        {"k": legacy_pk},
                    )
                    await db.commit()

                    # Запрос БЕЗ валидного X-Bot-Token не мигрирует данные.
                    req_bad = SimpleNamespace(
                        cookies={auth.COOKIE: new_raw},
                        headers={"x-tg-user-id": str(uid), "x-bot-token": "wrong-token"},
                    )
                    await auth.get_or_issue_user(req_bad, Response(), db)
                    still_old = (
                        await db.execute(
                            text("SELECT course FROM anon_profiles WHERE user_token_hash = :h"),
                            {"h": legacy_h},
                        )
                    ).scalar_one_or_none()
                    assert still_old == 3, "X-TG-User-Id must be ignored without valid X-Bot-Token"

                    # Запрос С валидным X-Bot-Token мигрирует профиль и избранное.
                    req_ok = SimpleNamespace(
                        cookies={auth.COOKIE: new_raw},
                        headers={"x-tg-user-id": str(uid), "x-bot-token": "unit-bot-token-unique-111111"},
                    )
                    await auth.get_or_issue_user(req_ok, Response(), db)
                    migrated_course = (
                        await db.execute(
                            text("SELECT course FROM anon_profiles WHERE user_token_hash = :h"),
                            {"h": new_h},
                        )
                    ).scalar_one_or_none()
                    migrated_fav = (
                        await db.execute(
                            text("SELECT count(*) FROM anon_favorites WHERE user_token_hash = :h"),
                            {"h": new_h},
                        )
                    ).scalar_one()
                    assert migrated_course == 3 and migrated_fav == 1

                    # Миграция upload_prefs.
                    prefs = await upload_prefs.get_prefs_tg(db, uid)
                    assert prefs is not None and prefs["owner_key"] == new_pk and prefs["skip_prompts"] is True
                    old_left = (
                        await db.execute(
                            text("SELECT count(*) FROM upload_prefs WHERE owner_key = :k"),
                            {"k": legacy_pk},
                        )
                    ).scalar_one()
                    assert old_left == 0
            finally:
                async with AsyncSession(eng) as db:
                    await db.execute(text("DELETE FROM anon_favorites WHERE user_token_hash IN (:a, :b)"), {"a": legacy_h, "b": new_h})
                    await db.execute(text("DELETE FROM anon_profiles WHERE user_token_hash IN (:a, :b)"), {"a": legacy_h, "b": new_h})
                    await db.execute(text("DELETE FROM anonymous_users WHERE token_hash IN (:a, :b)"), {"a": legacy_h, "b": new_h})
                    await db.execute(text("DELETE FROM upload_prefs WHERE owner_key IN (:a, :b)"), {"a": legacy_pk, "b": new_pk})
                    await db.commit()
                await eng.dispose()

        asyncio.run(_migration_test())
    finally:
        settings.anon_token_hmac_secret = orig_hmac
        settings.bot_ingest_token = orig_bot
        settings.scraper_ingest_token = orig_scraper
        settings.allow_bot_token_fallback = orig_fb
    return True


# --- 4. P2-11: атомарный votes.py + Literal[-1, 0, 1] + rate limit ---


def test_atomic_votes_and_schema() -> bool:
    for valid in (-1, 0, 1):
        assert VoteIn(value=valid).value == valid
    for invalid in (5, -2, 2):
        rejected = False
        try:
            VoteIn(value=invalid)
        except ValidationError:
            rejected = True
        assert rejected, f"VoteIn must reject {invalid}"

    if not _pg_available() or not _redis_available():
        print("SKIP live_atomic_votes: PostgreSQL или Redis недоступен")
        return True

    async def _votes_test() -> None:
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from starlette.responses import Response

        from app.routers import votes as votes_router

        eng = create_async_engine(settings.database_url)
        orig_limiter = votes_router.vote_rate_limiter
        ns = f"w105vote_{uuid.uuid4().hex[:8]}"
        votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=3, per_day=30, namespace=ns)
        created_hashes: list[str] = []
        material_id: int | None = None
        orig_score: int | None = None
        orig_updated = None
        try:
            async with AsyncSession(eng) as db:
                row = (
                    await db.execute(
                        text(
                            "SELECT id, score, updated_at FROM materials "
                            "WHERE moderation_status = 'approved' ORDER BY id LIMIT 1"
                        )
                    )
                ).mappings().first()
                assert row is not None
                material_id = int(row["id"])
                orig_score = int(row["score"] or 0)
                orig_updated = row["updated_at"]

                # Конкурентные голоса с разными cookie (через широкий лимитер на IP).
                votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=50, per_day=50, namespace=ns)

            async def _one_vote(idx: int, val: int) -> int:
                raw_tok = f"w105-vote-tok-{ns}-{idx}"
                created_hashes.append(auth._hash(raw_tok))
                async with AsyncSession(eng) as s:
                    req = SimpleNamespace(
                        cookies={auth.COOKIE: raw_tok},
                        headers={"x-forwarded-for": f"198.19.2.{idx}"},
                        client=SimpleNamespace(host="172.18.0.5"),
                    )
                    res = await votes_router.vote(material_id, VoteIn(value=val), req, Response(), s)
                    return int(res["score"])

            await asyncio.gather(*[_one_vote(i, 1 if i % 2 == 0 else -1) for i in range(10)])
            async with AsyncSession(eng) as db:
                actual_score = (
                    await db.execute(text("SELECT score FROM materials WHERE id = :m"), {"m": material_id})
                ).scalar_one()
                expected_sum = (
                    await db.execute(text("SELECT COALESCE(SUM(value), 0) FROM votes WHERE material_id = :m"), {"m": material_id})
                ).scalar_one()
                updated_after = (
                    await db.execute(text("SELECT updated_at FROM materials WHERE id = :m"), {"m": material_id})
                ).scalar_one()
                assert int(actual_score) == int(expected_sum), f"score mismatch: {actual_score} != {expected_sum}"
                assert updated_after == orig_updated, "vote must not touch materials.updated_at (cache v6)"

            # Rate-limit срабатывает даже при смене cookie (per-IP).
            votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=2, per_day=30, namespace=f"{ns}_rl")
            got_429 = False
            for i in range(4):
                raw_tok = f"w105-rl-tok-{ns}-{i}"
                created_hashes.append(auth._hash(raw_tok))
                async with AsyncSession(eng) as s:
                    req = SimpleNamespace(
                        cookies={auth.COOKIE: raw_tok},
                        headers={"x-forwarded-for": "198.19.3.99"},
                        client=SimpleNamespace(host="172.18.0.5"),
                    )
                    try:
                        await votes_router.vote(material_id, VoteIn(value=1), req, Response(), s)
                    except HTTPException as exc:
                        assert exc.status_code == 429 and "Retry-After" in (exc.headers or {})
                        got_429 = True
                        break
            assert got_429, "vote_rate_limiter must return 429 even when rotating cookies"
        finally:
            votes_router.vote_rate_limiter = orig_limiter
            async with AsyncSession(eng) as db:
                if created_hashes:
                    await db.execute(
                        text("DELETE FROM votes WHERE token_hash = ANY(:hs)"),
                        {"hs": created_hashes},
                    )
                    await db.execute(
                        text("DELETE FROM anonymous_users WHERE token_hash = ANY(:hs)"),
                        {"hs": created_hashes},
                    )
                if material_id is not None and orig_score is not None:
                    await db.execute(
                        text("UPDATE materials SET score = :s WHERE id = :m"),
                        {"s": orig_score, "m": material_id},
                    )
                await db.commit()
            await close_async_redis(current_loop_only=True)
            await eng.dispose()
            _delete_redis_keys([f"rl:{ns}:*", f"rl:{ns}_rl:*"])

    asyncio.run(_votes_test())
    return True


# --- 5. Хостовые проверки prod compose, Dockerfile и backup.sh/restore.sh ---


def test_prod_compose_least_privilege_and_backups() -> bool:
    root = _repo_root()
    if root is None:
        print("SKIP prod_compose_and_backups: корень репозитория не смонтирован в контейнер")
        return True

    compose_prod = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    compose_dev = (root / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")

    compose_prod_code = "\n".join(
        line for line in compose_prod.splitlines() if not line.lstrip().startswith("#")
    )
    # Парсим секции сервисов docker-compose.prod.yml (без PyYAML для совместимости с лёгким CI).
    assert "env_file:" not in compose_prod_code, "docker-compose.prod.yml must not use env_file:"
    assert "--maxmemory" in compose_prod_code and "noeviction" in compose_prod_code and "allkeys-lru" in compose_prod_code
    assert "--maxmemory" in compose_dev and "noeviction" in compose_dev and "allkeys-lru" in compose_dev
    assert "--forwarded-allow-ips '*'" not in dockerfile
    assert '--forwarded-allow-ips "*"' not in compose_prod_code
    assert '"*"' not in compose_prod_code

    def _service_block(text: str, name: str) -> str:
        marker = f"\n  {name}:\n"
        start = text.index(marker) + len(marker)
        rest = text[start:]
        next_idx = len(rest)
        for line_pos in range(len(rest)):
            if rest[line_pos : line_pos + 3] == "\n  " and line_pos + 3 < len(rest):
                ch = rest[line_pos + 3]
                if ch.isalpha() or ch == "_":
                    next_idx = line_pos
                    break
        return rest[:next_idx]

    def _env_keys(block: str) -> set[str]:
        keys: set[str] = set()
        in_env = False
        for line in block.splitlines():
            if line.strip() == "environment:":
                in_env = True
                continue
            if in_env:
                if line.startswith("      ") and ":" in line:
                    keys.add(line.strip().split(":", 1)[0].strip())
                elif line.startswith("    ") and not line.startswith("      "):
                    break
        return keys

    backend_env = _env_keys(_service_block(compose_prod_code, "backend"))
    worker_env = _env_keys(_service_block(compose_prod_code, "worker"))
    worker_bulk_env = _env_keys(_service_block(compose_prod_code, "worker-bulk"))
    bot_env = _env_keys(_service_block(compose_prod_code, "bot"))
    scraper_env = _env_keys(_service_block(compose_prod_code, "scraper"))

    for forbidden in ("TELEGRAM_BOT_TOKEN", "TG_SESSION_STRING", "TG_API_ID", "TG_API_HASH"):
        assert forbidden not in backend_env, f"backend leaked {forbidden}"
    for forbidden in (
        "SCRAPER_INGEST_TOKEN", "POSTGRES_PASSWORD", "REDIS_PASSWORD",
        "MINIO_ROOT_PASSWORD", "DEEPSEEK_API_KEY", "TG_SESSION_STRING",
        "TG_API_HASH", "DATABASE_URL", "REDIS_URL",
    ):
        assert forbidden not in bot_env, f"bot leaked {forbidden}"
    for wname, wenv in (("worker", worker_env), ("worker-bulk", worker_bulk_env)):
        for forbidden in (
            "ADMIN_API_TOKEN", "SCRAPER_INGEST_TOKEN", "BOT_INGEST_TOKEN",
            "TELEGRAM_BOT_TOKEN", "TG_SESSION_STRING", "TG_API_HASH",
            "ANON_TOKEN_HMAC_SECRET",
        ):
            assert forbidden not in wenv, f"{wname} leaked {forbidden}"
    for forbidden in ("BOT_INGEST_TOKEN", "ADMIN_API_TOKEN", "TELEGRAM_BOT_TOKEN", "ANON_TOKEN_HMAC_SECRET"):
        assert forbidden not in scraper_env, f"scraper leaked {forbidden}"
    assert "ANON_TOKEN_HMAC_SECRET" in backend_env and "ANON_TOKEN_HMAC_SECRET" in bot_env

    # bash -n + отказ BACKUP_INCLUDE_ENV=1 без шифрования.
    bash = shutil.which("bash")
    if bash is None:
        print("SKIP bash_checks: bash не найден")
        return True
    for script in ("scripts/backup.sh", "scripts/restore.sh"):
        proc = subprocess.run([bash, "-n", str(root / script)], capture_output=True, text=True)
        assert proc.returncode == 0, f"bash -n {script} failed: {proc.stderr}"
    env = dict(os.environ)
    env["BACKUP_INCLUDE_ENV"] = "1"
    env.pop("BACKUP_AGE_RECIPIENT", None)
    env.pop("BACKUP_AGE_RECIPIENTS_FILE", None)
    env.pop("BACKUP_PASSPHRASE_FILE", None)
    env.pop("BACKUP_PASSPHRASE", None)
    proc = subprocess.run(
        [bash, str(root / "scripts" / "backup.sh"), "--dry-run"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0, "backup.sh must refuse BACKUP_INCLUDE_ENV=1 without encryption"
    return True


def main() -> int:
    tests = {
        "atomic_rate_limiters_and_eviction": test_atomic_rate_limiters_and_eviction,
        "atomic_llm_budget_breaker_and_live_usage": test_atomic_llm_budget_breaker_and_live_usage,
        "hmac_tokens_and_bot_token_separation": test_hmac_tokens_and_bot_token_separation,
        "atomic_votes_and_schema": test_atomic_votes_and_schema,
        "prod_compose_least_privilege_and_backups": test_prod_compose_least_privilege_and_backups,
    }
    passed = 0
    for name, fn in tests.items():
        try:
            ok = bool(fn())
            print(f"{'OK  ' if ok else 'FAIL'} {name}")
            if ok:
                passed += 1
        except Exception as exc:  # noqa: BLE001
            import traceback

            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    total = len(tests)
    print(f"ИТОГ: {'OK' if passed == total else 'FAIL'} ({passed}/{total} проверок)")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
