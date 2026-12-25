"""UGC-загрузка (фото/документы/альбомы) и настройки автора `/settings` (W5-02)."""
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
from ..services import tg_upload_flow as flow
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
    UGC_PREFS_API,
    MAX_UPLOAD_MB,
    TG_DOWNLOAD_LIMIT_MB,
    WEB_UPLOAD_URL,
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

def _b():
    import sys

    return sys.modules.get("app.bot")


router = Router(name="ugc_upload")
fsm_router = Router(name="ugc_upload_fsm")
_ALBUM_BUFFER: dict[str, dict[str, Any]] = {}
_ALBUM_TASKS: dict[str, asyncio.Task] = {}




def _too_big_text() -> str:
    """Понятный ответ на лимит Bot API 20 МБ (не падаем исключением)."""
    return (
        "📦 Файл больше 20 МБ: Telegram Bot API не отдаёт боту такие файлы.\n"
        f"Загрузите его через веб-форму {WEB_UPLOAD_URL} — там доступно до "
        f"{MAX_UPLOAD_MB} МБ на файл."
    )


def _ugc_headers(user_id: int | None) -> dict[str, str]:
    headers = {"X-Bot-Token": UGC_BOT_TOKEN}
    if user_id:
        headers["X-TG-User-Id"] = str(int(user_id))
        # W1-05 (P2-11): изолируем per-IP лимиты UGC между пользователями бота.
        headers["X-Forwarded-For"] = bot_common.user_pseudo_ip(int(user_id))
    return headers


async def _ugc_call(method: str, url: str, user_id: int | None, **kwargs) -> httpx.Response:
    """Запрос к внутреннему UGC-API с токеном бота (без прокси, до 3 минут)."""
    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=180,
    ) as (client, is_pooled):
        if is_pooled:
            kwargs.setdefault("timeout", 180)
        return await client.request(method, url, headers=_ugc_headers(user_id), **kwargs)


async def _fetch_prefs(user_id: int | None) -> dict | None:
    try:
        response = await _ugc_call("GET", UGC_PREFS_API, user_id)
        if response.status_code == 200:
            return response.json()
    except Exception as exc:  # noqa: BLE001
        logging.info("Настройки загрузки недоступны: %s", exc)
    return None


async def _save_prefs(user_id: int | None, **values) -> bool:
    try:
        response = await _ugc_call("PUT", UGC_PREFS_API, user_id, json=values)
        return response.status_code == 200
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось сохранить настройки загрузки: %s", exc)
        return False


async def _download_document(document: types.Document) -> tuple[str, bytes, str] | None:
    size_mb = int(document.file_size or 0) / (1024 * 1024)
    if size_mb > TG_DOWNLOAD_LIMIT_MB:
        return None
    try:
        info = await (_b().bot if _b() is not None else bot).get_file(document.file_id)
    except TelegramBadRequest as exc:
        if "too big" in str(exc).lower():
            return None
        raise
    info_size = int(getattr(info, "file_size", 0) or 0) / (1024 * 1024)
    if info_size > TG_DOWNLOAD_LIMIT_MB:
        return None
    buffer = await (_b().bot if _b() is not None else bot).download_file(info.file_path)
    return (
        document.file_name or "file.bin",
        buffer.read(),
        document.mime_type or "application/octet-stream",
    )


async def _download_photo(photo: types.PhotoSize) -> tuple[str, bytes, str]:
    info = await (_b().bot if _b() is not None else bot).get_file(photo.file_id)
    buffer = await (_b().bot if _b() is not None else bot).download_file(info.file_path)
    return (f"photo-{photo.file_unique_id}.jpg", buffer.read(), "image/jpeg")


def _remember_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=flow.REMEMBER_BUTTON, callback_data="ugcpref:on")],
            [InlineKeyboardButton(text=flow.FORGET_BUTTON, callback_data="ugcpref:menu")],
            [InlineKeyboardButton(text=flow.SKIP_BUTTON, callback_data="ugcpref:skip")],
        ]
    )


