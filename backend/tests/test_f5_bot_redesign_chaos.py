"""Фаза F.5: комплексный chaos- и контракт-сьют редизайна бота `STUDENT DUMP`.

Запуск: `docker compose exec -T backend python -m tests.test_f5_bot_redesign_chaos`
0¥ LLM (`llm_budget:*` дельта == 0), 0 мутаций живой БД и MinIO.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
from aiogram import Bot, types
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import ErrorEvent, Update

import app.bot as bot_module
from app.bot_routers import (
    common as bot_common,
    html_formatter as fmt,
    middlewares as bot_mw,
    ugc_upload as ugc_mod,
)
from app.services import moderation_view, tg_upload_flow as flow

CHAT_ID = 910_001
USER_ID = 910_001


class ChaosFakeSession(BaseSession):
    """Мок Bot API с управляемыми сбоями и подсчётом параллелизма/кэша."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []
        self.files: dict[str, bytes] = {}
        self.paths: dict[str, bytes] = {}
        self.get_file_order: list[str] = []
        self.fail_once: dict[str, Exception] = {}
        self.fail_document_if_str = False
        self._id = 50_000

    def register(self, file_id: str, payload: bytes) -> str:
        self.files[file_id] = payload
        return file_id

    async def make_request(self, bot, method, timeout=None):  # noqa: ANN001, ARG002
        name = type(method).__name__
        markup = getattr(method, "reply_markup", None)
        inline = None
        if markup is not None and getattr(markup, "inline_keyboard", None):
            inline = [[b.callback_data for b in row if getattr(b, "callback_data", None)] for row in markup.inline_keyboard]
        doc = getattr(method, "document", None)
        doc_kind = "str" if isinstance(doc, str) else ("file" if doc is not None else None)
        doc_val = doc if isinstance(doc, str) else getattr(doc, "filename", None)
        self.sent.append({
            "method": name,
            "chat_id": getattr(method, "chat_id", None),
            "message_id": getattr(method, "message_id", None),
            "text": getattr(method, "text", None),
            "caption": getattr(method, "caption", None),
            "parse_mode": str(getattr(method, "parse_mode", None)),
            "markup": inline,
            "reply_markup": markup,
            "doc_kind": doc_kind,
            "doc_val": doc_val,
            "cache_time": getattr(method, "cache_time", None),
            "results": getattr(method, "results", None),
            "show_alert": getattr(method, "show_alert", None),
        })
        if name == "SendDocument" and self.fail_document_if_str and isinstance(doc, str):
            self.fail_document_if_str = False
            raise TelegramBadRequest(method=method, message="Bad Request: wrong file identifier")
        if name in self.fail_once:
            raise self.fail_once.pop(name)
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="StudentDump", username="student_dump_bot")
        if name in ("SendMessage", "EditMessageText", "EditMessageCaption"):
            self._id += 1
            return types.Message(
                message_id=self._id, date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or CHAT_ID), type="private"),
                text=getattr(method, "text", None),
            ).as_(bot)
        if name == "SendDocument":
            self._id += 1
            return types.Message(
                message_id=self._id, date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or CHAT_ID), type="private"),
                document=types.Document(file_id="tg-cached-fid-99", file_unique_id="u99", file_name=str(doc_val or "doc.pdf"), file_size=128),
            ).as_(bot)
        if name == "GetFile":
            fid = str(getattr(method, "file_id", ""))
            self.get_file_order.append(fid)
            blob = self.files.get(fid, b"%PDF-1.4\ntest")
            path = f"chaos/{fid}"
            self.paths[path] = blob
            return types.File(file_id=fid, file_unique_id=f"u-{fid}", file_size=len(blob), file_path=path)
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001, ARG002
        for path, blob in self.paths.items():
            if str(url).endswith(path):
                yield blob
                return
        yield b"%PDF-1.4\n"

    async def close(self) -> None:
        return None


