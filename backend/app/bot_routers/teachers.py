"""👨‍🏫 Преподаватели: поиск по фамилии, полное ИИ-досье, избранное и отзывы.

Данные — `/teachers`, `/teachers/{id}`, `POST /teachers/{id}/reviews`, `/me/favorites`.
Чистый рендер и загрузка данных вынесены в `teachers_views.py`.
"""
from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c
from .teachers_views import (  # noqa: F401
    PAGE_SIZE,
    REVIEWS_PAGE_SIZE,
    fetch_profile as _profile,
    fetch_teacher as _teacher,
    fetch_teachers as _teachers,
    is_favorite_teacher,
    render_institute_list,
    render_institute_teachers,
    render_reviews,
    render_search,
    render_subject_teachers,
    render_teacher_card,
    render_teacher_materials,
    render_teachers_hub,
)

router = Router(name="teachers")


class TeacherStates(StatesGroup):
    """Ожидание фамилии для поиска и текста нового отзыва."""

    waiting_query = State()
    waiting_review = State()


def _search_prompt() -> tuple[str, object]:
    return (
        "👨‍🏫 <b>Поиск преподавателя</b>\n"
        "Напишите фамилию (или часть ФИО) — покажу ИИ-досье, отзывы и материалы.\n"
        "Например: «Иванов».",
        c.cancel_keyboard(),
    )


async def _toggle_favorite_teacher(user_id: int | None, tid: int) -> tuple[bool, str]:
    profile = await _profile(user_id)
    already = is_favorite_teacher(profile, tid)
    try:
        if already:
            resp = await c.api_delete(f"/me/favorites/teacher/{int(tid)}", user_id=user_id)
            if resp.status_code >= 400:
                return False, c.http_error_text(resp)
            return True, "💔 Убрано из избранного"
        resp = await c.api_post(
            "/me/favorites",
            user_id=user_id,
            json={"entity_type": "teacher", "entity_id": int(tid)},
        )
        if resp.status_code >= 400:
            return False, c.http_error_text(resp)
        return True, "⭐ Добавлено в избранное"
    except Exception as exc:  # noqa: BLE001
        logging.warning("Преподаватели: ошибка избранного #%s: %s", tid, exc)
        return False, "❌ Сервис избранного временно недоступен."


# --- Вход в раздел и FSM ----------------------------------------------------
async def open_teachers(message: types.Message, state: FSMContext) -> None:
    await c.push_nav(state, "tc:hub")
    text, keyboard = await render_teachers_hub(c.user_id_from_message(message))
    await c.send_html(message, text, keyboard)


