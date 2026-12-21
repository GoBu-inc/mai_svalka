"""Пакет E: роутинг команд Telegram-бота на реальном `Dispatcher` aiogram.

Запуск: `docker compose exec backend python -m tests.test_bot_routing`

Проверяем (без сети и реального Telegram — `FakeSession`):
* `/discover` от админа попадает в `cmd_discover` (карточки), а НЕ в текстовый поиск;
* `/discover` от чужого `chat_id` получает отказ и НЕ улетает в поиск;
* неизвестная `/foobar` не улетает в поиск по базе (вежливый ответ);
* обычный текст «физика» по-прежнему попадает в поиск (`🔎 Поиск: <b>физика</b>`);
* `/start`, `/settings`, `/mod`, `/reports`, `/add_*` от админа отвечают без ошибок,
  а от чужого `chat_id` — без действий (админ-команды не выполняются);
* callback-хэндлеры `disc:*`, `tgmod:*`, `rep:*` отбивают чужих и работают у админа;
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
        self.sent.append(
            {
                "method": name,
                "chat_id": getattr(method, "chat_id", None),
                "text": getattr(method, "text", None),
                "parse_mode": str(getattr(method, "parse_mode", None)),
                "markup": markup_data,
                "callback_query_id": getattr(method, "callback_query_id", None),
                "show_alert": getattr(method, "show_alert", None),
                "message_id": getattr(method, "message_id", None),
                "reply_markup": markup,
            }
        )
        if name == "GetMe":
            return types.User(id=1, is_bot=True, first_name="TestBot", username="test_bot")
        if name == "SendMessage":
            self._id += 1
            return types.Message(
                message_id=self._id,
                date=datetime.now(timezone.utc),
                chat=types.Chat(id=int(getattr(method, "chat_id", 0) or 0), type="private"),
                text=getattr(method, "text", None),
            )
        return True

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):  # noqa: ANN001, ARG002
        yield b""

    async def close(self) -> None:  # noqa: D102
        return None


class FakeAsyncClient:
    """Мок `httpx.AsyncClient` для внутреннего API (поиск/настройки)."""

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003, ARG002
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:  # noqa: ANN002
        return False

    async def get(self, url: str, **kwargs):  # noqa: ANN003, ARG002
        if "/internal/upload-prefs" in str(url):
            return httpx.Response(200, json={})
        if "/autocomplete" in str(url):
            return httpx.Response(200, json={"items": []})
        return httpx.Response(
            200, json={"items": [{"id": 1, "title": "Физика <тест> & Ко"}]}
        )

    async def post(self, url: str, **kwargs):  # noqa: ANN003, ARG002
        return httpx.Response(200, json={"status": "pending", "material_id": 1})

    async def request(self, method: str, url: str, **kwargs):  # noqa: ANN003, ARG002
        return httpx.Response(200, json={})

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


async def _fake_api_call(method: str, path: str, **kwargs):  # noqa: ANN003, ARG001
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
        # 1) /discover от админа → карточки кандидатов, а не поиск.
        sent = await h.feed(_message_update(update_id, ADMIN_CHAT_ID, "/discover"))
        update_id += 1
        texts = h.texts(sent)
        cards = [m for m in sent if m.get("method") == "SendMessage" and m.get("markup")]
        ok = (
            len(texts) == len(CANDIDATES) + 1
            and any("кандидат #101" in t for t in texts)
            and any("кандидат #102" in t for t in texts)
            and any("Кандидатов показано: 2" in t for t in texts)
            and not any("🔎 Поиск" in t for t in texts)
            and len(cards) == len(CANDIDATES)
            and all(
                row.startswith("disc:approve:") or row.startswith("disc:") for c in cards
                for row in (c.get("markup") or [[]])[0]
            )
        )
        add("discover_admin_routed_to_cmd_discover", ok, str(texts)[:300])

        # 2) /discover от чужого chat_id → отказ, НЕ поиск.
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/discover"))
        update_id += 1
        texts = h.texts(sent)
        ok = (
            len(texts) == 1
            and "только администратору" in texts[0]
            and not any("🔎 Поиск" in t for t in texts)
            and not any(m.get("markup") for m in sent)
        )
        add("discover_stranger_refused_not_search", ok, str(texts)[:200])

        # 3) неизвестная /foobar → вежливый ответ, НЕ поиск (и у админа, и у чужих).
        for chat_id, label in ((STRANGER_CHAT_ID, "stranger"), (ADMIN_CHAT_ID, "admin")):
            sent = await h.feed(_message_update(update_id, chat_id, "/foobar"))
            update_id += 1
            texts = h.texts(sent)
            ok = (
                len(texts) == 1
                and "Неизвестная команда /foobar" in texts[0]
                and not any("🔎 Поиск" in t for t in texts)
            )
            add(f"unknown_command_not_search_{label}", ok, str(texts)[:200])

        # 4) обычный текст → текстовый поиск с HTML-экранированием.
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "физика"))
        update_id += 1
        texts = h.texts(sent)
        search_msgs = [m for m in sent if m.get("method") == "SendMessage" and "🔎 Поиск" in str(m.get("text"))]
        ok = (
            len(search_msgs) == 1
            and "🔎 Поиск: <b>физика</b>" in search_msgs[0]["text"]
            and "HTML" in (search_msgs[0]["parse_mode"] or "")
            and "Физика &lt;тест&gt; &amp; Ко" in search_msgs[0]["text"]
            and any(m.get("method") == "SendChatAction" for m in sent)
        )
        add("regular_text_goes_to_search", ok, str(texts)[:200])

        # 5) /start и пользовательские /settings отвечают всем.
        for chat_id, label in ((ADMIN_CHAT_ID, "admin"), (STRANGER_CHAT_ID, "stranger")):
            sent = await h.feed(_message_update(update_id, chat_id, "/start"))
            update_id += 1
            texts = h.texts(sent)
            add(
                f"start_{label}",
                len(texts) == 1 and "Студенческого хаба" in texts[0],
                str(texts)[:150],
            )
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/settings"))
        update_id += 1
        texts = h.texts(sent)
        add("settings_user_allowed", len(texts) == 1 and bool(texts[0]), str(texts)[:150])

        # 6) админ-команды: чужой chat_id — единый отказ «только администратору»; админ — ответ.
        for command in ("/mod", "/reports", "/add_tg @chan", "/add_github o/r", "/add_site https://e.ru/x"):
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
            add(
                f"admin_cmd_admin_answers_{command.split()[0].lstrip('/')}",
                len(texts) >= 1 and bool(texts[0]),
                str(texts)[:150],
            )

        # 7) callback'и: disc:* у админа работает, у чужих — alert «Нет доступа».
        sent = await h.feed(_callback_update(update_id, STRANGER_CHAT_ID, "disc:skip:101"))
        update_id += 1
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        ok = (
            len(answers) == 1
            and answers[0].get("show_alert") is True
            and "Нет доступа" in str(answers[0].get("text"))
        )
        add("callback_disc_stranger_denied", ok, str(answers)[:200])

        sent = await h.feed(_callback_update(update_id, ADMIN_CHAT_ID, "disc:skip:101"))
        update_id += 1
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        edits = [m for m in sent if m.get("method") == "EditMessageText"]
        ok = (
            len(answers) == 1
            and answers[0].get("show_alert") is not True
            and "Пропущено" in str(answers[0].get("text"))
            and any("⏭ Пропущено" in str(m.get("text")) for m in edits)
        )
        add("callback_disc_admin_skip", ok, str(answers)[:200])

        for data, label in (("tgmod:approve:1", "tgmod"), ("rep:resolve:1", "rep")):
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

        # 8) FSM: неизвестная команда не превращается в «предмет», обычный текст работает.
        context = bot_module.dp.fsm.get_context(
            h.bot, chat_id=STRANGER_CHAT_ID, user_id=USER_ID
        )
        await context.set_state(bot_module.FilterStates.waiting_for_discipline)
        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "/foobar"))
        update_id += 1
        texts = h.texts(sent)
        state_after = await context.get_state()
        ok = (
            len(texts) == 1
            and "Неизвестная команда /foobar" in texts[0]
            and state_after == bot_module.FilterStates.waiting_for_discipline
        )
        add("fsm_unknown_command_keeps_state", ok, f"state={state_after} texts={texts[:1]}")

        sent = await h.feed(_message_update(update_id, STRANGER_CHAT_ID, "математика"))
        update_id += 1
        texts = h.texts(sent)
        state_after = await context.get_state()
        ok = (
            any("Фильтр обновлен" in t for t in texts)
            and state_after is None
            and not any("🔎 Поиск" in t for t in texts)
        )
        add("fsm_text_filter_saved", ok, f"state={state_after} texts={texts[:1]}")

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
                    if not button["callback_data"].startswith("disc:"):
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


