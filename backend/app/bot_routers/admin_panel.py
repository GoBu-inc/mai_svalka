"""Админ-команды бота: `/admin`, `/mod`, `/reports`, `/discover`, `/add_*` (Фаза F.5)."""
from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..services import tg_upload_flow as flow
from ..services.moderation_view import human_subject, human_type
from . import common as bot_common
from .bot_core import (
    DISCOVERY_API,
    REPORTS_API,
    UGC_MODERATION_API,
    _ADMIN_DENY_TEXT,
    _api_call,
    _command_arg,
    _is_admin,
    bot,
)


def _b():
    import sys

    return sys.modules.get("app.bot")


def _cur_bot():
    mod = _b()
    return mod.bot if mod is not None else bot


def _cur_api_call():
    mod = _b()
    return mod._api_call if mod is not None else _api_call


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


async def _fetch_count(path: str, params: dict[str, Any]) -> str:
    try:
        resp = await _cur_api_call()("GET", path, params=params)
        if resp.status_code != 200:
            return "?"
        data = resp.json()
        return str(len(data)) if isinstance(data, list) else "?"
    except Exception:  # noqa: BLE001
        return "?"


async def _build_admin_summary() -> tuple[str, InlineKeyboardMarkup]:
    ugc_n = await _fetch_count(f"{UGC_MODERATION_API}/queue", {"status": "pending", "limit": 50})
    tg_n = await _fetch_count(
        "/scraper/moderation",
        {"status": "pending", "source_type": "telegram", "notified": "false", "limit": 50},
    )
    rep_open = await _fetch_count(REPORTS_API, {"status": "open", "limit": 50})
    rep_q = await _fetch_count(REPORTS_API, {"status": "auto_quarantined", "limit": 50})
    disc_n = await _fetch_count(DISCOVERY_API, {"status": "candidate", "limit": 50})

    if rep_open.isdigit() and rep_q.isdigit():
        rep_total = str(int(rep_open) + int(rep_q))
    else:
        rep_total = f"{rep_open}+{rep_q}"

    text = (
        "🛡 <b>Админ-панель STUDENT DUMP</b>\n\n"
        f"📥 Очередь UGC (pending): <b>{html.escape(ugc_n)}</b>\n"
        f"📡 Модерация Telegram: <b>{html.escape(tg_n)}</b>\n"
        f"🚩 Жалобы и баги: <b>{html.escape(rep_total)}</b>\n"
        f"🕸 Находки источников: <b>{html.escape(disc_n)}</b>\n\n"
        "Команды: /mod · /reports · /discover · /add_tg · /add_github · /add_site"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📥 Модерация", callback_data="adm:mod"),
                InlineKeyboardButton(text="🚩 Жалобы", callback_data="adm:reports"),
            ],
            [
                InlineKeyboardButton(text="🕸 Находки", callback_data="adm:discover"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:refresh"),
            ],
        ]
    )
    return text, markup


