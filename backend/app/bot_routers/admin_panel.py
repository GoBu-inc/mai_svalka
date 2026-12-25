"""Админ-команды бота: `/mod`, `/reports`, `/discover`, `/add_*` (W5-02)."""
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
    DISCOVERY_API,
    REPORTS_API,
    UGC_MODERATION_API,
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


router = Router(name="admin_panel")

from .admin_moderation import (
    _caption,
    _discovery_card_text,
    _discovery_keyboard,
    _keyboard,
    _patch_card,
    _resolve,
    _send_discovery_cards,
    _suggest_subjects,
    _suggest_teachers,
    callbacks_router,
    discovery_callback,
    moderation_callback,
    moderation_subject_text,
    moderation_teacher_text,
)


async def _send_ugc_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Карточки `pending`-материалов из UGC-карантина с ✅/❌ (+ список ошибок)."""
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "GET",
            f"{UGC_MODERATION_API}/queue",
            params={"status": "pending", "limit": max(1, int(limit))},
        )
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"
        logging.warning("Очередь UGC недоступна: %s", message)
        return 0, [message[:200]]
    if response.status_code != 200:
        message = f"HTTP {response.status_code}: {response.text[:120]}"
        logging.warning("Очередь UGC: %s", message)
        return 0, [message[:200]]

    sent = 0
    errors: list[str] = []
    for item in response.json() or []:
        size_mb = float(item.get("size") or 0) / (1024 * 1024)
        text = (
            f"📥 Студенческая загрузка #{item.get('id')}\n"
            f"📄 {str(item.get('title') or '')[:200]}\n"
            f"🏷 Тип: {item.get('type') or 'other'}\n"
            f"📚 Предмет: {item.get('discipline') or '—'}\n"
            f"🏫 Институт: {item.get('institute') or '—'}\n"
            f"👤 Преподаватель: {item.get('teacher') or '—'}\n"
            f"📦 {size_mb:.1f} МБ · источник: {item.get('uploader_kind') or '—'}"
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Одобрить", callback_data=f"ugcmod:approve:{int(item['id'])}"
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить", callback_data=f"ugcmod:reject:{int(item['id'])}"
                    ),
                ]
            ]
        )
        try:
            await (_b().bot if _b() is not None else bot).send_message(chat_id, text[:4000], reply_markup=keyboard)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            message = f"#{item.get('id')}: {type(exc).__name__}: {exc}"
            logging.warning("Не удалось отправить карточку UGC %s", message)
            errors.append(message[:200])
    return sent, errors


def _report_card_text(item: dict) -> str:
    is_bug = item.get("kind") == "bug_report"
    log = item.get("auto_action_log") if isinstance(item.get("auto_action_log"), dict) else {}
    lines = [
        f"🚩 {'Баг' if is_bug else 'Жалоба'} #{item.get('id')} · "
        f"{item.get('category')} · {item.get('status')}"
    ]
    if item.get("material_id"):
        lines.append(
            f"📄 Материал #{item.get('material_id')}: "
            f"{str(item.get('material_title') or '')[:150]}"
        )
    if item.get("description"):
        lines.append(f"📝 {str(item.get('description'))[:300]}")
    if item.get("page_url"):
        lines.append(f"🌐 {str(item.get('page_url'))[:200]}")
    if log.get("subsystem"):
        lines.append(f"🧩 Подсистема: {log['subsystem']}")
    if log.get("action"):
        lines.append(f"⚙️ Авто: {log.get('action')} ({log.get('trigger') or '—'})")
    return "\n".join(lines)[:4000]


def _report_keyboard(item: dict) -> InlineKeyboardMarkup:
    report_id = int(item.get("id"))
    rows = [
        [InlineKeyboardButton(text="✅ Закрыть", callback_data=f"rep:resolve:{report_id}")]
    ]
    if item.get("material_id"):
        if item.get("status") == "auto_quarantined":
            rows.append(
                [
                    InlineKeyboardButton(
                        text="↩️ Вернуть из карантина",
                        callback_data=f"rep:restore:{report_id}",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Удалить материал",
                    callback_data=f"rep:delete:{report_id}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_report_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Последние `open` и `auto_quarantined` обращения с кнопками действий.

    Возвращает `(отправлено, ошибки)`: сбой API/Telegram больше не выглядит как
    «обращений 0» — админ видит причину и в ответе, и в логах.
    """
    sent = 0
    errors: list[str] = []
    for status_value in ("open", "auto_quarantined"):
        try:
            response = await (_b()._api_call if _b() is not None else _api_call)(
                "GET",
                REPORTS_API,
                params={"status": status_value, "limit": max(1, int(limit))},
            )
        except Exception as exc:  # noqa: BLE001
            message = f"{status_value}: {type(exc).__name__}: {exc}"
            logging.warning("Список обращений недоступен (%s)", message)
            errors.append(message[:200])
            continue
        if response.status_code != 200:
            message = f"{status_value}: HTTP {response.status_code} {response.text[:120]}"
            logging.warning("Список обращений: %s", message)
            errors.append(message[:200])
            continue
        for item in response.json() or []:
            try:
                await (_b().bot if _b() is not None else bot).send_message(
                    chat_id, _report_card_text(item), reply_markup=_report_keyboard(item)
                )
                sent += 1
            except Exception as exc:  # noqa: BLE001
                message = f"#{item.get('id')}: {type(exc).__name__}: {exc}"
                logging.warning("Не удалось отправить обращение %s", message)
                errors.append(message[:200])
    return sent, errors


