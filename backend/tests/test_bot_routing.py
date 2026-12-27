"""Пакет E + F.5: роутинг команд и callback-ов Telegram-бота на реальном `Dispatcher` aiogram.

Запуск: `docker compose exec -T backend python -m tests.test_bot_routing`

Проверяем (без сети и реального Telegram — `FakeSession`):
* `/discover` от админа попадает в `cmd_discover` (карточки), а НЕ в поиск;
* `/discover` от чужого `chat_id` получает отказ и НЕ улетает в поиск;
* неизвестная `/foobar` не улетает в поиск по базе (вежливый ответ);
* обычный текст «физика» попадает в Smart Omnibox (`0¥`, `/materials` с `mt:` кнопками);
* `/start` (приветствие `STUDENT DUMP`, 2-рядная Reply-клавиатура, инлайн-хаб) и `/settings`;
* `/admin`, `/mod`, `/reports`, `/add_*` от админа и чужих;
* 2-шаговое подтверждение `rep:delete` -> `rep:delconfirm`, строгий whitelist `ugcmod:*`,
  `disc:skip` снимает `reply_markup=None`;
* FSM сохраняет состояние на `/foobar` и сбрасывается при кнопке нижнего меню;
* `card_text`/`keyboard_rows` выдерживают спецсимволы, пустые поля и длинные URL.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import httpx
from aiogram import Bot, types
from aiogram.client.session.base import BaseSession
from aiogram.types import Update

import app.bot as bot_module
from app.bot_routers import common as bot_common
from app.services import discovery_view

ADMIN_CHAT_ID = 777_000
STRANGER_CHAT_ID = 555_000
USER_ID = 4242
CANDIDATES = [
    {
        "id": 101,
        "source_type": "github",
        "identifier": "owner/repo<&>",
        "title": "МИА <script>& repo",
        "url": "https://github.com/owner/repo?a=1&b=<2>",
        "preview_meta": {"files": 3, "matched_markers": ["mai", "8<9"]},
        "discovered_from": "github-search",
        "score": 70,
    },
    {
        "id": 102,
        "source_type": "website",
        "identifier": "https://mai.ru/",
        "title": "",
        "url": "",
        "preview_meta": {},
        "score": 0,
    },
]


class FakeSession(BaseSession):
    """Мок Telegram Bot API: записывает исходящие вызовы, ничего не отправляет."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []
        self._id = 10_000

    async def make_request(self, bot, method, timeout=None):  # noqa: ANN001, ARG002
        name = type(method).__name__
        markup = getattr(method, "reply_markup", None)
        markup_data = None
        if markup is not None and getattr(markup, "inline_keyboard", None):
            markup_data = [
                [btn.callback_data for btn in row] for row in markup.inline_keyboard
            ]
        reply_keyboard = None
        if markup is not None and getattr(markup, "keyboard", None):
            reply_keyboard = [[button.text for button in row] for row in markup.keyboard]
        self.sent.append(
            {
                "method": name,
                "chat_id": getattr(method, "chat_id", None),
                "text": getattr(method, "text", None),
                "parse_mode": str(getattr(method, "parse_mode", None)),
                "markup": markup_data,
                "reply_keyboard": reply_keyboard,
                "callback_query_id": getattr(method, "callback_query_id", None),
                "show_alert": getattr(method, "show_alert", None),
                "message_id": getattr(method, "message_id", None),
                "reply_markup": markup,
            }
        )
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="TestBot", username="student_dump_bot")
        if name == "SendMessage":
            self._id += 1
            return types.Message(
                message_id=self._id,
                date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or 0), type="private"),
                text=getattr(method, "text", None),
            ).as_(bot)
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001, ARG002
        yield b""

    async def close(self) -> None:
        return None


class FakeAsyncClient:
    """Мок `httpx.AsyncClient` для внутреннего API (Omnibox/поиск/настройки)."""

    ai_calls = 0

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003, ARG002
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:  # noqa: ANN002
        return False

    async def request(self, method: str, url: str, **kwargs):  # noqa: ANN003, ARG002
        target = str(url)
        if "/search/ai" in target:
            type(self).ai_calls += 1
            return httpx.Response(200, json={"answer": "mock"})
        if "/internal/upload-prefs" in target:
            return httpx.Response(200, json={})
        if "/autocomplete" in target:
            return httpx.Response(200, json={"items": []})
        if "/structure/institutes" in target:
            return httpx.Response(200, json=[{"id": 1, "number": 1, "short_name": "Авиатехника"}])
        if "/structure/groups" in target:
            return httpx.Response(200, json={"items": [], "has_more": False})
        if "/directory/subjects" in target:
            return httpx.Response(200, json=[])
        if "/teachers" in target:
            return httpx.Response(200, json={"items": [], "total": 0})
        if "/materials" in target:
            return httpx.Response(
                200,
                json={"items": [{"id": 1, "title": "Физика <тест> & Ко", "type": "lecture"}], "total": 1},
            )
        return httpx.Response(200, json={})

    async def get(self, url: str, **kwargs):  # noqa: ANN003
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs):  # noqa: ANN003
        return await self.request("POST", url, **kwargs)

    async def close(self) -> None:
        return None


