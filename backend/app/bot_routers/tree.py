"""🌳 Дерево МАИ: институт → группа → предмет → материалы/преподаватели.

Инлайн-навигация с историей `nav_stack` (`tr:`) и избранным для групп/предметов.
Чистый рендер и загрузка данных вынесены в `tree_views.py`.
"""
from __future__ import annotations

import logging
import re

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c
from .tree_views import (  # noqa: F401
    PAGE_SIZE,
    fetch_group_subject_detail,
    fetch_group_subjects,
    fetch_groups_all as _groups,
    fetch_institutes as _institutes,
    fetch_profile as _profile,
    is_favorite,
    render_group_subjects,
    render_groups,
    render_institute_subject_card,
    render_institute_subjects,
    render_institutes,
    render_subject_card,
    render_subject_materials,
    render_subject_teachers,
)

router = Router(name="tree")
_FALLBACK_24_RE = re.compile(r"-24(?=$|\D)")


class TreeStates(StatesGroup):
    """Ожидание шифра группы для поиска (внутри института или по всему МАИ)."""

    waiting_group_query = State()


async def _profile_group(user_id: int | None) -> dict | None:
    profile = await _profile(user_id)
    return (profile or {}).get("group") if profile else None


async def _toggle_favorite(user_id: int | None, entity_type: str, entity_id: int) -> tuple[bool, str]:
    profile = await _profile(user_id)
    already = is_favorite(profile, entity_type, entity_id)
    try:
        if already:
            resp = await c.api_delete(
                f"/me/favorites/{entity_type}/{int(entity_id)}", user_id=user_id
            )
            if resp.status_code >= 400:
                return False, c.http_error_text(resp)
            return True, "💔 Убрано из избранного"
        resp = await c.api_post(
            "/me/favorites",
            user_id=user_id,
            json={"entity_type": entity_type, "entity_id": int(entity_id)},
        )
        if resp.status_code >= 400:
            return False, c.http_error_text(resp)
        return True, "⭐ Добавлено в избранное"
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: ошибка избранного %s#%s: %s", entity_type, entity_id, exc)
        return False, "❌ Сервис избранного временно недоступен."


# --- Вход в раздел ----------------------------------------------------------
async def open_tree(message: types.Message, state: FSMContext) -> None:
    text, keyboard = await render_institutes(1, c.user_id_from_message(message))
    await c.push_nav(state, "tr:i:1")
    await c.send_html(message, text, keyboard)