class MockBackendClient:
    """Полная изоляция от живой БД, MinIO и DeepSeek LLM (0¥)."""

    ai_calls = 0
    stream_calls = 0
    active_streams = 0
    max_streams = 0
    ugc_posts: list[dict] = []
    patch_calls: list[tuple[str, dict]] = []
    file_tg_id: str | None = None
    file_san_status: str = "clean"
    group_queries: list[str] = []

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003, ARG002
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:  # noqa: ANN002
        return False

    class _StreamResp:
        def __init__(self, status_code: int, payload: bytes) -> None:
            self.status_code = status_code
            self._payload = payload

        async def __aenter__(self):
            MockBackendClient.stream_calls += 1
            MockBackendClient.active_streams += 1
            if MockBackendClient.active_streams > MockBackendClient.max_streams:
                MockBackendClient.max_streams = MockBackendClient.active_streams
            await asyncio.sleep(0.03)
            return self

        async def __aexit__(self, *args) -> bool:  # noqa: ANN002
            MockBackendClient.active_streams -= 1
            return False

        async def aiter_bytes(self, chunk_size: int = 65536):  # noqa: ARG002
            yield self._payload

    def stream(self, method: str, url: str, **kwargs):  # noqa: ANN003, ARG002
        return self._StreamResp(200, b"%PDF-1.4\n%mock-content\n")

    async def request(self, method: str, url: str, **kwargs):  # noqa: ANN003
        m = str(method).upper()
        target = str(url)
        params = dict(kwargs.get("params") or {})
        if "/search/ai" in target:
            type(self).ai_calls += 1
            return httpx.Response(200, json={"answer": "mock"})
        if m == "PATCH" and "/telegram-file-id" in target:
            body = dict(kwargs.get("json") or {})
            type(self).patch_calls.append((target, body))
            type(self).file_tg_id = body.get("telegram_file_id")
            return httpx.Response(200, json={"ok": True, "file_id": 501, "telegram_file_id": type(self).file_tg_id})
        if "/internal/ugc/materials" in target and m == "POST":
            raw_files = kwargs.get("files") or []
            fnames = []
            for item in raw_files:
                ft = item[1] if isinstance(item, tuple) and len(item) >= 2 else None
                if isinstance(ft, tuple) and ft:
                    fnames.append(str(ft[0]))
            type(self).ugc_posts.append({"data": dict(kwargs.get("data") or {}), "filenames": fnames})
            return httpx.Response(200, json={"status": "pending", "material_id": 777, "page_count": len(fnames)})
        if "/internal/upload-prefs" in target:
            return httpx.Response(200, json={"institute_id": None, "group_id": None, "subject_id": None, "skip_prompts": False})
        if "/structure/institutes" in target:
            return httpx.Response(200, json=[{"id": 1, "number": 1, "short_name": "Авиатехника", "materials_count": 100}])
        if "/structure/groups" in target:
            q = str(params.get("q") or "")
            type(self).group_queries.append(q)
            if "-25" in q or (q and "-" in q and not q.endswith("-24")):
                return httpx.Response(200, json={"items": [{"id": 125, "code": "М8О-305Б-25", "institute_id": 8, "course": 1}], "has_more": False})
            return httpx.Response(200, json={"items": [], "has_more": False})
        if "/directory/subjects" in target:
            return httpx.Response(200, json=[{"id": 10, "canonical_name": "Физика", "materials_count": 5}])
        if "/teachers" in target:
            q = str(params.get("q") or "")
            sample = [{"id": 2176, "full_name": "Иванов И.И.", "avg_rating": 4.5, "reviews_count": 3, "has_profile": True}]
            items = sample if (not q or "иванов" in q.lower()) else []
            return httpx.Response(200, json={"items": items, "total": len(items)})
        if "/materials/831" in target:
            return httpx.Response(200, json={
                "id": 831, "title": "Legacy PDF", "type": "lecture", "moderation_status": "approved",
                "files": [{"id": 8310, "filename": "legacy.pdf", "size": 2048, "sanitization_status": "legacy", "url": "/api/materials/download/k/legacy.pdf"}],
            })
        if "/materials/661" in target:
            return httpx.Response(200, json={
                "id": 661, "title": "Чистый конспект", "type": "lecture", "moderation_status": "approved",
                "files": [{"id": 501, "filename": "clean.pdf", "size": 2048, "sanitization_status": type(self).file_san_status, "telegram_file_id": type(self).file_tg_id, "url": "/api/materials/download/k/clean.pdf"}],
            })
        if "/materials" in target:
            return httpx.Response(200, json={"items": [{"id": 661, "title": "Физика конспект", "type": "lecture"}], "total": 1})
        if "/me/profile" in target:
            return httpx.Response(200, json={"favorites": [], "group": None})
        return httpx.Response(200, json={})

    async def get(self, url: str, **kwargs):  # noqa: ANN003
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs):  # noqa: ANN003
        return await self.request("POST", url, **kwargs)


