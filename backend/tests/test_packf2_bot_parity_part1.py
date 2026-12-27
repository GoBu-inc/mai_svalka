"""Пакет F2 (Часть 1/2): Telegram-бот `STUDENT DUMP` — `/start`, Дерево МАИ, Библиотека.

Запуск: `docker compose exec -T backend python -m tests.test_packf2_bot_parity_part1`
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import datetime, timezone

import httpx
from aiogram import Bot, types
from aiogram.client.session.base import BaseSession
from aiogram.types import Update

import app.bot as bot_module
from app.bot_routers import common as bot_common
from app.services.throttle import ChatThrottle

API_BASE = "http://127.0.0.1:8000"
ADMIN_CHAT_ID = 0
USER_ID = 990_042
USER2_ID = 990_043
TEST_USER_IDS: tuple[int, ...] = (USER_ID, USER2_ID)
_FIXED_RL_NAMESPACES: tuple[str, ...] = ("forum", "review", "ai", "upload")
_MINUTE_RL_NAMESPACES: tuple[str, ...] = ("search", "autocomplete")
_DAILY_SNAPSHOT_NAMESPACES: tuple[str, ...] = ("forum", "review")
CHAT_ID = 880_042
CHAT2_ID = 880_043
THREAD_PREFIX = "QA-PackF2"
SMALL_MATERIAL_ID = 661
BIG_MATERIAL_ID = 1078
TEACHER_ID = 2176
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class FakeSession(BaseSession):
    """Мок Telegram Bot API: пишет вызовы (текст, кнопки, документы, команды)."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []
        self._id = 30_000

    async def make_request(self, bot, method, timeout=None):  # noqa: ANN001, ARG002
        name = type(method).__name__
        markup = getattr(method, "reply_markup", None)
        inline = None
        if markup is not None and getattr(markup, "inline_keyboard", None):
            inline = [[btn.callback_data for btn in row] for row in markup.inline_keyboard]
        reply_keyboard = None
        if markup is not None and getattr(markup, "keyboard", None):
            reply_keyboard = [[button.text for button in row] for row in markup.keyboard]
        document = getattr(method, "document", None)
        doc_info = None
        if document is not None:
            import os

            payload = getattr(document, "data", None)
            doc_path = getattr(document, "path", None)
            if isinstance(payload, (bytes, bytearray)):
                doc_size = len(payload)
            elif doc_path and os.path.exists(doc_path):
                doc_size = os.path.getsize(doc_path)
            else:
                doc_size = None
            doc_info = {"filename": getattr(document, "filename", None), "size": doc_size}
        commands = getattr(method, "commands", None)
        command_names = (
            [getattr(command, "command", None) for command in commands] if commands else None
        )
        self.sent.append({
            "method": name,
            "chat_id": getattr(method, "chat_id", None),
            "text": getattr(method, "text", None),
            "caption": getattr(method, "caption", None),
            "parse_mode": str(getattr(method, "parse_mode", None)),
            "markup": inline,
            "reply_keyboard": reply_keyboard,
            "reply_markup": markup,
            "document": doc_info,
            "commands": command_names,
            "show_alert": getattr(method, "show_alert", None),
        })
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="TestBot", username="student_dump_bot")
        if name in ("SendMessage", "SendDocument", "EditMessageText", "EditMessageCaption"):
            self._id += 1
            return types.Message(
                message_id=self._id,
                date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or CHAT_ID), type="private"),
                text=getattr(method, "text", None),
            ).as_(bot)
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001, ARG002
        yield b""

    async def close(self) -> None:
        return None


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _message_update(update_id: int, chat_id: int, user_id: int, text: str) -> Update:
    return Update.model_validate({
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": _now(),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "text": text,
        },
    })


def _callback_update(update_id: int, chat_id: int, user_id: int, data: str, text: str = "Карточка") -> Update:
    return Update.model_validate({
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "chat_instance": "ci",
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "data": data,
            "message": {"message_id": update_id, "date": _now(), "chat": {"id": chat_id, "type": "private"}, "text": text},
        },
    })


