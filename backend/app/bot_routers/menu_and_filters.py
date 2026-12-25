"""Главное меню, быстрый поиск, фильтры и fallback-обработчики бота (W5-02)."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

from ..http_clients import use_async_http_client
from ..services.search_guard import guard_bot_query
from . import common as bot_common
from .bot_core import (
    ADMIN_API_TOKEN,
    API_URL,
    BOT_TOKEN,
    FILTER_MAP,
    PUBLIC_WEB_URL,
    TG_ADMIN_CHAT_ID,
    TG_ADMIN_USER_IDS,
    TG_STAGING_DIR,
    UGC_API,
    UGC_BOT_TOKEN,
    _ADMIN_DENY_TEXT,
    _ALBUM_TTL_SECONDS,
    _DIGEST_STATE_KEY,
    _MAX_ALBUM_BUFFERS,
    _MAX_MOD_FILE_BYTES,
    _SEEN_REPORTS_MAX,
    _SEEN_REPORTS_STATE_KEY,
    _STATE_TTL_WEEK,
    _UGC_BOT_TOKEN_ERR,
    _UGC_BOT_TOKEN_FALLBACK,
    _admin_headers,
    _api_call,
    _command_arg,
    _is_admin,
    _msg_text_base,
    _staging_file,
    _user_cookie,
    bot,
    dp,
    get_course_keyboard,
    get_filter_keyboard,
    get_main_keyboard,
    get_type_keyboard,
    logger,
    FilterStates,
    ModerationStates,
    UploadStates,
    MODERATION_BATCH,
    MODERATION_POLL_SECONDS,
)

from . import (
    ai_search as ai_section,
    cabinet as cabinet_section,
    forum as forum_section,
    library as library_section,
    teachers as teachers_section,
    tree as tree_section,
)
from .ugc_upload import _upload_help
from aiogram.types import BotCommand

MENU_BUTTON_HANDLERS = {
    bot_common.BTN_TREE: tree_section.open_tree,
    bot_common.BTN_LIBRARY: library_section.open_library,
    bot_common.BTN_AI: ai_section.open_ai,
    bot_common.BTN_TEACHERS: teachers_section.open_teachers,
    bot_common.BTN_FORUM: forum_section.open_forum,
    bot_common.BTN_CABINET: cabinet_section.open_cabinet,
}

BOT_COMMANDS_LIST = [
    BotCommand(command=name, description=desc)
    for name, desc in bot_common.BOT_COMMANDS
]

pre_router = Router(name="menu_pre")
router = Router(name="menu_and_filters")
fallback_router = Router(name="fallback")


async def _open_search_hint(message: types.Message) -> None:
    await message.answer(
        "🔍 Просто напишите название материала или предмет в чат — найду в библиотеке.",
        reply_markup=get_main_keyboard(),
    )


def _b():
    import sys

    return sys.modules.get("app.bot")


@pre_router.message(StateFilter("*"), F.text.in_(bot_common.MAIN_MENU_BUTTONS))
async def main_menu_dispatch(message: types.Message, state: FSMContext) -> None:
    """Кнопка нижнего меню В ЛЮБОМ FSM-состоянии: сброс FSM + открытие раздела.

    Объявлен ДО FSM-хэндлеров текста и ДО общего поиска: текст кнопки меню
    никогда не улетает в ИИ, заголовок ветки или фильтр.
    """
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
    parts = (message.text or "").strip().split(maxsplit=1)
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


@pre_router.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await state.update_data(active_filter="all")
    await message.answer(
        "Привет! Я бот Студенческого хаба. 🎓\n"
        "Это карманная версия сайта: Дерево МАИ, Библиотека с фильтрами и скачиванием "
        "файлов, ИИ-поиск, Преподаватели и отзывы, Форум, загрузка материалов и личный "
        "кабинет с избранным.\n"
        "Выберите раздел на клавиатуре ниже или просто напишите название материала.",
        reply_markup=get_main_keyboard(),
    )
    tma_btn = bot_common.webapp_btn("📱 Открыть приложение STUDENT DUMP", "/")
    if tma_btn is not None:
        await message.answer(
            "Быстрый запуск веб-версии прямо в Telegram:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]),
        )


@pre_router.message(StateFilter(FilterStates), ~F.text)
async def filter_state_non_text(message: types.Message, state: FSMContext) -> None:
    await message.answer(
        "⚠️ Сейчас ожидается текст: введите название (например, «физика») "
        "или нажмите «Отмена», чтобы вернуться в меню.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")]]
        ),
    )


@pre_router.callback_query(F.data == "fsm_cancel")
async def fsm_cancel(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Выход из FSM-состояния (фильтры/уточнения) без `/start`."""
    await state.set_state(None)
    await state.update_data(active_filter="all")
    try:
        await callback.answer("Отменено")
    except Exception:  # noqa: BLE001 — callbacks Telegram могут отвалиться
        pass
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
    _b_mod = _b()
    _cur_bot = _b_mod.bot if _b_mod is not None else bot
    await _cur_bot.send_message(
        callback.from_user.id, "Вы вернулись в главное меню.", reply_markup=get_main_keyboard()
    )