async def _add_source_command(
    message: types.Message, command: str, endpoint: str, hint: str
) -> None:
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    arg = _command_arg(message, command)
    if not arg:
        await message.answer(hint)
        return
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "POST", f"/scraper/sources/{endpoint}", json={"value": arg}
        )
    except Exception as exc:  # noqa: BLE001
        await message.answer(f"❌ Ошибка API: {html.escape(str(exc))}", parse_mode="HTML")
        return
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            detail = str((response.json() or {}).get("detail") or detail)
        except Exception:  # noqa: BLE001
            pass
        await message.answer(f"❌ {html.escape(detail)}", parse_mode="HTML")
        return
    payload = response.json() or {}
    queued = "🚀 сбор запущен" if payload.get("queued") else "⏳ в очереди Redis не отправлено"
    await message.answer(
        f"✅ {html.escape(str(payload.get('message') or 'Источник добавлен.'))}\n{queued}",
        parse_mode="HTML",
    )


@router.message(Command("mod"))
async def cmd_mod(message: types.Message) -> None:
    """Ручной опрос очередей модерации (только в админ-чате)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    ugc_sent, ugc_errors = await _send_ugc_cards(message.chat.id)
    from .background_workers import moderation_poll_once

    parser_sent, parser_error = await moderation_poll_once()
    summary = f"Карточек UGC: {ugc_sent}, из Telegram-сбора: {parser_sent}"
    problems = list(ugc_errors)
    if parser_error:
        problems.append(f"telegram: {parser_error}")
    if problems:
        summary += f"\nОшибок: {len(problems)}\n" + "\n".join(
            f"• {item}" for item in problems[:3]
        )
    await message.answer(summary)


@router.callback_query(F.data.startswith("ugcmod:"))
async def ugc_moderation_callback(callback: types.CallbackQuery) -> None:
    action, material_id, _ = flow.parse_callback("ugcmod", callback.data or "")
    if material_id is None:
        await callback.answer()
        return
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return

    try:
        if action == "approve":
            response = await (_b()._api_call if _b() is not None else _api_call)(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/approve",
                data={"note": "ok in bot"},
            )
        else:
            response = await (_b()._api_call if _b() is not None else _api_call)(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/reject",
                data={"reason": "reject in bot"},
            )
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return

    if response.status_code >= 400:
        await callback.answer(
            f"API {response.status_code}: {response.text[:120]}", show_alert=True
        )
        return
    await callback.answer("Готово")
    done = flow.moderation_result_text(action)
    message = callback.message
    if message is not None:
        base = message.text or message.caption or f"Материал #{material_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


@router.message(Command("reports"))
async def cmd_reports(message: types.Message) -> None:
    """Ручной список жалоб и багов (только админ-чат)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    sent, errors = await _send_report_cards(message.chat.id)
    if errors:
        await message.answer(
            f"Обращений отправлено: {sent}. Ошибок: {len(errors)}\n"
            + "\n".join(f"• {item}" for item in errors[:3])
        )
        return
    await message.answer(f"Обращений отправлено: {sent}")


@router.callback_query(F.data.startswith("rep:"))
async def report_callback(callback: types.CallbackQuery) -> None:
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        report_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректное обращение", show_alert=True)
        return
    if action == "resolve":
        payload = {"status": "resolved", "resolution_note": "Закрыто из бота"}
        done = "✅ Закрыто"
    elif action == "restore":
        payload = {
            "status": "resolved",
            "resolution_note": "Возвращено из карантина (бот)",
            "restore_material": True,
        }
        done = "↩️ Возвращено из карантина"
    elif action == "delete":
        payload = {
            "status": "resolved",
            "resolution_note": "Материал удалён из бота",
            "delete_material": True,
        }
        done = "🗑 Материал удалён"
    else:
        await callback.answer()
        return
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)("PATCH", f"{REPORTS_API}/{report_id}", json=payload)
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return
    if response.status_code >= 400:
        await callback.answer(
            f"API {response.status_code}: {response.text[:120]}", show_alert=True
        )
        return
    await callback.answer("Готово")
    message = callback.message
    if message is not None:
        base = message.text or f"Обращение #{report_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


@router.message(Command("add_tg"))
async def cmd_add_tg(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_tg",
        "add-tg",
        "Формат: /add_tg @handle | t.me/channel | -1001234567890",
    )


@router.message(Command("add_github"))
async def cmd_add_github(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_github",
        "add-github",
        "Формат: /add_github owner/repo или https://github.com/owner/repo",
    )


@router.message(Command("add_site"))
async def cmd_add_site(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_site",
        "add-site",
        "Формат: /add_site https://example.ru/materials",
    )


@router.message(Command("discover"))
async def cmd_discover(message: types.Message) -> None:
    """`/discover` — очередь кандидатов источников (только админ-чат)."""
    if not _is_admin(message):
        await message.answer("⛔ Команда доступна только администратору.")
        return
    sent, error = await _send_discovery_cards(message.chat.id)
    if error:
        await message.answer(
            f"❌ Очередь находок недоступна: {html.escape(error[:200])}", parse_mode="HTML"
        )
        return
    if sent == 0:
        return
    await message.answer(f"Кандидатов показано: {sent}")