def _callbacks(sent: list[dict]) -> list[str]:
    return [str(d) for item in sent for row in (item.get("markup") or []) for d in (row or []) if d]


def _texts(sent: list[dict]) -> list[str]:
    return [str(m.get("text") or "") for m in sent if m.get("method") == "SendMessage"]


def _all_texts(sent: list[dict]) -> list[str]:
    return [str(m.get("text") or "") for m in sent if m.get("method") in ("SendMessage", "EditMessageText")]


def _find_callback(sent: list[dict], prefix: str) -> str:
    return next((d for d in _callbacks(sent) if d.startswith(prefix)), "")


class Harness:
    def __init__(self) -> None:
        self.fake = FakeSession()
        self.bot = Bot(token="42:TEST", session=self.fake)
        self.history: list[dict] = []
        self._saved: dict[str, object] = {}

    def __enter__(self) -> "Harness":
        self._saved = {
            "bot": bot_module.bot,
            "tg_admin": bot_module.TG_ADMIN_CHAT_ID,
            "throttle": bot_module.search_throttle,
            "ai_throttle": bot_module.ai_section.ai_throttle,
        }
        bot_module.bot = self.bot
        bot_module.TG_ADMIN_CHAT_ID = ADMIN_CHAT_ID
        bot_module.search_throttle = ChatThrottle(per_minute=1000)
        bot_module.ai_section.ai_throttle = ChatThrottle(per_minute=1000)
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        bot_module.bot = self._saved["bot"]
        bot_module.TG_ADMIN_CHAT_ID = self._saved["tg_admin"]
        bot_module.search_throttle = self._saved["throttle"]
        bot_module.ai_section.ai_throttle = self._saved["ai_throttle"]

    async def feed(self, update: Update) -> list[dict]:
        self.fake.sent.clear()
        await bot_module.dp.feed_update(self.bot, update)
        snapshot = list(self.fake.sent)
        self.history.extend(snapshot)
        return snapshot


async def _db_scalar(sql: str, params: dict | None = None):
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        return (await conn.execute(sql_text(sql), params or {})).scalar()


async def _db_scalar_row(sql: str, params: dict | None = None):
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        return (await conn.execute(sql_text(sql), params or {})).first()


async def _db_exec(sql: str, params: dict | None = None) -> None:
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.begin() as conn:
        await conn.execute(sql_text(sql), params or {})


async def _llm_budget_snapshot() -> dict[str, str]:
    import redis.asyncio as aioredis
    from app.config import settings

    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    snap: dict[str, str] = {}
    try:
        async for key in client.scan_iter(match="llm_budget:*"):
            snap[str(key)] = str(await client.get(key) or "")
    finally:
        await (getattr(client, "aclose", None) or client.close)()
    return snap


