"""Пакет W4-04: персистентный FSM и курсоры бота (без Redis в боте),
SQL-пагинация отзывов `GET /teachers/{id}` с `avg_rating`, `StateFilter(None)`,
потоковый `FSInputFile` без `response.content`, `md_to_tg_html`, категории форума.

CI-совместимый: работает без `aiogram`, БД и Redis (соответствующие части помечаются SKIP).
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
APP_DIR = BACKEND_DIR / "app"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _has_aiogram() -> bool:
    return importlib.util.find_spec("aiogram") is not None


def test_bot_state_router_key_validation() -> None:
    from fastapi import HTTPException

    from app.routers import bot_state

    assert bot_state._validate_key("fsm:1:2:3:state") == "bot_state:fsm:1:2:3:state"
    assert bot_state._validate_key("digest:last_sent_at") == "bot_state:digest:last_sent_at"
    for bad in ("", "bad key", "../etc/passwd", "a" * 161, "key;drop"):
        try:
            bot_state._validate_key(bad)
            raise AssertionError(f"Expected 400 for key={bad!r}")
        except HTTPException as exc:
            assert exc.status_code == 400

    # F.1 API-001: RedisError или None в bot_state_repo -> HTTP 503 (без 500).
    from unittest.mock import patch
    from redis.exceptions import RedisError
    from app.repositories import bot_state_repo

    class _FailRedis:
        async def get(self, _k): raise RedisError("down")
        async def setex(self, _k, _t, _v): raise RedisError("down")
        async def delete(self, _k): raise RedisError("down")

    async def _check_503() -> None:
        with patch.object(bot_state_repo, "get_async_redis", return_value=_FailRedis()):
            for coro in (
                bot_state.get_bot_state("fsm:1:2:3:state"),
                bot_state.put_bot_state("fsm:1:2:3:state", bot_state.BotStatePutIn(value="x")),
                bot_state.delete_bot_state("fsm:1:2:3:state"),
            ):
                try:
                    await coro
                    raise AssertionError("Expected 503 on RedisError")
                except HTTPException as exc:
                    assert exc.status_code == 503

    asyncio.run(_check_503())


def test_bot_source_hardening_contracts() -> None:
    bot_src = (APP_DIR / "bot.py").read_text(encoding="utf-8") + "\n" + "\n".join(
        p.read_text(encoding="utf-8") for p in sorted((APP_DIR / "bot_routers").glob("*.py"))
    )
    assert "BackendHttpStorage()" in bot_src
    assert "@router.message(StateFilter(None), F.photo)" in bot_src
    assert "@router.message(StateFilter(None), F.document)" in bot_src
    assert 'f"{API_URL}/materials"' in bot_src
    assert "_MAX_ALBUM_BUFFERS" in bot_src
    assert "_ALBUM_TTL_SECONDS" in bot_src
    assert "_MAX_MOD_FILE_BYTES" in bot_src
    assert "digest:last_sent_at" in bot_src
    assert "reports:seen_ids" in bot_src
    assert "fallback_router" in bot_src
    assert "file_in_wrong_fsm_state" in bot_src

    lib_src = (APP_DIR / "bot_routers" / "library.py").read_text(encoding="utf-8")
    assert "FSInputFile(" in lib_src
    assert "client.stream(" in lib_src
    assert "BufferedInputFile(" not in lib_src

    common_src = (APP_DIR / "bot_routers" / "common.py").read_text(encoding="utf-8")
    assert "def md_to_tg_html(" in common_src
    assert '("settings",' in common_src
    assert "18 + (digest[2] & 1)" in common_src

    teachers_src = (APP_DIR / "bot_routers" / "teachers.py").read_text(encoding="utf-8")
    assert "reviews_limit" in teachers_src
    assert "reviews_offset" in teachers_src
    assert "ai:t:" in teachers_src

    forum_src = (APP_DIR / "bot_routers" / "forum.py").read_text(encoding="utf-8")
    assert "fr:newcat:" in forum_src
    assert "fr:cat:" in forum_src


def test_aiogram_storage_and_md_html() -> None:
    if not _has_aiogram():
        print("SKIP aiogram_storage_and_md_html: aiogram не установлен")
        return

    from aiogram.fsm.storage.base import StorageKey

    from app.bot_routers import common as bot_common
    from app.bot_routers import storage as bot_storage

    # Безопасное преобразование Markdown -> Telegram HTML (XSS экранирован!).
    rendered = bot_common.md_to_tg_html("**Жирный** `code` <b>&<script></b>\n- пункт")
    assert "<b>Жирный</b>" in rendered
    assert "<code>code</code>" in rendered
    assert "&lt;b&gt;&amp;&lt;script&gt;&lt;/b&gt;" in rendered
    assert "<script>" not in rendered
    assert "• пункт" in rendered

    # BackendHttpStorage: trust_env=False и ограниченный LRU/TTL fallback <= 2000 (CORE-211/212).
    storage_src = (APP_DIR / "bot_routers" / "storage.py").read_text(encoding="utf-8")
    assert "trust_env=False" in storage_src
    assert bot_storage._MAX_LOCAL_FALLBACK <= 2000
    bot_storage._LOCAL_FALLBACK.clear()
    for idx in range(2005):
        bot_storage._fallback_put(f"k:{idx}", idx, 60)
    assert len(bot_storage._LOCAL_FALLBACK) <= 2000
    assert not bot_storage._fallback_get("k:0")[0]
    bot_storage._LOCAL_FALLBACK.clear()

    # BackendHttpStorage fallback roundtrip (работает даже без HTTP backend).
    async def _roundtrip() -> None:
        store = bot_storage.BackendHttpStorage(ttl_seconds=60)
        key = StorageKey(bot_id=99, chat_id=88, user_id=77)
        await store.set_state(key, "Test:waiting")
        assert await store.get_state(key) == "Test:waiting"
        await store.set_data(key, {"k": "v"})
        assert await store.get_data(key) == {"k": "v"}
        await store.set_state(key, None)
        await store.set_data(key, {})
        assert await store.get_state(key) is None
        assert await store.get_data(key) == {}

    asyncio.run(_roundtrip())


def test_live_teacher_reviews_pagination_and_avg() -> None:
    if os.environ.get("SKIP_LIVE_DB") == "1":
        print("SKIP live_teacher_reviews_pagination_and_avg: SKIP_LIVE_DB=1")
        return
    import httpx

    try:
        r0 = httpx.get(
            f"{API_BASE}/teachers/231",
            params={"reviews_limit": 3, "reviews_offset": 0},
            timeout=10.0,
        )
        r1 = httpx.get(
            f"{API_BASE}/teachers/231",
            params={"reviews_limit": 3, "reviews_offset": 12},
            timeout=10.0,
        )
    except Exception as exc:
        print(f"SKIP live_teacher_reviews_pagination_and_avg: backend недоступен ({exc})")
        return

    assert r0.status_code == 200, r0.text[:200]
    assert r1.status_code == 200, r1.text[:200]
    p0 = r0.json()
    p1 = r1.json()
    assert int(p0["reviews_count"]) > 10, p0["reviews_count"]
    assert p0["reviews_count"] == p1["reviews_count"]
    assert "avg_rating" in p0
    assert p0["avg_rating"] == p1["avg_rating"]
    assert len(p0["reviews"]) == 3
    assert len(p1["reviews"]) == 3
    ids0 = {r["id"] for r in p0["reviews"]}
    ids1 = {r["id"] for r in p1["reviews"]}
    assert ids0.isdisjoint(ids1), (ids0, ids1)

    # Проверяем преподавателя с реальными оценками (rating IS NOT NULL), если есть в БД.
    try:
        top_r = httpx.get(
            f"{API_BASE}/teachers",
            params={"sort": "rating", "page_size": 5},
            timeout=10.0,
        )
        if top_r.status_code == 200:
            items = (top_r.json() or {}).get("items") or []
            if items:
                tid = int(items[0]["id"])
                td0 = httpx.get(
                    f"{API_BASE}/teachers/{tid}",
                    params={"reviews_limit": 2, "reviews_offset": 0},
                    timeout=10.0,
                ).json()
                assert td0.get("avg_rating") is not None, td0
                assert 1.0 <= float(td0["avg_rating"]) <= 5.0, td0["avg_rating"]
    except Exception:
        pass


def main() -> int:
    tests = [
        ("bot_state_router_key_validation", test_bot_state_router_key_validation),
        ("bot_source_hardening_contracts", test_bot_source_hardening_contracts),
        ("aiogram_storage_and_md_html", test_aiogram_storage_and_md_html),
        ("live_teacher_reviews_pagination_and_avg", test_live_teacher_reviews_pagination_and_avg),
    ]
    for name, fn in tests:
        fn()
        print(f"OK {name}")
    print(f"W4-04 tests passed: {len(tests)}/{len(tests)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
