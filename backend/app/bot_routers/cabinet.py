"""🎓 Личный кабинет: моя группа/институт и избранное.

Профиль и избранное бэкенда живут по cookie `anon_token` (`GET/PUT /me/profile`,
`GET/POST/DELETE /me/favorites`). Бот шлёт детерминированный токен
`tg + sha256("telegram-bot:{telegram_user_id}")[:40]` — у каждого студента свой
профиль и своё избранное, без регистрации и ПДн.
"""
from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c
from . import tree as tree_section

router = Router(name="cabinet")
PAGE_SIZE = 5
PICK_PAGE_SIZE = 8


class CabinetStates(StatesGroup):
    """Ожидание шифра группы для поиска."""

    waiting_group = State()


# --- Данные -----------------------------------------------------------------
async def _profile(user_id: int | None) -> dict | None:
    try:
        response = await c.api_get("/me/profile", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Кабинет: профиль недоступен: %s", exc)
    return None


async def _favorites(user_id: int | None) -> dict | None:
    try:
        response = await c.api_get("/me/favorites", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Кабинет: избранное недоступно: %s", exc)
    return None


async def _search_groups(query: str) -> list[dict]:
    try:
        response = await c.api_get(
            "/structure/groups", params={"q": query[:60], "limit": 10}
        )
        if response.status_code == 200:
            return list((response.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Кабинет: поиск групп недоступен: %s", exc)
    return []


async def _institutes() -> list[dict]:
    try:
        response = await c.api_get("/structure/institutes")
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Кабинет: институты недоступны: %s", exc)
    return []


async def _institute_groups(inst_id: int) -> list[dict]:
    try:
        response = await c.api_get(
            "/structure/groups", params={"institute_id": int(inst_id), "limit": 300}
        )
        if response.status_code == 200:
            return list((response.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Кабинет: группы института недоступны: %s", exc)
    return []


def _fav_material_count(profile: dict | None) -> int:
    return sum(
        1
        for ref in (profile or {}).get("favorites") or []
        if ref.get("entity_type") == "material"
    )


# --- Экраны -----------------------------------------------------------------
async def render_cabinet(user_id: int | None) -> tuple[str, object]:
    profile = await _profile(user_id)
    institute = (profile or {}).get("institute") or {}
    group = (profile or {}).get("group") or {}
    course = (profile or {}).get("course")
    fav_count = _fav_material_count(profile)
    lines = ["🎓 <b>Личный кабинет</b>"]
    if institute:
        inst_lbl = c.format_institute_label(
            institute.get("id"),
            [institute],
            with_name=True,
        )
        lines.append(f"🏫 {c.esc(inst_lbl)}")
    else:
        lines.append("🏫 Институт: <i>не выбран</i>")
    if group:
        code = c.esc(c.clip_field(group.get("code"), 40))
        group_course = group.get("course") or course
        lines.append(f"👥 Группа: <b>{code}</b> ({c.esc(group_course)} курс)")
    else:
        lines.append("👥 Группа: <i>не выбрана</i>")
    lines.append(f"⭐ В избранном материалов: <b>{fav_count}</b>")
    rows = [
        [c.btn("🎓 Выбрать / сменить группу", "cb:grp")],
        [
            c.btn("⭐ Моё избранное", "cb:fav:1"),
            c.btn("📚 Материалы моей группы", "cb:gm"),
        ],
        c.menu_row(),
    ]
    return "\n".join(lines), c.kb(rows)


def _group_prompt() -> tuple[str, object]:
    return (
        "🎓 <b>Выбор группы</b>\n"
        "Введите шифр группы (например, <code>М3О-211БВ-25</code>) или выберите по институту.",
        c.kb(
            [
                [c.btn("🏛 Выбрать по институту", "cb:inst:1")],
                c.cancel_row(),
                c.menu_row(),
            ]
        ),
    )


def _group_matches_screen(groups: list[dict], query: str) -> tuple[str, object]:
    rows: list[list] = []
    lines = [f"🔎 <b>Группы по запросу «{c.esc(query[:60])}»</b>"]
    if not groups:
        lines.append("\nНичего не найдено — проверьте шифр (пример: М3О-211БВ-25).")
    for group in groups[:10]:
        code = c.clip_field(group.get("code"), 34)
        course = group.get("course")
        rows.append([c.btn(f"👥 {code} ({course} курс)", f"cb:setg:{int(group['id'])}")])
        lines.append(f"• {c.esc(code)}")
    rows.append([c.btn("🔎 Искать снова", "cb:gq")])
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_institute_picker(page: int) -> tuple[str, object]:
    institutes = await _institutes()
    pages = max(1, (len(institutes) + PICK_PAGE_SIZE - 1) // PICK_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PICK_PAGE_SIZE
    rows: list[list] = []
    for inst in institutes[start : start + PICK_PAGE_SIZE]:
        inst_lbl = c.format_institute_label(inst.get("id"), [inst])
        name = c.clip_field(inst.get("short_name") or inst.get("name"), 26)
        rows.append([c.btn(f"🏛 {inst_lbl} · {name}", f"cb:il:{int(inst['id'])}:1")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:inst:{int(p)}", page, pages))
    rows.append([c.btn("🔎 Поиск по шифру", "cb:gq")])
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return (f"🏛 <b>Выбор института</b>\n<i>Страница {page}/{pages}</i>", c.kb(rows))


async def render_institute_groups(inst_id: int, page: int) -> tuple[str, object]:
    groups = await _institute_groups(inst_id)
    pages = max(1, (len(groups) + PICK_PAGE_SIZE - 1) // PICK_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PICK_PAGE_SIZE
    rows: list[list] = []
    inst_lbl = c.format_institute_label(inst_id, await c.get_institutes_cached())
    lines = [
        f"🏛 <b>Группы: {c.esc(inst_lbl)}</b>",
        f"Всего: {len(groups)} · стр. {page}/{pages}",
    ]
    if not groups:
        lines.append("\nГруппы не найдены.")
    for group in groups[start : start + PICK_PAGE_SIZE]:
        code = c.clip_field(group.get("code"), 34)
        rows.append(
            [c.btn(f"👥 {code} ({group.get('course')} курс)", f"cb:setg:{int(group['id'])}")]
        )
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:il:{int(inst_id)}:{int(p)}", page, pages))
    rows.append([c.btn("⬅️ К институтам", "cb:inst:1")])
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_favorites(page: int, user_id: int | None) -> tuple[str, object]:
    payload = await _favorites(user_id)
    if payload is None:
        return (
            "⭐ <b>Избранное</b>\n\nСервис избранного временно недоступен.",
            c.kb([[c.btn("🔄 Обновить", "cb:fav:1")], c.menu_row()]),
        )
    materials = list(payload.get("materials") or [])
    pages = max(1, (len(materials) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    lines = [
        "⭐ <b>Моё избранное</b>",
        f"Материалов: <b>{len(materials)}</b> · стр. {page}/{pages}",
    ]
    if not materials:
        lines.append("\nПока пусто — жмите «⭐ В избранное» в карточке материала.")
    for index, item in enumerate(materials[start : start + PAGE_SIZE], start=start + 1):
        mid = int(item.get("id") or 0)
        title = c.clip_field(item.get("title"), 100)
        lines.append(f"{index}. {c.esc(title)}")
        rows.append(
            [c.btn(f"{index}. 📄 {title[:24]}", f"mt:{mid}"), c.btn("💔", f"cb:fd:{mid}")]
        )
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:fav:{int(p)}", page, pages))
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Вход и навигация -------------------------------------------------------
async def open_cabinet(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = await render_cabinet(c.user_id_from_message(message))
    await c.send_html(message, text, keyboard)


@router.message(Command("cabinet"), StateFilter("*"))
async def cmd_cabinet(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await open_cabinet(message, state)


@router.message(StateFilter(CabinetStates.waiting_group), F.text, ~F.text.startswith("/"))
async def cabinet_group_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    query = c.clean_text(message.text).strip()[:60]
    await state.clear()
    if len(query) < 2:
        await c.send_html(
            message,
            "Слишком короткий шифр — введите хотя бы 2 символа (например, М3О-211БВ).",
            c.kb([[c.btn("🎓 Ввести снова", "cb:gq")], c.menu_row()]),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb([[c.btn("🎓 Ввести снова", "cb:gq")], c.menu_row()]),
        )
        return
    groups = await _search_groups(query)
    text, keyboard = _group_matches_screen(groups, query)
    await c.send_html(message, text, keyboard)


@router.callback_query(F.data.startswith("cb:"))
async def cabinet_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    try:
        if action in ("menu", "noop"):
            await c.answer_callback(callback)
            return
        if action in ("grp", "gq"):
            await state.clear()
            await state.set_state(CabinetStates.waiting_group)
            await c.answer_callback(callback, "Введите шифр группы")
            text, keyboard = _group_prompt()
        elif action == "inst":
            page = int(parts[2]) if len(parts) > 2 else 1
            await state.clear()
            await c.answer_callback(callback)
            text, keyboard = await render_institute_picker(page)
        elif action == "il":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await state.clear()
            await c.answer_callback(callback)
            text, keyboard = await render_institute_groups(inst_id, page)
        elif action == "setg":
            gid = int(parts[2])
            response = await c.api_put(
                "/me/profile", user_id=user_id, json={"group_id": int(gid)}
            )
            if response.status_code >= 400:
                await c.answer_callback(
                    callback, c.http_error_text(response)[:190], alert=True
                )
                return
            payload = response.json() or {}
            group = payload.get("group") or {}
            code = c.clip_field(group.get("code") or f"#{gid}", 40)
            await c.answer_callback(callback, f"✅ Группа сохранена: {code}")
            text, keyboard = await render_cabinet(user_id)
        elif action == "fav":
            page = int(parts[2]) if len(parts) > 2 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_favorites(page, user_id)
        elif action == "fd":
            mid = int(parts[2])
            response = await c.api_delete(
                f"/me/favorites/material/{int(mid)}", user_id=user_id
            )
            if response.status_code >= 400:
                await c.answer_callback(
                    callback, c.http_error_text(response)[:190], alert=True
                )
                return
            await c.answer_callback(callback, "💔 Убрано из избранного")
            text, keyboard = await render_favorites(1, user_id)
        elif action == "gm":
            profile = await _profile(user_id)
            group = (profile or {}).get("group") or {}
            gid = int(group.get("id") or 0)
            if gid <= 0:
                await c.answer_callback(
                    callback,
                    "Группа не выбрана — сначала нажмите «🎓 Выбрать / сменить группу».",
                    alert=True,
                )
                return
            await c.answer_callback(callback)
            text, keyboard = await tree_section.render_group_subjects(gid, 1)
        elif action == "back":
            await c.answer_callback(callback)
            text, keyboard = await render_cabinet(user_id)
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


__all__ = [
    "CabinetStates",
    "PAGE_SIZE",
    "cabinet_callback",
    "cabinet_group_text",
    "cmd_cabinet",
    "open_cabinet",
    "render_cabinet",
    "render_favorites",
    "render_institute_groups",
    "render_institute_picker",
    "router",
]

