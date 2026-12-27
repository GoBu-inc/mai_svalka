"""Рендер экранов и загрузка данных раздела «🌳 Дерево МАИ»."""
from __future__ import annotations

import logging

from . import common as c

PAGE_SIZE = 8
INST_PAGE_SIZE = 16


# --- Загрузка данных --------------------------------------------------------
async def fetch_institutes(user_id: int | None = None) -> list[dict]:
    try:
        response = await c.api_get("/structure/institutes", user_id=user_id)
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001 — сеть бота не должна ронять процесс
        logging.warning("Дерево: институты недоступны: %s", exc)
    return []


async def fetch_profile(user_id: int | None) -> dict | None:
    if not user_id:
        return None
    try:
        response = await c.api_get("/me/profile", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Дерево: профиль недоступен: %s", exc)
    return None


def is_favorite(profile: dict | None, entity_type: str, entity_id: int) -> bool:
    for ref in (profile or {}).get("favorites") or []:
        if ref.get("entity_type") == entity_type and int(ref.get("entity_id") or 0) == int(entity_id):
            return True
    return False


async def fetch_groups_page(
    inst_id: int | None,
    *,
    course: int | None = None,
    query: str = "",
    limit: int = PAGE_SIZE,
    offset: int = 0,
) -> tuple[list[dict], int, bool]:
    params: dict = {"limit": max(1, min(500, int(limit))), "offset": max(0, int(offset))}
    if inst_id:
        params["institute_id"] = int(inst_id)
    if course:
        params["course"] = int(course)
    if query:
        params["q"] = query
    try:
        response = await c.api_get("/structure/groups", params=params)
        if response.status_code == 200:
            payload = response.json() or {}
            items = list(payload.get("items") or [])
            total = int(payload.get("total") or len(items))
            has_more = bool(payload.get("has_more"))
            return items, total, has_more
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: группы недоступны: %s", exc)
    return [], 0, False


async def fetch_groups_all(
    inst_id: int | None,
    *,
    course: int | None = None,
    query: str = "",
    limit: int = 300,
) -> list[dict]:
    """Загружает группы с поддержкой пагинации `offset` / `has_more` (`CORE-217`)."""
    collected: list[dict] = []
    offset = 0
    chunk_size = min(300, max(1, int(limit)))
    for _ in range(20):
        items, _total, has_more = await fetch_groups_page(
            inst_id, course=course, query=query, limit=chunk_size, offset=offset
        )
        if not items:
            break
        collected.extend(items)
        if not has_more or (limit > 0 and len(collected) >= limit and limit != 300):
            break
        offset += len(items)
    return collected


async def fetch_group_subjects(gid: int) -> dict | None:
    try:
        response = await c.api_get(f"/structure/groups/{int(gid)}/subjects")
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: предметы группы недоступны: %s", exc)
    return None


async def fetch_group_subject_detail(gid: int, sid: int) -> dict | None:
    try:
        response = await c.api_get(f"/structure/groups/{int(gid)}/subjects/{int(sid)}")
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Дерево: карточка предмета недоступна: %s", exc)
    return None


async def fetch_institute_subjects(inst_id: int) -> list[dict]:
    try:
        response = await c.api_get(f"/tree/institutes/{int(inst_id)}/subjects")
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Дерево: предметы института недоступны: %s", exc)
    return []


# --- Экраны -----------------------------------------------------------------
async def render_institutes(page: int = 1, user_id: int | None = None) -> tuple[str, object]:
    items = await fetch_institutes(user_id)
    if not items:
        return (
            "🌳 <b>Дерево МАИ</b>\n\nСправочник институтов временно недоступен — попробуйте позже.",
            c.kb([[c.btn("🔄 Обновить", "tr:i:1")], c.menu_row()]),
        )
    non_empty = [inst for inst in items if int(inst.get("materials_count") or 0) > 0]
    empty_items = [inst for inst in items if int(inst.get("materials_count") or 0) <= 0]
    shown = non_empty or items
    pages = max(1, (len(shown) + INST_PAGE_SIZE - 1) // INST_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * INST_PAGE_SIZE

    rows: list[list] = []
    pair: list = []
    for inst in shown[start : start + INST_PAGE_SIZE]:
        short = c.format_institute_short(inst)
        mats = int(inst.get("materials_count") or 0)
        label = f"{c.clip_field(short, 22)} ({mats})"
        pair.append(c.btn(label, f"tr:c:{int(inst['id'])}:1:0"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    if pages > 1:
        rows.append(c.pager_row("tr:i:", page, pages))

    rows.append([c.btn("🔎 Найти группу по шифру", "tr:gq:0")])
    profile = await fetch_profile(user_id)
    group = (profile or {}).get("group") or {}
    if group and group.get("id"):
        code = c.clip_field(group.get("code"), 28)
        rows.append([c.btn(f"⚡ Моя группа: {code}", "tr:my")])
    rows.append(c.menu_row())

    lines = [
        "🌳 <b>Дерево МАИ</b>",
        "Выберите институт — дальше группы, предметы, материалы и преподаватели.",
    ]
    if non_empty and empty_items:
        hidden = ", ".join(c.esc(c.format_institute_short(i)) for i in empty_items[:5])
        suffix = f" (+{len(empty_items) - 5})" if len(empty_items) > 5 else ""
        lines.append(f"<i>Без материалов скрыто ({len(empty_items)}): {hidden}{suffix}</i>")
    if pages > 1:
        lines.append(f"<i>Страница {page}/{pages}</i>")
    return "\n".join(lines), c.kb(rows)


async def render_groups(
    inst_id: int, page: int, course: int, user_id: int | None
) -> tuple[str, object]:
    institutes = await fetch_institutes(user_id)
    inst = next((i for i in institutes if int(i.get("id") or 0) == int(inst_id)), None)
    if inst is None:
        return await render_institutes(1, user_id)

    page = max(1, int(page))
    offset = (page - 1) * PAGE_SIZE
    groups, total, _has_more = await fetch_groups_page(
        inst_id, course=course or None, limit=PAGE_SIZE, offset=offset
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > pages:
        page = pages
        offset = (page - 1) * PAGE_SIZE
        groups, total, _has_more = await fetch_groups_page(
            inst_id, course=course or None, limit=PAGE_SIZE, offset=offset
        )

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
    for group in groups:
        code = c.clip_field(group.get("code"), 28)
        rows.append([c.btn(f"👥 {code}", f"tr:s:{int(group['id'])}:1")])
    rows.append([c.btn("🔎 Поиск по шифру", f"tr:gq:{int(inst_id)}")])
    rows.append([c.btn("📚 Предметы института", f"tr:is:{int(inst_id)}:1")])
    if pages > 1:
        rows.append(c.pager_row(f"tr:c:{int(inst_id)}:", page, pages, f":{int(course or 0)}"))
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
        f"👥 Групп: {int(inst.get('groups_count') or total)} · "
        f"📚 Предметов: {int(inst.get('subjects_count') or 0)} · "
        f"{mat_line}",
    ]
    if course:
        lines.append(f"Курс: {int(course)}")
    lines.append(f"<i>Страница {page}/{pages}</i>")
    if not groups:
        lines.append("\nГрупп не найдено — попробуйте поиск по шифру.")
    return "\n".join(lines), c.kb(rows)


async def render_group_subjects(
    gid: int, page: int, user_id: int | None = None
) -> tuple[str, object]:
    payload = await fetch_group_subjects(gid)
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
        name = c.clip_field(subject.get("canonical_name"), 32)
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
    if pages > 1:
        rows.append(c.pager_row(f"tr:s:{int(gid)}:", page, pages))
    profile = await fetch_profile(user_id)
    fav_label = (
        "💔 Убрать группу из избранного"
        if is_favorite(profile, "group", gid)
        else "⭐ Группу в избранное"
    )
    rows.append([c.btn(fav_label, f"tr:fg:{int(gid)}:{int(page)}")])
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


async def render_subject_card(
    gid: int, sid: int, user_id: int | None = None
) -> tuple[str, object]:
    payload = await fetch_group_subject_detail(gid, sid)
    if not payload:
        return (
            "📚 <b>Предмет</b>\n\nНе удалось загрузить карточку предмета.",
            c.kb([[c.btn("⬅️ К предметам группы", f"tr:s:{int(gid)}:1")], c.menu_row()]),
        )
    subject = payload.get("subject") or {}
    group = payload.get("group") or {}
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
    action_row = []
    if materials:
        action_row.append(
            c.btn(f"📄 Материалы ({len(materials)})", f"tr:sm:{int(gid)}:{int(sid)}:1")
        )
    else:
        action_row.append(c.btn("📤 Загрузить материал", "tr:up"))
    action_row.append(
        c.btn(f"👨‍🏫 Преподаватели ({len(teachers)})", f"tr:st:{int(gid)}:{int(sid)}:1")
    )

    profile = await fetch_profile(user_id)
    fav_label = (
        "💔 Убрать предмет из избранного"
        if is_favorite(profile, "subject", sid)
        else "⭐ Предмет в избранное"
    )
    rows = [
        action_row,
        [c.btn(fav_label, f"tr:fs:{int(sid)}:{int(gid)}")],
        [c.btn("⬅️ К предметам группы", f"tr:s:{int(gid)}:1")],
        c.menu_row(),
    ]
    name = c.esc(c.clip_field(subject.get("canonical_name"), 100))
    text_lines = [
        f"📚 <b>{name}</b>",
        f"👥 Группа: {c.esc(group.get('code'))}",
        f"📄 Материалов: <b>{len(materials)}</b>"
        + (f" (+{other_count} других институтов)" if other_count else ""),
        f"👨‍🏫 Преподавателей: <b>{len(teachers)}</b>",
        "",
        "Выберите, что открыть:" if materials else "Материалов пока нет — можно загрузить свой файл!",
    ]
    return "\n".join(text_lines), c.kb(rows)


async def render_subject_materials(gid: int, sid: int, page: int) -> tuple[str, object]:
    payload = await fetch_group_subject_detail(gid, sid)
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
        rows.append([c.btn("📤 Загрузить материал", "tr:up")])
    for index, item in enumerate(materials[start : start + per_page], start=start + 1):
        title = c.clip_field(item.get("title"), 90)
        suffix = f" · {c.esc(item.get('type'))}" if item.get("type") else ""
        lines.append(f"{index}. {c.esc(title)}{suffix}")
        rows.append([c.btn(f"{index}. 📄 {c.clip_field(title, 28)}", f"mt:{int(item['id'])}")])
    if other_count:
        lines.append(f"\n<i>Ещё {other_count} материалов других институтов — ищите в Библиотеке.</i>")
    if pages > 1:
        rows.append(c.pager_row(f"tr:sm:{int(gid)}:{int(sid)}:", page, pages))
    rows.append([c.btn("⬅️ К предмету", f"tr:sb:{int(gid)}:{int(sid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_subject_teachers(gid: int, sid: int, page: int) -> tuple[str, object]:
    payload = await fetch_group_subject_detail(gid, sid)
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
    pages = max(1, (len(everyone) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * PAGE_SIZE
    rows: list[list] = []
    name = c.esc(c.clip_field(subject.get("canonical_name"), 90))
    lines = [f"👨‍🏫 <b>Преподаватели: {name}</b>", f"Всего: {len(everyone)}"]
    if not everyone:
        lines.append("\nПреподаватели по предмету пока не указаны.")
    for teacher in everyone[start : start + PAGE_SIZE]:
        full = c.clip_field(teacher.get("full_name"), 50)
        mark = "⭐ " if teacher.get("has_profile") else ""
        rows.append([c.btn(f"{mark}{full}", f"tc:v:{int(teacher['id'])}")])
        dep = teacher.get("department_code")
        lines.append(f"• {c.esc(full)}" + (f" · каф. {c.esc(dep)}" if dep else ""))
    if pages > 1:
        rows.append(c.pager_row(f"tr:st:{int(gid)}:{int(sid)}:", page, pages))
    rows.append([c.btn("⬅️ К предмету", f"tr:sb:{int(gid)}:{int(sid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_institute_subjects(inst_id: int, page: int) -> tuple[str, object]:
    subjects = await fetch_institute_subjects(inst_id)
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
    if pages > 1:
        rows.append(c.pager_row(f"tr:is:{int(inst_id)}:", page, pages))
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


async def render_institute_subject_card(
    inst_id: int, sid: int, user_id: int | None = None
) -> tuple[str, object]:
    subjects = await fetch_institute_subjects(inst_id)
    subject = next((s for s in subjects if int(s.get("id") or 0) == int(sid)), None)
    if subject is None:
        return (
            "📚 <b>Предмет</b>\n\nПредмет не найден в этом институте.",
            c.kb([[c.btn("⬅️ К предметам института", f"tr:is:{int(inst_id)}:1")], c.menu_row()]),
        )
    mats = int(subject.get("materials_count") or 0)
    teach = int(subject.get("teachers_count") or 0)
    action_row = []
    if mats > 0:
        action_row.append(
            c.btn(f"📄 Материалы ({mats})", f"lb:p:1:{int(inst_id)}:0:{int(sid)}:a:c")
        )
    else:
        action_row.append(c.btn("📤 Загрузить материал", "tr:up"))
    action_row.append(c.btn(f"👨‍🏫 Преподаватели ({teach})", f"tc:subj:{int(sid)}:1"))

    profile = await fetch_profile(user_id)
    fav_label = (
        "💔 Убрать предмет из избранного"
        if is_favorite(profile, "subject", sid)
        else "⭐ Предмет в избранное"
    )
    rows = [
        action_row,
        [c.btn(fav_label, f"tr:fis:{int(sid)}:{int(inst_id)}")],
        [c.btn("⬅️ К предметам института", f"tr:is:{int(inst_id)}:1")],
        c.menu_row(),
    ]
    name = c.esc(c.clip_field(subject.get("canonical_name"), 100))
    inst_label = c.format_institute_label(inst_id, await c.get_institutes_cached())
    text = (
        f"📚 <b>{name}</b>\n"
        f"🏛 {c.esc(inst_label)}\n"
        f"📄 Материалов: <b>{mats}</b> · 👨‍🏫 Преподавателей: <b>{teach}</b>\n\n"
        + ("Выберите, что открыть:" if mats > 0 else "Материалов пока нет — загрузите свой файл!")
    )
    return text, c.kb(rows)


__all__ = [
    "INST_PAGE_SIZE",
    "PAGE_SIZE",
    "fetch_group_subject_detail",
    "fetch_group_subjects",
    "fetch_groups_all",
    "fetch_groups_page",
    "fetch_institute_subjects",
    "fetch_institutes",
    "fetch_profile",
    "is_favorite",
    "render_group_subjects",
    "render_groups",
    "render_institute_subject_card",
    "render_institute_subjects",
    "render_institutes",
    "render_subject_card",
    "render_subject_materials",
    "render_subject_teachers",
]
