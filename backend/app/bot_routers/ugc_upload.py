"""UGC-загрузка (фото/документы/альбомы) и настройки автора `/settings` (Фаза F.5)."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import html
import logging
import tempfile
import time
from typing import Any

import httpx
from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..http_clients import use_async_http_client
from ..services import tg_upload_flow as flow
from . import common as bot_common
from .bot_core import (
    MAX_UPLOAD_MB, PUBLIC_WEB_URL, TG_DOWNLOAD_LIMIT_MB, UGC_API, UGC_BOT_TOKEN,
    UGC_PREFS_API, WEB_UPLOAD_URL, _ALBUM_TTL_SECONDS, _MAX_ALBUM_BUFFERS,
    _api_call, bot, get_main_keyboard,
)


@dataclass(slots=True)
class AlbumItem:
    """Лёгкие метаданные элемента альбома (~200 Б, без бинарных байтов в RAM)."""

    message_id: int
    file_id: str
    filename: str
    mime_type: str
    size: int
    is_photo: bool


def _b():
    import sys

    return sys.modules.get("app.bot")


def _bot_ref():
    b_mod = _b()
    return b_mod.bot if b_mod is not None and getattr(b_mod, "bot", None) is not None else bot


router = Router(name="ugc_upload")
fsm_router = Router(name="ugc_upload_fsm")
_ALBUM_BUFFER: dict[str, dict[str, Any]] = {}
_ALBUM_GROUP_TASKS: dict[str, asyncio.Task[Any]] = {}
_ALBUM_TASKS: set[asyncio.Task[Any]] = set()


async def wait_album_tasks(timeout: float = 3.0) -> None:
    """Дожидается/отменяет фоновые задачи сборки альбомов при остановке бота."""
    if not _ALBUM_TASKS:
        return
    _done, still_running = await asyncio.wait(list(_ALBUM_TASKS), timeout=max(0.1, float(timeout)))
    for task in still_running:
        task.cancel()
    if still_running:
        await asyncio.gather(*still_running, return_exceptions=True)


def _too_big_text() -> str:
    return (
        f"📦 Файл больше {TG_DOWNLOAD_LIMIT_MB} МБ: Telegram Bot API не отдаёт боту такие файлы.\n"
        f"Загрузите его через веб-форму {WEB_UPLOAD_URL} — там доступно до {MAX_UPLOAD_MB} МБ на файл."
    )


def _too_big_keyboard() -> InlineKeyboardMarkup | None:
    tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
    return InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None


def _ugc_headers(user_id: int | None) -> dict[str, str]:
    headers = {"X-Bot-Token": UGC_BOT_TOKEN}
    if user_id:
        headers["X-TG-User-Id"] = str(int(user_id))
        headers["X-Forwarded-For"] = bot_common.user_pseudo_ip(int(user_id))
    return headers


async def _ugc_call(method: str, url: str, user_id: int | None, **kwargs) -> httpx.Response:
    """Запрос к внутреннему UGC-API с токеном бота (без прокси, до 3 минут)."""
    async with use_async_http_client(
        "bot_backend", client_cls=httpx.AsyncClient, trust_env=False, timeout=180,
    ) as (client, is_pooled):
        if is_pooled:
            kwargs.setdefault("timeout", 180)
        return await client.request(method, url, headers=_ugc_headers(user_id), **kwargs)


async def _fetch_prefs(user_id: int | None) -> dict | None:
    try:
        response = await _ugc_call("GET", UGC_PREFS_API, user_id)
        return response.json() if response.status_code == 200 else None
    except Exception as exc:  # noqa: BLE001
        logging.info("Настройки загрузки недоступны: %s", exc)
        return None


async def _save_prefs(user_id: int | None, **values) -> bool:
    try:
        return (await _ugc_call("PUT", UGC_PREFS_API, user_id, json=values)).status_code == 200
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось сохранить настройки загрузки: %s", exc)
        return False


def _remember_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=flow.REMEMBER_BUTTON, callback_data="ugcpref:on")],
        [InlineKeyboardButton(text=flow.FORGET_BUTTON, callback_data="ugcpref:menu")],
        [InlineKeyboardButton(text=flow.SKIP_BUTTON, callback_data="ugcpref:skip")],
    ])


def _photo_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 Загрузить в базу", callback_data="ugcconf:send")],
        [InlineKeyboardButton(text="⚙️ Настроить предмет", callback_data="ugcpref:menu")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="ugcconf:cancel")],
    ])


async def _download_item_to_spool(item: AlbumItem) -> tuple[tempfile.SpooledTemporaryFile, int] | None:
    """Потоково скачивает файл из Telegram во временный spool (<= 1 МБ в RAM)."""
    if item.size > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        return None
    use_bot = _bot_ref()
    try:
        info = await use_bot.get_file(item.file_id)
    except TelegramBadRequest as exc:
        if "too big" in str(exc).lower():
            return None
        raise
    info_size = int(getattr(info, "file_size", 0) or 0)
    if info_size > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        return None
    spool = tempfile.SpooledTemporaryFile(max_size=1_048_576, mode="w+b")
    try:
        res = await use_bot.download_file(info.file_path, destination=spool)
        if spool.tell() == 0 and res is not None and res is not spool and hasattr(res, "read"):
            if (raw := res.read()):
                spool.write(raw)
        spool.seek(0)
        return spool, info_size or item.size
    except Exception:
        spool.close()
        raise


async def _send_ugc(
    chat_id: int, user_id: int | None, files: list[tuple[str, Any, str]],
    caption: str, *, discipline: str = "", type_: str = "other",
) -> bool:
    """Отправляет набор файлов в `/internal/ugc/materials` и показывает статус."""
    data = {"title": (caption or "").strip()[:200], "type": type_ or "other", "use_prefs": "1"}
    if discipline.strip():
        data["discipline"] = discipline.strip()[:200]
    multipart = [("files", (name, payload, mime)) for name, payload, mime in files]
    use_bot = _bot_ref()
    try:
        async with use_async_http_client(
            "bot_backend", client_cls=httpx.AsyncClient, trust_env=False, timeout=180,
        ) as (client, is_pooled):
            req_kwargs = {"timeout": 180} if is_pooled else {}
            response = await client.post(UGC_API, data=data, files=multipart, headers=_ugc_headers(user_id), **req_kwargs)
    except Exception as exc:  # noqa: BLE001
        await use_bot.send_message(chat_id, f"❌ Не удалось связаться с сервером: {html.escape(str(exc))}")
        return False

    if response.status_code == 200:
        result = response.json() or {}
        await use_bot.send_message(chat_id, flow.status_text(result, public_url=PUBLIC_WEB_URL))
        if result.get("status") == "pending" and not flow.prefs_ready(await _fetch_prefs(user_id)):
            await use_bot.send_message(chat_id, flow.remember_prompt(), reply_markup=_remember_keyboard())
        return True
    try:
        detail = str((response.json() or {}).get("detail") or "")
    except Exception:  # noqa: BLE001
        detail = response.text[:200]
    await use_bot.send_message(chat_id, flow.http_error_text(response.status_code, detail))
    return False


async def _send_items_spooled(chat_id: int, user_id: int | None, items: list[AlbumItem], caption: str) -> bool:
    """Скачивает элементы под `DOWNLOAD_SEMAPHORE` в `SpooledTemporaryFile` и шлёт 1 запрос."""
    spools: list[tempfile.SpooledTemporaryFile] = []
    files_payload: list[tuple[str, Any, str]] = []
    too_big, use_bot = False, _bot_ref()
    try:
        async with bot_common.DOWNLOAD_SEMAPHORE:
            for item in items:
                try:
                    downloaded = await _download_item_to_spool(item)
                except Exception as exc:  # noqa: BLE001
                    await use_bot.send_message(chat_id, f"❌ Не удалось скачать файл: {html.escape(str(exc))}", parse_mode="HTML")
                    return False
                if downloaded is None:
                    too_big = True
                    continue
                spools.append(downloaded[0])
                files_payload.append((item.filename, downloaded[0], item.mime_type))
        if not files_payload:
            if too_big:
                await use_bot.send_message(chat_id, _too_big_text(), reply_markup=_too_big_keyboard())
            return False
        sender = _send_ugc
        if (b_mod := _b()) is not None and (b_sender := getattr(b_mod, "_send_ugc", None)) is not None and b_sender is not _ORIG_SEND_UGC:
            sender = b_sender
        return await sender(chat_id, user_id, files_payload, caption)
    finally:
        for sp in spools:
            try:
                sp.close()
            except Exception:  # noqa: BLE001
                pass


async def _evict_album_overflow(now_mono: float) -> None:
    for k in [k for k, v in _ALBUM_BUFFER.items() if (now_mono - float(v.get("ts") or 0.0)) > _ALBUM_TTL_SECONDS]:
        if (task := _ALBUM_GROUP_TASKS.pop(k, None)) is not None:
            task.cancel()
        _ALBUM_BUFFER.pop(k, None)
    use_bot = _bot_ref()
    while len(_ALBUM_BUFFER) >= _MAX_ALBUM_BUFFERS:
        oldest_key = min(_ALBUM_BUFFER.keys(), key=lambda k: float(_ALBUM_BUFFER[k].get("ts") or 0.0))
        if (task := _ALBUM_GROUP_TASKS.pop(oldest_key, None)) is not None:
            task.cancel()
        evicted = _ALBUM_BUFFER.pop(oldest_key, None)
        if (evicted_chat_id := (evicted or {}).get("chat_id")):
            try:
                await use_bot.send_message(int(evicted_chat_id), "⚠️ Очередь приёма перегружена — повторите отправку через минуту.")
            except Exception:  # noqa: BLE001
                pass


async def _album_add(message: types.Message, item: AlbumItem) -> None:
    """Склеивает альбом (`media_group_id`) в лёгком метаданных-буфере без `bytes` в RAM."""
    now_mono, group = time.monotonic(), str(message.media_group_id or "")
    if not group:
        await _send_items_spooled(message.chat.id, getattr(message.from_user, "id", None), [item], message.caption or "")
        return
    if group not in _ALBUM_BUFFER:
        await _evict_album_overflow(now_mono)
    entry = _ALBUM_BUFFER.setdefault(
        group, {"items": [], "chat_id": message.chat.id, "user_id": getattr(message.from_user, "id", None), "caption": "", "ts": now_mono, "total_bytes": 0},
    )
    entry["ts"] = now_mono
    max_items = flow.MAX_ALBUM_PHOTOS if item.is_photo else flow.MAX_ALBUM_DOCS
    if len(entry["items"]) < max_items and (int(entry["total_bytes"]) + item.size) <= flow.MAX_ALBUM_TOTAL_BYTES:
        entry["items"].append(item)
        entry["total_bytes"] = int(entry["total_bytes"]) + item.size
    if not entry["caption"] and message.caption:
        entry["caption"] = message.caption
    if (previous := _ALBUM_GROUP_TASKS.pop(group, None)) is not None:
        previous.cancel()
    task = asyncio.create_task(_album_flush_later(group))
    _ALBUM_TASKS.add(task)
    task.add_done_callback(_ALBUM_TASKS.discard)
    _ALBUM_GROUP_TASKS[group] = task


async def _album_flush_later(group: str) -> None:
    try:
        await asyncio.sleep(flow.MEDIA_GROUP_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return
    _ALBUM_GROUP_TASKS.pop(group, None)
    entry = _ALBUM_BUFFER.pop(group, None)
    if not entry or not entry["items"]:
        return
    items: list[AlbumItem] = list(entry["items"])
    items.sort(key=lambda x: x.message_id)
    await _send_items_spooled(entry["chat_id"], entry["user_id"], items, entry["caption"])


async def _upload_help(message: types.Message) -> None:
    await message.answer(
        flow.upload_help_text(TG_DOWNLOAD_LIMIT_MB, WEB_UPLOAD_URL, max_mb=MAX_UPLOAD_MB),
        parse_mode="HTML", disable_web_page_preview=True, reply_markup=get_main_keyboard(),
    )


async def _resolve_settings_names(prefs: dict | None, user_id: int | None) -> dict[str, str]:
    """Подтягивает человеческие названия института, шифр группы и название предмета."""
    names: dict[str, str] = {}
    if not prefs:
        return names
    if (inst_id := prefs.get("institute_id")):
        try:
            institutes = await bot_common.get_institutes_cached(user_id)
            names["institute"] = bot_common.format_institute_label(int(inst_id), institutes, with_name=True)
        except Exception:  # noqa: BLE001
            pass
    if (group_id := prefs.get("group_id")):
        try:
            resp = await bot_common.api_get(f"/structure/groups/{int(group_id)}/subjects", user_id=user_id)
            if resp.status_code == 200 and (code := str(((resp.json() or {}).get("group") or {}).get("code") or "").strip()):
                names["group"] = code
        except Exception:  # noqa: BLE001
            pass
    if (subject_id := prefs.get("subject_id")):
        try:
            resp = await bot_common.api_get("/directory/subjects", user_id=user_id, params={"include_id": int(subject_id), "limit": 1})
            if resp.status_code == 200:
                for row in resp.json() or []:
                    if int(row.get("id") or 0) == int(subject_id) and (cname := str(row.get("canonical_name") or "").strip()):
                        names["subject"] = cname
                        break
        except Exception:  # noqa: BLE001
            pass
    return names


async def _prefs_keyboard(prefs: dict | None) -> InlineKeyboardMarkup:
    """Все активные институты МАИ (сеткой по 2 в ряд) для `/settings` + сброс режима."""
    rows: list[list[InlineKeyboardButton]] = []
    try:
        call_fn = _api_call
        if (b_mod := _b()) is not None and (b_call := getattr(b_mod, "_api_call", None)) is not None and b_call is not _ORIG_API_CALL:
            call_fn = b_call
        response = await call_fn("GET", "/structure/institutes")
        if response.status_code == 200:
            current = (prefs or {}).get("institute_id")
            items = [inst for inst in (response.json() or []) if inst.get("is_active_schedule", True)]
            pair: list[InlineKeyboardButton] = []
            for inst in items:
                inst_id = int(inst["id"])
                mark = "✅ " if current and inst_id == int(current) else "🏫 "
                pair.append(InlineKeyboardButton(text=f"{mark}{bot_common.format_institute_short(inst)}"[:32], callback_data=f"ugcpref:inst:{inst_id}"))
                if len(pair) == 2:
                    rows.append(pair)
                    pair = []
            if pair:
                rows.append(pair)
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник институтов недоступен: %s", exc)
    rows.append([InlineKeyboardButton(text="♻️ Сбросить настройки", callback_data="ugcpref:reset")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(StateFilter("*"), Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext) -> None:
    """`/cancel` в любом состоянии: сброс FSM и возврат в главное меню."""
    await state.clear()
    await message.answer("❌ Действие отменено. Вы в главном меню.", reply_markup=get_main_keyboard())


@router.message(StateFilter("*"), Command("upload"))
async def cmd_upload(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await _upload_help(message)


@router.message(StateFilter(None), F.photo)
async def ugc_photo(message: types.Message, state: FSMContext) -> None:
    """Фото и альбомы: с подписью/альбом/`prefs_ready` — в 1 шаг; иначе подтверждение."""
    photo = message.photo[-1]
    item = AlbumItem(
        message_id=int(getattr(message, "message_id", 0) or 0),
        file_id=photo.file_id, filename=f"photo-{photo.file_unique_id}.jpg",
        mime_type="image/jpeg", size=int(getattr(photo, "file_size", 0) or 0), is_photo=True,
    )
    user_id = getattr(message.from_user, "id", None)
    if message.media_group_id or (message.caption or "").strip() or flow.prefs_ready(await _fetch_prefs(user_id)):
        await _album_add(message, item)
        return
    await state.update_data(pending_photo=asdict(item))
    await message.answer(flow.photo_confirm_text(item.filename), reply_markup=_photo_confirm_keyboard())


@router.message(StateFilter(None), F.document)
async def ugc_document(message: types.Message) -> None:
    """Документ или альбом документов (`media_group_id`) принимаются в 1 шаг."""
    document = message.document
    size = int(getattr(document, "file_size", 0) or 0)
    if size > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await message.answer(_too_big_text(), reply_markup=_too_big_keyboard())
        return
    item = AlbumItem(
        message_id=int(getattr(message, "message_id", 0) or 0),
        file_id=document.file_id, filename=document.file_name or "file.bin",
        mime_type=document.mime_type or "application/octet-stream", size=size, is_photo=False,
    )
    await _album_add(message, item)


@router.message(StateFilter("*"), Command("settings"))
async def cmd_settings(message: types.Message, state: FSMContext) -> None:
    """Настройки загрузки: институт по умолчанию и режим «больше не спрашивать»."""
    await state.clear()
    user_id = getattr(message.from_user, "id", None)
    prefs = await _fetch_prefs(user_id)
    names = await _resolve_settings_names(prefs, user_id)
    await message.answer(flow.settings_text(prefs, names=names), reply_markup=await _prefs_keyboard(prefs))


@router.callback_query(F.data.startswith("ugcconf:"))
async def ugc_photo_confirm_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    action = (callback.data or "").split(":")[1] if ":" in (callback.data or "") else ""
    user_id = getattr(callback.from_user, "id", None)
    if action == "cancel":
        await state.update_data(pending_photo=None)
        await bot_common.answer_callback(callback, "Отменено")
        if callback.message:
            try:
                await callback.message.edit_text("❌ Загрузка фото отменена.")
            except TelegramBadRequest:
                pass
        return
    if action == "send":
        raw_pending = (await state.get_data()).get("pending_photo")
        await state.update_data(pending_photo=None)
        if not isinstance(raw_pending, dict) or not raw_pending.get("file_id"):
            await bot_common.answer_callback(callback, "Фото не найдено — отправьте ещё раз", alert=True)
            return
        await bot_common.answer_callback(callback, "Загружаю фото…")
        item = AlbumItem(
            message_id=int(raw_pending.get("message_id") or 0), file_id=str(raw_pending["file_id"]),
            filename=str(raw_pending.get("filename") or "photo.jpg"),
            mime_type=str(raw_pending.get("mime_type") or "image/jpeg"),
            size=int(raw_pending.get("size") or 0), is_photo=bool(raw_pending.get("is_photo", True)),
        )
        chat_id = getattr(getattr(callback.message, "chat", None), "id", None) or user_id
        if callback.message:
            try:
                await callback.message.edit_text("⏳ Загружаю фото в базу…")
            except TelegramBadRequest:
                pass
        if chat_id:
            await _send_items_spooled(int(chat_id), user_id, [item], "")
        return
    await bot_common.answer_callback(callback)


async def _safe_edit_ugc(message: types.Message | None, text: str) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("ugcpref:"))
async def ugc_prefs_callback(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    action, user_id = (parts[1] if len(parts) > 1 else ""), getattr(callback.from_user, "id", None)
    if action == "on":
        ok = await _save_prefs(user_id, skip_prompts=True)
        await bot_common.answer_callback(callback, "Включено" if ok else "Не удалось")
        if ok:
            await _safe_edit_ugc(callback.message, "✅ Режим «больше не спрашивать» включён: файлы принимаются сразу.")
    elif action == "skip":
        await bot_common.answer_callback(callback, "Ок")
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except TelegramBadRequest:
                pass
    elif action == "menu":
        prefs = await _fetch_prefs(user_id)
        names = await _resolve_settings_names(prefs, user_id)
        await bot_common.answer_callback(callback)
        if callback.message:
            await callback.message.answer(flow.settings_text(prefs, names=names), reply_markup=await _prefs_keyboard(prefs))
    elif action == "inst" and len(parts) > 2 and parts[2].isdigit():
        ok = await _save_prefs(user_id, institute_id=int(parts[2]), skip_prompts=True)
        await bot_common.answer_callback(callback, "Сохранено" if ok else "Ошибка")
        if ok:
            await _safe_edit_ugc(callback.message, "✅ Институт сохранён, режим «больше не спрашивать» включён.")
    elif action == "reset":
        try:
            await _ugc_call("DELETE", UGC_PREFS_API, user_id)
            await bot_common.answer_callback(callback, "Сброшено")
            await _safe_edit_ugc(callback.message, "♻️ Настройки загрузки сброшены.")
        except Exception:  # noqa: BLE001
            await bot_common.answer_callback(callback, "Не удалось сбросить", alert=True)
    else:
        await bot_common.answer_callback(callback)


_ORIG_SEND_UGC = _send_ugc
_ORIG_API_CALL = _api_call
