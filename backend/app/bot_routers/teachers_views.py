"""Рендер экранов и загрузка данных раздела «👨‍🏫 Преподаватели»."""
from __future__ import annotations

import logging

from . import common as c

PAGE_SIZE = 8
REVIEWS_PAGE_SIZE = 3


# --- Загрузка данных --------------------------------------------------------
async def fetch_teachers(params: dict, user_id: int | None = None) -> dict | None:
    try:
        response = await c.api_get("/teachers", user_id=user_id, params=params)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Преподаватели недоступны: %s", exc)
    return None


async def fetch_teacher(
    tid: int,
    user_id: int | None = None,
    *,
    reviews_limit: int = 20,
    reviews_offset: int = 0,
) -> dict | None:
    try:
        response = await c.api_get(
            f"/teachers/{int(tid)}",
            user_id=user_id,
            params={
                "reviews_limit": max(1, min(100, int(reviews_limit))),
                "reviews_offset": max(0, int(reviews_offset)),
            },
        )
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Карточка преподавателя #%s недоступна: %s", tid, exc)
    return None


async def fetch_profile(user_id: int | None) -> dict | None:
    if not user_id:
        return None
    try:
        response = await c.api_get("/me/profile", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Преподаватели: профиль недоступен: %s", exc)
    return None


def is_favorite_teacher(profile: dict | None, tid: int) -> bool:
    for ref in (profile or {}).get("favorites") or []:
        if ref.get("entity_type") == "teacher" and int(ref.get("entity_id") or 0) == int(tid):
            return True
    return False


async def fetch_institutes() -> list[dict]:
    try:
        response = await c.api_get("/structure/institutes")
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Преподаватели: институты недоступны: %s", exc)
    return []


def _brief_line(teacher: dict) -> str:
    meta: list[str] = []
    if teacher.get("department_code"):
        meta.append(f"каф. {c.esc(teacher.get('department_code'))}")
    if teacher.get("institute_number"):
        num = int(teacher.get("institute_number"))
        meta.append("ПИШ (№14)" if num == 14 else f"институт №{num}")
    if int(teacher.get("reviews_count") or 0):
        meta.append(f"отзывов {int(teacher.get('reviews_count') or 0)}")
    line = f"• {c.esc(c.clip_field(teacher.get('full_name'), 60))}"
    if meta:
        line += " — " + ", ".join(meta)
    return line


def _list_screen(
    payload: dict | None,
    title: str,
    page: int,
    make_cb,
    back: list | None = None,
) -> tuple[str, object]:
    if not payload:
        return (
            f"{title}\n\nСписок преподавателей временно недоступен — попробуйте позже.",
            c.kb([[c.btn("🔄 Обновить", make_cb(max(1, page)))], c.menu_row()]),
        )
    items = list(payload.get("items") or [])
    total = int(payload.get("total") or 0)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    rows: list[list] = []
    lines = [title, f"Найдено: <b>{total}</b> · стр. {page}/{pages}"]
    if not items:
        lines.append("\nНикого не нашли — попробуйте другую фамилию.")
    for teacher in items:
        name = c.clip_field(teacher.get("full_name"), 48)
        mark = "⭐ " if teacher.get("has_profile") else ""
        rows.append([c.btn(f"{mark}{name}", f"tc:v:{int(teacher['id'])}")])
        lines.append(_brief_line(teacher))
    if pages > 1:
        rows.append(c.pager_custom(make_cb, page, pages))
    for row in back or []:
        rows.append(row)
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Экраны -----------------------------------------------------------------
async def render_teachers_hub(user_id: int | None) -> tuple[str, object]:
    """Компактный хаб преподавателей без принудительного захвата FSM."""
    payload = await fetch_teachers(
        {"has_profile": "true", "sort": "reviews", "page": 1, "page_size": 5},
        user_id,
    )
    items = list((payload or {}).get("items") or [])
    if not items:
        payload = await fetch_teachers(
            {"sort": "reviews", "page": 1, "page_size": 5},
            user_id,
        )
        items = list((payload or {}).get("items") or [])

    rows: list[list] = [
        [
            c.btn("🔎 Найти преподавателя", "tc:s"),
            c.btn("🏛 По институту", "tc:inst:1"),
        ]
    ]
    lines = [
        "👨‍🏫 <b>Преподаватели МАИ и ИИ-досье</b>",
        "Ищите по фамилии или откройте преподавателя по институту.",
    ]
    if items:
        lines.append("")
        lines.append("<b>Популярные досье:</b>")
        for teacher in items[:5]:
            name = c.clip_field(teacher.get("full_name"), 44)
            mark = "⭐ " if teacher.get("has_profile") else ""
            rows.append([c.btn(f"{mark}{name}", f"tc:v:{int(teacher['id'])}")])
            lines.append(_brief_line(teacher))
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_search(
    query: str, page: int, user_id: int | None
) -> tuple[str, object]:
    payload = await fetch_teachers(
        {"q": query[:80], "page": int(page), "page_size": PAGE_SIZE}, user_id
    )
    return _list_screen(
        payload,
        f"🔎 <b>Поиск преподавателей: «{c.esc(query[:60])}»</b>",
        page,
        lambda p: f"tc:q:{int(p)}",
        back=[[c.btn("🔎 Новый поиск", "tc:s"), c.btn("👨‍🏫 Хаб", "tc:hub")]],
    )


async def render_institute_list(page: int) -> tuple[str, object]:
    institutes = await fetch_institutes()
    per_page = 8
    pages = max(1, (len(institutes) + per_page - 1) // per_page)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * per_page
    rows: list[list] = []
    for inst in institutes[start : start + per_page]:
        label = c.clip_field(c.format_institute_short(inst), 34)
        rows.append([c.btn(f"🏛 {label}", f"tc:il:{int(inst['id'])}:1")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"tc:inst:{int(p)}", page, pages))
    rows.append([c.btn("🔎 Поиск по фамилии", "tc:s"), c.btn("👨‍🏫 Хаб", "tc:hub")])
    rows.append(c.menu_row())
    return (
        f"🏛 <b>Преподаватели по институтам</b>\n<i>Страница {page}/{pages}</i>",
        c.kb(rows),
    )


async def render_institute_teachers(
    inst_id: int, page: int, user_id: int | None
) -> tuple[str, object]:
    payload = await fetch_teachers(
        {"institute_id": int(inst_id), "page": int(page), "page_size": PAGE_SIZE},
        user_id,
    )
    inst_lbl = c.format_institute_label(inst_id, await c.get_institutes_cached())
    return _list_screen(
        payload,
        f"🏛 <b>Преподаватели: {c.esc(inst_lbl)}</b>",
        page,
        lambda p: f"tc:il:{int(inst_id)}:{int(p)}",
        back=[[c.btn("⬅️ К институтам", "tc:inst:1")]],
    )


async def render_subject_teachers(
    subject_id: int, page: int, user_id: int | None
) -> tuple[str, object]:
    payload = await fetch_teachers(
        {"subject_id": int(subject_id), "page": int(page), "page_size": PAGE_SIZE},
        user_id,
    )
    return _list_screen(
        payload,
        f"📚 <b>Преподаватели предмета #{int(subject_id)}</b>",
        page,
        lambda p: f"tc:subj:{int(subject_id)}:{int(p)}",
        back=[c.back_row()],
    )


async def render_teacher_card(tid: int, user_id: int | None) -> tuple[str, object]:
    teacher = await fetch_teacher(tid, user_id)
    if not teacher:
        return (
            f"👨‍🏫 <b>Преподаватель #{int(tid)}</b>\n\nКарточка не найдена.",
            c.kb([[c.btn("🔄 Обновить", f"tc:v:{int(tid)}")], c.menu_row()]),
        )
    reviews = list(teacher.get("reviews") or [])
    materials = list(teacher.get("materials") or [])
    reviews_total = int(teacher.get("reviews_count") or 0)
    api_avg = teacher.get("avg_rating")
    rated = [float(r["rating"]) for r in reviews if r.get("rating") is not None]

    lines = [f"👨‍🏫 <b>{c.esc(c.clip_field(teacher.get('full_name'), 150))}</b>"]
    aliases = [str(a).strip() for a in (teacher.get("aliases") or []) if str(a).strip()]
    if aliases:
        shown_aliases = ", ".join(c.esc(c.clip_field(a, 30)) for a in aliases[:5])
        lines.append(f"🏷 Прозвища: {shown_aliases}")

    dep = teacher.get("department_code")
    inst_number = teacher.get("institute_number")
    dep_line = f"🏛 Кафедра: {c.esc(dep)}" if dep else "🏛 Кафедра: —"
    if inst_number:
        dep_line += f" · {'ПИШ (№14)' if int(inst_number) == 14 else f'институт №{c.esc(inst_number)}'}"
    lines.append(dep_line)

    if teacher.get("academic_degree"):
        lines.append(f"🎓 {c.esc(c.clip_field(teacher.get('academic_degree'), 120))}")
    subjects = list(teacher.get("subjects_json") or [])
    if subjects:
        shown = ", ".join(c.esc(c.clip_field(x, 40)) for x in subjects[:6])
        lines.append(f"📚 Предметы: {shown}")

    if api_avg is not None:
        lines.append(
            f"⭐ Средняя оценка: <b>{float(api_avg):.2f}</b>/5 (отзывов: {reviews_total})"
        )
    elif rated:
        average = sum(rated) / len(rated)
        lines.append(
            f"⭐ Средняя оценка: <b>{average:.1f}</b>/5 "
            f"(оценок: {len(rated)}, отзывов: {reviews_total})"
        )
    elif reviews_total:
        lines.append(f"💬 Отзывов: {reviews_total}")
    else:
        lines.append("💬 Отзывов пока нет — станьте первым!")

    strictness = teacher.get("strictness_score")
    if strictness is not None:
        lines.append(f"⚖️ Строгость: <b>{float(strictness):.1f}</b>/5")

    style = c.sanitize_display_text(teacher.get("teaching_style"))
    if style:
        lines.append(f"🧭 Стиль: {c.esc(c.clip_field(style, 260))}")

    reqs = c.sanitize_display_text(teacher.get("requirements_summary"))
    if reqs:
        lines.append(f"📋 Требования: {c.esc(c.clip_field(reqs, 420))}")

    tips = c.sanitize_display_text(teacher.get("exam_tips"))
    if tips:
        lines.append(f"💡 На экзамене: {c.esc(c.clip_field(tips, 420))}")

    profile = await fetch_profile(user_id)
    fav_label = (
        "💔 Убрать из избранного"
        if is_favorite_teacher(profile, tid)
        else "⭐ В избранное"
    )

    rows: list[list] = [
        [c.btn("💬 Отзывы", f"tc:rv:{int(tid)}:1"), c.btn(fav_label, f"tc:fv:{int(tid)}")]
    ]
    if materials:
        rows.append([c.btn(f"📄 Материалы ({len(materials)})", f"tc:mt:{int(tid)}:1")])
    rows.append([c.btn("🤖 Спросить по преподавателю", f"ai:t:{int(tid)}")])
    rows.append([c.btn("✍️ Оставить отзыв", f"tc:wr:{int(tid)}")])
    share_row = [c.url_btn("🌐 Открыть / поделиться", f"{c.PUBLIC_WEB_URL}/teachers/{int(tid)}")]
    tma = c.webapp_btn("📱 Приложение", f"/teachers/{int(tid)}")
    if tma is not None:
        share_row.append(tma)
    rows.append(share_row)
    rows.append([c.btn("🔎 Найти другого", "tc:s"), c.btn("⬅️ Назад", "nav:back")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_reviews(tid: int, page: int, user_id: int | None) -> tuple[str, object]:
    page = max(1, int(page))
    offset = (page - 1) * REVIEWS_PAGE_SIZE
    teacher = await fetch_teacher(
        tid, user_id, reviews_limit=REVIEWS_PAGE_SIZE, reviews_offset=offset
    )
    if not teacher:
        return (
            "💬 <b>Отзывы</b>\n\nКарточка преподавателя не найдена.",
            c.kb([[c.btn("⬅️ Назад", f"tc:v:{int(tid)}")], c.menu_row()]),
        )
    reviews = list(teacher.get("reviews") or [])
    total = int(teacher.get("reviews_count") or len(reviews))
    pages = max(1, (total + REVIEWS_PAGE_SIZE - 1) // REVIEWS_PAGE_SIZE)
    if page > pages:
        page = pages
        offset = (page - 1) * REVIEWS_PAGE_SIZE
        teacher = await fetch_teacher(
            tid, user_id, reviews_limit=REVIEWS_PAGE_SIZE, reviews_offset=offset
        ) or teacher
        reviews = list(teacher.get("reviews") or [])
    rows: list[list] = []
    shown_from = offset + 1 if reviews else 0
    shown_to = offset + len(reviews)
    lines = [
        f"💬 <b>Отзывы: {c.esc(c.clip_field(teacher.get('full_name'), 90))}</b>",
        f"Показано {shown_from}–{shown_to} из {total} · стр. {page}/{pages}",
    ]
    if not reviews:
        lines.append("\nОтзывов пока нет.")
    for review in reviews[:REVIEWS_PAGE_SIZE]:
        rating = review.get("rating")
        when = c.fmt_date(review.get("review_date") or review.get("created_at"))
        header_parts: list[str] = []
        if rating is not None:
            header_parts.append(f"<b>⭐ {float(rating):.0f}/5</b>")
        if when:
            header_parts.append(f"<i>{c.esc(when)}</i>")
        text_value = c.clip_field(review.get("raw_text"), 700)
        lines.append("")
        if header_parts:
            lines.append(" · ".join(header_parts))
        lines.append(c.esc(text_value))
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"tc:rv:{int(tid)}:{int(p)}", page, pages))
    rows.append([c.btn("✍️ Оставить отзыв", f"tc:wr:{int(tid)}")])
    rows.append([c.btn("⬅️ К преподавателю", f"tc:v:{int(tid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_teacher_materials(
    tid: int, page: int, user_id: int | None
) -> tuple[str, object]:
    teacher = await fetch_teacher(tid, user_id)
    if not teacher:
        return (
            "📄 <b>Материалы преподавателя</b>\n\nКарточка не найдена.",
            c.kb([[c.btn("⬅️ Назад", f"tc:v:{int(tid)}")], c.menu_row()]),
        )
    materials = list(teacher.get("materials") or [])
    per_page = 5
    pages = max(1, (len(materials) + per_page - 1) // per_page)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * per_page
    rows: list[list] = []
    lines = [
        f"📄 <b>Материалы: {c.esc(c.clip_field(teacher.get('full_name'), 90))}</b>",
        f"Всего: {len(materials)} · стр. {page}/{pages}",
    ]
    if not materials:
        lines.append("\nМатериалы к преподавателю пока не привязаны.")
    for index, item in enumerate(materials[start : start + per_page], start=start + 1):
        title = c.clip_field(item.get("title"), 90)
        disc = item.get("discipline")
        lines.append(f"{index}. {c.esc(title)}" + (f" · {c.esc(disc)}" if disc else ""))
        rows.append([c.btn(f"{index}. 📄 {c.clip_field(title, 28)}", f"mt:{int(item['id'])}")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"tc:mt:{int(tid)}:{int(p)}", page, pages))
    rows.append([c.btn("⬅️ К преподавателю", f"tc:v:{int(tid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


__all__ = [
    "PAGE_SIZE",
    "REVIEWS_PAGE_SIZE",
    "fetch_institutes",
    "fetch_profile",
    "fetch_teacher",
    "fetch_teachers",
    "is_favorite_teacher",
    "render_institute_list",
    "render_institute_teachers",
    "render_reviews",
    "render_search",
    "render_subject_teachers",
    "render_teacher_card",
    "render_teacher_materials",
    "render_teachers_hub",
]