def _test_user_rl_targets(user_ids: tuple[int, ...] = TEST_USER_IDS) -> tuple[list[str], list[str]]:
    exact_keys: list[str] = []
    scan_patterns: list[str] = []
    for uid in user_ids:
        raw_token = bot_common.user_cookie_token(uid)
        tok16 = hashlib.sha256(raw_token.encode()).hexdigest()[:16]
        tok64 = hashlib.sha256(raw_token.encode()).hexdigest()
        dbl16 = hashlib.sha256(tok64.encode()).hexdigest()[:16]
        pseudo_ip = bot_common.user_pseudo_ip(uid)
        rk_tok = "rk:" + hashlib.sha256(f"reports:{raw_token}".encode()).hexdigest()[:32]
        rk_ip = "rk:" + hashlib.sha256(f"reports:{pseudo_ip}".encode()).hexdigest()[:32]
        tg_hash = hashlib.sha256(str(uid).encode()).hexdigest()
        tg_subj16 = hashlib.sha256(f"tg:{uid}".encode()).hexdigest()[:16]
        for w in ("w", "d"):
            exact_keys.extend((
                f"rl:ugc:reports:{w}:report:{rk_tok}", f"rl:ugc:reports:{w}:report:{rk_ip}",
                f"rl:ugc:reports:{w}:ip:{pseudo_ip}", f"rl:ugc:reports:{w}:tgip:{pseudo_ip}",
                f"rl:ugc:upload:{w}:user:{tok64}", f"rl:ugc:upload:{w}:tg:{uid}",
                f"rl:ugc:upload:{w}:tg:{tg_hash}", f"rl:ugc:upload:{w}:ip:{pseudo_ip}",
                f"rl:ugc:upload:{w}:tgip:{pseudo_ip}",
            ))
        for ns in _FIXED_RL_NAMESPACES:
            scan_patterns.extend((
                f"rl:{ns}:tok:{tok16}:*", f"rl:{ns}:tok:{dbl16}:*",
                f"rl:{ns}:tgusr:{tg_subj16}:*", f"rl:{ns}:ip:{pseudo_ip}:*", f"rl:{ns}:tgip:{pseudo_ip}:*",
            ))
        for ns in _MINUTE_RL_NAMESPACES:
            scan_patterns.extend((f"rl:{ns}:ipm:{pseudo_ip}:*", f"rl:{ns}:tgip:{pseudo_ip}:*", f"rl:{ns}:usr:{tg_subj16}:*"))
    return list(dict.fromkeys(exact_keys)), list(dict.fromkeys(scan_patterns))


async def _snapshot_daily_counters() -> dict[str, int | None]:
    import redis.asyncio as aioredis

    from app.config import settings

    day_bucket = datetime.now(timezone.utc).strftime("%Y%m%d")
    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    snapshot: dict[str, int | None] = {}
    try:
        for ns in _DAILY_SNAPSHOT_NAMESPACES:
            key = f"rl:{ns}:day:{day_bucket}"
            raw = await client.get(key)
            snapshot[key] = int(raw) if raw is not None else None
    finally:
        close = getattr(client, "aclose", None) or getattr(client, "close")
        await close()
    return snapshot


async def _reset_rate_limits(
    user_ids: tuple[int, ...] = TEST_USER_IDS,
    *,
    daily_snapshot: dict[str, int | None] | None = None,
) -> int:
    import redis.asyncio as aioredis

    from app.config import settings

    exact_keys, scan_patterns = _test_user_rl_targets(user_ids)
    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    removed = 0
    try:
        if exact_keys:
            removed += int(await client.delete(*exact_keys))
        for pattern in scan_patterns:
            async for key in client.scan_iter(match=pattern):
                removed += int(await client.delete(key))
        if daily_snapshot:
            for key, prev_value in daily_snapshot.items():
                cur_raw = await client.get(key)
                if cur_raw is None:
                    continue
                if prev_value is None:
                    removed += int(await client.delete(key))
                elif int(cur_raw) > prev_value:
                    await client.set(key, str(prev_value), keepttl=True)
    finally:
        close = getattr(client, "aclose", None) or getattr(client, "close")
        await close()
    return removed


def _token_hash(user_id: int) -> str:
    return hashlib.sha256(bot_common.user_cookie_token(user_id).encode()).hexdigest()


async def _baseline() -> dict:
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        row = (await conn.execute(sql_text("select downloads, views, moderation_status from materials where id = :id"), {"id": SMALL_MATERIAL_ID})).first()
        max_review = (await conn.execute(sql_text("select coalesce(max(id), 0) from teacher_reviews"))).scalar()
        max_report = (await conn.execute(sql_text("select coalesce(max(id), 0) from user_reports"))).scalar()
        reviews_count = (await conn.execute(sql_text("select coalesce(reviews_count, 0) from teachers where id = :id"), {"id": TEACHER_ID})).scalar()
    return {
        "downloads": int(row[0] or 0) if row else 0,
        "views": int(row[1] or 0) if row else 0,
        "moderation_status": str(row[2] or "approved") if row else "approved",
        "max_review_id": int(max_review or 0),
        "max_report_id": int(max_report or 0),
        "teacher_reviews_count": int(reviews_count or 0),
        "token_hashes": [_token_hash(USER_ID), _token_hash(USER2_ID)],
        "daily_rl": await _snapshot_daily_counters(),
    }