@router.message(Command("teachers"), StateFilter("*"))
async def cmd_teachers(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await open_teachers(message, state)


@router.message(StateFilter(TeacherStates.waiting_query), F.text, ~F.text.startswith("/"))
async def teacher_query_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    query = c.clean_text(message.text).strip()[:80]
    if len(query) < 2:
        await c.send_html(
            message,
            "Слишком короткий запрос — введите хотя бы 2 буквы фамилии:",
            c.cancel_keyboard(),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await state.set_state(None)
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb([[c.btn("🔎 Новый поиск", "tc:s")], c.menu_row()]),
        )
        return
    await state.set_state(None)
    await state.update_data(tc_q=query)
    await c.push_nav(state, "tc:q:1")
    text, keyboard = await render_search(query, 1, c.user_id_from_message(message))
    await c.send_html(message, text, keyboard)


@router.message(StateFilter(TeacherStates.waiting_review), F.text, ~F.text.startswith("/"))
async def teacher_review_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    tid = int(data.get("tc_teacher") or 0)
    rating = int(data.get("tc_rating") or 0)
    body = c.clean_text(message.text).strip()
    if tid <= 0 or not (1 <= rating <= 5):
        await state.set_state(None)
        await c.send_html(
            message,
            "Не понял, к какому преподавателю отзыв. Откройте карточку заново: /teachers",
            c.kb([c.menu_row()]),
        )
        return
    if len(body) < 5:
        await c.send_html(
            message,
            "Слишком короткий отзыв — напишите хотя бы 5 символов (или «❌ Отмена»):",
            c.cancel_keyboard(),
        )
        return
    if len(body) > 2000:
        await c.send_html(
            message,
            "Слишком длинный отзыв (максимум 2000 символов) — сократите текст:",
            c.cancel_keyboard(),
        )
        return
    await state.set_state(None)
    try:
        response = await c.api_post(
            f"/teachers/{int(tid)}/reviews",
            user_id=c.user_id_from_message(message),
            json={"rating": rating, "text": body},
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Отзыв не отправлен: %s", exc)
        await c.send_html(
            message,
            "❌ Не удалось связаться с сервером — попробуйте позже.",
            c.kb([[c.btn("👨‍🏫 К преподавателю", f"tc:v:{int(tid)}")], c.menu_row()]),
        )
        return
    if response.status_code in (200, 201):
        await c.send_html(
            message,
            f"✅ Отзыв опубликован! Оценка: <b>{rating}/5</b>.",
            c.kb([[c.btn("👨‍🏫 К преподавателю", f"tc:v:{int(tid)}")], c.menu_row()]),
        )
        return
    await c.send_html(
        message,
        c.http_error_text(response, subject="Отзыв"),
        c.kb([[c.btn("✍️ Попробовать снова", f"tc:wr:{int(tid)}")], c.menu_row()]),
    )


# --- Инлайн-действия и nav_stack --------------------------------------------
async def _dispatch_teacher_cb(
    callback: types.CallbackQuery,
    state: FSMContext,
    raw_cb: str,
    *,
    push_history: bool,
) -> None:
    parts = (raw_cb or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    message = getattr(callback, "message", None)
    try:
        if action in ("hub", "l"):
            await state.set_state(None)
            await c.answer_callback(callback)
            text, keyboard = await render_teachers_hub(user_id)
            if push_history:
                nav_cb = "tc:hub" if action == "hub" else f"tc:l:{int(parts[2]) if len(parts) > 2 else 1}"
                await c.push_nav(state, nav_cb)
        elif action == "s":
            await state.set_state(TeacherStates.waiting_query)
            await state.update_data(tc_q="")
            await c.answer_callback(callback, "Введите фамилию")
            if message is not None:
                text, keyboard = _search_prompt()
                await c.send_html(message, text, keyboard)
            return
        elif action == "wr":
            tid = int(parts[2])
            await c.answer_callback(callback, "Выберите оценку")
            rows = [
                [c.btn(str(n), f"tc:rate:{tid}:{n}") for n in range(1, 6)],
                c.cancel_row(),
            ]
            await c.safe_edit(
                callback,
                f"✍️ <b>Отзыв о преподавателе #{tid}</b>\nВыберите оценку от 1 до 5:",
                c.kb(rows),
            )
            return
        elif action == "rate":
            tid = int(parts[2])
            rating = int(parts[3])
            if not (1 <= rating <= 5):
                await c.answer_callback(callback, "Оценка должна быть 1–5", alert=True)
                return
            await state.set_state(TeacherStates.waiting_review)
            await state.update_data(tc_teacher=tid, tc_rating=rating)
            await c.answer_callback(callback, f"Оценка {rating}/5")
            await c.safe_edit(
                callback,
                f"✍️ Оценка: <b>{rating}/5</b>\n"
                "Напишите текст отзыва одним сообщением (без оскорблений и личных данных):",
                c.cancel_keyboard(),
            )
            return
        elif action == "q":
            page = int(parts[2]) if len(parts) > 2 else 1
            data = await state.get_data()
            query = c.clean_text(data.get("tc_q")).strip()
            await c.answer_callback(callback)
            if not query:
                text, keyboard = await render_teachers_hub(user_id)
                await c.safe_edit(callback, text, keyboard)
                return
            text, keyboard = await render_search(query, page, user_id)
            if push_history:
                await c.push_nav(state, f"tc:q:{page}")
        elif action == "v":
            tid = int(parts[2])
            await c.answer_callback(callback)
            text, keyboard = await render_teacher_card(tid, user_id)
            if push_history:
                await c.push_nav(state, f"tc:v:{tid}")
        elif action == "fv":
            tid = int(parts[2])
            ok, note = await _toggle_favorite_teacher(user_id, tid)
            await c.answer_callback(callback, note, alert=not ok)
            if not ok:
                return
            text, keyboard = await render_teacher_card(tid, user_id)
        elif action == "rv":
            tid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_reviews(tid, page, user_id)
            if push_history:
                await c.push_nav(state, f"tc:rv:{tid}:{page}")
        elif action == "mt":
            tid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_teacher_materials(tid, page, user_id)
            if push_history:
                await c.push_nav(state, f"tc:mt:{tid}:{page}")
        elif action == "inst":
            page = int(parts[2]) if len(parts) > 2 else 1
            await state.set_state(None)
            await c.answer_callback(callback)
            text, keyboard = await render_institute_list(page)
            if push_history:
                await c.push_nav(state, f"tc:inst:{page}")
        elif action == "il":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institute_teachers(inst_id, page, user_id)
            if push_history:
                await c.push_nav(state, f"tc:il:{inst_id}:{page}")
        elif action == "subj":
            subject_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_teachers(subject_id, page, user_id)
            if push_history:
                await c.push_nav(state, f"tc:subj:{subject_id}:{page}")
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(F.data.startswith("tc:"))
async def teacher_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _dispatch_teacher_cb(callback, state, callback.data or "", push_history=True)


async def navigate_cb(callback: types.CallbackQuery, state: FSMContext, target_cb: str) -> None:
    """Возврат в Преподавателей через `nav:back` без повторного пуша в `nav_stack`."""
    await _dispatch_teacher_cb(callback, state, target_cb, push_history=False)


c.register_nav_handler("tc:", navigate_cb)


__all__ = [
    "TeacherStates",
    "cmd_teachers",
    "navigate_cb",
    "open_teachers",
    "render_institute_list",
    "render_institute_teachers",
    "render_reviews",
    "render_search",
    "render_subject_teachers",
    "render_teacher_card",
    "render_teacher_materials",
    "render_teachers_hub",
    "router",
    "teacher_callback",
    "teacher_query_text",
    "teacher_review_text",
]
