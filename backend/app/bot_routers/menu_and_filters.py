"""Главное меню STUDENT DUMP, deep-links, команды и fallback-обработчики (Фаза F.5)."""
from __future__ import annotations

import re
import time

from aiogram import F, Router, types
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand

from . import common as bot_common
from .bot_core import (
    ai_section,
    bot,
    cabinet_section,
    forum_section,
    library_section,
    teachers_section,
    tree_section,
)
from .ugc_upload import _upload_help

MENU_BUTTON_HANDLERS = {
    bot_common.BTN_TREE: tree_section.open_tree,
    bot_common.BTN_LIBRARY: library_section.open_library,
    bot_common.BTN_AI: ai_section.open_ai,
    bot_common.BTN_TEACHERS: teachers_section.open_teachers,
    bot_common.BTN_FORUM: forum_section.open_forum,
    bot_common.BTN_CABINET: cabinet_section.open_cabinet,
}

_REPLY_BUTTONS = (
    *bot_common.MAIN_MENU_BUTTONS,
    bot_common.BTN_FORUM,
    bot_common.BTN_SEARCH,
)

BOT_COMMANDS_LIST = [
    BotCommand(command=name, description=desc)
    for name, desc in bot_common.BOT_COMMANDS
]

pre_router = Router(name="menu_pre")
router = Router(name="menu_and_filters")
fallback_router = Router(name="fallback")

_DEEP_LINK_ID_RE = re.compile(r"^([mtg])_(\d+)$")
_MEDIA_FSM_WARN_CACHE: dict[tuple[int, str], float] = {}
_MEDIA_FSM_WARN_TTL = 10.0
_MEDIA_FSM_WARN_MAX = 500


def _b():
    import sys

    return sys.modules.get("app.bot")


def _cur_bot():
    mod = _b()
    return mod.bot if mod is not None else bot


def _should_warn_media_group(chat_id: int, media_group_id: str | None) -> bool:
    """10-секундный дедуп предупреждения на `(chat_id, media_group_id)` для альбомов в FSM."""
    if not media_group_id:
        return True
    now = time.monotonic()
    expired = [k for k, ts in _MEDIA_FSM_WARN_CACHE.items() if (now - ts) >= _MEDIA_FSM_WARN_TTL]
    for k in expired:
        _MEDIA_FSM_WARN_CACHE.pop(k, None)
    key = (int(chat_id), str(media_group_id))
    prev = _MEDIA_FSM_WARN_CACHE.get(key)
    if prev is not None and (now - prev) < _MEDIA_FSM_WARN_TTL:
        return False
    if len(_MEDIA_FSM_WARN_CACHE) >= _MEDIA_FSM_WARN_MAX:
        oldest = min(_MEDIA_FSM_WARN_CACHE.items(), key=lambda kv: kv[1])[0]
        _MEDIA_FSM_WARN_CACHE.pop(oldest, None)
    _MEDIA_FSM_WARN_CACHE[key] = now
    return True


def _start_hub_keyboard():
    rows = []
    tma_btn = bot_common.webapp_btn("📱 Открыть STUDENT DUMP", "/")
    if tma_btn is not None:
        rows.append([tma_btn])
    rows.append(
        [
            bot_common.btn("🎓 Выбрать группу", "cb:grp"),
            bot_common.btn(bot_common.BTN_LIBRARY, "lb:p:1:0:0:0:a:c"),
        ]
    )
    rows.append(
        [
            bot_common.btn(bot_common.BTN_AI, "ai:open"),
            bot_common.btn(bot_common.BTN_TEACHERS, "tc:l:1"),
        ]
    )
    rows.append([bot_common.btn(bot_common.BTN_FORUM, "fr:l:1")])
    return bot_common.kb(rows)


async def _open_search_hint(message: types.Message) -> None:
    await bot_common.send_html(
        message,
        "🔍 Просто напишите предмет, фамилию преподавателя, шифр группы или вопрос в чат.",
        bot_common.get_main_keyboard(),
    )


@pre_router.message(StateFilter("*"), F.text.in_(_REPLY_BUTTONS))
async def main_menu_dispatch(message: types.Message, state: FSMContext) -> None:
    """Кнопка нижнего меню в любом FSM-состоянии: сброс FSM + открытие раздела."""
    text_value = (message.text or "").strip()
    await state.clear()
    if text_value == bot_common.BTN_UPLOAD:
        await _upload_help(message)
        return
    if text_value == bot_common.BTN_SEARCH:
        await _open_search_hint(message)
        return
    handler = MENU_BUTTON_HANDLERS.get(text_value)
    if handler is not None:
        await handler(message, state)


@pre_router.message(StateFilter("*"), Command("start"))
async def cmd_start(message: types.Message, state: FSMContext) -> None:
    """Единый старт STUDENT DUMP + маршрутизация deep-links `m_/t_/g_/ai_`."""
    await state.clear()
    raw = bot_common.clean_text(message.text).strip()
    parts = raw.split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    user_id = bot_common.user_id_from_message(message)

    if arg:
        match = _DEEP_LINK_ID_RE.match(arg)
        if match:
            kind, raw_id = match.group(1), int(match.group(2))
            if kind == "m":
                text, markup = await library_section.render_material_card(raw_id, user_id)
                await bot_common.send_html(message, text, markup)
                return
            if kind == "t":
                text, markup = await teachers_section.render_teacher_card(raw_id, user_id)
                await bot_common.send_html(message, text, markup)
                return
            if kind == "g":
                text, markup = await tree_section.render_group_subjects(raw_id, 1)
                await bot_common.send_html(message, text, markup)
                return
        if arg.startswith("ai_"):
            query = arg[3:].replace("_", " ").strip()
            await ai_section.open_ai(message, state, query)
            return

    welcome = (
        "🎓 <b>STUDENT DUMP</b> — база знаний МАИ в Telegram\n\n"
        "Пишите прямо в чат предмет, фамилию преподавателя, шифр группы (например, "
        "<code>М3О-211БВ-25</code>) или учебный вопрос — подберу материалы.\n"
        "Отправляйте PDF/документы или фото конспектов — загрузим в базу."
    )
    await bot_common.send_html(message, welcome, bot_common.get_main_keyboard())
    await bot_common.send_html(
        message,
        "🧭 <b>Быстрый переход по разделам STUDENT DUMP:</b>",
        _start_hub_keyboard(),
    )