def _now() -> int:
    return int(time.time())


def _msg(uid: int, text: str = "", **extra) -> Update:
    payload = {"message_id": uid, "date": _now(), "chat": {"id": CHAT_ID, "type": "private"}, "from": {"id": USER_ID, "is_bot": False, "first_name": "Chaos"}}
    if text:
        payload["text"] = text
    payload.update(extra)
    return Update.model_validate({"update_id": uid, "message": payload})


def _cb(uid: int, data: str, text: str = "Карточка") -> Update:
    return Update.model_validate({
        "update_id": uid,
        "callback_query": {
            "id": f"cb-{uid}", "chat_instance": "ci",
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Chaos"},
            "data": data,
            "message": {"message_id": uid, "date": _now(), "chat": {"id": CHAT_ID, "type": "private"}, "text": text},
        },
    })


def _all_cbs(history: list[dict]) -> list[str]:
    return [str(cb) for item in history for row in (item.get("markup") or []) for cb in (row or []) if cb]


async def _llm_budget_snapshot() -> dict[str, str]:
    try:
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
    except Exception:
        return {}


async def _run_suite() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    uid = {"v": 1}

    def nxt() -> int:
        uid["v"] += 1
        return uid["v"] - 1

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))

    llm_before = await _llm_budget_snapshot()
    session = ChaosFakeSession()
    tg_bot = Bot(token="42:CHAOS", session=session)
    history: list[dict] = []

    saved = {"bot": bot_module.bot, "async_client": bot_module.httpx.AsyncClient, "throttle": bot_module.search_throttle, "ai_throttle": bot_module.ai_section.ai_throttle}
    bot_module.bot = tg_bot
    bot_module.httpx.AsyncClient = MockBackendClient
    bot_module.search_throttle = bot_module.search_throttle.__class__(per_minute=1000)
    bot_module.ai_section.ai_throttle = bot_module.ai_section.ai_throttle.__class__(per_minute=1000)
    mem_state: dict[str, object] = {}

    async def _mem_get(k: str):
        v = mem_state.get(k)
        return (True, v) if v is not None else (False, None)

    async def _mem_put(k: str, v, ttl_seconds: int = 60):  # noqa: ARG001
        mem_state[k] = v
        return True

    async def _mem_del(k: str):
        mem_state.pop(k, None)
        return True

    async def feed(upd: Update) -> list[dict]:
        session.sent.clear()
        await bot_module.dp.feed_update(tg_bot, upd)
        snap = list(session.sent)
        history.extend(snap)
        return snap

    try:
        with (
            patch("app.bot_routers.storage.bot_state_get", side_effect=_mem_get),
            patch("app.bot_routers.storage.bot_state_put", side_effect=_mem_put),
            patch("app.bot_routers.storage.bot_state_delete", side_effect=_mem_del),
            patch("app.bot_routers.library_handlers.bot_state_get", side_effect=_mem_get),
            patch("app.bot_routers.library_handlers.bot_state_put", side_effect=_mem_put),
            patch("app.bot_routers.library_handlers.bot_state_delete", side_effect=_mem_del),
        ):
            # 1) cb:menu P0: сбрасывает FSM + state.data, не перехватывается cabinet.py.
            ctx = bot_module.dp.fsm.get_context(tg_bot, chat_id=CHAT_ID, user_id=USER_ID)
            await ctx.set_state(bot_module.ai_section.AiStates.waiting_question)
            await ctx.update_data(leaked="yes")
            sent = await feed(_cb(nxt(), "cb:menu"))
            st_after, data_after = await ctx.get_state(), await ctx.get_data()
            add(
                "cb_menu_p0_resets_fsm_and_data",
                st_after is None
                and data_after == {}
                and any("STUDENT DUMP" in str(m.get("text") or "") for m in sent)
                and any(m.get("method") == "AnswerCallbackQuery" for m in sent),
                f"st={st_after} data={data_after}",
            )

            # 2) Матрица всех FSM x навигация / команды / медиа (0 угонов контекста).
            fsm_states = [
                bot_module.ai_section.AiStates.waiting_question,
                bot_module.library_section.LibraryStates.waiting_query,
                bot_module.teachers_section.TeacherStates.waiting_query,
                bot_module.teachers_section.TeacherStates.waiting_review,
                bot_module.forum_section.ForumStates.waiting_title,
                bot_module.forum_section.ForumStates.waiting_body,
                bot_module.forum_section.ForumStates.waiting_reply,
                bot_module.cabinet_section.CabinetStates.waiting_group,
                bot_module.tree_section.TreeStates.waiting_group_query,
                bot_module.ModerationStates.waiting_subject,
            ]
            matrix_ok = True
            matrix_err = ""
            for st in fsm_states:
                for nav_cb in ("mt:661", "tr:i", "lb:p:1:0:0:0:a:c", "tc:v:2176"):
                    await ctx.set_state(st)
                    await feed(_cb(nxt(), nav_cb))
                    if await ctx.get_state() is not None:
                        matrix_ok, matrix_err = False, f"{st} not cleared on {nav_cb}"
                        break
                if not matrix_ok:
                    break
                for cmd in ("/start", "/upload", "/settings"):
                    await ctx.set_state(st)
                    await feed(_msg(nxt(), cmd))
                    if await ctx.get_state() is not None:
                        matrix_ok, matrix_err = False, f"{st} not cleared on {cmd}"
                        break
                await ctx.set_state(st)
                s_unk = await feed(_msg(nxt(), "/unknown_cmd"))
                if await ctx.get_state() != st.state or not any("Неизвестная команда" in str(m.get("text") or "") for m in s_unk):
                    matrix_ok, matrix_err = False, f"{st} broken on /unknown_cmd"
                    break
                for media_kw in (
                    {"sticker": {"file_id": "stk1", "file_unique_id": "us1", "type": "regular", "width": 100, "height": 100, "is_animated": False, "is_video": False}},
                    {"voice": {"file_id": "vc1", "file_unique_id": "uv1", "duration": 2}},
                    {"photo": [{"file_id": "ph1", "file_unique_id": "up1", "width": 300, "height": 300, "file_size": 500}]},
                ):
                    await ctx.set_state(st)
                    MockBackendClient.ugc_posts.clear()
                    s_med = await feed(_msg(nxt(), **media_kw))
                    if MockBackendClient.ugc_posts or not any("текстовый ответ" in str(m.get("text") or "") for m in s_med):
                        matrix_ok, matrix_err = False, f"{st} hijacked media {list(media_kw)}"
                        break
                if not matrix_ok:
                    break
            await ctx.clear()
            add("fsm_matrix_zero_hijacks", matrix_ok, matrix_err)

            # 3) Chaos Telegram errors + 100% AnswerCallbackQuery.
            session.fail_once["EditMessageText"] = TelegramBadRequest(method=None, message="Bad Request: message is not modified")  # type: ignore[arg-type]
            sent_mod = await feed(_cb(nxt(), "lb:p:1:0:0:0:a:c"))
            ans_mod = [m for m in sent_mod if m.get("method") == "AnswerCallbackQuery"]

            session.fail_once["SendMessage"] = TelegramBadRequest(method=None, message="Bad Request: can't parse entities")  # type: ignore[arg-type]
            await fmt.send_html(
                types.Message(message_id=1, date=datetime.now(timezone.utc), chat=types.Chat(id=CHAT_ID, type="private")).as_(tg_bot),
                "<b>Тест</b> fallback",
            )
            plain_ok = any(m.get("method") == "SendMessage" and m.get("parse_mode") in ("None", "Default('parse_mode')") for m in session.sent)
            r_retry = await bot_mw.global_error_handler(ErrorEvent(update=_msg(nxt(), "/start"), exception=TelegramRetryAfter(method=None, message="flood", retry_after=0.05)))  # type: ignore[arg-type]
            await ctx.set_state(bot_module.ai_section.AiStates.waiting_question)
            r_forb = await bot_mw.global_error_handler(ErrorEvent(update=_msg(nxt(), "/start"), exception=TelegramForbiddenError(method=None, message="blocked")), state=ctx)  # type: ignore[arg-type]
            add("chaos_tg_errors_and_100pct_cb_answer", len(ans_mod) == 1 and plain_ok and r_retry and r_forb and (await ctx.get_state()) is None, f"ans={len(ans_mod)} plain={plain_ok}")

            # 4) Альбом 5 PDF = 1 заявка, сортировка фото по message_id, overflow 50, одиночное фото.
            MockBackendClient.ugc_posts.clear()
            for idx in range(5):
                fid = f"pdf-alb-{idx}"
                session.register(fid, b"%PDF-1.4\npdf")
                await feed(_msg(
                    nxt(),
                    media_group_id="mg-5pdf",
                    caption="Конспект 5 PDF" if idx == 0 else "",
                    document={"file_id": fid, "file_unique_id": f"u-{fid}", "file_name": f"doc_{idx}.pdf", "mime_type": "application/pdf", "file_size": 100},
                ))
            await asyncio.sleep(flow.MEDIA_GROUP_DEBOUNCE_SECONDS + 0.6)
            pdf5_ok = len(MockBackendClient.ugc_posts) == 1 and len(MockBackendClient.ugc_posts[0]["filenames"]) == 5

            MockBackendClient.ugc_posts.clear()
            session.get_file_order.clear()
            base_mid = nxt()
            for offset in (2, 0, 1):
                fid = f"ph-sort-{offset}"
                session.register(fid, b"\xff\xd8\xff\xe0jpg")
                await feed(Update.model_validate({
                    "update_id": nxt(),
                    "message": {
                        "message_id": base_mid + offset, "date": _now(),
                        "chat": {"id": CHAT_ID, "type": "private"},
                        "from": {"id": USER_ID, "is_bot": False, "first_name": "Chaos"},
                        "media_group_id": "mg-sort",
                        "caption": "Сортировка" if offset == 0 else "",
                        "photo": [{"file_id": fid, "file_unique_id": f"u-{fid}", "width": 300, "height": 400, "file_size": 100}],
                    },
                }))
            await asyncio.sleep(flow.MEDIA_GROUP_DEBOUNCE_SECONDS + 0.6)
            sort_ok = len(MockBackendClient.ugc_posts) == 1 and session.get_file_order[-3:] == ["ph-sort-0", "ph-sort-1", "ph-sort-2"]

            # Переполнение _MAX_ALBUM_BUFFERS = 50 -> уведомление вытесненному чату.
            ugc_mod._ALBUM_BUFFER.clear()
            base_ts = time.monotonic()
            for i in range(ugc_mod._MAX_ALBUM_BUFFERS):
                ugc_mod._ALBUM_BUFFER[f"full-{i}"] = {
                    "items": [], "chat_id": 7000 + i, "user_id": 7000 + i,
                    "caption": "", "ts": base_ts + i * 0.001, "total_bytes": 0,
                }
            session.register("pdf-ovf", b"%PDF-1.4\nx")
            session.sent.clear()
            await feed(_msg(nxt(), media_group_id="mg-ovf", document={"file_id": "pdf-ovf", "file_unique_id": "u-ovf", "file_name": "ovf.pdf", "mime_type": "application/pdf", "file_size": 50}))
            ovf_notified = any(m.get("chat_id") == 7000 and "перегружена" in str(m.get("text") or "").lower() for m in session.sent)
            for k in list(ugc_mod._ALBUM_GROUP_TASKS):
                ugc_mod._ALBUM_GROUP_TASKS.pop(k).cancel()
            ugc_mod._ALBUM_BUFFER.clear()

            # Одиночное фото без подписи при not prefs_ready -> превью-подтверждение.
            MockBackendClient.ugc_posts.clear()
            session.register("ph-single", b"\xff\xd8\xff\xe0jpg")
            s_single = await feed(_msg(nxt(), photo=[{"file_id": "ph-single", "file_unique_id": "u-s", "width": 300, "height": 400, "file_size": 100}]))
            single_cbs = _all_cbs(s_single)
            add(
                "ugc_albums_sort_overflow_single_preview",
                pdf5_ok and sort_ok and ovf_notified and not MockBackendClient.ugc_posts and "ugcconf:send" in single_cbs and "ugcconf:cancel" in single_cbs,
                f"pdf5={pdf5_ok} sort={sort_ok} ovf={ovf_notified} cbs={single_cbs}",
            )

            # 5) Отказ legacy PDF /m/831 (SendDocument НЕ вызывается).
            sent_leg = await feed(_cb(nxt(), "mt:d:831:8310"))
            add("legacy_pdf_blocked", not any(m.get("method") == "SendDocument" for m in sent_leg), str(sent_leg)[:200])

            # 6) Semaphore(2) + L1/L2 кэш telegram_file_id + инвалидация при TelegramBadRequest.
            MockBackendClient.stream_calls = 0
            MockBackendClient.max_streams = 0
            MockBackendClient.patch_calls.clear()
            MockBackendClient.file_tg_id = None
            sem_ok = bot_common.DOWNLOAD_SEMAPHORE._value == 2
            await asyncio.gather(*(feed(_cb(nxt(), "mt:d:661:501")) for _ in range(4)))
            max_conc_ok = MockBackendClient.max_streams <= 2
            patched_ok = any(b.get("telegram_file_id") == "tg-cached-fid-99" for _, b in MockBackendClient.patch_calls)
            streams_before = MockBackendClient.stream_calls
            s_cached = await feed(_cb(nxt(), "mt:d:661:501"))
            cache_hit_ok = MockBackendClient.stream_calls == streams_before and any(m.get("doc_kind") == "str" for m in s_cached)
            session.fail_document_if_str = True
            s_reheal = await feed(_cb(nxt(), "mt:d:661:501"))
            reheal_ok = MockBackendClient.stream_calls == streams_before + 1 and any(b.get("telegram_file_id") is None for _, b in MockBackendClient.patch_calls) and any(m.get("method") == "SendDocument" for m in s_reheal)
            add("semaphore_and_tg_file_id_l1_l2", sem_ok and max_conc_ok and patched_ok and cache_hit_ok and reheal_ok, f"sem={sem_ok} max={MockBackendClient.max_streams} hit={cache_hit_ok} reheal={reheal_ok}")

            # 7) PATCH /internal/bot/files/{file_id}/telegram-file-id контракт (403 через ASGITransport, 404, 200).
            from fastapi import HTTPException
            from app.main import app
            from app.routers.bot_state import patch_bot_telegram_file_id
            from app.schemas_api import TelegramFileIdIn

            real_client_cls = saved["async_client"]
            async with real_client_cls(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as asgi_client:
                r403 = await asgi_client.patch("/internal/bot/files/1/telegram-file-id", json={"telegram_file_id": "x"})
            ep_403 = r403.status_code == 403

            with patch("app.repositories.bot_state_repo.update_telegram_file_id", return_value=(False, None)):
                try:
                    await patch_bot_telegram_file_id(999_999_999, TelegramFileIdIn(telegram_file_id="x"), db=None)  # type: ignore[arg-type]
                    ep_404 = False
                except HTTPException as exc:
                    ep_404 = exc.status_code == 404
            with patch("app.repositories.bot_state_repo.update_telegram_file_id", return_value=(True, "fid-1")):
                ep_200 = (await patch_bot_telegram_file_id(1, TelegramFileIdIn(telegram_file_id="fid-1"), db=None)).telegram_file_id == "fid-1"  # type: ignore[arg-type]
            add("patch_telegram_file_id_contract", ep_403 and ep_404 and ep_200, f"403={ep_403} 404={ep_404} 200={ep_200}")

            # 8) Smart Omnibox 0¥ (группа -24 -> -25, вопрос -> ai:ask_pending, препод, предмет).
            MockBackendClient.ai_calls = 0
            MockBackendClient.group_queries.clear()
            s_grp = await feed(_msg(nxt(), "М8О-305Б-24"))
            s_q = await feed(_msg(nxt(), "как решить интеграл по матану?"))
            s_tch = await feed(_msg(nxt(), "Иванов"))
            s_sub = await feed(_msg(nxt(), "физика"))
            add(
                "smart_omnibox_zero_llm",
                MockBackendClient.ai_calls == 0
                and len(MockBackendClient.group_queries) >= 2
                and any("tr:s:125" in cb for cb in _all_cbs(s_grp))
                and "ai:ask_pending" in _all_cbs(s_q)
                and "tc:v:2176" in _all_cbs(s_tch)
                and "mt:661" in _all_cbs(s_sub),
                f"ai={MockBackendClient.ai_calls} gq={MockBackendClient.group_queries}",
            )

            # 9) md_to_tg_html v2 (LaTeX/таблицы/ссылки) + sanitize_display_text + split_html_safe + labels.
            md_html = fmt.md_to_tg_html(r"$$\int_0^1 \frac{a}{b} x^2 + \alpha$$" + "\n| Col1 | Col2 |\n|---|---|\n| 1 | 2 |")
            link_html = fmt.md_to_tg_html("[документ](https://example.com/file_1^2?x=1&y=2)")
            san = fmt.sanitize_display_text("/guillemotleft.cyrТест/guillemotright.cyr new_subject Описание изображения (DeepSeek Vision): **привет**")
            chunks = fmt.split_html_safe("<b>" + ("слово &amp; " * 30) + "</b>", limit=90)
            deep_chunks = fmt.split_html_safe('<pre><b><i><a href="https://example.com/12345">' + "x" * 120 + "</a></i></b></pre>", limit=90)
            deep_ok = (
                len(deep_chunks) >= 2
                and all(len(c) <= 90 and c.count("<") == c.count(">") for c in deep_chunks)
                and all(
                    c.count("<pre>") == c.count("</pre>")
                    and c.count("<b>") == c.count("</b>")
                    and c.count("<i>") == c.count("</i>")
                    and len(re.findall(r"<a\b[^>]*>", c)) == c.count("</a>")
                    for c in deep_chunks
                )
            )
            fmt_ok = (
                "∫" in md_html and "(a)/(b)" in md_html and "²" in md_html and "α" in md_html
                and "<pre>" in md_html and "«Тест»" in san and "new_subject" not in san
                and 'href="https://example.com/file_1^2?x=1&amp;y=2"' in link_html
                and len(chunks) >= 2 and all(c.count("<b>") == c.count("</b>") for c in chunks)
                and deep_ok
                and moderation_view.human_subject("new_subject") != "new_subject"
                and moderation_view.human_subject("other") == "другое"
            )
            add("html_v2_sanitize_split_and_labels", fmt_ok, f"link={link_html!r} deep={deep_chunks[:2]}")

            # 10) Inline @student_dump_bot + клик tc:l:1 из /start-хаба.
            iq_upd = Update.model_validate({
                "update_id": nxt(),
                "inline_query": {"id": "iq-1", "from": {"id": USER_ID, "is_bot": False, "first_name": "Inl"}, "query": "физика", "offset": ""},
            })
            s_iq = await feed(iq_upd)
            iq_ans = next((m for m in s_iq if m.get("method") == "AnswerInlineQuery"), None)
            add("inline_mode_student_dump_bot", bool(iq_ans) and iq_ans.get("cache_time") == 30 and bool(iq_ans.get("results")), str(iq_ans)[:160])

            s_tcl = await feed(_cb(nxt(), "tc:l:1"))
            tcl_cbs = _all_cbs(s_tcl)
            add(
                "teachers_hub_tc_l_1_callback",
                any(m.get("method") == "AnswerCallbackQuery" for m in s_tcl)
                and any("Преподаватели" in str(m.get("text") or "") for m in s_tcl)
                and "tc:s" in tcl_cbs and "tc:inst:1" in tcl_cbs,
                str(s_tcl)[:200],
            )

            # 11) nav:back стек + _patch_card (редактирует исходную карточку и снимает клавиатуру выбора).
            await ctx.clear()
            await bot_common.push_nav(ctx, "lb:p:1:0:0:0:a:c")
            await bot_common.push_nav(ctx, "mt:661")
            s_nb = await feed(_cb(nxt(), "nav:back"))
            add("nav_back_stack_roundtrip", any("Файлы (" in str(m.get("text") or "") or "Чистый конспект" in str(m.get("text") or "") for m in s_nb), str(s_nb)[:160])

            async def _fake_mod_api(method: str, path: str, **kwargs):  # noqa: ANN003, ARG001
                return httpx.Response(200, json={"ai_classification": {"manual_override": {"discipline": "Физика"}}})

            saved_adm = (bot_module.TG_ADMIN_CHAT_ID, bot_module._api_call)
            bot_module.TG_ADMIN_CHAT_ID = CHAT_ID
            bot_module._api_call = _fake_mod_api
            try:
                card_upd = Update.model_validate({
                    "update_id": nxt(),
                    "callback_query": {
                        "id": "cb-mod-1", "chat_instance": "ci",
                        "from": {"id": USER_ID, "is_bot": False, "first_name": "Admin"},
                        "data": "tgmod:subject:42",
                        "message": {"message_id": 7777, "date": _now(), "chat": {"id": CHAT_ID, "type": "private"}, "caption": "Оригинал карточки #42"},
                    },
                })
                await feed(card_upd)
                await feed(_cb(nxt(), "tgmod:subject_set:42:10"))
                s_res = await feed(_cb(nxt(), "tgmod:skip_teacher:42"))
                cap_ed = [m for m in s_res if m.get("method") == "EditMessageCaption" and m.get("message_id") == 7777]
                rm_kb = [m for m in s_res if m.get("method") == "EditMessageReplyMarkup" and m.get("reply_markup") is None]
                add("tgmod_patch_card_updates_original_msg", bool(cap_ed) and cap_ed[0].get("reply_markup") is None and bool(rm_kb), str(s_res)[:200])
            finally:
                bot_module.TG_ADMIN_CHAT_ID, bot_module._api_call = saved_adm

    finally:
        bot_module.bot, bot_module.httpx.AsyncClient = saved["bot"], saved["async_client"]
        bot_module.search_throttle, bot_module.ai_section.ai_throttle = saved["throttle"], saved["ai_throttle"]

    # 12) Все callback_data <= 64 байт UTF-8 и 0¥ LLM.
    all_cbs = _all_cbs(history)
    too_long = [cb for cb in all_cbs if len(cb.encode("utf-8")) > 64]
    add("all_callbacks_le_64_bytes", bool(all_cbs) and not too_long, f"total={len(all_cbs)} bad={too_long[:3]}")
    llm_after = await _llm_budget_snapshot()
    add("llm_budget_zero_delta", llm_before == llm_after, f"before={llm_before} after={llm_after}")
    return results


def main() -> int:
    results = asyncio.run(_run_suite())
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
