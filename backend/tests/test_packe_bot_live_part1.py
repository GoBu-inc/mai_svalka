"""Пакет E (Часть 1/2): live-тест `/discover`, админ-команд `/admin` и Smart Omnibox.

Запуск: `docker compose exec -T backend python -m tests.test_packe_bot_live_part1`
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
from aiogram import Bot, types
from aiogram.client.session.base import BaseSession
from aiogram.types import Update

import app.bot as bot_module
from app.services.throttle import ChatThrottle

ADMIN_CHAT_ID = 777_000
STRANGER_CHAT_ID = 555_000
USER_ID = 4242
QA_TITLE = "QA-PackE-rt bot"


class FakeSession(BaseSession):
    """Мок Telegram Bot API: пишет исходящие вызовы и отдаёт файлы из памяти."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []
        self.files: dict[str, bytes] = {}
        self.paths: dict[str, bytes] = {}
        self._id = 20_000

    def register(self, file_id: str, payload: bytes) -> str:
        self.files[file_id] = payload
        return file_id

    async def make_request(self, bot, method, timeout=None):  # noqa: ANN001, ARG002
        name = type(method).__name__
        markup = getattr(method, "reply_markup", None)
        markup_data = None
        if markup is not None and getattr(markup, "inline_keyboard", None):
            markup_data = [[btn.callback_data for btn in row] for row in markup.inline_keyboard]
        self.sent.append({
            "method": name,
            "chat_id": getattr(method, "chat_id", None),
            "text": getattr(method, "text", None),
            "parse_mode": str(getattr(method, "parse_mode", None)),
            "markup": markup_data,
            "show_alert": getattr(method, "show_alert", None),
        })
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="TestBot", username="student_dump_bot")
        if name == "SendMessage":
            self._id += 1
            return types.Message(
                message_id=self._id,
                date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or 0), type="private"),
                text=getattr(method, "text", None),
            )
        if name == "GetFile":
            file_id = str(getattr(method, "file_id", ""))
            data = self.files.get(file_id, b"")
            path = f"qa/{file_id}"
            self.paths[path] = data
            return types.File(
                file_id=file_id, file_unique_id=f"uniq-{file_id}", file_size=len(data), file_path=path
            )
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001, ARG002
        for path, data in self.paths.items():
            if str(url).endswith(path):
                yield data
                return
        yield b""

    async def close(self) -> None:
        return None


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _message_update(update_id: int, chat_id: int, text: str) -> Update:
    return Update.model_validate({
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": _now(),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
            "text": text,
        },
    })


def _callback_update(update_id: int, chat_id: int, data: str, text: str = "Карточка") -> Update:
    return Update.model_validate({
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "chat_instance": "ci",
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
            "data": data,
            "message": {"message_id": update_id, "date": _now(), "chat": {"id": chat_id, "type": "private"}, "text": text},
        },
    })


def _document_update(
    update_id: int, chat_id: int, file_id: str, file_name: str, size: int, caption: str = ""
) -> Update:
    return Update.model_validate({
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": _now(),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
            "caption": caption,
            "document": {
                "file_id": file_id,
                "file_unique_id": f"uniq-{file_id}",
                "file_name": file_name,
                "mime_type": "text/plain",
                "file_size": size,
            },
        },
    })


def _photo_update(
    update_id: int,
    chat_id: int,
    file_id: str,
    size: int,
    media_group_id: str | None = None,
    caption: str = "",
) -> Update:
    message: dict = {
        "message_id": update_id,
        "date": _now(),
        "chat": {"id": chat_id, "type": "private"},
        "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
        "caption": caption,
        "photo": [
            {"file_id": file_id, "file_unique_id": f"uniq-{file_id}", "width": 300, "height": 400, "file_size": size}
        ],
    }
    if media_group_id:
        message["media_group_id"] = media_group_id
    return Update.model_validate({"update_id": update_id, "message": message})


