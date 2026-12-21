"""🌳 Дерево МАИ: институт → группа → предмет → материалы/преподаватели.

Инлайн-навигация с кнопкой «⬅️ Назад» на каждом шаге и пагинацией.
Данные — только через HTTP API `backend` (`/structure/*`, `/tree/*`, `/me/profile`).
"""
from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c

router = Router(name="tree")
PAGE_SIZE = 8


class TreeStates(StatesGroup):
    """Ожидание шифра группы для поиска внутри института."""

    waiting_group_query = State()


# --- Загрузка данных --------------------------------------------------------
async def _institutes(user_id: int | None = None) -> list[dict]:
    try:
        response = await c.api_get("/structure/institutes", user_id=user_id)
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001 — сеть бота не должна ронять процесс
        logging.warning("Дерево: институты недоступны: %s", exc)
    return []


async def _profile_group(user_id: int | None) -> dict | None:
    try:
        response = await c.api_get("/me/profile", user_id=user_id)
        if response.status_code == 200:
            return (response.json() or {}).get("group")
    except Exception as exc:  # noqa: BLE001
        logging.info("Дерево: профиль недоступен: %s", exc)
    return None


async def _groups(
    inst_id: int, *, course: int | None = None, query: str = "", limit: int = 300
) -> list[dict]:
    params: dict = {"institute_id": inst_id, "limit": limit}
    if course:
        params["course"] = course
    if query:
        params["q"] = query
    try:
        response = await c.api_get("/structure/groups", params=params)
        if response.status_code == 200:
            return list((response.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: группы недоступны: %s", exc)
    return []


async def _group_subjects(gid: int) -> dict | None:
    try:
        response = await c.api_get(f"/structure/groups/{int(gid)}/subjects")
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: предметы группы недоступны: %s", exc)
    return None


async def _group_subject_detail(gid: int, sid: int) -> dict | None:
    try:
        response = await c.api_get(f"/structure/groups/{int(gid)}/subjects/{int(sid)}")
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Дерево: карточка предмета недоступна: %s", exc)
    return None


async def _institute_subjects(inst_id: int) -> list[dict]:
    try:
        response = await c.api_get(f"/tree/institutes/{int(inst_id)}/subjects")
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: предметы института недоступны: %s", exc)
    return []


# --- Экраны -----------------------------------------------------------------
async def render_institutes(page: int, user_id: int | None) -> tuple[str, object]:
    items = await _institutes(user_id)
    if not items:
        return (
            "🌳 <b>Дерево МАИ</b>\n\nСправочник институтов временно недоступен — попробуйте позже.",
            c.kb([[c.btn("🔄 Обновить", "tr:i:1")], c.menu_row()]),
        )
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    for inst in items[start : start + PAGE_SIZE]:
        number = inst.get("number")
        name = c.clip_field(inst.get("short_name") or inst.get("name") or "Институт", 40)
        mats = int(inst.get("materials_count") or 0)
        rows.append([c.btn(f"🏛 {number} · {name} ({mats} мат.)", f"tr:c:{int(inst['id'])}:1:0")])
    nav = c.pager_row("tr:i:", page, pages)
    if nav:
        rows.append(nav)
    group = await _profile_group(user_id)
    if group and group.get("id"):
        code = c.clip_field(group.get("code"), 30)
        rows.append([c.btn(f"⚡ Моя группа: {code}", "tr:my")])
    rows.append(c.menu_row())
    text = (
        "🌳 <b>Дерево МАИ</b>\n"
        "Выберите институт — дальше группы, предметы, материалы и преподаватели.\n"
        f"<i>Страница {page}/{pages}</i>"
    )
    return text, c.kb(rows)


async def render_groups(
    inst_id: int, page: int, course: int, user_id: int | None
) -> tuple[str, object]:
    institutes = await _institutes(user_id)
    inst = next((i for i in institutes if int(i.get("id") or 0) == int(inst_id)), None)
    if inst is None:
        return await render_institutes(1, user_id)
    groups = await _groups(inst_id, course=course or None)
    pages = max(1, (len(groups) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    courses = [int(x) for x in (inst.get("courses") or [])]
    if courses:
        course_row = []
        for value in courses[:6]:
            mark = "✅ " if course and int(course) == value else ""
            course_row.append(c.btn(f"{mark}{value} курс", f"tr:c:{int(inst_id)}:1:{value}"))
        rows.append(course_row)
        if course:
            rows.append([c.btn("↩️ Все курсы", f"tr:c:{int(inst_id)}:1:0")])
    for group in groups[start : start + PAGE_SIZE]:
        code = c.clip_field(group.get("code"), 28)
        rows.append([c.btn(f"👥 {code}", f"tr:s:{int(group['id'])}:1")])
    rows.append([c.btn("🔎 Поиск по шифру", f"tr:gq:{int(inst_id)}")])
    rows.append([c.btn("📚 Предметы института", f"tr:is:{int(inst_id)}:1")])
    nav = c.pager_row(f"tr:c:{int(inst_id)}:", page, pages, f":{int(course or 0)}")
    if nav:
        rows.append(nav)
    rows.append([c.btn("⬅️ К институтам", "tr:i:1")])
    rows.append(c.menu_row())
    inst_label = c.format_institute_label(inst_id, institutes, with_name=True)
    origin_cnt = int(inst.get("origin_materials_count") or 0)
    shared_cnt = int(inst.get("shared_materials_count") or 0)
    total_cnt = int(inst.get("materials_count") or 0)
    mat_line = (
        f"📄 Материалов: {total_cnt} ({origin_cnt} + {shared_cnt} общих)"
        if shared_cnt > 0
        else f"📄 Материалов: {total_cnt}"
    )
    lines = [
        f"🏛 <b>{c.esc(inst_label)}</b>",
        f"👥 Групп: {int(inst.get('groups_count') or 0)} · "
        f"📚 Предметов: {int(inst.get('subjects_count') or 0)} · "
        f"{mat_line}",
    ]
    if course:
        lines.append(f"Курс: {int(course)}")
    lines.append(f"<i>Страница {page}/{pages}</i>")
    if not groups:
        lines.append("\nГрупп не найдено — попробуйте поиск по шифру.")
    return "\n".join(lines), c.kb(rows)


async def render_group_subjects(gid: int, page: int) -> tuple[str, object]:
    payload = await _group_subjects(gid)
    if not payload:
        return (
            f"👥 <b>Группа #{int(gid)}</b>\n\nНе удалось загрузить предметы группы.",
            c.kb([[c.btn("⬅️ К институтам", "tr:i:1")], c.menu_row()]),
        )
    group = payload.get("group") or {}
    subjects = list(payload.get("subjects") or [])
    pages = max(1, (len(subjects) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    for subject in subjects[start : start + PAGE_SIZE]:
        name = c.clip_field(subject.get("canonical_name"), 34)
        mats = int(subject.get("materials_count") or 0)
        teach = int(subject.get("teachers_count") or 0)
        rows.append(
            [
                c.btn(
                    f"📚 {name} ({mats} мат., {teach} преп.)",
                    f"tr:sb:{int(gid)}:{int(subject['subject_id'])}",
                )
            ]
        )
    nav = c.pager_row(f"tr:s:{int(gid)}:", page, pages)
    if nav:
        rows.append(nav)
    inst_id = int(group.get("institute_id") or 0)
    if inst_id:
        rows.append([c.btn("⬅️ К группам института", f"tr:c:{inst_id}:1:0")])
    else:
        rows.append([c.btn("⬅️ К институтам", "tr:i:1")])
    rows.append(c.menu_row())
    code = c.esc(group.get("code"))
    text = (
        f"👥 <b>Группа {code}</b>\n"
        f"Курс: {c.esc(group.get('course'))} · Предметов: {len(subjects)} · "
        f"Преподавателей: {int(payload.get('teachers_total') or 0)}\n"
        f"<i>Страница {page}/{pages}</i>\n\nВыберите предмет:"
    )
    if not subjects:
        text = f"👥 <b>Группа {code}</b>\n\nПредметы для группы пока не найдены."
    return text, c.kb(rows)


async def render_subject_card(gid: int, sid: int) -> tuple[str, object]:
    payload = await _group_subject_detail(gid, sid)
    if not payload:
        return (
            "📚 <b>Предмет</b>\n\nНе удалось загрузить карточку предмета.",
            c.kb([[c.btn("⬅️ К предметам группы", f"tr:s:{int(gid)}:1")], c.menu_row()]),
        )
    subject = payload.get("subject") or {}
    group = payload.get("group") or {}
    # W4-04 (P2-27): дедупликация group_teachers ∪ institute_teachers по id.
    seen_tids: set[int] = set()
    teachers: list[dict] = []
    for t in list(payload.get("group_teachers") or []) + list(
        payload.get("institute_teachers") or []
    ):
        tid = int(t.get("id") or 0)
        if tid and tid not in seen_tids:
            seen_tids.add(tid)
            teachers.append(t)
    materials = list(payload.get("relevant_materials") or [])
    other_count = int(payload.get("other_materials_count") or 0)
    rows = [
        [
            c.btn("📄 Материалы предмета", f"tr:sm:{int(gid)}:{int(sid)}:1"),
            c.btn("👨‍🏫 Преподаватели предмета", f"tr:st:{int(gid)}:{int(sid)}:1"),
        ],
        [c.btn("⬅️ К предметам группы", f"tr:s:{int(gid)}:1")],
        c.menu_row(),
    ]
    name = c.esc(c.clip_field(subject.get("canonical_name"), 100))
    text = (
        f"📚 <b>{name}</b>\n"
        f"👥 Группа: {c.esc(group.get('code'))}\n"
        f"📄 Материалов: <b>{len(materials)}</b>"
        + (f" (+{other_count} других институтов)" if other_count else "")
        + f"\n👨‍🏫 Преподавателей: <b>{len(teachers)}</b>\n\n"
        "Выберите, что открыть:"
    )
    return text, c.kb(rows)


async def render_subject_materials(gid: int, sid: int, page: int) -> tuple[str, object]:
    payload = await _group_subject_detail(gid, sid)
    if not payload:
        return (
            "📄 <b>Материалы предмета</b>\n\nНе удалось загрузить список.",
            c.kb([[c.btn("⬅️ Назад", f"tr:sb:{int(gid)}:{int(sid)}")], c.menu_row()]),
        )
    subject = payload.get("subject") or {}
    materials = list(payload.get("relevant_materials") or [])
    other_count = int(payload.get("other_materials_count") or 0)
    per_page = 5
    pages = max(1, (len(materials) + per_page - 1) // per_page)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * per_page
    rows: list[list] = []
    title_name = c.esc(c.clip_field(subject.get("canonical_name"), 90))
    lines = [f"📄 <b>Материалы: {title_name}</b>"]
    if not materials:
        lines.append("\nМатериалов по предмету пока нет.")
    for index, item in enumerate(materials[start : start + per_page], start=start + 1):
        title = c.clip_field(item.get("title"), 90)
        suffix = f" · {c.esc(item.get('type'))}" if item.get("type") else ""
        lines.append(f"{index}. {c.esc(title)}{suffix}")
        rows.append([c.btn(f"{index}. 📄 {title[:28]}", f"mt:{int(item['id'])}")])
    if other_count:
        lines.append(f"\n<i>Ещё {other_count} материалов других институтов — ищите в Библиотеке.</i>")
    nav = c.pager_row(f"tr:sm:{int(gid)}:{int(sid)}:", page, pages)
    if nav:
        rows.append(nav)
    rows.append([c.btn("⬅️ К предмету", f"tr:sb:{int(gid)}:{int(sid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_subject_teachers(gid: int, sid: int, page: int) -> tuple[str, object]:
    payload = await _group_subject_detail(gid, sid)
    if not payload:
        return (
            "👨‍🏫 <b>Преподаватели предмета</b>\n\nНе удалось загрузить список.",
            c.kb([[c.btn("⬅️ Назад", f"tr:sb:{int(gid)}:{int(sid)}")], c.menu_row()]),
        )
    subject = payload.get("subject") or {}
    everyone: list[dict] = []
    seen: set[int] = set()
    combined = list(payload.get("group_teachers") or []) + list(
        payload.get("institute_teachers") or []
    )
    for teacher in combined:
        tid = int(teacher.get("id") or 0)
        if tid and tid not in seen:
            seen.add(tid)
            everyone.append(teacher)
    per_page = 8
    pages = max(1, (len(everyone) + per_page - 1) // per_page)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * per_page
    rows: list[list] = []
    name = c.esc(c.clip_field(subject.get("canonical_name"), 90))
    lines = [f"👨‍🏫 <b>Преподаватели: {name}</b>", f"Всего: {len(everyone)}"]
    if not everyone:
        lines.append("\nПреподаватели по предмету пока не указаны.")
    for teacher in everyone[start : start + per_page]:
        full = c.clip_field(teacher.get("full_name"), 50)
        mark = "⭐ " if teacher.get("has_profile") else ""
        rows.append([c.btn(f"{mark}{full}", f"tc:v:{int(teacher['id'])}")])
        dep = teacher.get("department_code")
        lines.append(f"• {c.esc(full)}" + (f" · каф. {c.esc(dep)}" if dep else ""))
    nav = c.pager_row(f"tr:st:{int(gid)}:{int(sid)}:", page, pages)
    if nav:
        rows.append(nav)
    rows.append([c.btn("⬅️ К предмету", f"tr:sb:{int(gid)}:{int(sid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_institute_subjects(inst_id: int, page: int) -> tuple[str, object]:
    subjects = await _institute_subjects(inst_id)
    subjects.sort(
        key=lambda s: (-int(s.get("materials_count") or 0), str(s.get("canonical_name") or ""))
    )
    with_mats = [s for s in subjects if int(s.get("materials_count") or 0) > 0]
    shown = with_mats or subjects
    pages = max(1, (len(shown) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    for subject in shown[start : start + PAGE_SIZE]:
        name = c.clip_field(subject.get("canonical_name"), 32)
        mats = int(subject.get("materials_count") or 0)
        rows.append(
            [c.btn(f"📚 {name} ({mats} мат.)", f"tr:isb:{int(inst_id)}:{int(subject['id'])}")]
        )
    nav = c.pager_row(f"tr:is:{int(inst_id)}:", page, pages)
    if nav:
        rows.append(nav)
    rows.append([c.btn("⬅️ К группам института", f"tr:c:{int(inst_id)}:1:0")])
    rows.append([c.btn("⬅️ К институтам", "tr:i:1")])
    rows.append(c.menu_row())
    inst_label = c.format_institute_label(inst_id, await c.get_institutes_cached())
    text = (
        f"📚 <b>Предметы: {c.esc(inst_label)}</b>\n"
        f"С материалами: {len(with_mats)} из {len(subjects)}\n"
        f"<i>Страница {page}/{pages}</i>"
    )
    if not shown:
        text += "\n\nПредметы не найдены."
    return text, c.kb(rows)


async def render_institute_subject_card(inst_id: int, sid: int) -> tuple[str, object]:
    subjects = await _institute_subjects(inst_id)
    subject = next((s for s in subjects if int(s.get("id") or 0) == int(sid)), None)
    if subject is None:
        return (
            "📚 <b>Предмет</b>\n\nПредмет не найден в этом институте.",
            c.kb([[c.btn("⬅️ К предметам института", f"tr:is:{int(inst_id)}:1")], c.menu_row()]),
        )
    rows = [
        [
            c.btn("📄 Материалы предмета", f"lb:p:1:{int(inst_id)}:{int(sid)}:a"),
            c.btn("👨‍🏫 Преподаватели предмета", f"tc:subj:{int(sid)}:1"),
        ],
        [c.btn("⬅️ К предметам института", f"tr:is:{int(inst_id)}:1")],
        c.menu_row(),
    ]
    name = c.esc(c.clip_field(subject.get("canonical_name"), 100))
    mats = int(subject.get("materials_count") or 0)
    teach = int(subject.get("teachers_count") or 0)
    inst_label = c.format_institute_label(inst_id, await c.get_institutes_cached())
    text = (
        f"📚 <b>{name}</b>\n"
        f"🏛 {c.esc(inst_label)}\n"
        f"📄 Материалов: <b>{mats}</b> · 👨‍🏫 Преподавателей: <b>{teach}</b>\n\n"
        "Выберите, что открыть:"
    )
    return text, c.kb(rows)


# --- Вход в раздел ----------------------------------------------------------
async def open_tree(message: types.Message, state: FSMContext) -> None:
    text, keyboard = await render_institutes(1, c.user_id_from_message(message))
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
    await state.clear()
    if not inst_id:
        await c.send_html(message, "Выберите институт заново: /tree", c.kb([c.menu_row()]))
        return
    if len(query) < 2:
        await c.send_html(
            message,
            "Слишком короткий шифр — введите хотя бы 2 символа (например, М3О-211БВ).",
            c.kb([[c.btn("🔎 Повторить", f"tr:gq:{inst_id}")], c.menu_row()]),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb([[c.btn("🔎 Повторить", f"tr:gq:{inst_id}")], c.menu_row()]),
        )
        return
    groups = await _groups(inst_id, query=query, limit=20)
    rows: list[list] = []
    lines = [f"🔎 <b>Группы по запросу «{c.esc(query)}»</b>"]
    if not groups:
        lines.append("\nНичего не найдено. Проверьте шифр (пример: М3О-211БВ-25).")
    for group in groups[:12]:
        code = c.clip_field(group.get("code"), 30)
        rows.append([c.btn(f"👥 {code}", f"tr:s:{int(group['id'])}:1")])
        lines.append(f"• {c.esc(code)}")
    rows.append([c.btn("🔎 Искать снова", f"tr:gq:{inst_id}")])
    rows.append([c.btn("⬅️ К группам института", f"tr:c:{inst_id}:1:0")])
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


# --- Инлайн-навигация --------------------------------------------------------
@router.callback_query(F.data.startswith("tr:"))
async def tree_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Все кнопки дерева: `tr:i:1`, `tr:c:1:1:0`, `tr:s:5:1`, `tr:sb:5:12` и т.д."""
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    try:
        if action == "i":
            page = int(parts[2]) if len(parts) > 2 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institutes(page, user_id)
        elif action == "c":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            course = int(parts[4]) if len(parts) > 4 else 0
            await c.answer_callback(callback)
            text, keyboard = await render_groups(inst_id, page, course, user_id)
        elif action == "my":
            group = await _profile_group(user_id)
            if not group or not group.get("id"):
                await c.answer_callback(
                    callback,
                    "Группа не выбрана: откройте 🎓 Кабинет → «Выбрать / сменить группу».",
                    alert=True,
                )
                return
            await c.answer_callback(callback)
            text, keyboard = await render_group_subjects(int(group["id"]), 1)
        elif action == "gq":
            inst_id = int(parts[2])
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
        elif action == "s":
            gid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_group_subjects(gid, page)
        elif action == "sb":
            gid, sid = int(parts[2]), int(parts[3])
            await c.answer_callback(callback)
            text, keyboard = await render_subject_card(gid, sid)
        elif action == "sm":
            gid, sid = int(parts[2]), int(parts[3])
            page = int(parts[4]) if len(parts) > 4 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_materials(gid, sid, page)
        elif action == "st":
            gid, sid = int(parts[2]), int(parts[3])
            page = int(parts[4]) if len(parts) > 4 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_teachers(gid, sid, page)
        elif action == "is":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institute_subjects(inst_id, page)
        elif action == "isb":
            inst_id, sid = int(parts[2]), int(parts[3])
            await c.answer_callback(callback)
            text, keyboard = await render_institute_subject_card(inst_id, sid)
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


__all__ = [
    "PAGE_SIZE",
    "TreeStates",
    "cmd_tree",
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