async def _cleanup(base: dict) -> list[str]:
    notes: list[str] = []
    await _db_exec(
        "update materials set downloads = :d, views = :v, moderation_status = :s where id = :id",
        {"d": base["downloads"], "v": base["views"], "s": base["moderation_status"], "id": SMALL_MATERIAL_ID},
    )
    await _db_exec("delete from teacher_reviews where id > :m and source_url = 'bot:review'", {"m": base["max_review_id"]})
    await _db_exec("update teachers set reviews_count = :c where id = :id", {"c": base["teacher_reviews_count"], "id": TEACHER_ID})
    await _db_exec("delete from user_reports where id > :m and material_id = :mid", {"m": base["max_report_id"], "mid": SMALL_MATERIAL_ID})
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        thread_ids = [int(r[0]) for r in (await conn.execute(sql_text("select id from threads where title like :p"), {"p": THREAD_PREFIX + "%"})).all()]
    for tid in thread_ids:
        await _db_exec("delete from posts where thread_id = :id", {"id": tid})
        await _db_exec("delete from threads where id = :id", {"id": tid})
    for token_hash in base["token_hashes"]:
        await _db_exec("delete from anon_favorites where user_token_hash = :h", {"h": token_hash})
        await _db_exec("delete from anon_profiles where user_token_hash = :h", {"h": token_hash})
        await _db_exec("delete from anonymous_users where token_hash = :h", {"h": token_hash})
    leftovers = int(await _db_scalar("select count(*) from threads where title like :p", {"p": THREAD_PREFIX + "%"}) or 0)
    bot_reviews = int(await _db_scalar("select count(*) from teacher_reviews where id > :m and source_url = 'bot:review'", {"m": base["max_review_id"]}) or 0)
    test_reports = int(await _db_scalar("select count(*) from user_reports where id > :m and material_id = :mid", {"m": base["max_report_id"], "mid": SMALL_MATERIAL_ID}) or 0)
    test_users = int(await _db_scalar("select count(*) from anonymous_users where token_hash = any(:hashes)", {"hashes": base["token_hashes"]}) or 0)
    if leftovers or bot_reviews or test_reports or test_users:
        notes.append(f"leftovers threads={leftovers} reviews={bot_reviews} reports={test_reports} users={test_users}")
    removed = await _reset_rate_limits(daily_snapshot=base.get("daily_rl"))
    notes.append(f"rl_removed={removed}")
    return notes


async def _first_group_with_subjects() -> tuple[int, str, int]:
    gid = await _db_scalar(
        "select g.id from study_groups g join group_subject_teachers gst "
        "on gst.group_id = g.id group by g.id order by count(*) desc limit 1"
    )
    row = await _db_scalar_row(
        "select id, code, institute_id from study_groups where id = :id", {"id": int(gid)}
    )
    return int(row[0]), str(row[1]), int(row[2])


