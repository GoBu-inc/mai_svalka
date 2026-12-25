"""Пакет F2: Telegram-бот — карманный двойник сайта (живой прогон на Dispatcher).

Запуск: `docker compose exec -T backend python -m tests.test_packf2_bot_parity`

Исходящие вызовы Telegram мокаются (`FakeSession`), HTTP к `backend` — настоящие.
После прогона тест убирает за собой БД, Redis-лимиты и профили тестовых пользователей.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from datetime import datetime, timezone

import httpx
from aiogram import Bot, types
from aiogram.client.session.base import BaseSession
from aiogram.types import Update

import app.bot as bot_module
from app.bot_routers import common as bot_common
from app.bot_routers import library as library_section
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
            doc_info = {
                "filename": getattr(document, "filename", None),
                "size": doc_size,
            }
        commands = getattr(method, "commands", None)
        command_names = (
            [getattr(command, "command", None) for command in commands] if commands else None
        )
        self.sent.append(
            {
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
            }
        )
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="TestBot", username="test_bot")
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

    async def close(self) -> None:  # noqa: D102
        return None


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _message_update(update_id: int, chat_id: int, user_id: int, text: str) -> Update:
    return Update.model_validate(
        {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "date": _now(),
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
                "text": text,
            },
        }
    )


def _callback_update(
    update_id: int, chat_id: int, user_id: int, data: str, text: str = "Карточка"
) -> Update:
    return Update.model_validate(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "chat_instance": "ci",
                "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
                "data": data,
                "message": {
                    "message_id": update_id,
                    "date": _now(),
                    "chat": {"id": chat_id, "type": "private"},
                    "text": text,
                },
            },
        }
    )


def _callbacks(sent: list[dict]) -> list[str]:
    result: list[str] = []
    for item in sent:
        for row in item.get("markup") or []:
            for data in row or []:
                if data:
                    result.append(str(data))
    return result


def _texts(sent: list[dict]) -> list[str]:
    return [str(m.get("text") or "") for m in sent if m.get("method") == "SendMessage"]


def _all_texts(sent: list[dict]) -> list[str]:
    return [
        str(m.get("text") or "")
        for m in sent
        if m.get("method") in ("SendMessage", "EditMessageText")
    ]


def _find_callback(sent: list[dict], prefix: str) -> str:
    for data in _callbacks(sent):
        if data.startswith(prefix):
            return data
    return ""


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


# --- БД/Redis-помощники -----------------------------------------------------
async def _db_scalar(sql: str, params: dict | None = None):
    from sqlalchemy import text as sql_text

    from app.db import engine

    async with engine.connect() as conn:
        return (await conn.execute(sql_text(sql), params or {})).scalar()


async def _db_exec(sql: str, params: dict | None = None) -> None:
    from sqlalchemy import text as sql_text

    from app.db import engine

    async with engine.begin() as conn:
        await conn.execute(sql_text(sql), params or {})


def _test_user_rl_targets(
    user_ids: tuple[int, ...] = TEST_USER_IDS,
) -> tuple[list[str], list[str]]:
    """Точные ключи и персональные шаблоны `rl:*` только тестовых пользователей."""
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

        for window in ("w", "d"):
            exact_keys.extend(
                (
                    f"rl:ugc:reports:{window}:report:{rk_tok}",
                    f"rl:ugc:reports:{window}:report:{rk_ip}",
                    f"rl:ugc:reports:{window}:ip:{pseudo_ip}",
                    f"rl:ugc:reports:{window}:tgip:{pseudo_ip}",
                    f"rl:ugc:upload:{window}:user:{tok64}",
                    f"rl:ugc:upload:{window}:tg:{uid}",
                    f"rl:ugc:upload:{window}:tg:{tg_hash}",
                    f"rl:ugc:upload:{window}:ip:{pseudo_ip}",
                    f"rl:ugc:upload:{window}:tgip:{pseudo_ip}",
                )
            )
        for ns in _FIXED_RL_NAMESPACES:
            scan_patterns.append(f"rl:{ns}:tok:{tok16}:*")
            scan_patterns.append(f"rl:{ns}:tok:{dbl16}:*")
            scan_patterns.append(f"rl:{ns}:tgusr:{tg_subj16}:*")
            scan_patterns.append(f"rl:{ns}:ip:{pseudo_ip}:*")
            scan_patterns.append(f"rl:{ns}:tgip:{pseudo_ip}:*")
        for ns in _MINUTE_RL_NAMESPACES:
            scan_patterns.append(f"rl:{ns}:ipm:{pseudo_ip}:*")
            scan_patterns.append(f"rl:{ns}:tgip:{pseudo_ip}:*")
            scan_patterns.append(f"rl:{ns}:usr:{tg_subj16}:*")
    return list(dict.fromkeys(exact_keys)), list(dict.fromkeys(scan_patterns))


async def _snapshot_daily_counters() -> dict[str, int | None]:
    """Снимок суточных счётчиков только тех namespace, которые реально трогает тест.

    `rl:ai:day:*` не читается и не изменяется никогда (W0-03, P2-32).
    """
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
    """Удаляет строго ключи `rl:*` тестовых пользователей и откатывает дельту дневных ключей."""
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


# --- Базовая точка и уборка -------------------------------------------------
async def _baseline() -> dict:
    from sqlalchemy import text as sql_text

    from app.db import engine

    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sql_text(
                    "select downloads, views, moderation_status from materials where id = :id"
                ),
                {"id": SMALL_MATERIAL_ID},
            )
        ).first()
        max_review = (
            await conn.execute(sql_text("select coalesce(max(id), 0) from teacher_reviews"))
        ).scalar()
        max_report = (
            await conn.execute(sql_text("select coalesce(max(id), 0) from user_reports"))
        ).scalar()
        reviews_count = (
            await conn.execute(
                sql_text("select coalesce(reviews_count, 0) from teachers where id = :id"),
                {"id": TEACHER_ID},
            )
        ).scalar()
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
        {
            "d": base["downloads"],
            "v": base["views"],
            "s": base["moderation_status"],
            "id": SMALL_MATERIAL_ID,
        },
    )
    await _db_exec(
        "delete from teacher_reviews where id > :m and source_url = 'bot:review'",
        {"m": base["max_review_id"]},
    )
    await _db_exec(
        "update teachers set reviews_count = :c where id = :id",
        {"c": base["teacher_reviews_count"], "id": TEACHER_ID},
    )
    await _db_exec(
        "delete from user_reports where id > :m and material_id = :mid",
        {"m": base["max_report_id"], "mid": SMALL_MATERIAL_ID},
    )
    from sqlalchemy import text as sql_text

    from app.db import engine

    async with engine.connect() as conn:
        thread_ids = [
            int(r[0])
            for r in (
                await conn.execute(
                    sql_text("select id from threads where title like :p"),
                    {"p": THREAD_PREFIX + "%"},
                )
            ).all()
        ]
    for tid in thread_ids:
        await _db_exec("delete from posts where thread_id = :id", {"id": tid})
        await _db_exec("delete from threads where id = :id", {"id": tid})
    for token_hash in base["token_hashes"]:
        await _db_exec(
            "delete from anon_favorites where user_token_hash = :h", {"h": token_hash}
        )
        await _db_exec(
            "delete from anon_profiles where user_token_hash = :h", {"h": token_hash}
        )
        await _db_exec(
            "delete from anonymous_users where token_hash = :h", {"h": token_hash}
        )
    # Остатки
    leftovers = int(
        await _db_scalar(
            "select count(*) from threads where title like :p", {"p": THREAD_PREFIX + "%"}
        )
        or 0
    )
    bot_reviews = int(
        await _db_scalar(
            "select count(*) from teacher_reviews where id > :m and source_url = 'bot:review'",
            {"m": base["max_review_id"]},
        )
        or 0
    )
    test_reports = int(
        await _db_scalar(
            "select count(*) from user_reports where id > :m and material_id = :mid",
            {"m": base["max_report_id"], "mid": SMALL_MATERIAL_ID},
        )
        or 0
    )
    test_users = int(
        await _db_scalar(
            "select count(*) from anonymous_users where token_hash = any(:hashes)",
            {"hashes": base["token_hashes"]},
        )
        or 0
    )
    if leftovers or bot_reviews or test_reports or test_users:
        notes.append(
            f"leftovers threads={leftovers} reviews={bot_reviews} "
            f"reports={test_reports} users={test_users}"
        )
    removed = await _reset_rate_limits(daily_snapshot=base.get("daily_rl"))
    notes.append(f"rl_removed={removed}")
    return notes


async def _db_scalar_row(sql: str, params: dict | None = None):
    from sqlalchemy import text as sql_text

    from app.db import engine

    async with engine.connect() as conn:
        return (await conn.execute(sql_text(sql), params or {})).first()


async def _first_group_with_subjects() -> tuple[int, str, int]:
    """Группа с предметами (id, code, institute_id) для навигации по дереву."""
    gid = await _db_scalar(
        "select g.id from study_groups g join group_subject_teachers gst "
        "on gst.group_id = g.id group by g.id order by count(*) desc limit 1"
    )
    row = await _db_scalar_row(
        "select id, code, institute_id from study_groups where id = :id", {"id": int(gid)}
    )
    return int(row[0]), str(row[1]), int(row[2])


async def _scenario() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))

    counter = {"v": 1}

    def nxt() -> int:
        counter["v"] += 1
        return counter["v"] - 1

    await _reset_rate_limits()
    base = await _baseline()
    cleanup_notes: list[str] = []
    async with httpx.AsyncClient(base_url=API_BASE, trust_env=False, timeout=30) as client:
        inst_list = (await client.get("/structure/institutes")).json()
        top_inst = max(inst_list, key=lambda i: int(i.get("materials_count") or 0))
        top_inst_id = int(top_inst["id"])
        group_id, group_code, group_inst_id = await _first_group_with_subjects()
        material_small = (await client.get(f"/materials/{SMALL_MATERIAL_ID}")).json()
        small_file = (material_small.get("files") or [{}])[0]
    try:
        with Harness() as h:
            # === 1. /start, нижнее меню, set_my_commands ====================
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/start"))
            texts = _texts(sent)
            kb_rows = next(
                (m.get("reply_keyboard") for m in sent if m.get("reply_keyboard")), None
            )
            expected_rows = [
                [bot_common.BTN_TREE, bot_common.BTN_LIBRARY],
                [bot_common.BTN_AI, bot_common.BTN_TEACHERS],
                [bot_common.BTN_FORUM, bot_common.BTN_UPLOAD],
                [bot_common.BTN_CABINET, bot_common.BTN_SEARCH],
            ]
            add(
                "start_main_menu_keyboard",
                len(texts) == 1
                and "Студенческого хаба" in texts[0]
                and kb_rows == expected_rows,
                f"rows={kb_rows} texts={texts[:1]}",
            )
            h.fake.sent.clear()
            commands_ok = await bot_module.setup_bot_commands(h.bot)
            cmd_calls = [m for m in h.fake.sent if m.get("method") == "SetMyCommands"]
            cmd_names = cmd_calls[0].get("commands") if cmd_calls else []
            expected_cmds = [
                "start", "tree", "library", "ai", "teachers",
                "forum", "upload", "cabinet", "settings", "cancel",
            ]
            add(
                "set_my_commands",
                commands_ok and cmd_names == expected_cmds,
                f"commands={cmd_names}",
            )

            # === 2. 🌳 Дерево МАИ ===========================================
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_TREE)
            )
            cbs = _callbacks(sent)
            add(
                "tree_institutes",
                any("Дерево МАИ" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:c:") for cb in cbs),
                f"cbs={cbs[:4]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tr:c:{group_inst_id}:1:0")
            )
            add(
                "tree_institute_groups",
                any("Институт №" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:s:") for cb in _callbacks(sent)),
                str(_all_texts(sent))[:200],
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tr:s:{group_id}:1")
            )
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
                and any(cb.startswith("tr:sm:") for cb in cbs)
                and any(cb.startswith("tr:st:") for cb in cbs),
                f"subj={subj_cb} cbs={cbs[:4]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tr:sm:{group_id}:{sid}:1")
            )
            add(
                "tree_subject_materials",
                any("Материалы:" in t for t in _all_texts(sent)),
                str(_all_texts(sent))[:200],
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tr:st:{group_id}:{sid}:1")
            )
            st_texts = _all_texts(sent)
            add(
                "tree_subject_teachers",
                any("Преподаватели:" in t and "Всего:" in t for t in st_texts)
                and (
                    any(cb.startswith("tc:v:") for cb in _callbacks(sent))
                    or any("Всего: 0" in t for t in st_texts)
                ),
                f"texts={st_texts[:1]} cbs={_callbacks(sent)[:3]}",
            )

            # === 3. 📚 Библиотека, карточка, скачивание, жалоба ==============
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_LIBRARY)
            )
            texts = _all_texts(sent)
            cbs = _callbacks(sent)
            add(
                "library_list_and_filters",
                any("Библиотека материалов" in t for t in texts)
                and any("Найдено:" in t for t in texts)
                and any(cb.startswith("lb:fi:") for cb in cbs)
                and any(cb.startswith("lb:fs:") for cb in cbs)
                and any(cb.startswith("lb:ft:") for cb in cbs)
                and any(cb.startswith("lb:q:") for cb in cbs)
                and "lb:p:2:0:0:a" in cbs,
                f"cbs={cbs[:8]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, "lb:fs:1:0:0:a")
            )
            fs_texts = _all_texts(sent)
            match = re.search(r"всего (\d+)", " ".join(fs_texts))
            subjects_total = int(match.group(1)) if match else 0
            add(
                "library_subjects_with_materials_only",
                50 <= subjects_total <= 150
                and any(cb.startswith("lb:ss:") for cb in _callbacks(sent)),
                f"subjects={subjects_total} texts={fs_texts[:1]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"lb:si:{top_inst_id}:0:a")
            )
            add(
                "library_institute_filter",
                any("Найдено:" in t for t in _all_texts(sent))
                and any(cb.startswith("mt:") for cb in _callbacks(sent)),
                str(_all_texts(sent))[:200],
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, "lb:p:2:0:0:a")
            )
            add(
                "library_pagination",
                any("стр. 2/" in t for t in _all_texts(sent)),
                str(_all_texts(sent))[:160],
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"mt:{SMALL_MATERIAL_ID}")
            )
            cbs = _callbacks(sent)
            card_texts = _all_texts(sent)
            add(
                "material_card",
                any("Файлы (" in t for t in card_texts)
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
                f"docs={docs[:1]} expected={small_file.get('size')}/{small_file.get('filename')}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"mt:{BIG_MATERIAL_ID}")
            )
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
                f"cbs={big_cb} texts={big_texts[:1]}",
            )
            sent = await h.feed(
                _callback_update(
                    nxt(), CHAT_ID, USER_ID, f"mt:rp:{SMALL_MATERIAL_ID}:brk"
                )
            )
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
                f"reports={reports_created} texts={_all_texts(sent)[:1]}",
            )

            # === 4. 🤖 ИИ-поиск =============================================
            real_api_get = bot_common.api_get
            ai_calls = {"count": 0}

            async def _ai_guard_get(
                path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT
            ):
                if path == "/search/ai":
                    ai_calls["count"] += 1
                return await real_api_get(
                    path, user_id=user_id, params=params, timeout=timeout
                )

            bot_common.api_get = _ai_guard_get
            try:
                sent = await h.feed(
                    _message_update(nxt(), CHAT_ID, USER_ID, "/ai сука блядь")
                )
            finally:
                bot_common.api_get = real_api_get
            add(
                "ai_prohibited_zero_llm_calls",
                ai_calls["count"] == 0
                and any("🚫" in t for t in _all_texts(sent))
                and not any("⏳" in t for t in _texts(sent)),
                f"calls={ai_calls['count']} texts={_texts(sent)[:1]}",
            )

            ai_payload = {
                "answer": "Ответ по закону Ома: U = I·R <b> & <script>",
                "sources": ["homework 05 pillow recurs"],
                "source_items": [
                    {"id": SMALL_MATERIAL_ID, "title": "homework 05 pillow recurs"}
                ],
                "teachers": [{"id": TEACHER_ID, "full_name": "Иванов И.И."}],
                "knowledge_articles": [],
                "context_fallback": "global",
            }
            mocked_calls = {"n": 0}

            async def _ai_mock_get(
                path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT
            ):
                if path == "/search/ai":
                    mocked_calls["n"] += 1
                    return httpx.Response(200, json=ai_payload)
                return await real_api_get(
                    path, user_id=user_id, params=params, timeout=timeout
                )

            bot_common.api_get = _ai_mock_get
            try:
                sent = await h.feed(
                    _message_update(
                        nxt(), CHAT_ID, USER_ID, "/ai закон ома для участка цепи"
                    )
                )
            finally:
                bot_common.api_get = real_api_get
            ai_texts = _all_texts(sent)
            answer_text = next(
                (t for t in ai_texts if "ИИ-поиск" in t and "закон ома" in t.lower()), ""
            )
            add(
                "ai_answer_mocked_with_source_buttons",
                mocked_calls["n"] == 1
                and any("⏳ Ищу в базе" in t for t in _texts(sent))
                and "&lt;b&gt; &amp; &lt;script&gt;" in answer_text
                and f"mt:{SMALL_MATERIAL_ID}" in _callbacks(sent)
                and f"tc:v:{TEACHER_ID}" in _callbacks(sent),
                f"calls={mocked_calls['n']} texts={ai_texts[:2]}",
            )

            async def _ai_429_get(
                path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT
            ):
                if path == "/search/ai":
                    return httpx.Response(
                        429,
                        json={"detail": "Слишком много запросов к ИИ."},
                        headers={"Retry-After": "120"},
                    )
                return await real_api_get(
                    path, user_id=user_id, params=params, timeout=timeout
                )

            bot_common.api_get = _ai_429_get
            try:
                sent = await h.feed(
                    _message_update(nxt(), CHAT_ID, USER_ID, "/ai физика")
                )
            finally:
                bot_common.api_get = real_api_get
            add(
                "ai_429_handled",
                any("Лимит запросов к ИИ" in t for t in _all_texts(sent)),
                str(_all_texts(sent)[:2])[:200],
            )

            # === 5. 👨‍🏫 Преподаватели ========================================
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tc:v:{TEACHER_ID}")
            )
            card_texts = _all_texts(sent)
            cbs = _callbacks(sent)
            add(
                "teacher_card",
                any("Кафедра" in t for t in card_texts)
                and f"tc:rv:{TEACHER_ID}:1" in cbs
                and f"tc:wr:{TEACHER_ID}" in cbs,
                f"texts={card_texts[:1]} cbs={cbs[:5]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rv:{TEACHER_ID}:1")
            )
            review_texts = _all_texts(sent)
            add(
                "teacher_reviews_no_email",
                any("Отзывы:" in t for t in review_texts)
                and not any(EMAIL_RE.search(t) for t in review_texts),
                str(review_texts[:1])[:220],
            )
            bot_reviews_before = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews "
                    "where source_url = 'bot:review' and id > :m",
                    {"m": base["max_review_id"]},
                )
                or 0
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:wr:{TEACHER_ID}"))
            await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rate:{TEACHER_ID}:5")
            )
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, "сука блядь отзыв о паре")
            )
            bot_reviews_after_reject = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews "
                    "where source_url = 'bot:review' and id > :m",
                    {"m": base["max_review_id"]},
                )
                or 0
            )
            add(
                "teacher_review_profanity_rejected",
                any("🚫" in t for t in _all_texts(sent))
                and bot_reviews_after_reject == bot_reviews_before,
                f"texts={_all_texts(sent)[:1]} count={bot_reviews_after_reject}",
            )
            review_marker = (
                f"QA-PackF2 отзыв {uuid.uuid4().hex[:6]}: понятные объяснения, "
                "хорошие лабораторные."
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:wr:{TEACHER_ID}"))
            await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rate:{TEACHER_ID}:5")
            )
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, review_marker)
            )
            created_reviews = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews where source_url = 'bot:review' "
                    "and id > :m and raw_text like :t",
                    {"m": base["max_review_id"], "t": "QA-PackF2%"},
                )
                or 0
            )
            add(
                "teacher_review_publish_ok",
                any("Отзыв опубликован" in t for t in _all_texts(sent))
                and created_reviews >= 1,
                f"reviews={created_reviews} texts={_all_texts(sent)[:1]}",
            )

            # === 6. 💬 Форум ================================================
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_FORUM)
            )
            add(
                "forum_threads_list",
                any("Студенческий форум" in t for t in _all_texts(sent))
                and "fr:new" in _callbacks(sent),
                f"cbs={_callbacks(sent)[:5]}",
            )
            thread_title = f"{THREAD_PREFIX} ветка {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, thread_title))
            sent = await h.feed(
                _message_update(
                    nxt(), CHAT_ID, USER_ID, "Нормальный вопрос по расписанию и лабораторным."
                )
            )
            created_cb = _find_callback(sent, "fr:v:")
            thread_id = int(created_cb.split(":")[2]) if created_cb else 0
            posts_count = int(
                await _db_scalar(
                    "select count(*) from posts where thread_id = :id", {"id": thread_id}
                )
                or 0
            )
            add(
                "forum_create_thread",
                any("Ветка создана" in t for t in _all_texts(sent))
                and bool(created_cb)
                and posts_count == 1,
                f"tid={thread_id} posts={posts_count} texts={_all_texts(sent)[:1]}",
            )
            await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"fr:r:{thread_id}")
            )
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, "Спасибо, ответ полезный!")
            )
            posts_after_reply = int(
                await _db_scalar(
                    "select count(*) from posts where thread_id = :id", {"id": thread_id}
                )
                or 0
            )
            add(
                "forum_create_reply",
                any("Ответ опубликован" in t for t in _all_texts(sent))
                and posts_after_reply == 2,
                f"posts={posts_after_reply} texts={_all_texts(sent)[:1]}",
            )
            bad_thread_title = f"{THREAD_PREFIX} мат {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bad_thread_title))
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, "сука блядь идиоты")
            )
            bad_created = int(
                await _db_scalar(
                    "select count(*) from threads where title = :t", {"t": bad_thread_title}
                )
                or 0
            )
            add(
                "forum_profanity_rejected_422",
                any("🚫" in t for t in _all_texts(sent)) and bad_created == 0,
                f"created={bad_created} texts={_all_texts(sent)[:1]}",
            )
            short_thread_title = f"{THREAD_PREFIX} ссылка {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, short_thread_title))
            sent = await h.feed(
                _message_update(
                    nxt(), CHAT_ID, USER_ID, "Смотри https://bit.ly/abc123 — там конспект."
                )
            )
            short_created = int(
                await _db_scalar(
                    "select count(*) from threads where title = :t",
                    {"t": short_thread_title},
                )
                or 0
            )
            add(
                "forum_shortener_rejected_422",
                any("🚫" in t for t in _all_texts(sent))
                and any("сокращател" in t for t in _all_texts(sent))
                and short_created == 0,
                f"created={short_created} texts={_all_texts(sent)[:1]}",
            )

            # === 7. 🎓 Кабинет: группа, избранное, изоляция ==================
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_CABINET)
            )
            add(
                "cabinet_screen",
                any("Личный кабинет" in t for t in _all_texts(sent))
                and any("не выбрана" in t for t in _all_texts(sent))
                and "cb:grp" in _callbacks(sent)
                and "cb:fav:1" in _callbacks(sent)
                and "cb:gm" in _callbacks(sent),
                f"cbs={_callbacks(sent)[:5]}",
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:grp"))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, group_code))
            setg_cb = _find_callback(sent, f"cb:setg:{group_id}")
            add(
                "cabinet_group_search",
                any("Группы по запросу" in t for t in _all_texts(sent))
                and bool(setg_cb or _find_callback(sent, "cb:setg:")),
                f"setg={setg_cb} texts={_all_texts(sent)[:1]}",
            )
            chosen_cb = setg_cb or _find_callback(sent, "cb:setg:")
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, chosen_cb))
            profile_resp = await bot_common.api_get("/me/profile", user_id=USER_ID)
            profile = profile_resp.json() if profile_resp.status_code == 200 else {}
            saved_group = (profile.get("group") or {}).get("id")
            add(
                "cabinet_group_saved",
                any("Группа сохранена" in str(m.get("text") or "") for m in sent)
                and any(
                    (profile.get("group") or {}).get("code", "") in t
                    for t in _all_texts(sent)
                )
                and saved_group is not None,
                f"saved_group={saved_group} texts={_all_texts(sent)[:1]}",
            )
            # Избранное: добавляем материал, проверяем список и изоляцию 2-го юзера.
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"mt:f:{SMALL_MATERIAL_ID}")
            )
            fav_profile = (
                await bot_common.api_get("/me/profile", user_id=USER_ID)
            ).json()
            fav_refs = [
                ref for ref in fav_profile.get("favorites") or []
                if ref.get("entity_type") == "material"
                and int(ref.get("entity_id") or 0) == SMALL_MATERIAL_ID
            ]
            user2_profile = (
                await bot_common.api_get("/me/profile", user_id=USER2_ID)
            ).json()
            user2_refs = [
                ref for ref in user2_profile.get("favorites") or []
                if ref.get("entity_type") == "material"
            ]
            add(
                "cabinet_favorite_add_and_isolation",
                bool(fav_refs)
                and not user2_refs
                and any(
                    "Добавлено в избранное" in str(m.get("text") or "") for m in sent
                ),
                f"favs={len(fav_refs)} user2={len(user2_refs)}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, "cb:fav:1")
            )
            fav_texts = _all_texts(sent)
            add(
                "cabinet_favorites_list",
                any("Моё избранное" in t for t in fav_texts)
                and any("homework 05 pillow recurs" in t for t in fav_texts)
                and f"mt:{SMALL_MATERIAL_ID}" in _callbacks(sent)
                and f"cb:fd:{SMALL_MATERIAL_ID}" in _callbacks(sent),
                f"texts={fav_texts[:1]} cbs={_callbacks(sent)[:5]}",
            )
            sent = await h.feed(
                _callback_update(nxt(), CHAT_ID, USER_ID, f"cb:fd:{SMALL_MATERIAL_ID}")
            )
            fav_profile_after = (
                await bot_common.api_get("/me/profile", user_id=USER_ID)
            ).json()
            fav_left = [
                ref for ref in fav_profile_after.get("favorites") or []
                if ref.get("entity_type") == "material"
            ]
            add(
                "cabinet_favorite_remove",
                not fav_left
                and any("Убрано из избранного" in str(m.get("text") or "") for m in sent),
                f"left={len(fav_left)}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:gm"))
            add(
                "cabinet_my_group_materials",
                any("Группа" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:sb:") for cb in _callbacks(sent)),
                str(_all_texts(sent)[:1])[:200],
            )

            # === 8. Переключение разделов из активного FSM ====================
            context = bot_module.dp.fsm.get_context(
                h.bot, chat_id=CHAT_ID, user_id=USER_ID
            )
            await context.set_state(bot_module.ai_section.AiStates.waiting_question)
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_LIBRARY)
            )
            state_after = await context.get_state()
            add(
                "fsm_menu_button_resets_state",
                state_after is None
                and any("Библиотека материалов" in t for t in _all_texts(sent))
                and not any("Слишком короткий вопрос" in t for t in _all_texts(sent)),
                f"state={state_after} texts={_all_texts(sent)[:1]}",
            )
            await context.set_state(bot_module.ai_section.AiStates.waiting_question)
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_AI)
            )
            state_after = await context.get_state()
            add(
                "fsm_menu_ai_button_opens_prompt",
                state_after == bot_module.ai_section.AiStates.waiting_question
                and any("ИИ-поиск по базе знаний" in t for t in _all_texts(sent)),
                f"state={state_after}",
            )
            await context.set_state(bot_module.teachers_section.TeacherStates.waiting_query)
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/cancel"))
            state_after = await context.get_state()
            add(
                "cancel_command_resets_state",
                state_after is None and any("отменено" in t for t in _all_texts(sent)),
                f"state={state_after}",
            )

            # === 9. Текстовый поиск + быстрые кнопки карточек =================
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "физика"))
            search_msgs = [
                m
                for m in sent
                if m.get("method") == "SendMessage"
                and "🔎 Поиск" in str(m.get("text") or "")
            ]
            search_cbs = _callbacks(search_msgs)
            add(
                "search_text_keeps_quick_card_buttons",
                len(search_msgs) == 1
                and bool(search_cbs)
                and all(cb.startswith("mt:") for cb in search_cbs),
                f"msgs={len(search_msgs)} cbs={search_cbs[:6]}",
            )

            # === 10. HTML-безопасность и лимиты callback_data =================
            esc_value = bot_common.esc("a<b>&c")
            long_chunks = bot_common.split_html_safe(
                bot_common.esc("a & b <c> " * 1500), 3700
            )
            chunks_ok = bool(long_chunks) and all(
                len(chunk) <= 3700 for chunk in long_chunks
            )
            for chunk in long_chunks:
                amp = chunk.rfind("&")
                if amp != -1 and ";" not in chunk[amp:]:
                    chunks_ok = False
            real_api_get2 = bot_common.api_get

            async def _special_get(
                path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT
            ):
                if path == "/materials/987654321":
                    return httpx.Response(
                        200,
                        json={
                            "id": 987654321,
                            "title": "Тест <script>& «кавычки»",
                            "description": "A < B & C > D",
                            "discipline": "Физика <&>",
                            "institute": "И1 & Ко",
                            "teacher": "Иванов <И.И.>",
                            "type": "lab",
                            "files": [
                                {
                                    "id": 1,
                                    "filename": "a<b>.pdf",
                                    "size": 1024,
                                    "url": "/api/materials/download/k/a<b>.pdf",
                                }
                            ],
                            "score": 1,
                            "downloads": 2,
                        },
                    )
                if path == "/me/profile":
                    return httpx.Response(200, json={"favorites": []})
                return await real_api_get2(
                    path, user_id=user_id, params=params, timeout=timeout
                )

            bot_common.api_get = _special_get
            try:
                special_text, special_kb = await library_section.render_material_card(
                    987654321, USER_ID
                )
            finally:
                bot_common.api_get = real_api_get2

            special_cbs = [
                str(btn.callback_data)
                for row in special_kb.inline_keyboard
                for btn in row
                if btn.callback_data
            ]
            add(
                "html_safety_special_chars",
                esc_value == "a&lt;b&gt;&amp;c"
                and "&lt;script&gt;" in special_text
                and "A &lt; B &amp; C &gt; D" in special_text
                and len(special_text) <= 4000
                and chunks_ok
                and all(len(cb.encode("utf-8")) <= 64 for cb in special_cbs),
                f"len={len(special_text)} chunks={len(long_chunks)} text={special_text[:120]}",
            )
            all_cbs = [
                str(cb)
                for item in h.history
                for row in (item.get("markup") or [])
                for cb in (row or [])
                if cb
            ]
            too_long_cb = [cb for cb in all_cbs if len(cb.encode("utf-8")) > 64]
            too_long_texts = [
                len(item.get("text") or "")
                for item in h.history
                if isinstance(item.get("text"), str)
                and len(item.get("text") or "") > 4096
            ]
            too_long_captions = [
                len(item.get("caption") or "")
                for item in h.history
                if isinstance(item.get("caption"), str)
                and len(item.get("caption") or "") > 1024
            ]
            add(
                "callback_data_bytes_and_message_limits",
                bool(all_cbs)
                and not too_long_cb
                and not too_long_texts
                and not too_long_captions,
                f"callbacks={len(all_cbs)} "
                f"max_bytes={max((len(cb.encode('utf-8')) for cb in all_cbs), default=0)} "
                f"long_cb={too_long_cb[:2]} long_texts={too_long_texts[:2]} "
                f"long_caps={too_long_captions[:2]}",
            )

    finally:
        cleanup_notes.extend(await _cleanup(base))
        await _reset_rate_limits()
    add(
        "cleanup_no_leftovers",
        not any(note.startswith("leftovers") for note in cleanup_notes),
        "; ".join(cleanup_notes),
    )
    return results


def main() -> int:
    results = asyncio.run(_scenario())
    failed = 0
    for name, ok, detail in results:
        if ok:
            print(f"OK   {name}")
        else:
            failed += 1
            print(f"FAIL {name}: {detail}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(results)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())