@router.message(Command("tree"), StateFilter("*"))
async def cmd_tree(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await open_tree(message, state)


@router.message(StateFilter(TreeStates.waiting_group_query), F.text, ~F.text.startswith("/"))
async def tree_group_query(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    inst_id = int(data.get("tr_inst") or 0)
    query = c.clean_text(message.text).strip()[:60]
    if len(query) < 2:
        await c.send_html(
            message,
            "Слишком короткий шифр — введите хотя бы 2 символа (например, <code>М3О-211БВ-25</code>):",
            c.cancel_keyboard(),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await state.set_state(None)
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb([[c.btn("🔎 Повторить", f"tr:gq:{inst_id}")], c.menu_row()]),
        )
        return
    await state.set_state(None)
    groups = await _groups(inst_id or None, query=query, limit=20)
    fallback_query = ""
    if not groups and _FALLBACK_24_RE.search(query):
        candidate = _FALLBACK_24_RE.sub("-25", query)
        groups = await _groups(inst_id or None, query=candidate, limit=20)
        if groups:
            fallback_query = candidate

    rows: list[list] = []
    lines = [f"🔎 <b>Группы по запросу «{c.esc(query)}»</b>"]
    if fallback_query:
        lines.append(
            f"<i>По «{c.esc(query)}» совпадений нет — показаны группы с шифром «{c.esc(fallback_query)}»:</i>"
        )
    elif not groups:
        lines.append("\nНичего не найдено. Проверьте шифр (пример: М3О-211БВ-25).")
    for group in groups[:12]:
        code = c.clip_field(group.get("code"), 30)
        rows.append([c.btn(f"👥 {code}", f"tr:s:{int(group['id'])}:1")])
        lines.append(f"• {c.esc(code)}")
    rows.append([c.btn("🔎 Искать снова", f"tr:gq:{inst_id}")])
    if inst_id:
        rows.append([c.btn("⬅️ К группам института", f"tr:c:{inst_id}:1:0")])
    else:
        rows.append([c.btn("⬅️ К институтам", "tr:i:1")])
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


# --- Диспетчеризация callback и nav_stack -----------------------------------
async def _dispatch_tree_cb(
    callback: types.CallbackQuery,
    state: FSMContext,
    raw_cb: str,
    *,
    push_history: bool,
) -> None:
    parts = (raw_cb or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    try:
        if action == "i":
            page = int(parts[2]) if len(parts) > 2 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institutes(page, user_id)
            if push_history:
                await c.push_nav(state, f"tr:i:{page}")
        elif action == "c":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            course = int(parts[4]) if len(parts) > 4 else 0
            await c.answer_callback(callback)
            text, keyboard = await render_groups(inst_id, page, course, user_id)
            if push_history:
                await c.push_nav(state, f"tr:c:{inst_id}:{page}:{course}")
        elif action == "my":
            group = await _profile_group(user_id)
            if not group or not group.get("id"):
                await c.answer_callback(
                    callback,
                    "Группа не выбрана: откройте 🎓 Кабинет → «Выбрать / сменить группу».",
                    alert=True,
                )
                return
            gid = int(group["id"])
            await c.answer_callback(callback)
            text, keyboard = await render_group_subjects(gid, 1, user_id)
            if push_history:
                await c.push_nav(state, f"tr:s:{gid}:1")
        elif action == "gq":
            inst_id = int(parts[2]) if len(parts) > 2 else 0
            await state.set_state(TreeStates.waiting_group_query)
            await state.update_data(tr_inst=inst_id)
            await c.answer_callback(callback, "Введите шифр группы")
            if callback.message is not None:
                await c.send_html(
                    callback.message,
                    "🔎 Введите шифр группы (например, <code>М3О-211БВ-25</code>):",
                    c.cancel_keyboard(),
                )
            return
        elif action == "up":
            await c.answer_callback(callback)
            if callback.message is not None:
                from .ugc_upload import _upload_help

                await _upload_help(callback.message)
            return
        elif action == "s":
            gid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_group_subjects(gid, page, user_id)
            if push_history:
                await c.push_nav(state, f"tr:s:{gid}:{page}")
        elif action == "fg":
            gid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            ok, note = await _toggle_favorite(user_id, "group", gid)
            await c.answer_callback(callback, note, alert=not ok)
            if not ok:
                return
            text, keyboard = await render_group_subjects(gid, page, user_id)
        elif action == "sb":
            gid, sid = int(parts[2]), int(parts[3])
            await c.answer_callback(callback)
            text, keyboard = await render_subject_card(gid, sid, user_id)
            if push_history:
                await c.push_nav(state, f"tr:sb:{gid}:{sid}")
        elif action == "fs":
            sid, gid = int(parts[2]), int(parts[3])
            ok, note = await _toggle_favorite(user_id, "subject", sid)
            await c.answer_callback(callback, note, alert=not ok)
            if not ok:
                return
            text, keyboard = await render_subject_card(gid, sid, user_id)
        elif action == "sm":
            gid, sid = int(parts[2]), int(parts[3])
            page = int(parts[4]) if len(parts) > 4 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_materials(gid, sid, page)
            if push_history:
                await c.push_nav(state, f"tr:sm:{gid}:{sid}:{page}")
        elif action == "st":
            gid, sid = int(parts[2]), int(parts[3])
            page = int(parts[4]) if len(parts) > 4 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_teachers(gid, sid, page)
            if push_history:
                await c.push_nav(state, f"tr:st:{gid}:{sid}:{page}")
        elif action == "is":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institute_subjects(inst_id, page)
            if push_history:
                await c.push_nav(state, f"tr:is:{inst_id}:{page}")
        elif action == "isb":
            inst_id, sid = int(parts[2]), int(parts[3])
            await c.answer_callback(callback)
            text, keyboard = await render_institute_subject_card(inst_id, sid, user_id)
            if push_history:
                await c.push_nav(state, f"tr:isb:{inst_id}:{sid}")
        elif action == "fis":
            sid, inst_id = int(parts[2]), int(parts[3])
            ok, note = await _toggle_favorite(user_id, "subject", sid)
            await c.answer_callback(callback, note, alert=not ok)
            if not ok:
                return
            text, keyboard = await render_institute_subject_card(inst_id, sid, user_id)
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(F.data.startswith("tr:"))
async def tree_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Все кнопки дерева: `tr:i:1`, `tr:c:1:1:0`, `tr:s:5:1`, `tr:sb:5:12` и т.д."""
    await _dispatch_tree_cb(callback, state, callback.data or "", push_history=True)


async def navigate_cb(callback: types.CallbackQuery, state: FSMContext, target_cb: str) -> None:
    """Возврат в Дерево через `nav:back` без повторного пуша в `nav_stack`."""
    await _dispatch_tree_cb(callback, state, target_cb, push_history=False)


c.register_nav_handler("tr:", navigate_cb)


__all__ = [
    "PAGE_SIZE",
    "TreeStates",
    "cmd_tree",
    "navigate_cb",
    "open_tree",
    "render_groups",
    "render_group_subjects",
    "render_institutes",
    "render_institute_subject_card",
    "render_institute_subjects",
    "render_subject_card",
    "render_subject_materials",
    "render_subject_teachers",
    "router",
    "tree_callback",
    "tree_group_query",
]