def _png_bytes(seed: int) -> bytes:
    import io
    import random
    from PIL import Image, ImageDraw

    rng = random.Random(seed)
    image = Image.new("RGB", (500, 700), (int(rng.random() * 240), 240, 245))
    draw = ImageDraw.Draw(image)
    for _ in range(60):
        x0, y0 = rng.randrange(0, 460), rng.randrange(0, 660)
        draw.line(
            [(x0, y0), (x0 + rng.randrange(10, 160), y0 + rng.randrange(10, 160))],
            fill=(rng.randrange(0, 250), rng.randrange(0, 250), rng.randrange(0, 250)),
            width=rng.randrange(1, 6),
        )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def _ensure_discovery_candidates() -> list[str]:
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        count = (
            await conn.execute(sql_text("select count(*) from discovered_sources where status = 'candidate'"))
        ).scalar()
    if int(count or 0) > 0:
        return []
    identifiers: list[str] = []
    for index in range(2):
        identifier = f"qa-packf2-{uuid.uuid4().hex[:10]}@botlive"
        identifiers.append(identifier)
        async with engine.begin() as conn:
            await conn.execute(
                sql_text(
                    "insert into discovered_sources "
                    "(source_type, identifier, title, url, discovered_from, preview_meta, score, status) "
                    "values ('telegram', :ident, :title, :url, 'qa-packf2', '{}'::jsonb, :score, 'candidate')"
                ),
                {
                    "ident": identifier,
                    "title": f"QA PackF2 кандидат {index + 1}",
                    "url": "https://example.test/qa-packf2",
                    "score": 50 + index,
                },
            )
    return identifiers


async def _cleanup_seeded_candidates(identifiers: list[str]) -> None:
    if not identifiers:
        return
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.begin() as conn:
        await conn.execute(
            sql_text("delete from discovered_sources where identifier = any(:ids)"),
            {"ids": identifiers},
        )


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


async def _reset_rate_limits(prefixes: tuple[str, ...] = ("rl:ugc:",)) -> int:
    import redis.asyncio as aioredis
    from app.config import settings

    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    removed = 0
    try:
        for prefix in prefixes:
            async for key in client.scan_iter(match=prefix + "*"):
                removed += int(await client.delete(key))
    finally:
        await (getattr(client, "aclose", None) or client.close)()
    return removed


async def _db_count(sql: str, params: dict | None = None) -> int:
    from sqlalchemy import text as sql_text
    from app.db import engine

    async with engine.connect() as conn:
        return int((await conn.execute(sql_text(sql), params or {})).scalar() or 0)


class CountingAsyncClient(httpx.AsyncClient):
    calls = 0

    async def request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        type(self).calls += 1
        return await super().request(*args, **kwargs)


class Harness:
    def __init__(self) -> None:
        self.fake = FakeSession()
        self.bot = Bot(token="42:TEST", session=self.fake)
        self._saved: dict[str, object] = {}

    def __enter__(self) -> "Harness":
        self._saved = {
            "bot": bot_module.bot,
            "tg_admin": bot_module.TG_ADMIN_CHAT_ID,
            "throttle": bot_module.search_throttle,
        }
        bot_module.bot = self.bot
        bot_module.TG_ADMIN_CHAT_ID = ADMIN_CHAT_ID
        bot_module.search_throttle = ChatThrottle(per_minute=1000)
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        bot_module.bot = self._saved["bot"]
        bot_module.TG_ADMIN_CHAT_ID = self._saved["tg_admin"]
        bot_module.search_throttle = self._saved["throttle"]

    async def feed(self, update: Update) -> list[dict]:
        self.fake.sent.clear()
        await bot_module.dp.feed_update(self.bot, update)
        return list(self.fake.sent)

    @staticmethod
    def texts(sent: list[dict]) -> list[str]:
        return [str(item.get("text") or "") for item in sent if item.get("method") == "SendMessage"]


