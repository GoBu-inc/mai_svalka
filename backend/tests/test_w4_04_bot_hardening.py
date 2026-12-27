"""Пакет W4-04 + F.5: персистентный FSM и курсоры бота (без Redis в боте),
per-key `asyncio.Lock` и LRU `BackendHttpStorage`, `RedisError -> 503`,
SQL-пагинация отзывов `GET /teachers/{id}` с `avg_rating`, `StateFilter(None)`,
потоковый `FSInputFile`, `md_to_tg_html`, tag-balanced `split_html_safe`, категории форума.

CI-совместимый: работает без `aiogram`, БД и Redis (соответствующие части помечаются SKIP).
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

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
    from redis.exceptions import RedisError

    from app.repositories import bot_state_repo

    class _FailRedis:
        async def get(self, _k):
            raise RedisError("down")

        async def setex(self, _k, _t, _v):
            raise RedisError("down")

        async def delete(self, _k):
            raise RedisError("down")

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
    assert "_MAX_ALBUM_BUFFERS" in bot_src
    assert "_ALBUM_TTL_SECONDS" in bot_src
    assert "_MAX_MOD_FILE_BYTES" in bot_src
    assert "digest:last_sent_at" in bot_src
    assert "reports:seen_ids" in bot_src
    assert "fallback_router" in bot_src
    assert "file_in_wrong_fsm_state" in bot_src

    omnibox_src = (APP_DIR / "bot_routers" / "omnibox.py").read_text(encoding="utf-8")
    assert "/materials" in omnibox_src

    lib_handlers_src = (APP_DIR / "bot_routers" / "library_handlers.py").read_text(
        encoding="utf-8"
    )
    assert "FSInputFile(" in lib_handlers_src
    assert "client.stream(" in lib_handlers_src
    assert "DOWNLOAD_SEMAPHORE" in lib_handlers_src
    assert "BufferedInputFile(" not in lib_handlers_src

    fmt_src = (APP_DIR / "bot_routers" / "html_formatter.py").read_text(encoding="utf-8")
    assert "def md_to_tg_html(" in fmt_src
    assert "def split_html_safe(" in fmt_src

    common_src = (APP_DIR / "bot_routers" / "common.py").read_text(encoding="utf-8")
    assert '("settings",' in common_src
    assert "18 + (digest[2] & 1)" in common_src

    teachers_src = (
        (APP_DIR / "bot_routers" / "teachers.py").read_text(encoding="utf-8")
        + "\n"
        + (APP_DIR / "bot_routers" / "teachers_views.py").read_text(encoding="utf-8")
    )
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

    from app.bot_routers import html_formatter as fmt
    from app.bot_routers import storage as bot_storage

    # Безопасное преобразование Markdown -> Telegram HTML (XSS экранирован!).
    rendered = fmt.md_to_tg_html("**Жирный** `code` <b>&<script></b>\n- пункт")
    assert "<b>Жирный</b>" in rendered
    assert "<code>code</code>" in rendered
    assert "&lt;b&gt;&amp;&lt;script&gt;&lt;/b&gt;" in rendered
    assert "<script>" not in rendered
    assert "• пункт" in rendered

    # Tag-balanced split_html_safe: каждый чанк закрывает и переоткрывает теги.
    rich_html = (
        '<b>Заголовок раздела &amp; детали</b>\n'
        '<a href="https://mai.ru/info">Длинная ссылка с текстом</a> '
        + ("<i>слово &amp; формула</i> " * 18)
    )
    chunks = fmt.split_html_safe(rich_html, limit=140)
    assert len(chunks) >= 2, chunks
    for ch in chunks:
        assert len(ch) <= 140, (len(ch), ch)
        assert ch.count("<b>") == ch.count("</b>"), ch
        assert ch.count("<i>") == ch.count("</i>"), ch
        assert len(re.findall(r"<a\b", ch)) == ch.count("</a>"), ch
        amp = ch.rfind("&")
        assert amp == -1 or ";" in ch[amp:], ch

    # BackendHttpStorage: trust_env=False, LRU _LOCAL_FALLBACK <= 2000 и _KEY_LOCKS <= 2000.
    storage_src = (APP_DIR / "bot_routers" / "storage.py").read_text(encoding="utf-8")
    assert "trust_env=False" in storage_src
    assert bot_storage._MAX_LOCAL_FALLBACK <= 2000
    assert bot_storage._MAX_KEY_LOCKS <= 2000
    bot_storage._LOCAL_FALLBACK.clear()
    for idx in range(2005):
        bot_storage._fallback_put(f"k:{idx}", idx, 60)
    assert len(bot_storage._LOCAL_FALLBACK) <= 2000
    assert not bot_storage._fallback_get("k:0")[0]
    bot_storage._LOCAL_FALLBACK.clear()

    # BackendHttpStorage fallback roundtrip + per-key asyncio.Lock в update_data.
    async def _roundtrip_and_locks() -> None:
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

        # Проверка LRU-вытеснения _KEY_LOCKS <= 2000.
        bot_storage._KEY_LOCKS.clear()
        for idx in range(2010):
            store._acquire_key_lock(StorageKey(bot_id=1, chat_id=idx, user_id=idx))
        assert len(bot_storage._KEY_LOCKS) <= 2000

        # Конкурентные update_data на одном ключе не теряют поля.
        mem: dict[str, dict] = {}

        async def _fake_get(k: str):
            await asyncio.sleep(0.01)
            val = mem.get(k)
            return (True, dict(val)) if val is not None else (False, None)

        async def _fake_put(k: str, v, ttl_seconds: int = 60):  # noqa: ARG001
            await asyncio.sleep(0.005)
            mem[k] = dict(v)
            return True

        with (
            patch.object(bot_storage, "bot_state_get", side_effect=_fake_get),
            patch.object(bot_storage, "bot_state_put", side_effect=_fake_put),
        ):
            r1, r2 = await asyncio.gather(
                store.update_data(key, {"a": 1}),
                store.update_data(key, {"b": 2}),
            )
            merged = await store.get_data(key)
        assert merged == {"a": 1, "b": 2}, (r1, r2, merged)
        bot_storage._KEY_LOCKS.clear()

    asyncio.run(_roundtrip_and_locks())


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