def _message_update(update_id: int, chat_id: int, text: str) -> Update:
    return Update.model_validate(
        {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "date": int(time.time()),
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
                "text": text,
            },
        }
    )


def _callback_update(update_id: int, chat_id: int, data: str) -> Update:
    return Update.model_validate(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "chat_instance": "ci",
                "from": {"id": USER_ID, "is_bot": False, "first_name": "Tester"},
                "data": data,
                "message": {
                    "message_id": update_id,
                    "date": int(time.time()),
                    "chat": {"id": chat_id, "type": "private"},
                    "text": "Карточка кандидата",
                },
            },
        }
    )


_API_CALLS: list[tuple[str, str, dict]] = []


async def _fake_api_call(method: str, path: str, **kwargs):  # noqa: ANN003
    _API_CALLS.append((str(method).upper(), str(path), dict(kwargs)))
    if str(method).upper() == "GET":
        if "discovered" in str(path):
            return httpx.Response(200, json=CANDIDATES)
        return httpx.Response(200, json=[])
    return httpx.Response(200, json={"message": "ok", "queued": True})


class _Harness:
    def __init__(self) -> None:
        self.fake = FakeSession()
        self.bot = Bot(token="42:TEST", session=self.fake)
        self._saved: dict[str, object] = {}

    def __enter__(self) -> "_Harness":
        from app.services.throttle import ChatThrottle

        self._saved = {
            "bot": bot_module.bot,
            "tg_admin": bot_module.TG_ADMIN_CHAT_ID,
            "api_call": bot_module._api_call,
            "throttle": bot_module.search_throttle,
            "async_client": bot_module.httpx.AsyncClient,
        }
        bot_module.bot = self.bot
        bot_module.TG_ADMIN_CHAT_ID = ADMIN_CHAT_ID
        bot_module._api_call = _fake_api_call
        bot_module.search_throttle = ChatThrottle(per_minute=1000)
        bot_module.httpx.AsyncClient = FakeAsyncClient
        FakeAsyncClient.ai_calls = 0
        _API_CALLS.clear()
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        bot_module.bot = self._saved["bot"]
        bot_module.TG_ADMIN_CHAT_ID = self._saved["tg_admin"]
        bot_module._api_call = self._saved["api_call"]
        bot_module.search_throttle = self._saved["throttle"]
        bot_module.httpx.AsyncClient = self._saved["async_client"]

    async def feed(self, update: Update) -> list[dict]:
        self.fake.sent.clear()
        await bot_module.dp.feed_update(self.bot, update)
        return list(self.fake.sent)

    @staticmethod
    def texts(sent: list[dict]) -> list[str]:
        return [str(m.get("text") or "") for m in sent if m.get("method") == "SendMessage"]


