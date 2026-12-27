"""Инлайн-модерация scraper-очереди (`tgmod:*`) и discovery (`disc:*`) (Фаза F.5)."""
from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..services import discovery_view
from ..services.moderation_view import (
    parse_callback,
    subject_keyboard,
    teacher_keyboard,
)
from . import common as bot_common
from .bot_core import (
    DISCOVERY_API,
    ModerationStates,
    _api_call,
    _is_admin,
    _msg_text_base,
    bot,
)


def _b():
    import sys

    return sys.modules.get("app.bot")


callbacks_router = Router(name="admin_panel_callbacks")


def _keyboard(rows: list[list[dict]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=str(btn["text"]), callback_data=str(btn["callback_data"])
                )
                for btn in row
            ]
            for row in rows
            if row
        ]
    )


def _caption(text: str, extra: str = "") -> str:
    """Лимит подписи Telegram — 1024 символа."""
    body = f"{extra}\n\n{text}" if extra else text
    return body[:1020]


async def _patch_card(
    callback: types.CallbackQuery,
    status_line: str,
    *,
    card_data: dict[str, Any] | None = None,
) -> None:
    """Обновляет исходную карточку модерации и снимает клавиатуру со временного выбора."""
    message = callback.message
    saved = card_data or {}
    orig_chat_id = saved.get("mod_card_chat_id")
    orig_msg_id = saved.get("mod_card_msg_id")

    if orig_chat_id and orig_msg_id and (
        message is None
        or message.message_id != int(orig_msg_id)
        or message.chat.id != int(orig_chat_id)
    ):
        tg_bot = _b().bot if _b() is not None else bot
        base = str(saved.get("mod_card_text") or "")
        text = _caption(base, status_line)
        try:
            if saved.get("mod_card_is_caption"):
                await tg_bot.edit_message_caption(
                    chat_id=int(orig_chat_id),
                    message_id=int(orig_msg_id),
                    caption=text,
                    reply_markup=None,
                )
            else:
                await tg_bot.edit_message_text(
                    chat_id=int(orig_chat_id),
                    message_id=int(orig_msg_id),
                    text=text,
                    reply_markup=None,
                )
        except Exception as exc:  # noqa: BLE001 — карточка могла быть удалена
            logging.info("Не удалось обновить исходную карточку %s: %s", orig_msg_id, exc)
        if message is not None:
            try:
                await message.edit_reply_markup(reply_markup=None)
            except Exception as exc:  # noqa: BLE001
                logging.info("Не удалось снять клавиатуру выбора %s: %s", message.message_id, exc)
        return

    if message is None:
        return
    base = message.caption or message.text or ""
    text = _caption(base, status_line)
    try:
        if message.caption is not None:
            await message.edit_caption(caption=text, reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except Exception as exc:  # noqa: BLE001 — карточка могла быть удалена
        logging.info("Не удалось обновить карточку %s: %s", message.message_id, exc)


async def _suggest_subjects(query: str) -> list[dict]:
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "GET", "/directory/subjects", params={"q": query.strip(), "limit": 6}
        )
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник предметов недоступен: %s", exc)
    return []