async def _scenario_part1() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    uid = 1

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))

    llm_before = await _llm_budget_snapshot()
    seeded_candidates = await _ensure_discovery_candidates()
    try:
        with Harness() as h:
            token = os.getenv("ADMIN_API_TOKEN", "")
            async with httpx.AsyncClient(
                base_url="http://127.0.0.1:8000", timeout=30.0, trust_env=False
            ) as client:
                resp = await client.get(
                    "/scraper/discovered",
                    params={"status": "candidate", "limit": 200},
                    headers={"X-Admin-Token": token},
                )
            candidates = resp.json() if resp.status_code == 200 else []
            bad: list[str] = []
            if not candidates:
                bad.append(f"GET /scraper/discovered -> {resp.status_code}, пусто")
            for item in candidates:
                text = bot_module._discovery_card_text(item)
                if not isinstance(text, str) or not text or len(text) > 4096 or "\x00" in text:
                    bad.append(f"card id={item.get('id')}")
                keyboard = bot_module._discovery_keyboard(int(item.get("id") or 0))
                for row in keyboard.inline_keyboard:
                    for button in row:
                        data = button.callback_data or ""
                        if len(data.encode("utf-8")) > 64 or not data.startswith("disc:"):
                            bad.append(f"btn {data[:32]!r}")
            add(f"discover_all_candidates_rendered({len(candidates)})", not bad, "; ".join(bad)[:300])

            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/discover"))
            uid += 1
            texts = Harness.texts(sent)
            cards = [m for m in sent if m.get("method") == "SendMessage" and "кандидат #" in str(m.get("text"))]
            add(
                "discover_admin_live",
                len(cards) == min(5, len(candidates))
                and any("Кандидатов показано" in t for t in texts)
                and all(len(t) <= 4096 for t in texts),
                str(texts)[:220],
            )

            sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, "/discover"))
            uid += 1
            texts = Harness.texts(sent)
            add("discover_stranger_live", len(texts) == 1 and "только администратору" in texts[0], str(texts)[:150])

            sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, "/foobar"))
            uid += 1
            texts = Harness.texts(sent)
            add("unknown_command_live", len(texts) == 1 and "Неизвестная команда" in texts[0], str(texts)[:150])

            for command in ("/admin", "/mod", "/reports", "/add_tg @qa_packe_none", "/add_github qa-packe/none", "/add_site https://example.com"):
                sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, command))
                uid += 1
                stexts = Harness.texts(sent)
                add(
                    f"admin_cmd_stranger_denied_{command.split()[0][1:]}",
                    len(stexts) == 1 and "только администратору" in stexts[0],
                    str(stexts)[:100],
                )

            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/start"))
            uid += 1
            add("admin_start", any("STUDENT DUMP" in t for t in Harness.texts(sent)), "")
            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/settings"))
            uid += 1
            add("admin_settings", len(Harness.texts(sent)) >= 1 and bool(Harness.texts(sent)[0]), str(Harness.texts(sent))[:100])
            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/admin"))
            uid += 1
            adm_texts = Harness.texts(sent)
            add("admin_panel_summary", any("Админ-панель STUDENT DUMP" in t for t in adm_texts), str(adm_texts)[:140])
            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/mod"))
            uid += 1
            add("admin_mod", any(t.startswith("Карточек UGC:") for t in Harness.texts(sent)), str(Harness.texts(sent))[:140])
            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/reports"))
            uid += 1
            add("admin_reports", any(t.startswith("Обращений отправлено:") for t in Harness.texts(sent)), str(Harness.texts(sent))[:140])
            sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, "/add_site"))
            uid += 1
            add("admin_add_site_hint", any("Формат:" in t for t in Harness.texts(sent)), str(Harness.texts(sent))[:120])
            for bad_url in ("http://127.0.0.1:8000", "http://db:5432"):
                sent = await h.feed(_message_update(uid, ADMIN_CHAT_ID, f"/add_site {bad_url}"))
                uid += 1
                texts = Harness.texts(sent)
                add(f"admin_add_site_ssrf_{bad_url.split('//')[1][:12]}", len(texts) == 1 and texts[0].startswith("❌"), str(texts)[:160])

            # Smart Omnibox (0¥) и цензура до backend.
            sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, "физика"))
            uid += 1
            omni_cbs = [cb for m in sent for row in (m.get("markup") or []) for cb in (row or []) if cb]
            add(
                "user_omnibox_live",
                any(cb.startswith("mt:") for cb in omni_cbs)
                and any(m.get("method") == "SendChatAction" for m in sent),
                f"cbs={omni_cbs[:6]} texts={Harness.texts(sent)[:1]}",
            )

            CountingAsyncClient.calls = 0
            saved_client = bot_module.httpx.AsyncClient
            bot_module.httpx.AsyncClient = CountingAsyncClient
            try:
                sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, "сука блядь"))
                uid += 1
            finally:
                bot_module.httpx.AsyncClient = saved_client
            texts = Harness.texts(sent)
            add(
                "user_censored_search_before_backend",
                CountingAsyncClient.calls == 0 and len(texts) == 1 and "🚫" in texts[0],
                f"calls={CountingAsyncClient.calls} texts={texts[:1]}",
            )

            bot_module.search_throttle = ChatThrottle(per_minute=2)
            replies: list[str] = []
            for query in ("физика", "матан", "термех"):
                sent = await h.feed(_message_update(uid, STRANGER_CHAT_ID, query))
                uid += 1
                replies.extend(Harness.texts(sent))
            add(
                "user_search_throttle",
                any("⏳" in t for t in replies) and sum(1 for t in replies if "⏳" in t) == 1,
                str(replies)[:200],
            )
            bot_module.search_throttle = ChatThrottle(per_minute=1000)
    finally:
        await _reset_rate_limits(("rl:ugc:", "rl:search:"))
        if seeded_candidates:
            await _cleanup_seeded_candidates(seeded_candidates)
    llm_after = await _llm_budget_snapshot()
    add("llm_budget_zero_delta", llm_before == llm_after, f"before={llm_before} after={llm_after}")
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