async def _send_ugc(
    chat_id: int,
    user_id: int | None,
    files: list[tuple[str, bytes, str]],
    caption: str,
    *,
    discipline: str = "",
    type_: str = "other",
) -> bool:
    """Отправляет набор файлов в UGC-API и показывает статус по-русски.

    Возвращает `True`, если backend принял загрузку (`200`), и `False` при
    ошибке сети/валидации — вызывающий код не должен делать вид, что всё прошло
    успешно (Фаза 24: `process_type` обязан проверять результат).
    """
    data = {
        "title": (caption or "").strip()[:200],
        "type": type_ or "other",
        "use_prefs": "1",
    }
    if discipline.strip():
        data["discipline"] = discipline.strip()[:200]
    multipart = [("files", (name, payload, mime)) for name, payload, mime in files]
    try:
        async with use_async_http_client(
            "bot_backend",
            client_cls=httpx.AsyncClient,
            trust_env=False,
            timeout=180,
        ) as (client, is_pooled):
            req_kwargs = {"timeout": 180} if is_pooled else {}
            response = await client.post(
                UGC_API, data=data, files=multipart, headers=_ugc_headers(user_id), **req_kwargs
            )
    except Exception as exc:  # noqa: BLE001 — сеть бота не должна ронять процесс
        await (_b().bot if _b() is not None else bot).send_message(
            chat_id, f"❌ Не удалось связаться с сервером: {html.escape(str(exc))}"
        )
        return False

    if response.status_code == 200:
        result = response.json() or {}
        await (_b().bot if _b() is not None else bot).send_message(chat_id, flow.status_text(result, public_url=PUBLIC_WEB_URL))
        prefs = await _fetch_prefs(user_id)
        if result.get("status") == "pending" and not flow.prefs_ready(prefs):
            await (_b().bot if _b() is not None else bot).send_message(chat_id, flow.remember_prompt(), reply_markup=_remember_keyboard())
        return True

    detail = ""
    try:
        detail = str((response.json() or {}).get("detail") or "")
    except Exception:  # noqa: BLE001
        detail = response.text[:200]
    await (_b().bot if _b() is not None else bot).send_message(chat_id, flow.http_error_text(response.status_code, detail))
    return False


async def _album_add(message: types.Message, item: tuple[str, bytes, str]) -> None:
    """Склеивает альбом (`media_group_id`) с коротким дебаунсом и лимитами памяти."""
    import time

    now_mono = time.monotonic()
    stale_keys = [
        k for k, v in _ALBUM_BUFFER.items()
        if (now_mono - float(v.get("ts") or 0.0)) > _ALBUM_TTL_SECONDS
    ]
    for k in stale_keys:
        task = _ALBUM_TASKS.pop(k, None)
        if task is not None:
            task.cancel()
        _ALBUM_BUFFER.pop(k, None)
    while len(_ALBUM_BUFFER) >= _MAX_ALBUM_BUFFERS:
        oldest_key = min(
            _ALBUM_BUFFER.keys(),
            key=lambda k: float(_ALBUM_BUFFER[k].get("ts") or 0.0),
        )
        task = _ALBUM_TASKS.pop(oldest_key, None)
        if task is not None:
            task.cancel()
        _ALBUM_BUFFER.pop(oldest_key, None)

    group = str(message.media_group_id or "")
    if not group:
        await (_b()._send_ugc if _b() is not None else _send_ugc)(
            message.chat.id,
            getattr(message.from_user, "id", None),
            [item],
            message.caption or "",
        )
        return

    entry = _ALBUM_BUFFER.setdefault(
        group,
        {
            "items": [],
            "chat_id": message.chat.id,
            "user_id": getattr(message.from_user, "id", None),
            "caption": "",
            "ts": now_mono,
        },
    )
    entry["ts"] = now_mono
    if len(entry["items"]) < flow.MAX_ALBUM_PHOTOS:
        entry["items"].append(item)
    if not entry["caption"] and message.caption:
        entry["caption"] = message.caption

    previous = _ALBUM_TASKS.pop(group, None)
    if previous is not None:
        previous.cancel()
    _ALBUM_TASKS[group] = asyncio.create_task(_album_flush_later(group))