async def _send_ugc_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Карточки `pending`-материалов из UGC-карантина с ✅/❌ (+ список ошибок)."""
    try:
        response = await _cur_api_call()(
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
            f"🏷 Тип: {human_type(item.get('type'))}\n"
            f"📚 Предмет: {human_subject(item.get('discipline'))}\n"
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
            await _cur_bot().send_message(chat_id, text[:4000], reply_markup=keyboard)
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
    rows = [[InlineKeyboardButton(text="✅ Закрыть", callback_data=f"rep:resolve:{report_id}")]]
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


def _report_delete_confirm_keyboard(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Да, удалить", callback_data=f"rep:delconfirm:{int(report_id)}"
                ),
                InlineKeyboardButton(
                    text="❌ Отмена", callback_data=f"rep:cancel:{int(report_id)}"
                ),
            ]
        ]
    )


async def _send_report_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Последние `open` и `auto_quarantined` обращения с кнопками действий."""
    sent = 0
    errors: list[str] = []
    for status_value in ("open", "auto_quarantined"):
        try:
            response = await _cur_api_call()(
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
                await _cur_bot().send_message(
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
        response = await _cur_api_call()(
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


async def _run_mod_command(chat_id: int) -> str:
    ugc_sent, ugc_errors = await _send_ugc_cards(chat_id)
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
    return summary


async def _run_reports_command(chat_id: int) -> str:
    sent, errors = await _send_report_cards(chat_id)
    if errors:
        return (
            f"Обращений отправлено: {sent}. Ошибок: {len(errors)}\n"
            + "\n".join(f"• {item}" for item in errors[:3])
        )
    return f"Обращений отправлено: {sent}"


@router.message(StateFilter("*"), Command("admin"))
async def cmd_admin(message: types.Message) -> None:
    """Сводка очередей модерации, жалоб и discovery для администратора."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    text, markup = await _build_admin_summary()
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(F.data.startswith("adm:"))
async def admin_callback(callback: types.CallbackQuery) -> None:
    """Быстрые действия из `/admin`."""
    if not _is_admin(callback):
        await bot_common.answer_callback(callback, "Нет доступа", alert=True)
        return
    action = (callback.data or "").split(":", 1)[1] if ":" in (callback.data or "") else ""
    message = callback.message
    if action == "refresh":
        await bot_common.answer_callback(callback, "Обновлено")
        if message is not None:
            text, markup = await _build_admin_summary()
            try:
                await message.edit_text(text, parse_mode="HTML", reply_markup=markup)
            except Exception:  # noqa: BLE001
                pass
        return
    if message is None:
        await bot_common.answer_callback(callback)
        return
    if action == "mod":
        await bot_common.answer_callback(callback, "Загружаю очереди…")
        await _cur_bot().send_message(message.chat.id, await _run_mod_command(message.chat.id))
        return
    if action == "reports":
        await bot_common.answer_callback(callback, "Загружаю жалобы…")
        await _cur_bot().send_message(message.chat.id, await _run_reports_command(message.chat.id))
        return
    if action == "discover":
        await bot_common.answer_callback(callback, "Загружаю находки…")
        sent, error = await _send_discovery_cards(message.chat.id)
        if error:
            await _cur_bot().send_message(
                message.chat.id,
                f"❌ Очередь находок недоступна: {html.escape(error[:200])}",
                parse_mode="HTML",
            )
        elif sent > 0:
            await _cur_bot().send_message(message.chat.id, f"Кандидатов показано: {sent}")
        return
    await bot_common.answer_callback(callback)


@router.message(StateFilter("*"), Command("mod"))
async def cmd_mod(message: types.Message) -> None:
    """Ручной опрос очередей модерации (только в админ-чате)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    await message.answer(await _run_mod_command(message.chat.id))


@router.callback_query(F.data.startswith("ugcmod:"))
async def ugc_moderation_callback(callback: types.CallbackQuery) -> None:
    action, material_id, _ = flow.parse_callback("ugcmod", callback.data or "")
    if material_id is None:
        await bot_common.answer_callback(callback)
        return
    if not _is_admin(callback):
        await bot_common.answer_callback(callback, "Нет доступа", alert=True)
        return
    if action not in ("approve", "reject"):
        await bot_common.answer_callback(callback, "Неизвестное действие", alert=True)
        return

    try:
        if action == "approve":
            response = await _cur_api_call()(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/approve",
                data={"note": "ok in bot"},
            )
        else:
            response = await _cur_api_call()(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/reject",
                data={"reason": "reject in bot"},
            )
    except Exception as exc:  # noqa: BLE001
        await bot_common.answer_callback(callback, f"Ошибка API: {exc}", alert=True)
        return

    if response.status_code >= 400:
        await bot_common.answer_callback(
            callback, f"API {response.status_code}: {response.text[:120]}", alert=True
        )
        return
    await bot_common.answer_callback(callback, "Готово")
    done = flow.moderation_result_text(action)
    message = callback.message
    if message is not None:
        base = message.text or message.caption or f"Материал #{material_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


@router.message(StateFilter("*"), Command("reports"))
async def cmd_reports(message: types.Message) -> None:
    """Ручной список жалоб и багов (только админ-чат)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    await message.answer(await _run_reports_command(message.chat.id))


@router.callback_query(F.data.startswith("rep:"))
async def report_callback(callback: types.CallbackQuery) -> None:
    if not _is_admin(callback):
        await bot_common.answer_callback(callback, "Нет доступа", alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        report_id = int(parts[2])
    except (IndexError, ValueError):
        await bot_common.answer_callback(callback, "Некорректное обращение", alert=True)
        return

    message = callback.message
    if action == "delete":
        await bot_common.answer_callback(callback, "Подтвердите удаление материала")
        if message is not None:
            try:
                await message.edit_reply_markup(
                    reply_markup=_report_delete_confirm_keyboard(report_id)
                )
            except Exception:  # noqa: BLE001
                pass
        return
    if action == "cancel":
        await bot_common.answer_callback(callback, "Удаление отменено")
        if message is not None:
            status_val = "auto_quarantined" if "auto_quarantined" in (message.text or "") else "open"
            try:
                await message.edit_reply_markup(
                    reply_markup=_report_keyboard(
                        {"id": report_id, "material_id": 1, "status": status_val}
                    )
                )
            except Exception:  # noqa: BLE001
                pass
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
    elif action == "delconfirm":
        payload = {
            "status": "resolved",
            "resolution_note": "Материал удалён из бота",
            "delete_material": True,
        }
        done = "🗑 Материал удалён"
    else:
        await bot_common.answer_callback(callback)
        return

    try:
        response = await _cur_api_call()("PATCH", f"{REPORTS_API}/{report_id}", json=payload)
    except Exception as exc:  # noqa: BLE001
        await bot_common.answer_callback(callback, f"Ошибка API: {exc}", alert=True)
        return
    if response.status_code >= 400:
        await bot_common.answer_callback(
            callback, f"API {response.status_code}: {response.text[:120]}", alert=True
        )
        return
    await bot_common.answer_callback(callback, "Готово")
    if message is not None:
        base = message.text or f"Обращение #{report_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


@router.message(StateFilter("*"), Command("add_tg"))
async def cmd_add_tg(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_tg",
        "add-tg",
        "Формат: /add_tg @handle | t.me/channel | -1001234567890",
    )


@router.message(StateFilter("*"), Command("add_github"))
async def cmd_add_github(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_github",
        "add-github",
        "Формат: /add_github owner/repo или https://github.com/owner/repo",
    )


@router.message(StateFilter("*"), Command("add_site"))
async def cmd_add_site(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_site",
        "add-site",
        "Формат: /add_site https://example.ru/materials",
    )


@router.message(StateFilter("*"), Command("discover"))
async def cmd_discover(message: types.Message) -> None:
    """`/discover` — очередь кандидатов источников (только админ-чат)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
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