async def _scenario_part1() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))

    counter = {"v": 1}

    def nxt() -> int:
        counter["v"] += 1
        return counter["v"] - 1

    await _reset_rate_limits()
    base = await _baseline()
    llm_before = await _llm_budget_snapshot()
    cleanup_notes: list[str] = []
    async with httpx.AsyncClient(base_url=API_BASE, trust_env=False, timeout=30) as client:
        inst_list = (await client.get("/structure/institutes")).json()
        top_inst = max(inst_list, key=lambda i: int(i.get("materials_count") or 0))
        top_inst_id = int(top_inst["id"])
        group_id, _group_code, group_inst_id = await _first_group_with_subjects()
        material_small = (await client.get(f"/materials/{SMALL_MATERIAL_ID}")).json()
        small_file = (material_small.get("files") or [{}])[0]
    try:
        with Harness() as h:
            # === 1. /start (STUDENT DUMP + 2-рядная Reply + инлайн-хаб) ===
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/start"))
            texts = _texts(sent)
            kb_rows = next((m.get("reply_keyboard") for m in sent if m.get("reply_keyboard")), None)
            expected_rows = [
                [bot_common.BTN_LIBRARY, bot_common.BTN_TREE, bot_common.BTN_AI],
                [bot_common.BTN_TEACHERS, bot_common.BTN_UPLOAD, bot_common.BTN_CABINET],
            ]
            hub_cbs = _callbacks(sent)
            add(
                "start_main_menu_keyboard",
                any("STUDENT DUMP" in t for t in texts)
                and kb_rows == expected_rows
                and any(cb.startswith("lb:") for cb in hub_cbs)
                and "cb:grp" in hub_cbs,
                f"rows={kb_rows} texts={texts[:2]} cbs={hub_cbs[:6]}",
            )
            h.fake.sent.clear()
            commands_ok = await bot_module.setup_bot_commands(h.bot)
            cmd_calls = [m for m in h.fake.sent if m.get("method") == "SetMyCommands"]
            cmd_names = cmd_calls[0].get("commands") if cmd_calls else []
            expected_cmds = [
                "start", "tree", "library", "ai", "teachers",
                "forum", "upload", "cabinet", "settings", "cancel",
            ]
            add("set_my_commands", commands_ok and cmd_names == expected_cmds, f"commands={cmd_names}")

            # === 2. Дерево МАИ ==============================================
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_TREE))
            cbs = _callbacks(sent)
            add(
                "tree_institutes",
                any("Дерево МАИ" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:c:") for cb in cbs)
                and any(cb.startswith("tr:gq") for cb in cbs),
                f"cbs={cbs[:6]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tr:c:{group_inst_id}:1:0"))
            add(
                "tree_institute_groups",
                any(("Институт" in t or "ПИШ" in t) for t in _all_texts(sent))
                and any(cb.startswith("tr:s:") for cb in _callbacks(sent)),
                str(_all_texts(sent))[:200],
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tr:s:{group_id}:1"))
            add(
                "tree_group_subjects",
                any("Группа" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:sb:") for cb in _callbacks(sent)),
                str(_all_texts(sent))[:200],
            )
            subj_cb = _find_callback(sent, "tr:sb:")
            sid = int(subj_cb.split(":")[-1]) if subj_cb else 0
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, subj_cb))
            cbs = _callbacks(sent)
            add(
                "tree_subject_card",
                bool(subj_cb)
                and any("Материалов:" in t and "Преподавателей:" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:sm:") or cb == "tr:up" for cb in cbs)
                and any(cb.startswith("tr:st:") for cb in cbs)
                and any(cb.startswith("tr:fs:") for cb in cbs),
                f"subj={subj_cb} cbs={cbs[:6]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tr:sm:{group_id}:{sid}:1"))
            add("tree_subject_materials", any("Материалы:" in t for t in _all_texts(sent)), str(_all_texts(sent))[:200])
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tr:st:{group_id}:{sid}:1"))
            st_texts = _all_texts(sent)
            add(
                "tree_subject_teachers",
                any("Преподаватели:" in t and "Всего:" in t for t in st_texts)
                and (any(cb.startswith("tc:v:") for cb in _callbacks(sent)) or any("Всего: 0" in t for t in st_texts)),
                f"texts={st_texts[:1]} cbs={_callbacks(sent)[:3]}",
            )

            # === 3. Библиотека ([1]..[5], 8-сегментные cb, скачивание, жалоба) ===
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_LIBRARY))
            texts = _all_texts(sent)
            cbs = _callbacks(sent)
            add(
                "library_list_and_filters",
                any("Библиотека материалов" in t for t in texts)
                and any("Найдено:" in t for t in texts)
                and any(cb.startswith("lb:fi:") for cb in cbs)
                and any(cb.startswith("lb:fc:") for cb in cbs)
                and any(cb.startswith("lb:fs:") for cb in cbs)
                and any(cb.startswith("lb:ft:") for cb in cbs)
                and any(cb.startswith("lb:fo:") for cb in cbs)
                and any(cb.startswith("lb:q:") for cb in cbs)
                and "lb:p:2:0:0:0:a:c" in cbs
                and any(cb.startswith("mt:") for cb in cbs),
                f"cbs={cbs[:10]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "lb:fs:1:0:0:0:a:c"))
            fs_texts = _all_texts(sent)
            match = re.search(r"всего (\d+)", " ".join(fs_texts))
            subjects_total = int(match.group(1)) if match else 0
            add(
                "library_subjects_with_materials_only",
                50 <= subjects_total <= 200 and any(cb.startswith("lb:ss:") for cb in _callbacks(sent)),
                f"subjects={subjects_total} texts={fs_texts[:1]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"lb:si:{top_inst_id}:0:0:a:c"))
            add(
                "library_institute_filter",
                any("Найдено:" in t for t in _all_texts(sent))
                and any(cb.startswith("mt:") for cb in _callbacks(sent)),
                str(_all_texts(sent))[:200],
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "lb:p:2:0:0:0:a:c"))
            add("library_pagination", any("стр. 2/" in t for t in _all_texts(sent)), str(_all_texts(sent))[:160])

            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"mt:{SMALL_MATERIAL_ID}"))
            cbs = _callbacks(sent)
            add(
                "material_card",
                any("Файлы (" in t for t in _all_texts(sent))
                and any(cb.startswith(f"mt:d:{SMALL_MATERIAL_ID}:") for cb in cbs)
                and f"mt:f:{SMALL_MATERIAL_ID}" in cbs
                and f"mt:r:{SMALL_MATERIAL_ID}" in cbs,
                f"cbs={cbs[:6]}",
            )
            download_cb = _find_callback(sent, f"mt:d:{SMALL_MATERIAL_ID}:")
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, download_cb))
            docs = [m for m in sent if m.get("method") == "SendDocument"]
            doc = docs[0].get("document") if docs else None
            add(
                "material_download_to_chat",
                len(docs) == 1
                and bool(doc)
                and doc.get("size") == int(small_file.get("size") or 0)
                and doc.get("filename") == small_file.get("filename"),
                f"docs={docs[:1]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"mt:{BIG_MATERIAL_ID}"))
            big_cb = _find_callback(sent, f"mt:d:{BIG_MATERIAL_ID}:")
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, big_cb))
            big_texts = _all_texts(sent)
            add(
                "material_big_file_link_fallback",
                bool(big_cb)
                and not any(m.get("method") == "SendDocument" for m in sent)
                and any("больше 45 МБ" in t for t in big_texts)
                and any("/api/materials/download/" in t for t in big_texts)
                and any(f"/m/{BIG_MATERIAL_ID}" in t for t in big_texts),
                f"cbs={big_cb}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"mt:rp:{SMALL_MATERIAL_ID}:brk"))
            answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
            reports_created = int(
                await _db_scalar(
                    "select count(*) from user_reports where id > :m and material_id = :mid",
                    {"m": base["max_report_id"], "mid": SMALL_MATERIAL_ID},
                )
                or 0
            )
            add(
                "material_report_auto_triage",
                reports_created >= 1
                and any("Жалоба" in t for t in _all_texts(sent))
                and bool(answers),
                f"reports={reports_created}",
            )
    finally:
        cleanup_notes.extend(await _cleanup(base))
        await _reset_rate_limits()
    llm_after = await _llm_budget_snapshot()
    add("llm_budget_zero_delta", llm_before == llm_after, f"before={llm_before} after={llm_after}")
    add("cleanup_no_leftovers", not any(n.startswith("leftovers") for n in cleanup_notes), "; ".join(cleanup_notes))
    return results


def main() -> int:
    results = asyncio.run(_scenario_part1())
    failed = 0
    for name, ok, detail in results:
        if ok:
            print(f"OK   {name}")
        else:
            failed += 1
            print(f"FAIL {name}: {detail}")
    print(f"ИТОГ (Part 1): {'OK' if not failed else 'FAIL'} ({len(results)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
