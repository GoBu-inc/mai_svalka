"""🎓 Личный кабинет: профиль (группа / институт+курс), сброс и 4 типа избранного.

Профиль и избранное живут на backend по HMAC-токену `anon_token` (`GET/PUT/DELETE /me/profile`,
`GET/POST/DELETE /me/favorites`). Стек возврата `nav_stack` подключён через префикс `cb:`.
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
from . import tree as tree_section

router = Router(name="cabinet")
PAGE_SIZE = 5
PICK_PAGE_SIZE = 8
_FALLBACK_24_RE = re.compile(r"-24(?=$|\D)")

FAV_TABS: tuple[tuple[str, str, str], ...] = (
    ("materials", "📄 Материалы", "material"),
    ("teachers", "👨‍🏫 Преподы", "teacher"),
    ("subjects", "📚 Предметы", "subject"),
    ("groups", "👥 Группы", "group"),
)
FAV_ENTITY_BY_TAB = {tab: entity for tab, _label, entity in FAV_TABS}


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


async def _institute_groups_page(
    inst_id: int, *, limit: int = PICK_PAGE_SIZE, offset: int = 0
) -> tuple[list[dict], int, bool]:
    try:
        response = await c.api_get(
            "/structure/groups",
            params={
                "institute_id": int(inst_id),
                "limit": max(1, min(500, int(limit))),
                "offset": max(0, int(offset)),
            },
        )
        if response.status_code == 200:
            payload = response.json() or {}
            items = list(payload.get("items") or [])
            total = int(payload.get("total") or len(items))
            has_more = bool(payload.get("has_more"))
            return items, total, has_more
    except Exception as exc:  # noqa: BLE001
        logging.info("Кабинет: группы института недоступны: %s", exc)
    return [], 0, False


async def _institute_groups(inst_id: int) -> list[dict]:
    """Полная выборка групп института по `offset`/`has_more` (`CORE-217`)."""
    collected: list[dict] = []
    offset = 0
    for _ in range(20):
        items, _total, has_more = await _institute_groups_page(
            inst_id, limit=300, offset=offset
        )
        if not items:
            break
        collected.extend(items)
        if not has_more:
            break
        offset += len(items)
    return collected


def _fav_counts_from_profile(profile: dict | None) -> dict[str, int]:
    counts = {"material": 0, "teacher": 0, "subject": 0, "group": 0}
    for ref in (profile or {}).get("favorites") or []:
        etype = str(ref.get("entity_type") or "")
        if etype in counts:
            counts[etype] += 1
    return counts


# --- Экраны -----------------------------------------------------------------
async def render_cabinet(user_id: int | None) -> tuple[str, object]:
    profile = await _profile(user_id)
    institute = (profile or {}).get("institute") or {}
    group = (profile or {}).get("group") or {}
    course = (profile or {}).get("course")
    counts = _fav_counts_from_profile(profile)
    total_favs = sum(counts.values())

    lines = ["🎓 <b>Личный кабинет</b>"]
    if institute:
        inst_lbl = c.format_institute_label(
            institute.get("id"), [institute], with_name=True
        )
        lines.append(f"🏫 {c.esc(inst_lbl)}")
    else:
        lines.append("🏫 Институт: <i>не выбран</i>")
    if group:
        code = c.esc(c.clip_field(group.get("code"), 40))
        group_course = group.get("course") or course
        lines.append(f"👥 Группа: <b>{code}</b> ({c.esc(group_course)} курс)")
    elif course:
        lines.append(f"👥 Группа: <i>не выбрана</i> · 🎓 Курс: <b>{int(course)}</b>")
    else:
        lines.append("👥 Группа: <i>не выбрана</i>")
    lines.append(
        f"⭐ В избранном: <b>{total_favs}</b> "
        f"(мат. {counts['material']} · преп. {counts['teacher']} · "
        f"предм. {counts['subject']} · гр. {counts['group']})"
    )

    rows: list[list] = [
        [c.btn("🎓 Выбрать / сменить группу", "cb:grp")],
        [
            c.btn("⭐ Моё избранное", "cb:fav:materials:1"),
            c.btn("📚 Материалы моей группы", "cb:gm"),
        ],
    ]
    if institute or group or course:
        rows.append([c.btn("🗑 Сбросить профиль", "cb:reset")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


def _group_prompt() -> tuple[str, object]:
    return (
        "🎓 <b>Выбор группы</b>\n"
        "Введите шифр группы (например, <code>М3О-211БВ-25</code>) или выберите по институту.",
        c.kb(
            [
                [c.btn("🏛 Выбрать по институту", "cb:inst:1")],
                c.cancel_row(),
            ]
        ),
    )


def _group_matches_screen(
    groups: list[dict], query: str, *, fallback_query: str = ""
) -> tuple[str, object]:
    rows: list[list] = []
    lines = [f"🔎 <b>Группы по запросу «{c.esc(query[:60])}»</b>"]
    if fallback_query:
        lines.append(
            f"<i>По «{c.esc(query[:60])}» совпадений нет — показаны группы с шифром «{c.esc(fallback_query)}»:</i>"
        )
    elif not groups:
        lines.append("\nНичего не найдено — проверьте шифр (пример: М3О-211БВ-25).")
    for group in groups[:10]:
        code = c.clip_field(group.get("code"), 34)
        course = group.get("course")
        rows.append([c.btn(f"👥 {code} ({course} курс)", f"cb:setg:{int(group['id'])}")])
        lines.append(f"• {c.esc(code)}")
    rows.append([c.btn("🔎 Искать снова", "cb:gq"), c.btn("🏛 По институту", "cb:inst:1")])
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
        label = c.clip_field(c.format_institute_short(inst), 34)
        rows.append([c.btn(f"🏛 {label}", f"cb:il:{int(inst['id'])}:1")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:inst:{int(p)}", page, pages))
    rows.append([c.btn("🔎 Поиск по шифру", "cb:gq")])
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return (f"🏛 <b>Выбор института</b>\n<i>Страница {page}/{pages}</i>", c.kb(rows))


async def render_institute_groups(inst_id: int, page: int) -> tuple[str, object]:
    page = max(1, int(page))
    offset = (page - 1) * PICK_PAGE_SIZE
    groups, total, _has_more = await _institute_groups_page(
        inst_id, limit=PICK_PAGE_SIZE, offset=offset
    )
    pages = max(1, (total + PICK_PAGE_SIZE - 1) // PICK_PAGE_SIZE)
    if page > pages:
        page = pages
        offset = (page - 1) * PICK_PAGE_SIZE
        groups, total, _has_more = await _institute_groups_page(
            inst_id, limit=PICK_PAGE_SIZE, offset=offset
        )
    rows: list[list] = []
    inst_lbl = c.format_institute_label(inst_id, await c.get_institutes_cached())
    lines = [
        f"🏛 <b>Группы: {c.esc(inst_lbl)}</b>",
        f"Всего: {total} · стр. {page}/{pages}",
    ]
    if not groups:
        lines.append("\nГруппы не найдены.")
    for group in groups:
        code = c.clip_field(group.get("code"), 34)
        rows.append(
            [c.btn(f"👥 {code} ({group.get('course')} курс)", f"cb:setg:{int(group['id'])}")]
        )
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:il:{int(inst_id)}:{int(p)}", page, pages))
    rows.append([c.btn("🎓 Указать только институт и курс", f"cb:csel:{int(inst_id)}")])
    rows.append([c.btn("⬅️ К институтам", "cb:inst:1")])
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_course_picker(inst_id: int) -> tuple[str, object]:
    inst_lbl = c.format_institute_label(inst_id, await c.get_institutes_cached(), with_name=True)
    rows = [
        [c.btn(f"{course} курс", f"cb:setic:{int(inst_id)}:{course}") for course in range(1, 4)],
        [c.btn(f"{course} курс", f"cb:setic:{int(inst_id)}:{course}") for course in range(4, 7)],
        [c.btn("⬅️ К группам института", f"cb:il:{int(inst_id)}:1")],
        [c.btn("⬅️ В кабинет", "cb:back")],
        c.menu_row(),
    ]
    text = (
        f"🎓 <b>Выбор курса</b>\n"
        f"🏫 {c.esc(inst_lbl)}\n"
        "Выберите ваш курс (если вашей группы нет в списке):"
    )
    return text, c.kb(rows)


def _fav_item_row(fav_type: str, index: int, item: dict) -> tuple[str, list]:
    if fav_type == "teachers":
        tid = int(item.get("id") or 0)
        name = c.clip_field(item.get("full_name"), 80)
        dep = f" (каф. {c.esc(item.get('department_code'))})" if item.get("department_code") else ""
        return (
            f"{index}. {c.esc(name)}{dep}",
            [
                c.btn(f"{index}. 👨‍🏫 {c.clip_field(name, 24)}", f"tc:v:{tid}"),
                c.btn("💔", f"cb:fd:teachers:{tid}"),
            ],
        )
    if fav_type == "subjects":
        sid = int(item.get("id") or 0)
        name = c.clip_field(item.get("canonical_name"), 80)
        return (
            f"{index}. {c.esc(name)}",
            [
                c.btn(f"{index}. 📚 {c.clip_field(name, 24)}", f"lb:p:1:0:0:{sid}:a:c"),
                c.btn("💔", f"cb:fd:subjects:{sid}"),
            ],
        )
    if fav_type == "groups":
        gid = int(item.get("id") or 0)
        code = c.clip_field(item.get("code"), 40)
        course = item.get("course")
        return (
            f"{index}. {c.esc(code)}" + (f" ({c.esc(course)} курс)" if course else ""),
            [
                c.btn(f"{index}. 👥 {c.clip_field(code, 24)}", f"tr:s:{gid}:1"),
                c.btn("💔", f"cb:fd:groups:{gid}"),
            ],
        )
    mid = int(item.get("id") or 0)
    title = c.clip_field(item.get("title"), 100)
    return (
        f"{index}. {c.esc(title)}",
        [
            c.btn(f"{index}. 📄 {c.clip_field(title, 24)}", f"mt:{mid}"),
            c.btn("💔", f"cb:fd:{mid}"),
        ],
    )


async def render_favorites(
    page: int, user_id: int | None, fav_type: str = "materials"
) -> tuple[str, object]:
    active = fav_type if fav_type in FAV_ENTITY_BY_TAB else "materials"
    payload = await _favorites(user_id)
    if payload is None:
        return (
            "⭐ <b>Избранное</b>\n\nСервис избранного временно недоступен.",
            c.kb([[c.btn("🔄 Обновить", f"cb:fav:{active}:1")], c.menu_row()]),
        )

    tab_rows: list[list] = [[], []]
    for idx, (tab_key, tab_label, _entity) in enumerate(FAV_TABS):
        cnt = len(payload.get(tab_key) or [])
        prefix = "✅ " if tab_key == active else ""
        tab_rows[idx // 2].append(
            c.btn(f"{prefix}{tab_label} ({cnt})", f"cb:fav:{tab_key}:1")
        )

    items = list(payload.get(active) or [])
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = list(tab_rows)
    tab_title = next((lbl for k, lbl, _e in FAV_TABS if k == active), "📄 Материалы")
    lines = [
        f"⭐ <b>Моё избранное · {tab_title}</b>",
        f"Всего: <b>{len(items)}</b> · стр. {page}/{pages}",
    ]
    if not items:
        lines.append("\nВ этой вкладке пока пусто — нажимайте «⭐ В избранное» на карточках.")
    for index, item in enumerate(items[start : start + PAGE_SIZE], start=start + 1):
        line, row = _fav_item_row(active, index, item)
        lines.append(line)
        rows.append(row)
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"cb:fav:{active}:{int(p)}", page, pages))
    rows.append([c.btn("⬅️ В кабинет", "cb:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Вход и навигация -------------------------------------------------------
async def open_cabinet(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await c.push_nav(state, "cb:home")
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
            c.kb([[c.btn("🎓 Ввести снова", "cb:gq")], c.menu_row()]),
        )
        return
    await state.set_state(None)
    groups = await _search_groups(query)
    fallback_query = ""
    if not groups and _FALLBACK_24_RE.search(query):
        candidate = _FALLBACK_24_RE.sub("-25", query)
        groups = await _search_groups(candidate)
        if groups:
            fallback_query = candidate
    text, keyboard = _group_matches_screen(groups, query, fallback_query=fallback_query)
    await c.send_html(message, text, keyboard)


async def _dispatch_cabinet_cb(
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
        if action in ("home", "back"):
            await c.answer_callback(callback)
            text, keyboard = await render_cabinet(user_id)
            if push_history:
                await c.push_nav(state, "cb:home")
        elif action in ("grp", "gq"):
            await state.set_state(CabinetStates.waiting_group)
            await c.answer_callback(callback, "Введите шифр группы")
            text, keyboard = _group_prompt()
        elif action == "inst":
            page = int(parts[2]) if len(parts) > 2 else 1
            await state.set_state(None)
            await c.answer_callback(callback)
            text, keyboard = await render_institute_picker(page)
            if push_history:
                await c.push_nav(state, f"cb:inst:{page}")
        elif action == "il":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await state.set_state(None)
            await c.answer_callback(callback)
            text, keyboard = await render_institute_groups(inst_id, page)
            if push_history:
                await c.push_nav(state, f"cb:il:{inst_id}:{page}")
        elif action == "csel":
            inst_id = int(parts[2])
            await c.answer_callback(callback)
            text, keyboard = await render_course_picker(inst_id)
        elif action == "setg":
            gid = int(parts[2])
            response = await c.api_put(
                "/me/profile", user_id=user_id, json={"group_id": int(gid)}
            )
            if response.status_code >= 400:
                await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
                return
            payload = response.json() or {}
            group = payload.get("group") or {}
            code = c.clip_field(group.get("code") or f"#{gid}", 40)
            await c.answer_callback(callback, f"✅ Группа сохранена: {code}")
            text, keyboard = await render_cabinet(user_id)
        elif action == "setic":
            inst_id, course = int(parts[2]), int(parts[3])
            response = await c.api_put(
                "/me/profile",
                user_id=user_id,
                json={"institute_id": inst_id, "course": course},
            )
            if response.status_code >= 400:
                await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
                return
            await c.answer_callback(callback, f"✅ Сохранено: {course} курс")
            text, keyboard = await render_cabinet(user_id)
        elif action == "reset":
            response = await c.api_delete("/me/profile", user_id=user_id)
            if response.status_code >= 400:
                await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
                return
            await c.answer_callback(callback, "🗑 Профиль сброшен")
            text, keyboard = await render_cabinet(user_id)
        elif action == "fav":
            if len(parts) >= 3 and parts[2].isdigit():
                fav_type = "materials"
                page = int(parts[2])
            elif len(parts) >= 3:
                fav_type = parts[2]
                page = int(parts[3]) if len(parts) > 3 else 1
            else:
                fav_type = "materials"
                page = 1
            if fav_type not in FAV_ENTITY_BY_TAB:
                fav_type = "materials"
            await c.answer_callback(callback)
            text, keyboard = await render_favorites(page, user_id, fav_type=fav_type)
            if push_history:
                await c.push_nav(state, f"cb:fav:{fav_type}:{page}")
        elif action == "fd":
            if len(parts) >= 4 and parts[2] in FAV_ENTITY_BY_TAB:
                fav_type = parts[2]
                entity_id = int(parts[3])
            else:
                fav_type = "materials"
                entity_id = int(parts[2])
            entity_type = FAV_ENTITY_BY_TAB[fav_type]
            response = await c.api_delete(
                f"/me/favorites/{entity_type}/{entity_id}", user_id=user_id
            )
            if response.status_code >= 400:
                await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
                return
            await c.answer_callback(callback, "💔 Убрано из избранного")
            text, keyboard = await render_favorites(1, user_id, fav_type=fav_type)
        elif action == "gm":
            profile = await _profile(user_id)
            group = (profile or {}).get("group") or {}
            gid = int(group.get("id") or 0)
            if gid <= 0:
                await state.set_state(CabinetStates.waiting_group)
                await c.answer_callback(callback, "Выберите группу")
                text, keyboard = _group_prompt()
            else:
                await c.answer_callback(callback)
                text, keyboard = await tree_section.render_group_subjects(gid, 1, user_id)
                if push_history:
                    await c.push_nav(state, f"tr:s:{gid}:1")
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(
    F.data.startswith("cb:"), ~F.data.in_({c.MENU_CALLBACK, "cb:noop"})
)
async def cabinet_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _dispatch_cabinet_cb(callback, state, callback.data or "", push_history=True)


async def navigate_cb(callback: types.CallbackQuery, state: FSMContext, target_cb: str) -> None:
    """Возврат в Кабинет через `nav:back` без повторного пуша в `nav_stack`."""
    await _dispatch_cabinet_cb(callback, state, target_cb, push_history=False)


c.register_nav_handler("cb:", navigate_cb)


__all__ = [
    "CabinetStates",
    "FAV_TABS",
    "PAGE_SIZE",
    "PICK_PAGE_SIZE",
    "cabinet_callback",
    "cabinet_group_text",
    "cmd_cabinet",
    "navigate_cb",
    "open_cabinet",
    "render_cabinet",
    "render_course_picker",
    "render_favorites",
    "render_institute_groups",
    "render_institute_picker",
    "router",
]