@router.message(F.text, ~F.text.startswith("/"), StateFilter(None))
async def handle_message(message: types.Message, state: FSMContext):
    text = message.text

    # Логика поиска
    # Пакет C (Контур 4): цензура запроса ДО отправки в backend (мат/жёсткий блок).
    refusal = guard_bot_query(text)
    if refusal:
        await message.answer(refusal)
        return
    # Фаза 24 (аудит P1-4): троттлинг на чат — не чаще N поисков в минуту.
    _b_mod = _b()
    _throttle = _b_mod.search_throttle if _b_mod is not None else None
    if _throttle is not None:
        allowed, retry_after = _throttle.check(message.chat.id)
    else:
        from .bot_core import search_throttle as _st

        allowed, retry_after = _st.check(message.chat.id)
    if not allowed:
        await message.answer(
            f"⏳ Слишком много поисковых запросов подряд. "
            f"Попробуйте через {retry_after} с — так бот не спамит сервер и Telegram."
        )
        return
    data = await state.get_data()
    # W4-04 (P2-26): единый поиск с сайтом и library.py — GET /materials?q=...&sort=relevance.
    params: dict = {"q": text[:200], "sort": "relevance", "page": 1, "page_size": 8}

    if data.get("active_filter") and data["active_filter"] != "all":
        params["type"] = data["active_filter"]
    if data.get("f_discipline"): params["discipline"] = data["f_discipline"]
    if data.get("f_teacher"): params["teacher"] = data["f_teacher"]
    if data.get("f_institute"): params["institute"] = data["f_institute"]
    if data.get("f_course"): params["course"] = data["f_course"]

    _cur_bot = _b_mod.bot if _b_mod is not None else bot
    await _cur_bot.send_chat_action(chat_id=message.chat.id, action="typing")

    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=bot_common.DEFAULT_TIMEOUT,
    ) as (client, is_pooled):
        try:
            req_kwargs = {"timeout": bot_common.DEFAULT_TIMEOUT} if is_pooled else {}
            user_id = getattr(getattr(message, "from_user", None), "id", None)
            resp = await client.get(
                f"{API_URL}/materials",
                params=params,
                headers=bot_common.tg_headers(user_id),
                cookies=_user_cookie(message),
                **req_kwargs,
            )
            if resp.status_code != 200:
                logging.warning("Поиск /search вернул HTTP %s", resp.status_code)
                await message.answer(
                    bot_common.http_error_text(resp, subject="Поиск"),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                return
            data = resp.json()
            items = data.get("items", [])
            warning_msg = data.get("message", "") # Получаем сообщение об отмене фильтров

            # H-6: HTML вместо Markdown + html.escape пользовательских строк
            # (в названии мог оказаться `<`, `&`, `*` — Markdown падал с
            # TelegramBadRequest и ответ не доходил).
            response_text = f"🔎 Поиск: <b>{html.escape(str(text))}</b>\n"

            # Выводим активные фильтры
            active_filters = []
            if params.get("discipline"): active_filters.append(f"Предмет: {html.escape(str(params['discipline']))}")
            if params.get("teacher"): active_filters.append(f"Препод: {html.escape(str(params['teacher']))}")
            if params.get("course"): active_filters.append(f"Курс: {html.escape(str(params['course']))}")
            if params.get("type"): active_filters.append(f"Тип: {html.escape(str(params['type']))}")

            if active_filters:
                response_text += " | ".join(active_filters) + "\n\n"
            else:
                response_text += "\n"

            # Если бэкенд вернул предупреждение (что это не 100% совпадение)
            if warning_msg and items:
                response_text += "ℹ️ <i>Совпадение не по всем параметрам, показаны ближайшие варианты.</i>\n\n"

            if not items:
                response_text += html.escape(warning_msg) if warning_msg else "Ничего не найдено 😔"
            else:
                for i, item in enumerate(items[:5], 1):
                    web_url = f"{PUBLIC_WEB_URL}/m/{item['id']}"
                    response_text += (
                        f"{i}. 📄 <b>{html.escape(str(item['title']))}</b>\n"
                        f"   🔗 {html.escape(web_url)}\n\n"
                    )

            # Пакет F2: быстрые кнопки 1–5 → карточка материала с «📥 Скачать».
            quick_buttons = [
                InlineKeyboardButton(text=str(i), callback_data=f"mt:{int(item['id'])}")
                for i, item in enumerate(items[:5], 1)
                if str(item.get("id") or "").isdigit()
            ]
            result_markup = (
                InlineKeyboardMarkup(inline_keyboard=[quick_buttons]) if quick_buttons else None
            )
            await message.answer(
                response_text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=result_markup,
            )
        except TelegramBadRequest as exc:
            # Экранирование не спасло (например, слишком длинный текст) — не роняем бота.
            logging.error("Telegram отклонил сообщение: %s", exc)
            await message.answer("Не удалось отформатировать ответ — попробуйте короче.")
        except Exception as e:
            logging.error(f"Ошибка API: {e}")
            await message.answer("Ошибка сервера.")


@router.callback_query(F.data.startswith("set_f_"))
async def choose_filter_text(callback: types.CallbackQuery, state: FSMContext):
    filter_type = callback.data.replace("set_f_", "")
    
    prompts = {
        "discipline": ("Введите название предмета (или напишите 'Сброс'):", FilterStates.waiting_for_discipline),
        "teacher": ("Введите ФИО преподавателя (или 'Сброс'):", FilterStates.waiting_for_teacher),
        "institute": ("Введите название кафедры (или 'Сброс'):", FilterStates.waiting_for_institute)
    }
    
    if filter_type in prompts:
        text, next_state = prompts[filter_type]
        await state.set_state(next_state)
        await callback.message.edit_text(text)
    elif filter_type == "course":
        await callback.message.edit_text("Выберите курс:", reply_markup=get_course_keyboard())


@router.callback_query(F.data.startswith("c_"))
async def save_course(callback: types.CallbackQuery, state: FSMContext):
    course = int(callback.data.split("_")[1])
    await state.update_data(f_course=course)
    data = await state.get_data()
    await callback.message.edit_text("Фильтры обновлены:", reply_markup=get_filter_keyboard(data))


@router.callback_query(F.data == "back_to_filters")
async def back_to_filters(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await callback.message.edit_text("Настройте параметры поиска:", reply_markup=get_filter_keyboard(data))


@router.callback_query(F.data == "reset_filters")
async def reset_filters(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(f_discipline=None, f_teacher=None, f_institute=None, f_course=None)
    data = await state.get_data()
    await callback.message.edit_text("Все фильтры сброшены:", reply_markup=get_filter_keyboard(data))


@router.message(FilterStates.waiting_for_discipline, F.text, ~F.text.startswith("/"))
async def save_discipline(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_discipline=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))


@router.message(FilterStates.waiting_for_teacher, F.text, ~F.text.startswith("/"))
async def save_teacher(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_teacher=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))


@router.message(FilterStates.waiting_for_institute, F.text, ~F.text.startswith("/"))
async def save_institute(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_institute=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))


@fallback_router.message(StateFilter("*"), F.photo | F.document)
async def file_in_wrong_fsm_state(message: types.Message) -> None:
    """Фото/документ внутри чужого FSM-шага не уходят в UGC (W4-04 P1-33)."""
    await message.answer(
        "⚠️ Сейчас бот ожидает текстовый ответ.\n"
        "Отправьте текст или нажмите /cancel, чтобы отменить текущий шаг."
    )


@fallback_router.message(F.text, F.text.startswith("/"))
async def unknown_command(message: types.Message) -> None:
    command = ((message.text or "").split(maxsplit=1) or [""])[0][:64]
    await message.answer(
        f"🤖 Неизвестная команда {html.escape(command)}.\n"
        "Доступны: /start, /tree, /library, /ai, /teachers, /forum, /upload, "
        "/cabinet, /cancel, /settings. Для администратора: /mod, /reports, /discover, "
        "/add_tg, /add_github, /add_site.",
        parse_mode="HTML",
    )