async def _album_flush_later(group: str) -> None:
    try:
        await asyncio.sleep(flow.MEDIA_GROUP_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return
    _ALBUM_TASKS.pop(group, None)
    entry = _ALBUM_BUFFER.pop(group, None)
    if not entry or not entry["items"]:
        return
    await (_b()._send_ugc if _b() is not None else _send_ugc)(entry["chat_id"], entry["user_id"], entry["items"], entry["caption"])


async def _upload_help(message: types.Message) -> None:
    text_value = (
        "➕ <b>Загрузка материалов</b>\n"
        "Просто отправьте файл (PDF, DOCX, PPTX, TXT, MD), фото или альбом фото — "
        "фото склеятся в один PDF.\n"
        "Название и предмет можно указать в подписи к файлу.\n"
        f"📦 Файлы больше {TG_DOWNLOAD_LIMIT_MB} МБ лучше загрузить через веб-форму: "
        f"{WEB_UPLOAD_URL}\n"
        "После отправки файл уходит на автоматическую проверку и появляется в "
        "библиотеке сразу после авто-аудита."
    )
    await message.answer(
        text_value,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=get_main_keyboard(),
    )


async def _prefs_keyboard(prefs: dict | None) -> InlineKeyboardMarkup:
    """Все активные институты МАИ (сеткой по 2 в ряд) для `/settings` + сброс режима."""
    rows: list[list[InlineKeyboardButton]] = []
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)("GET", "/structure/institutes")
        if response.status_code == 200:
            current = (prefs or {}).get("institute_id")
            items = [
                inst for inst in (response.json() or [])
                if inst.get("is_active_schedule", True)
            ]
            pair: list[InlineKeyboardButton] = []
            for inst in items:
                inst_id = int(inst["id"])
                mark = "✅ " if current and inst_id == int(current) else "🏫 "
                number = inst.get("number") or inst_id
                short = str(inst.get("short_name") or "").strip()
                label = f"{mark}ПИШ (№{number})" if (str(inst.get("kind") or "").lower() == "school" or int(number) == 14) else f"{mark}№{number} {short}".strip()
                pair.append(
                    InlineKeyboardButton(
                        text=label[:32],
                        callback_data=f"ugcpref:inst:{inst_id}",
                    )
                )
                if len(pair) == 2:
                    rows.append(pair)
                    pair = []
            if pair:
                rows.append(pair)
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник институтов недоступен: %s", exc)
    rows.append(
        [InlineKeyboardButton(text="♻️ Сбросить настройки", callback_data="ugcpref:reset")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(StateFilter("*"), Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext) -> None:
    """`/cancel` в любом состоянии: сброс FSM и возврат в главное меню."""
    await state.clear()
    await state.update_data(active_filter="all")
    await message.answer(
        "❌ Действие отменено. Вы в главном меню.", reply_markup=get_main_keyboard()
    )


@router.message(Command("upload"))
async def cmd_upload(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await _upload_help(message)


@router.message(StateFilter(None), F.photo)
async def ugc_photo(message: types.Message) -> None:
    """Фото и альбомы принимаются сразу: одно фото → 1 стр., альбом → N стр."""
    try:
        item = await _download_photo(message.photo[-1])
    except Exception as exc:  # noqa: BLE001
        await message.answer(
            f"❌ Не удалось скачать фото: {html.escape(str(exc))}", parse_mode="HTML"
        )
        return
    await _album_add(message, item)


@router.message(StateFilter(None), F.document)
async def ugc_document(message: types.Message) -> None:
    """Документ (PDF/DOCX/PPTX/TXT/MD) — один шаг, без вопросов о названии."""
    document = message.document
    try:
        item = await _download_document(document)
    except Exception as exc:  # noqa: BLE001
        if "too big" in str(exc).lower():
            tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
            kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
            await message.answer(_too_big_text(), reply_markup=kb_up)
            return
        await message.answer(
            f"❌ Не удалось скачать файл: {html.escape(str(exc))}", parse_mode="HTML"
        )
        return
    if item is None:
        tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
        kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
        await message.answer(_too_big_text(), reply_markup=kb_up)
        return
    await (_b()._send_ugc if _b() is not None else _send_ugc)(
        message.chat.id, getattr(message.from_user, "id", None), [item], message.caption or ""
    )


@router.message(Command("settings"))
async def cmd_settings(message: types.Message, state: FSMContext) -> None:
    """Настройки загрузки: институт по умолчанию и режим «больше не спрашивать»."""
    await state.clear()
    user_id = getattr(message.from_user, "id", None)
    prefs = await _fetch_prefs(user_id)
    await message.answer(flow.settings_text(prefs), reply_markup=await _prefs_keyboard(prefs))


@router.callback_query(F.data.startswith("ugcpref:"))
async def ugc_prefs_callback(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = getattr(callback.from_user, "id", None)

    if action == "on":
        ok = await _save_prefs(user_id, skip_prompts=True)
        await callback.answer("Включено" if ok else "Не удалось")
        if ok and callback.message:
            await callback.message.edit_text(
                "✅ Режим «больше не спрашивать» включён: файлы принимаются сразу."
            )
        return
    if action == "skip":
        await callback.answer("Ок")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
        return
    if action == "menu":
        prefs = await _fetch_prefs(user_id)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                flow.settings_text(prefs), reply_markup=await _prefs_keyboard(prefs)
            )
        return
    if action == "inst" and len(parts) > 2 and parts[2].isdigit():
        ok = await _save_prefs(user_id, institute_id=int(parts[2]), skip_prompts=True)
        await callback.answer("Сохранено" if ok else "Ошибка")
        if ok and callback.message:
            await callback.message.edit_text(
                "✅ Институт сохранён, режим «больше не спрашивать» включён."
            )
        return
    if action == "reset":
        try:
            await _ugc_call("DELETE", UGC_PREFS_API, user_id)
            await callback.answer("Сброшено")
            if callback.message:
                await callback.message.edit_text("♻️ Настройки загрузки сброшены.")
        except Exception:  # noqa: BLE001
            await callback.answer("Не удалось сбросить", show_alert=True)
        return
    await callback.answer()


@fsm_router.message(UploadStates.waiting_for_file, F.document)
async def process_file(message: types.Message, state: FSMContext):
    doc = message.document
    file_size = int(getattr(doc, "file_size", 0) or 0)
    if file_size > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
        kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
        await message.answer(_too_big_text(), reply_markup=kb_up)
        return
    allowed = (".pdf", ".docx", ".pptx", ".txt", ".md")
    if not (doc.file_name or "").lower().endswith(allowed):
        await message.answer(
            "Поддерживаются PDF, DOCX, PPTX, TXT и MD. "
            "Фото можно просто отправить в чат — они склеятся в один PDF."
        )
        return
    await state.update_data(file_id=doc.file_id, file_name=doc.file_name)
    await state.set_state(UploadStates.waiting_for_title)
    await message.answer(
        f"Файл «{html.escape(str(doc.file_name or ''))}» принят.\n\n"
        "Шаг 1 из 3: введите название материала.",
        parse_mode="HTML",
    )


@fsm_router.message(UploadStates.waiting_for_title, F.text, ~F.text.startswith("/"))
async def process_title(message: types.Message, state: FSMContext):
    await state.update_data(title=message.text)
    await state.set_state(UploadStates.waiting_for_discipline)
    await message.answer("Шаг 2 из 3: введите предмет / дисциплину.")


@fsm_router.message(UploadStates.waiting_for_discipline, F.text, ~F.text.startswith("/"))
async def process_discipline(message: types.Message, state: FSMContext):
    await state.update_data(discipline=message.text)
    await state.set_state(UploadStates.waiting_for_type)
    await message.answer("Шаг 3 из 3: выберите тип материала:", reply_markup=get_type_keyboard())


@fsm_router.callback_query(UploadStates.waiting_for_type, F.data.startswith("type_"))
async def process_type(callback: types.CallbackQuery, state: FSMContext):
    """Пошаговая загрузка: тот же внутренний UGC-эндпоинт, что у фото/файлов."""
    mat_type = (callback.data or "").replace("type_", "") or "other"
    data = await state.get_data()
    await callback.message.edit_text("Загрузка на сервер...")

    try:
        file_info = await (_b().bot if _b() is not None else bot).get_file(data["file_id"])
        if int(getattr(file_info, "file_size", 0) or 0) > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
            await state.clear()
            await callback.message.edit_text(_too_big_text())
            return
        file_bytes = await (_b().bot if _b() is not None else bot).download_file(file_info.file_path)
    except TelegramBadRequest as exc:
        await state.clear()
        await callback.message.edit_text(
            _too_big_text() if "too big" in str(exc).lower() else f"❌ Не удалось скачать файл: {html.escape(str(exc))}"
        )
        return
    payload_bytes = file_bytes.read()
    if len(payload_bytes) > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await state.clear()
        await callback.message.edit_text(_too_big_text())
        return

    # H-11: единый путь — `/internal/ugc/materials` с `X-Bot-Token`
    # (`uploader_kind=bot`), а не публичный `/ugc/materials` по cookie.
    sent = await (_b()._send_ugc if _b() is not None else _send_ugc)(
        callback.message.chat.id,
        getattr(callback.from_user, "id", None),
        [
            (
                data.get("file_name") or "file.bin",
                payload_bytes,
                "application/octet-stream",
            )
        ],
        data.get("title") or "",
        discipline=data.get("discipline") or "",
        type_=mat_type,
    )

    await state.clear()
    # Фаза 24: результат `_send_ugc` больше не игнорируется — пользователь видит
    # честный итог (при ошибке `_send_ugc` уже показал причину).
    if sent:
        await (_b().bot if _b() is not None else bot).send_message(
            callback.message.chat.id,
            "Вы вернулись в главное меню.",
            reply_markup=get_main_keyboard(),
        )
    else:
        await (_b().bot if _b() is not None else bot).send_message(
            callback.message.chat.id,
            "Загрузка не завершилась — отправьте файл ещё раз или воспользуйтесь веб-формой "
            f"{WEB_UPLOAD_URL}.",
            reply_markup=get_main_keyboard(),
        )


@fsm_router.callback_query(F.data == "cancel_upload")
async def cancel_upload(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Загрузка отменена.")
    await callback.message.answer("Вы вернулись в главное меню.", reply_markup=get_main_keyboard())
