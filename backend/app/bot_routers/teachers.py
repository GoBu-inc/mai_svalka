"""👨‍🏫 Преподаватели: поиск по фамилии, карточка, отзывы, добавление отзыва.

Данные — `/teachers`, `/teachers/{id}`, `POST /teachers/{id}/reviews` (цензура и
анти-ПДн выполняются на backend; мат/запрещённое → 422 в чат без падения).
"""
from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from . import common as c

router = Router(name="teachers")
PAGE_SIZE = 8
REVIEWS_PAGE_SIZE = 3


class TeacherStates(StatesGroup):
    """Ожидание фамилии для поиска и текста нового отзыва."""

    waiting_query = State()
    waiting_review = State()


# --- Загрузка данных --------------------------------------------------------
async def _teachers(params: dict, user_id: int | None = None) -> dict | None:
    try:
        response = await c.api_get("/teachers", user_id=user_id, params=params)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.warning("Преподаватели недоступны: %s", exc)
    return None


async def _teacher(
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


async def _institutes() -> list[dict]:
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
        meta.append(f"институт №{c.esc(teacher.get('institute_number'))}")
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
async def render_search(
    query: str, page: int, user_id: int | None
) -> tuple[str, object]:
    payload = await _teachers(
        {"q": query[:80], "page": int(page), "page_size": PAGE_SIZE}, user_id
    )
    return _list_screen(
        payload,
        f"🔎 <b>Поиск преподавателей: «{c.esc(query[:60])}»</b>",
        page,
        lambda p: f"tc:q:{int(p)}",
        back=[[c.btn("🔎 Новый поиск", "tc:s")]],
    )


async def render_institute_list(page: int) -> tuple[str, object]:
    institutes = await _institutes()
    per_page = 8
    pages = max(1, (len(institutes) + per_page - 1) // per_page)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * per_page
    rows: list[list] = []
    for inst in institutes[start : start + per_page]:
        inst_lbl = c.format_institute_label(inst.get("id"), [inst])
        label = f"🏛 {inst_lbl} · {c.clip_field(inst.get('short_name') or inst.get('name'), 26)}"
        rows.append([c.btn(label, f"tc:il:{int(inst['id'])}:1")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"tc:inst:{int(p)}", page, pages))
    rows.append([c.btn("🔎 Поиск по фамилии", "tc:s")])
    rows.append(c.menu_row())
    return (
        f"🏛 <b>Преподаватели по институтам</b>\n<i>Страница {page}/{pages}</i>",
        c.kb(rows),
    )


async def render_institute_teachers(
    inst_id: int, page: int, user_id: int | None
) -> tuple[str, object]:
    payload = await _teachers(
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
    payload = await _teachers(
        {"subject_id": int(subject_id), "page": int(page), "page_size": PAGE_SIZE},
        user_id,
    )
    return _list_screen(
        payload,
        f"📚 <b>Преподаватели предмета #{int(subject_id)}</b>",
        page,
        lambda p: f"tc:subj:{int(subject_id)}:{int(p)}",
        back=None,
    )


async def render_teacher_card(tid: int, user_id: int | None) -> tuple[str, object]:
    teacher = await _teacher(tid, user_id)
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
            f"⭐ Средняя оценка по отзывам: <b>{float(api_avg):.2f}</b>/5 "
            f"(всего отзывов: {reviews_total})"
        )
    elif rated:
        average = sum(rated) / len(rated)
        lines.append(
            f"⭐ Средняя оценка по отзывам: <b>{average:.1f}</b>/5 "
            f"(оценок: {len(rated)}, всего отзывов: {reviews_total})"
        )
    elif reviews_total:
        lines.append(f"💬 Отзывов: {reviews_total}")
    else:
        lines.append("💬 Отзывов пока нет — станьте первым!")
    if teacher.get("teaching_style"):
        lines.append(f"🧭 Стиль: {c.esc(c.clip_field(teacher.get('teaching_style'), 200))}")
    rows: list[list] = [[c.btn("💬 Отзывы", f"tc:rv:{int(tid)}:1")]]
    if materials:
        rows.append([c.btn("📄 Материалы", f"tc:mt:{int(tid)}:1")])
    rows.append([c.btn("🤖 Спросить по преподавателю", f"ai:t:{int(tid)}")])
    rows.append([c.btn("✍️ Оставить отзыв", f"tc:wr:{int(tid)}")])
    share_row = [c.url_btn("🌐 Открыть / поделиться", f"{c.PUBLIC_WEB_URL}/teachers/{int(tid)}")]
    tma = c.webapp_btn("📱 Приложение", f"/teachers/{int(tid)}")
    if tma is not None:
        share_row.append(tma)
    rows.append(share_row)
    rows.append([c.btn("⬅️ Назад к поиску", "tc:s")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_reviews(tid: int, page: int, user_id: int | None) -> tuple[str, object]:
    # W4-04 (P1-33): серверная пагинация по ВСЕМ approved-отзывам (не только первым 10).
    page = max(1, int(page))
    offset = (page - 1) * REVIEWS_PAGE_SIZE
    teacher = await _teacher(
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
        teacher = await _teacher(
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
        stars = f"⭐ {float(rating):.0f}/5" if rating is not None else "⭐ без оценки"
        when = c.fmt_date(review.get("review_date") or review.get("created_at"))
        text_value = c.clip_field(review.get("raw_text"), 700)
        lines.append("")
        lines.append(f"<b>{stars}</b>" + (f" · {c.esc(when)}" if when else ""))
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
    teacher = await _teacher(tid, user_id)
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
        rows.append([c.btn(f"{index}. 📄 {title[:28]}", f"mt:{int(item['id'])}")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"tc:mt:{int(tid)}:{int(p)}", page, pages))
    rows.append([c.btn("⬅️ К преподавателю", f"tc:v:{int(tid)}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Вход в раздел и FSM ----------------------------------------------------
def _search_prompt() -> tuple[str, object]:
    return (
        "👨‍🏫 <b>Преподаватели и отзывы</b>\n"
        "Напишите фамилию (или часть ФИО) — покажу карточку, отзывы и материалы.\n"
        "Например: «Иванов».",
        c.kb([[c.btn("🏛 По институту", "tc:inst:1")], c.cancel_row(), c.menu_row()]),
    )


async def open_teachers(message: types.Message, state: FSMContext) -> None:
    await state.set_state(TeacherStates.waiting_query)
    await state.update_data(tc_q="")
    text, keyboard = _search_prompt()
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
            "Слишком короткий запрос — введите хотя бы 2 буквы фамилии.",
            c.kb([[c.btn("🏛 По институту", "tc:inst:1")], c.cancel_row()]),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await state.clear()
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb([[c.btn("🔎 Новый поиск", "tc:s")], c.menu_row()]),
        )
        return
    await state.clear()
    await state.update_data(tc_q=query)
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
        await state.clear()
        await c.send_html(
            message,
            "Не понял, к какому преподавателю отзыв. Откройте карточку заново: /teachers",
            c.kb([c.menu_row()]),
        )
        return
    if len(body) < 5:
        await c.send_html(
            message,
            "Слишком короткий отзыв — напишите хотя бы 5 символов (или «❌ Отмена»).",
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
    await state.clear()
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


# --- Инлайн-действия --------------------------------------------------------
@router.callback_query(F.data.startswith("tc:"))
async def teacher_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    message = getattr(callback, "message", None)
    try:
        if action == "s":
            await state.clear()
            await state.set_state(TeacherStates.waiting_query)
            await state.update_data(tc_q="")
            await c.answer_callback(callback)
            if message is not None:
                text, keyboard = _search_prompt()
                await c.send_html(message, text, keyboard)
            return
        if action == "wr":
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
        if action == "rate":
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
        if action == "q":
            page = int(parts[2]) if len(parts) > 2 else 1
            data = await state.get_data()
            query = c.clean_text(data.get("tc_q")).strip()
            await c.answer_callback(callback)
            if not query:
                text, keyboard = _search_prompt()
                await c.safe_edit(callback, text, keyboard)
                return
            text, keyboard = await render_search(query, page, user_id)
        elif action == "v":
            tid = int(parts[2])
            await c.answer_callback(callback)
            text, keyboard = await render_teacher_card(tid, user_id)
        elif action == "rv":
            tid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_reviews(tid, page, user_id)
        elif action == "mt":
            tid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_teacher_materials(tid, page, user_id)
        elif action == "inst":
            page = int(parts[2]) if len(parts) > 2 else 1
            await state.clear()
            await c.answer_callback(callback)
            text, keyboard = await render_institute_list(page)
        elif action == "il":
            inst_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_institute_teachers(inst_id, page, user_id)
        elif action == "subj":
            subject_id = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            await c.answer_callback(callback)
            text, keyboard = await render_subject_teachers(subject_id, page, user_id)
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


__all__ = [
    "TeacherStates",
    "cmd_teachers",
    "open_teachers",
    "render_institute_list",
    "render_institute_teachers",
    "render_reviews",
    "render_search",
    "render_subject_teachers",
    "render_teacher_card",
    "render_teacher_materials",
    "router",
    "teacher_callback",
    "teacher_query_text",
    "teacher_review_text",
]