@pre_router.message(StateFilter("*"), Command("tree"))
async def cmd_tree_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await tree_section.open_tree(message, state)


@pre_router.message(StateFilter("*"), Command("library"))
async def cmd_library_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await library_section.open_library(message, state)


@pre_router.message(StateFilter("*"), Command("ai"))
async def cmd_ai_entry(message: types.Message, state: FSMContext) -> None:
    parts = bot_common.clean_text(message.text).strip().split(maxsplit=1)
    question = parts[1].strip() if len(parts) > 1 else ""
    await state.clear()
    await ai_section.open_ai(message, state, question)


@pre_router.message(StateFilter("*"), Command("teachers"))
async def cmd_teachers_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await teachers_section.open_teachers(message, state)


@pre_router.message(StateFilter("*"), Command("forum"))
async def cmd_forum_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await forum_section.open_forum(message, state)


@pre_router.message(StateFilter("*"), Command("cabinet"))
async def cmd_cabinet_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await cabinet_section.open_cabinet(message, state)


@pre_router.message(StateFilter("*"), Command("cancel"))
async def cmd_cancel_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await bot_common.send_html(
        message,
        "✅ Текущее действие отменено. Вы в главном меню STUDENT DUMP.",
        bot_common.get_main_keyboard(),
    )


@pre_router.callback_query(F.data == "fsm_cancel")
async def fsm_cancel(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Чистый выход из любого FSM-состояния по inline-кнопке «❌ Отмена»."""
    await state.clear()
    msg = getattr(callback, "message", None)
    if msg is not None:
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
    cur_bot = _cur_bot()
    chat_id = getattr(getattr(msg, "chat", None), "id", None)
    from_uid = getattr(getattr(callback, "from_user", None), "id", None)
    target_id = chat_id if chat_id is not None else from_uid
    if target_id is not None:
        try:
            await cur_bot.send_message(
                target_id,
                "Вы вернулись в главное меню.",
                reply_markup=bot_common.get_main_keyboard(),
            )
        except TelegramForbiddenError:
            if from_uid is not None and from_uid != target_id:
                try:
                    await cur_bot.send_message(
                        from_uid,
                        "Вы вернулись в главное меню.",
                        reply_markup=bot_common.get_main_keyboard(),
                    )
                except TelegramForbiddenError:
                    pass
    await bot_common.answer_callback(callback, "Отменено")


@fallback_router.message(StateFilter("*"), F.photo | F.document)
async def file_in_wrong_fsm_state(message: types.Message, state: FSMContext) -> None:
    """Фото/документ внутри чужого FSM-шага не уходят в UGC и не спамят в альбоме."""
    chat_id = int(getattr(getattr(message, "chat", None), "id", 0) or 0)
    media_group_id = getattr(message, "media_group_id", None)
    if not _should_warn_media_group(chat_id, media_group_id):
        return
    await bot_common.send_html(
        message,
        "⚠️ Сейчас бот ожидает текстовый ответ.\n"
        "Отправьте текст или нажмите /cancel, чтобы отменить текущий шаг.",
        bot_common.cancel_keyboard(),
    )


@fallback_router.message(
    StateFilter("*"), F.sticker | F.voice | F.video | F.video_note | F.audio
)
async def non_text_in_fsm_state(message: types.Message, state: FSMContext) -> None:
    """Вежливый ответ на стикеры, голосовые, видео и кружки."""
    current = await state.get_state()
    if current is not None:
        await bot_common.send_html(
            message,
            "⚠️ Сейчас ожидается текстовый ответ.\n"
            "Напишите текст или нажмите /cancel, чтобы отменить текущий шаг.",
            bot_common.cancel_keyboard(),
        )
        return
    await bot_common.send_html(
        message,
        "ℹ️ Я понимаю текстовые запросы, документы (PDF, DOCX, PPTX, TXT, MD) и фото конспектов.",
        bot_common.get_main_keyboard(),
    )


@fallback_router.message(StateFilter("*"), F.text, F.text.startswith("/"))
async def unknown_command(message: types.Message) -> None:
    command = ((message.text or "").split(maxsplit=1) or [""])[0][:64]
    await bot_common.send_html(
        message,
        f"🤖 Неизвестная команда {bot_common.esc(command)}.\n"
        "Доступны: /start, /tree, /library, /ai, /teachers, /forum, /upload, "
        "/cabinet, /cancel, /settings. Для администратора: /mod, /reports, /discover, "
        "/add_tg, /add_github, /add_site.",
    )


__all__ = [
    "BOT_COMMANDS_LIST",
    "MENU_BUTTON_HANDLERS",
    "_open_search_hint",
    "cmd_ai_entry",
    "cmd_cabinet_entry",
    "cmd_cancel_entry",
    "cmd_forum_entry",
    "cmd_library_entry",
    "cmd_start",
    "cmd_teachers_entry",
    "cmd_tree_entry",
    "fallback_router",
    "file_in_wrong_fsm_state",
    "fsm_cancel",
    "main_menu_dispatch",
    "non_text_in_fsm_state",
    "pre_router",
    "router",
    "unknown_command",
]
