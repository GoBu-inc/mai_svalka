"""💬 Студенческий форум: список веток, чтение, создание ветки и ответа.

Публикация идёт через автопилот `forum_moderation`: нормальный пост публикуется
сразу, мат/сокращатель/спам → 422 с понятным сообщением в чат.
"""
from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from . import common as c

router = Router(name="forum")
THREADS_PAGE_SIZE = 5
POSTS_PAGE_SIZE = 4

CATEGORY_LABELS = {
    "free": "💬 Свободное общение",
    "teachers": "👨‍🏫 О преподавателях",
    "solutions": "🧩 Решения задач",
    "specific_people": "🤝 Конкретные люди",
}


class ForumStates(StatesGroup):
    """Пошаговое создание ветки (заголовок → текст) и ответа в ветку."""

    waiting_title = State()
    waiting_body = State()
    waiting_reply = State()


# --- Загрузка данных --------------------------------------------------------
async def _threads(
    user_id: int | None = None, category: str | None = None
) -> list[dict] | None:
    try:
        params = {"category": category} if category and category != "all" else None
        response = await c.api_get("/threads", user_id=user_id, params=params)
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Форум: список веток недоступен: %s", exc)
    return None


async def _thread(tid: int, user_id: int | None = None) -> dict | None:
    try:
        response = await c.api_get(f"/threads/{int(tid)}", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Форум: ветка #%s недоступна: %s", tid, exc)
    return None


def _category_label(value: str | None) -> str:
    return CATEGORY_LABELS.get(str(value or ""), str(value or "Обсуждение"))


def _normalize_filter_cat(category: str | None) -> str:
    return str(category) if category in CATEGORY_LABELS else "all"


async def render_threads(
    page: int, user_id: int | None, category: str = "all"
) -> tuple[str, object]:
    active_cat = _normalize_filter_cat(category)
    threads = await _threads(user_id, category=active_cat)
    if threads is None:
        return (
            "💬 <b>Студенческий форум</b>\n\nСписок веток временно недоступен — попробуйте позже.",
            c.kb(
                [
                    [c.btn("🔄 Обновить", f"fr:l:1:{active_cat}"), c.btn("✍️ Новая ветка", "fr:new")],
                    c.menu_row(),
                ]
            ),
        )

    header = (
        f"💬 <b>Студенческий форум · {_category_label(active_cat)}</b>"
        if active_cat != "all"
        else "💬 <b>Студенческий форум</b>"
    )
    if not threads:
        empty_rows: list[list] = [[c.btn("✍️ Новая ветка", "fr:new")]]
        if active_cat != "all":
            empty_rows.append([c.btn("📋 Все ветки", "fr:cat:all")])
        empty_rows.append(c.menu_row())
        empty_hint = (
            "В этом разделе пока нет веток — создайте первую!"
            if active_cat != "all"
            else "Пока ни одной ветки — создайте первую!"
        )
        return f"{header}\n\n{empty_hint}", c.kb(empty_rows)

    rows: list[list] = [
        [c.btn("✍️ Новая ветка", "fr:new")],
        [
            c.btn(("✅ " if active_cat == "all" else "") + "Все", "fr:cat:all"),
            c.btn(("✅ " if active_cat == "free" else "") + "Общение", "fr:cat:free"),
            c.btn(("✅ " if active_cat == "teachers" else "") + "Преподы", "fr:cat:teachers"),
        ],
        [
            c.btn(("✅ " if active_cat == "solutions" else "") + "Решения", "fr:cat:solutions"),
            c.btn(("✅ " if active_cat == "specific_people" else "") + "Люди", "fr:cat:specific_people"),
        ],
    ]
    pages = max(1, (len(threads) + THREADS_PAGE_SIZE - 1) // THREADS_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * THREADS_PAGE_SIZE
    lines = [
        header,
        f"Веток: <b>{len(threads)}</b> · стр. {page}/{pages}",
    ]
    for thread in threads[start : start + THREADS_PAGE_SIZE]:
        tid = int(thread.get("id") or 0)
        title = c.clip_field(thread.get("title"), 110)
        when = c.fmt_date(
            thread.get("last_post_at") or thread.get("updated_at") or thread.get("created_at"),
            with_time=True,
        )
        pcount = int(thread.get("posts_count") or 0)
        lines.append("")
        lines.append(f"#{tid} · <b>{c.esc(title)}</b>")
        lines.append(
            f"{_category_label(thread.get('category'))}"
            + (f" · {pcount} сообщ." if pcount else "")
            + (f" · {c.esc(when)}" if when else "")
        )
        rows.append(
            [c.btn(f"#{tid} · {c.clip_field(title, 34)}", f"fr:v:{tid}:1:{active_cat}")]
        )
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"fr:l:{int(p)}:{active_cat}", page, pages))
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_thread(
    tid: int, page: int, user_id: int | None, category: str = "all"
) -> tuple[str, object]:
    safe_cat = _normalize_filter_cat(category)
    thread = await _thread(tid, user_id)
    if not thread:
        return (
            f"💬 <b>Ветка #{int(tid)}</b>\n\nВетка не найдена или скрыта модерацией.",
            c.kb([[c.btn("⬅️ К веткам", f"fr:l:1:{safe_cat}")], c.menu_row()]),
        )
    posts = list(thread.get("posts") or [])
    pages = max(1, (len(posts) + POSTS_PAGE_SIZE - 1) // POSTS_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * POSTS_PAGE_SIZE
    lines = [
        f"💬 <b>{c.esc(c.clip_field(thread.get('title'), 150))}</b>",
        f"{_category_label(thread.get('category'))} · сообщений: {len(posts)} · стр. {page}/{pages}",
    ]
    if not posts:
        lines.append("\nСообщений пока нет — напишите первый ответ.")
    for index, post in enumerate(posts[start : start + POSTS_PAGE_SIZE], start=start + 1):
        when = c.fmt_date(post.get("created_at"), with_time=True)
        lines.append("")
        lines.append(f"<b>#{index} Аноним</b>" + (f" · {c.esc(when)}" if when else ""))
        lines.append(c.esc(c.clip_field(post.get("content"), 700)))
    rows: list[list] = [[c.btn("💬 Ответить", f"fr:r:{int(tid)}")]]
    if pages > 1:
        rows.append(
            c.pager_custom(lambda p: f"fr:v:{int(tid)}:{int(p)}:{safe_cat}", page, pages)
        )
    rows.append([c.btn("⬅️ К веткам", f"fr:l:1:{safe_cat}")])
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Вход и публикация ------------------------------------------------------
async def open_forum(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await c.push_nav(state, "fr:l:1:all")
    text, keyboard = await render_threads(1, c.user_id_from_message(message))
    await c.send_html(message, text, keyboard)


@router.message(Command("forum"), StateFilter("*"))
async def cmd_forum(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await open_forum(message, state)


async def _create_thread(
    message: types.Message,
    title: str,
    body: str,
    category: str = "free",
    filter_cat: str = "all",
) -> None:
    safe_category = category if category in CATEGORY_LABELS else "free"
    safe_filter = _normalize_filter_cat(filter_cat)
    try:
        response = await c.api_post(
            "/threads",
            user_id=c.user_id_from_message(message),
            json={"title": title, "category": safe_category, "first_post": body},
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Форум: ветка не создана: %s", exc)
        await c.send_html(
            message,
            "❌ Не удалось связаться с сервером форума — попробуйте позже.",
            c.kb([[c.btn("✍️ Новая ветка", "fr:new")], c.menu_row()]),
        )
        return
    if response.status_code in (200, 201):
        payload = {}
        try:
            payload = response.json() or {}
        except Exception:  # noqa: BLE001
            payload = {}
        tid = int(payload.get("id") or 0)
        rows: list[list] = []
        if tid:
            rows.append([c.btn("📖 Открыть ветку", f"fr:v:{tid}:1:{safe_filter}")])
        rows.append([c.btn("💬 К веткам", f"fr:l:1:{safe_filter}")])
        rows.append(c.menu_row())
        await c.send_html(message, "✅ Ветка создана и опубликована!", c.kb(rows))
        return
    await c.send_html(
        message,
        c.http_error_text(response, subject="Ветка"),
        c.kb([[c.btn("✍️ Попробовать снова", "fr:new")], c.menu_row()]),
    )


async def _create_reply(
    message: types.Message, tid: int, content: str, filter_cat: str = "all"
) -> None:
    safe_filter = _normalize_filter_cat(filter_cat)
    try:
        response = await c.api_post(
            f"/threads/{int(tid)}/posts",
            user_id=c.user_id_from_message(message),
            json={"content": content},
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Форум: ответ не создан: %s", exc)
        await c.send_html(
            message,
            "❌ Не удалось связаться с сервером форума — попробуйте позже.",
            c.kb([[c.btn("⬅️ К веткам", f"fr:l:1:{safe_filter}")], c.menu_row()]),
        )
        return
    if response.status_code in (200, 201):
        await c.send_html(
            message,
            "✅ Ответ опубликован!",
            c.kb([[c.btn("📖 Открыть ветку", f"fr:v:{int(tid)}:1:{safe_filter}")], c.menu_row()]),
        )
        return
    await c.send_html(
        message,
        c.http_error_text(response, subject="Ответ"),
        c.kb(
            [
                [c.btn("💬 Попробовать снова", f"fr:r:{int(tid)}")],
                [c.btn("⬅️ К ветке", f"fr:v:{int(tid)}:1:{safe_filter}")],
                c.menu_row(),
            ]
        ),
    )


@router.message(StateFilter(ForumStates.waiting_title), F.text, ~F.text.startswith("/"))
async def forum_title_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    title = c.clean_text(message.text).strip()
    if len(title) < 3 or len(title) > 300:
        await c.send_html(
            message,
            "Заголовок должен быть от 3 до 300 символов. Введите заново (или «❌ Отмена»):",
            c.cancel_keyboard(),
        )
        return
    await state.update_data(fr_title=title)
    await state.set_state(ForumStates.waiting_body)
    await c.send_html(
        message,
        "Шаг 2 из 2: напишите текст первого сообщения ветки (до 5000 символов).",
        c.cancel_keyboard(),
    )


@router.message(StateFilter(ForumStates.waiting_body), F.text, ~F.text.startswith("/"))
async def forum_body_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    title = c.clean_text(data.get("fr_title")).strip()
    body = c.clean_text(message.text).strip()
    if not title:
        await state.set_state(None)
        await c.send_html(
            message,
            "Заголовок потерялся — начните заново: /forum",
            c.kb([[c.btn("✍️ Новая ветка", "fr:new")], c.menu_row()]),
        )
        return
    if len(body) < 1 or len(body) > 5000:
        await c.send_html(
            message,
            "Текст сообщения: от 1 до 5000 символов. Попробуйте ещё раз (или «❌ Отмена»):",
            c.cancel_keyboard(),
        )
        return
    category = str(data.get("fr_category") or "free")
    filter_cat = _normalize_filter_cat(data.get("fr_filter_cat"))
    await state.set_state(None)
    await _create_thread(
        message, title[:300], body[:5000], category=category, filter_cat=filter_cat
    )


@router.message(StateFilter(ForumStates.waiting_reply), F.text, ~F.text.startswith("/"))
async def forum_reply_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    tid = int(data.get("fr_thread") or 0)
    content = c.clean_text(message.text).strip()
    filter_cat = _normalize_filter_cat(data.get("fr_filter_cat"))
    if tid <= 0:
        await state.set_state(None)
        await c.send_html(
            message,
            "Ветка потерялась — откройте форум заново: /forum",
            c.kb([[c.btn("💬 К веткам", f"fr:l:1:{filter_cat}")], c.menu_row()]),
        )
        return
    if len(content) < 1 or len(content) > 5000:
        await c.send_html(
            message,
            "Текст ответа: от 1 до 5000 символов. Попробуйте ещё раз (или «❌ Отмена»):",
            c.cancel_keyboard(),
        )
        return
    await state.set_state(None)
    await _create_reply(message, tid, content[:5000], filter_cat=filter_cat)


def _new_category_kb(selected: str = "free") -> object:
    rows = [
        [
            c.btn(("✅ " if selected == "free" else "") + "Общение", "fr:newcat:free"),
            c.btn(("✅ " if selected == "teachers" else "") + "Преподы", "fr:newcat:teachers"),
        ],
        [
            c.btn(("✅ " if selected == "solutions" else "") + "Решения", "fr:newcat:solutions"),
            c.btn(("✅ " if selected == "specific_people" else "") + "Люди", "fr:newcat:specific_people"),
        ],
        c.cancel_row(),
    ]
    return c.kb(rows)


# --- Инлайн-действия и nav_stack --------------------------------------------
async def _dispatch_forum_cb(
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
        if action == "new":
            data = await state.get_data()
            default_cat = str(data.get("fr_filter_cat") or "free")
            if default_cat not in CATEGORY_LABELS:
                default_cat = "free"
            await state.set_state(ForumStates.waiting_title)
            await state.update_data(fr_title="", fr_category=default_cat)
            await c.answer_callback(callback, "Введите заголовок")
            if message is not None:
                await c.send_html(
                    message,
                    "✍️ <b>Новая ветка</b>\n"
                    f"Раздел: <b>{_category_label(default_cat)}</b> (можно переключить кнопкой ниже).\n"
                    "Шаг 1 из 2: введите заголовок (от 3 до 300 символов).",
                    _new_category_kb(default_cat),
                )
            return
        if action == "newcat":
            new_cat = parts[2] if len(parts) > 2 else "free"
            if new_cat not in CATEGORY_LABELS:
                new_cat = "free"
            await state.update_data(fr_category=new_cat)
            await c.answer_callback(callback, f"Раздел: {_category_label(new_cat)}")
            await c.safe_edit(
                callback,
                "✍️ <b>Новая ветка</b>\n"
                f"Раздел: <b>{_category_label(new_cat)}</b>.\n"
                "Шаг 1 из 2: введите заголовок (от 3 до 300 символов).",
                _new_category_kb(new_cat),
            )
            return
        if action == "cat":
            cat = _normalize_filter_cat(parts[2] if len(parts) > 2 else "all")
            await state.update_data(fr_filter_cat=cat)
            await c.answer_callback(callback)
            text, keyboard = await render_threads(1, user_id, category=cat)
            if push_history:
                await c.push_nav(state, f"fr:l:1:{cat}")
        elif action == "r":
            tid = int(parts[2])
            await state.set_state(ForumStates.waiting_reply)
            await state.update_data(fr_thread=tid)
            await c.answer_callback(callback, "Напишите ответ")
            if message is not None:
                await c.send_html(
                    message,
                    f"💬 <b>Ответ в ветку #{tid}</b>\nНапишите текст сообщения (до 5000 символов):",
                    c.cancel_keyboard(),
                )
            return
        elif action == "l":
            page = int(parts[2]) if len(parts) > 2 else 1
            cat = _normalize_filter_cat(parts[3] if len(parts) > 3 else "all")
            await state.update_data(fr_filter_cat=cat)
            await c.answer_callback(callback)
            text, keyboard = await render_threads(page, user_id, category=cat)
            if push_history:
                await c.push_nav(state, f"fr:l:{page}:{cat}")
        elif action == "v":
            tid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 1
            if len(parts) > 4:
                cat = _normalize_filter_cat(parts[4])
            else:
                data = await state.get_data()
                cat = _normalize_filter_cat(data.get("fr_filter_cat"))
            await state.update_data(fr_filter_cat=cat)
            await c.answer_callback(callback)
            text, keyboard = await render_thread(tid, page, user_id, category=cat)
            if push_history:
                await c.push_nav(state, f"fr:v:{tid}:{page}:{cat}")
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(F.data.startswith("fr:"))
async def forum_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _dispatch_forum_cb(callback, state, callback.data or "", push_history=True)


async def navigate_cb(callback: types.CallbackQuery, state: FSMContext, target_cb: str) -> None:
    """Возврат в Форум через `nav:back` без повторного пуша в `nav_stack`."""
    await _dispatch_forum_cb(callback, state, target_cb, push_history=False)


c.register_nav_handler("fr:", navigate_cb)


__all__ = [
    "CATEGORY_LABELS",
    "ForumStates",
    "cmd_forum",
    "forum_body_text",
    "forum_callback",
    "forum_reply_text",
    "forum_title_text",
    "navigate_cb",
    "open_forum",
    "render_thread",
    "render_threads",
    "router",
]