async def _scenario() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    update_id = 1

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))

    with _Harness() as h:
        # 1) /discover от админа -> карточки кандидатов, а не поиск.
        sent = await h.feed(_message_update(update_id, ADMIN_CHAT_ID, "/discover"))
        update_id += 1
        texts = h.texts(sent)
        cards = [m for m in sent if m.get("method") == "SendMessage" and m.get("markup")]
        ok = (
            len(texts) == len(CANDIDATES) + 1
            and any("кандидат #101" in t for t in texts)
            and any("кандидат #102" in t for t in texts)
            and any("Кандидатов показано: 2" in t for t in texts)
            and len(cards) == len(CANDIDATES)
            and all(
                row.startswith("disc:") for c_item in cards
                for row in (c_item.get("markup") or [[]])[0]
            )
        )
        add("discover_admin_routed_to_cmd_discover", ok, str(texts)[:300])

        # 2) /discover от чужого chat_id -> отказ, НЕ поиск.
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/discover"))
        update_id += 1
        texts = h.texts(sent)
        add(
            "discover_stranger_refused_not_search",
            len(texts) == 1
            and "только администратору" in texts[0]
            and not any(m.get("markup") for m in sent),
            str(texts)[:200],
        )

        # 3) неизвестная /foobar -> вежливый ответ, НЕ поиск (и у админа, и у чужих).
        for chat_id, label in ((STRANGER_CHAT_ID, "stranger"), (ADMIN_CHAT_ID, "admin")):
            sent = await h.feed(_message_update(update_id, chat_id, "/foobar"))
            update_id += 1
            texts = h.texts(sent)
            add(
                f"unknown_command_not_search_{label}",
                len(texts) == 1 and "Неизвестная команда /foobar" in texts[0],
                str(texts)[:200],
            )

        # 4) обычный текст -> Smart Omnibox с HTML-экранированием и 0 вызовами /search/ai.
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "физика"))
        update_id += 1
        texts = h.texts(sent)
        omni_msgs = [
            m for m in sent
            if m.get("method") == "SendMessage" and "Физика &lt;тест&gt; &amp; Ко" in str(m.get("text"))
        ]
        omni_cbs = [cb for m in omni_msgs for row in (m.get("markup") or []) for cb in row]
        add(
            "regular_text_goes_to_omnibox_zero_llm",
            len(omni_msgs) == 1
            and "HTML" in (omni_msgs[0]["parse_mode"] or "")
            and "mt:1" in omni_cbs
            and FakeAsyncClient.ai_calls == 0
            and any(m.get("method") == "SendChatAction" for m in sent),
            str(texts)[:250],
        )

        # 5) /start (STUDENT DUMP, 2-рядная Reply, инлайн-хаб) и /settings.
        expected_reply = [
            [bot_common.BTN_LIBRARY, bot_common.BTN_TREE, bot_common.BTN_AI],
            [bot_common.BTN_TEACHERS, bot_common.BTN_UPLOAD, bot_common.BTN_CABINET],
        ]
        for chat_id, label in ((ADMIN_CHAT_ID, "admin"), (STRANGER_CHAT_ID, "stranger")):
            sent = await h.feed(_message_update(update_id, chat_id, "/start"))
            update_id += 1
            texts = h.texts(sent)
            reply_kb = next((m.get("reply_keyboard") for m in sent if m.get("reply_keyboard")), None)
            hub_cbs = [cb for m in sent for row in (m.get("markup") or []) for cb in row if cb]
            add(
                f"start_{label}",
                any("STUDENT DUMP" in t for t in texts)
                and reply_kb == expected_reply
                and any(cb.startswith("lb:") for cb in hub_cbs),
                f"reply={reply_kb} texts={texts[:2]}",
            )
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/settings"))
        update_id += 1
        texts = h.texts(sent)
        add("settings_user_allowed", len(texts) >= 1 and bool(texts[0]), str(texts)[:150])

        # 6) админ-команды: чужой chat_id — отказ; админ — ответ (вкл. /admin).
        for command in ("/admin", "/mod", "/reports", "/add_tg @chan", "/add_github o/r", "/add_site https://e.ru/x"):
            sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, command))
            update_id += 1
            stranger_texts = h.texts(sent)
            add(
                f"admin_cmd_stranger_denied_{command.split()[0].lstrip('/')}",
                len(stranger_texts) == 1 and "только администратору" in stranger_texts[0],
                str(stranger_texts)[:150],
            )
            sent = await h.feed(_message_update(update_id, ADMIN_CHAT_ID, command))
            update_id += 1
            texts = h.texts(sent)
            ok = len(texts) >= 1 and bool(texts[0])
            if command == "/admin":
                adm_cbs = [cb for m in sent for row in (m.get("markup") or []) for cb in row if cb]
                ok = ok and "Админ-панель STUDENT DUMP" in texts[0] and "adm:mod" in adm_cbs
            add(
                f"admin_cmd_admin_answers_{command.split()[0].lstrip('/')}",
                ok,
                str(texts)[:150],
            )

        # 7) callback'и: disc:*, tgmod:*, rep:*, ugcmod:*, adm:*
        sent = await h.feed(_callback_update(update_id, STRANGER_CHAT_ID, "disc:skip:101"))
        update_id += 1
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        add(
            "callback_disc_stranger_denied",
            len(answers) == 1
            and answers[0].get("show_alert") is True
            and "Нет доступа" in str(answers[0].get("text")),
            str(answers)[:200],
        )

        sent = await h.feed(_callback_update(update_id, ADMIN_CHAT_ID, "disc:skip:101"))
        update_id += 1
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        edits = [m for m in sent if m.get("method") == "EditMessageText"]
        add(
            "callback_disc_admin_skip_clears_markup",
            len(answers) == 1
            and answers[0].get("show_alert") is not True
            and "Пропущено" in str(answers[0].get("text"))
            and any("⏭ Пропущено" in str(m.get("text")) and m.get("reply_markup") is None for m in edits),
            str(edits)[:200],
        )

        for data, label in (("tgmod:approve:1", "tgmod"), ("rep:resolve:1", "rep"), ("adm:refresh", "adm")):
            sent = await h.feed(_callback_update(update_id, STRANGER_CHAT_ID, data))
            update_id += 1
            answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
            add(
                f"callback_{label}_stranger_denied",
                len(answers) == 1
                and answers[0].get("show_alert") is True
                and "Нет доступа" in str(answers[0].get("text")),
                str(answers)[:200],
            )

        # ugcmod строгий whitelist: неизвестный action не должен вызывать /reject.
        _API_CALLS.clear()
        sent = await h.feed(_callback_update(update_id, ADMIN_CHAT_ID, "ugcmod:bogus:42"))
        update_id += 1
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        add(
            "ugcmod_unknown_action_rejected_strict",
            len(answers) == 1
            and answers[0].get("show_alert") is True
            and not _API_CALLS,
            f"calls={_API_CALLS} answers={answers}",
        )

        # rep:delete 2-шаговое подтверждение: step1 -> rep:delconfirm:1, step2 -> PATCH.
        _API_CALLS.clear()
        sent = await h.feed(_callback_update(update_id, ADMIN_CHAT_ID, "rep:delete:77"))
        update_id += 1
        markup_edits = [m for m in sent if m.get("method") == "EditMessageReplyMarkup"]
        confirm_cbs = [cb for m in markup_edits for row in (m.get("markup") or []) for cb in row]
        add(
            "rep_delete_two_step_confirm_prompt",
            not _API_CALLS
            and "rep:delconfirm:77" in confirm_cbs
            and "rep:cancel:77" in confirm_cbs,
            f"calls={_API_CALLS} cbs={confirm_cbs}",
        )
        sent = await h.feed(_callback_update(update_id, ADMIN_CHAT_ID, "rep:delconfirm:77"))
        update_id += 1
        patch_calls = [c for c in _API_CALLS if c[0] == "PATCH" and "/77" in c[1]]
        add(
            "rep_delconfirm_executes_patch",
            len(patch_calls) == 1 and patch_calls[0][2].get("json", {}).get("delete_material") is True,
            f"patches={patch_calls}",
        )

        # 8) FSM: неизвестная команда не сбивает состояние, кнопка меню сбрасывает.
        context = bot_module.dp.fsm.get_context(
            h.bot, chat_id=STRANGER_CHAT_ID, user_id=USER_ID
        )
        await context.set_state(bot_module.ai_section.AiStates.waiting_question)
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/foobar"))
        update_id += 1
        texts = h.texts(sent)
        state_after = await context.get_state()
        add(
            "fsm_unknown_command_keeps_state",
            len(texts) == 1
            and "Неизвестная команда /foobar" in texts[0]
            and state_after == bot_module.ai_section.AiStates.waiting_question,
            f"state={state_after} texts={texts[:1]}",
        )

        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, bot_common.BTN_LIBRARY))
        update_id += 1
        state_after = await context.get_state()
        add(
            "fsm_menu_button_clears_state",
            state_after is None and any("Библиотека" in t for t in h.texts(sent)),
            f"state={state_after} texts={h.texts(sent)[:1]}",
        )

    # 9) чистые функции карточки /discover: спецсимволы, пустые поля, длинные URL.
    long_item = {
        "id": 9,
        "source_type": "github",
        "title": "x" * 5000,
        "url": "https://e.com/" + "y" * 5000,
        "preview_meta": {
            "files": 999,
            "sample_files": ["f" * 3000, "<&>" * 500],
            "matched_markers": ["<&>" * 500],
        },
        "discovered_from": "a" * 3000,
        "score": 100,
    }
    card_ok = True
    for item in [*CANDIDATES, long_item, {"id": 7}, {"id": 8, "title": None, "url": None}]:
        text = discovery_view.card_text(item)
        if len(text) > 3996 or "\x00" in text:
            card_ok = False
        for row in discovery_view.keyboard_rows(int(item["id"])):
            for button in row:
                if len(button["callback_data"].encode("utf-8")) > 64:
                    card_ok = False
    add("discovery_card_rendering_limits", card_ok, f"long_len={len(discovery_view.card_text(long_item))}")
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