async def _suggest_teachers(query: str) -> list[dict]:
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "GET", "/teachers", params={"q": query.strip(), "page_size": 6}
        )
        if response.status_code == 200:
            return list((response.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник преподавателей недоступен: %s", exc)
    return []


async def _resolve(
    callback: types.CallbackQuery,
    state: FSMContext,
    item_id: int,
    payload: dict,
) -> None:
    """Фиксирует решение модератора через POST /scraper/moderation/{id}/resolve."""
    card_data = await state.get_data()
    body = dict(payload)
    decision = body.pop("decision", "approve")
    body["decision"] = decision
    body.setdefault("note", "moderated in bot")
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "POST", f"/scraper/moderation/{item_id}/resolve", json=body
        )
    except Exception as exc:  # noqa: BLE001
        await state.clear()
        await bot_common.answer_callback(callback, f"Ошибка API: {exc}", alert=True)
        return
    await state.clear()
    if response.status_code >= 400:
        await bot_common.answer_callback(
            callback, f"API {response.status_code}: {response.text[:150]}", alert=True
        )
        return

    data = response.json() if response.content else {}
    if decision == "approve":
        status = "✅ Одобрено — материал уйдёт в библиотеку в ближайшем тике"
    else:
        status = "❌ Отклонено (в библиотеку не попадёт)"
    override = (data.get("ai_classification") or {}).get("manual_override") or {}
    if override.get("discipline"):
        status += f"\n📚 Предмет: {override['discipline']}"
    if override.get("teacher"):
        status += f"\n👤 Преподаватель: {override['teacher']}"
    await bot_common.answer_callback(callback, "Готово")
    await _patch_card(callback, status, card_data=card_data)


def _discovery_card_text(item: dict) -> str:
    """Короткая карточка кандидата (чистая функция в `services/discovery_view.py`)."""
    return discovery_view.card_text(item)


def _discovery_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return _keyboard(discovery_view.keyboard_rows(item_id))


async def _send_discovery_cards(chat_id: int, limit: int = 5) -> tuple[int, str | None]:
    """Показывает топ кандидатов `discovered_sources` с кнопками approve/reject."""
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "GET", DISCOVERY_API, params={"status": "candidate", "limit": max(1, int(limit))}
        )
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return 0, f"HTTP {response.status_code}: {response.text[:120]}"
    items = list(response.json() or [])
    if not items:
        await (_b().bot if _b() is not None else bot).send_message(
            chat_id, "🕸 Новых кандидатов источников нет."
        )
        return 0, None
    sent = 0
    for item in items:
        try:
            await (_b().bot if _b() is not None else bot).send_message(
                chat_id,
                _discovery_card_text(item),
                reply_markup=_discovery_keyboard(int(item.get("id") or 0)),
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось отправить кандидата %s: %s", item.get("id"), exc)
    return sent, None


@callbacks_router.callback_query(F.data.startswith("disc:"))
async def discovery_callback(callback: types.CallbackQuery) -> None:
    """Кнопки карточки `/discover`: approve / reject / skip (только админ-чат)."""
    if not _is_admin(callback):
        await bot_common.answer_callback(callback, "Нет доступа", alert=True)
        return
    parsed = discovery_view.parse_callback(callback.data or "")
    if parsed is None:
        await bot_common.answer_callback(callback, "Некорректный кандидат", alert=True)
        return
    action, item_id = parsed
    if action == "skip":
        await bot_common.answer_callback(callback, "Пропущено")
        message = callback.message
        if message is not None:
            try:
                await message.edit_text(
                    f"{_msg_text_base(message)[:3500]}\n\n{discovery_view.result_text('skip')}",
                    reply_markup=None,
                )
            except Exception:  # noqa: BLE001 — карточка могла быть удалена
                pass
        return
    endpoint = "approve" if action == "approve" else "reject"
    try:
        response = await (_b()._api_call if _b() is not None else _api_call)(
            "POST", f"{DISCOVERY_API}/{item_id}/{endpoint}"
        )
    except Exception as exc:  # noqa: BLE001
        await bot_common.answer_callback(callback, f"Ошибка API: {exc}", alert=True)
        return
    if response.status_code >= 400:
        detail = response.text[:150]
        try:
            detail = str((response.json() or {}).get("detail") or detail)
        except Exception:  # noqa: BLE001
            pass
        await bot_common.answer_callback(
            callback, f"API {response.status_code}: {detail}", alert=True
        )
        return
    await bot_common.answer_callback(callback, "Готово")
    done = discovery_view.result_text(action)
    message = callback.message
    if message is not None:
        try:
            await message.edit_text(
                f"{_msg_text_base(message)[:3500]}\n\n{done}", reply_markup=None
            )
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


def _card_meta(callback: types.CallbackQuery) -> dict[str, Any]:
    msg = callback.message
    if msg is None:
        return {}
    return {
        "mod_card_chat_id": msg.chat.id,
        "mod_card_msg_id": msg.message_id,
        "mod_card_is_caption": msg.caption is not None,
        "mod_card_text": msg.caption or msg.text or "",
    }


@callbacks_router.callback_query(F.data.startswith("tgmod:"))
async def moderation_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = parse_callback(callback.data or "")
    if parsed is None:
        await bot_common.answer_callback(callback)
        return
    if not _is_admin(callback):
        await bot_common.answer_callback(callback, "Нет доступа", alert=True)
        return

    action, item_id, extra = parsed

    if action == "approve":
        await _resolve(callback, state, item_id, {"decision": "approve"})
    elif action == "reject":
        await _resolve(callback, state, item_id, {"decision": "reject"})
    elif action == "subject":
        await state.set_state(ModerationStates.waiting_subject)
        await state.update_data(mod_item_id=item_id, mod_subject_id=None, **_card_meta(callback))
        await bot_common.answer_callback(callback)
        if callback.message:
            await callback.message.answer(
                "🏷 Отправьте название предмета (можно часть: «матан», «физика»)."
            )
    elif action == "subject_set":
        subject_id = int(extra) if extra.isdigit() else 0
        await state.update_data(mod_item_id=item_id, mod_subject_id=subject_id)
        await state.set_state(ModerationStates.waiting_teacher)
        await bot_common.answer_callback(callback, "Предмет сохранён")
        if callback.message:
            await callback.message.answer(
                "Шаг 2/2: отправьте ФИО преподавателя или нажмите «Без преподавателя».",
                reply_markup=_keyboard(teacher_keyboard(item_id, [])),
            )
    elif action == "teacher":
        await state.set_state(ModerationStates.waiting_teacher)
        await state.update_data(mod_item_id=item_id, **_card_meta(callback))
        await bot_common.answer_callback(callback)
        if callback.message:
            await callback.message.answer(
                "👩‍🏫 Отправьте ФИО преподавателя (достаточно фамилии).",
                reply_markup=_keyboard(teacher_keyboard(item_id, [])),
            )
    elif action == "teacher_set":
        teacher_id = int(extra) if extra.isdigit() else 0
        data = await state.get_data()
        payload: dict = {"decision": "approve", "teacher_id": teacher_id}
        if data.get("mod_subject_id"):
            payload["subject_id"] = int(data["mod_subject_id"])
        await _resolve(callback, state, item_id, payload)
    elif action == "skip_teacher":
        data = await state.get_data()
        payload = {"decision": "approve"}
        if data.get("mod_subject_id"):
            payload["subject_id"] = int(data["mod_subject_id"])
        await _resolve(callback, state, item_id, payload)
    elif action == "cancel":
        saved = await state.get_data()
        await state.clear()
        await bot_common.answer_callback(callback, "Отменено")
        msg = callback.message
        if msg is not None and saved.get("mod_card_msg_id") and msg.message_id != int(
            saved["mod_card_msg_id"]
        ):
            try:
                await msg.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                pass
    else:
        await bot_common.answer_callback(callback)


@callbacks_router.message(ModerationStates.waiting_subject, F.text, ~F.text.startswith("/"))
async def moderation_subject_text(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message):
        return
    data = await state.get_data()
    item_id = int(data.get("mod_item_id") or 0)
    query = (message.text or "").strip()
    if not item_id:
        await state.clear()
        return
    if len(query) < 2:
        await message.answer("Слишком короткий запрос — пришлите название предмета.")
        return

    subjects = await _suggest_subjects(query)
    if not subjects:
        await message.answer(
            "Предмет не найден в справочнике. Уточните запрос или одобрите без предмета.",
            reply_markup=_keyboard(subject_keyboard(item_id, [])),
        )
        return
    await message.answer(
        "Выберите предмет:", reply_markup=_keyboard(subject_keyboard(item_id, subjects))
    )


@callbacks_router.message(ModerationStates.waiting_teacher, F.text, ~F.text.startswith("/"))
async def moderation_teacher_text(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message):
        return
    data = await state.get_data()
    item_id = int(data.get("mod_item_id") or 0)
    query = (message.text or "").strip()
    if not item_id:
        await state.clear()
        return

    teachers = await _suggest_teachers(query) if query else []
    if not teachers:
        await message.answer(
            "Преподаватель не найден. Можно одобрить без него или уточнить фамилию.",
            reply_markup=_keyboard(teacher_keyboard(item_id, [])),
        )
        return
    await message.answer(
        "Выберите преподавателя:",
        reply_markup=_keyboard(teacher_keyboard(item_id, teachers)),
    )
