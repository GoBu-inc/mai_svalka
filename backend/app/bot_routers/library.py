"""📚 Библиотека материалов: тонкий роутер и диспетчер навигации (Фаза F.5)."""
from __future__ import annotations

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c
from . import library_handlers as handlers
from . import library_views as views
from .library_handlers import (
    handle_my_group_materials, send_material_file, submit_material_report,
    toggle_material_favorite, vote_material,
)
from .library_views import (
    PAGE_SIZE, render_filter_courses, render_filter_institutes,
    render_filter_sorts, render_filter_subjects, render_filter_types,
    render_library, render_material_card, report_keyboard,
)

router = Router(name="library")


class LibraryStates(StatesGroup):
    """Ожидание текстового запроса для фильтра Библиотеки."""

    waiting_query = State()


def _came_from_library(callback: types.CallbackQuery) -> bool:
    markup = getattr(getattr(callback, "message", None), "reply_markup", None)
    return any(str(getattr(b, "callback_data", "") or "").startswith("lb:") for row in getattr(markup, "inline_keyboard", None) or () for b in row or ())


async def open_library(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await state.update_data(lb_current_cb=views.list_cb(1, 0, 0, 0, "a", "c"))
    text, keyboard = await render_library(1, 0, 0, "a", c.user_id_from_message(message), "", course=0, sort_code="c")
    await c.send_html(message, text, keyboard)


@router.message(Command("library"), StateFilter("*"))
async def cmd_library(message: types.Message, state: FSMContext) -> None:
    await open_library(message, state)


@router.message(StateFilter(LibraryStates.waiting_query), F.text, ~F.text.startswith("/"))
async def library_query_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    inst_id, course = int(data.get("lb_inst") or 0), views._norm_course(data.get("lb_course"))
    subj_id, tcode = int(data.get("lb_subj") or 0), str(data.get("lb_t") or "a")
    sort_code, query = views._norm_sort(data.get("lb_sort")), c.clean_text(message.text).strip()[:200]
    await state.clear()
    retry_cb = f"lb:q:{inst_id}:{course}:{subj_id}:{tcode}:{sort_code}"
    if len(query) < 2:
        await c.send_html(message, "Слишком короткий запрос — введите хотя бы 2 символа.", c.kb([[c.btn("🔍 Повторить", retry_cb)], c.menu_row()]))
        return
    if (refusal := guard_bot_query(query)):
        await c.send_html(message, c.esc(refusal), c.kb([[c.btn("🔍 Повторить", retry_cb)], c.menu_row()]))
        return
    await state.update_data(lb_q=query, lb_current_cb=views.list_cb(1, inst_id, course, subj_id, tcode, sort_code))
    text, keyboard = await render_library(1, inst_id, subj_id, tcode, c.user_id_from_message(message), query, course=course, sort_code=sort_code)
    await c.send_html(message, text, keyboard)


@router.callback_query(F.data.startswith("lb:"))
async def library_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await handlers.handle_lb_data(
        callback, state, callback.data or "", waiting_state=LibraryStates.waiting_query, render_lib=render_library,
    )


async def _handle_mt_data(callback: types.CallbackQuery, state: FSMContext, data: str) -> None:
    parts = data.split(":")
    action, user_id = (parts[1] if len(parts) > 1 else ""), c.user_id_from_callback(callback)
    try:
        if action == "d":
            await send_material_file(callback, int(parts[2]), int(parts[3]), user_id)
            return
        if action == "v":
            await vote_material(callback, int(parts[2]), int(parts[3]), user_id)
            return
        if action == "f":
            await toggle_material_favorite(callback, int(parts[2]), user_id)
            return
        if action == "r":
            mid = int(parts[2])
            await c.answer_callback(callback)
            await c.safe_edit(callback, f"🚩 <b>Жалоба на материал #{mid}</b>\nВыберите причину — жалоба уйдёт на автопроверку:", report_keyboard(mid))
            return
        if action == "rp":
            await submit_material_report(callback, int(parts[2]), parts[3], user_id)
            return
        mid = int(parts[1])
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    if _came_from_library(callback):
        cur_cb = str((await state.get_data()).get("lb_current_cb") or views.list_cb(1, 0, 0, 0, "a", "c"))
        await c.push_nav(state, cur_cb)
    await c.answer_callback(callback)
    text, keyboard = await render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(F.data.startswith("mt:"))
async def material_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _handle_mt_data(callback, state, callback.data or "")


async def navigate_cb(callback: types.CallbackQuery, state: FSMContext, target_cb: str) -> None:
    """Точка возврата для стека `nav:back` (`lb:` / `mt:`)."""
    if target_cb.startswith("mt:"):
        await _handle_mt_data(callback, state, target_cb)
    else:
        await handlers.handle_lb_data(
            callback, state, target_cb, waiting_state=LibraryStates.waiting_query, render_lib=render_library,
        )


c.register_nav_handler("lb:", navigate_cb)
c.register_nav_handler("mt:", navigate_cb)

__all__ = [
    "LibraryStates", "PAGE_SIZE", "cmd_library", "handle_my_group_materials",
    "library_callback", "library_query_text", "material_callback", "navigate_cb",
    "open_library", "render_filter_courses", "render_filter_institutes",
    "render_filter_sorts", "render_filter_subjects", "render_filter_types",
    "render_library", "render_material_card", "report_keyboard", "router",
    "send_material_file", "submit_material_report", "toggle_material_favorite", "vote_material",
]
