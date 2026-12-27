"""Детерминированный Smart Omnibox (0¥) для текстовых запросов вне FSM (Фаза F.5)."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import re
from typing import Any

from aiogram import F, Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext

from ..services.search_guard import guard_bot_query
from . import bot_core
from . import common as c

logger = logging.getLogger(__name__)

router = Router(name="omnibox")

GROUP_CODE_RE = re.compile(r"^[МM]\d+[ОЗВOB](?:-\d{1,3}[А-ЯA-Z]{0,3}(?:-\d{2})?)?$", re.I)
_GROUP_LAT_TO_CYR = str.maketrans("ABCEHKMOPTBXabcehkmoptbx", "АВСЕНКМОРТВХавсенкмортвх")
_QUESTION_STARTERS: tuple[str, ...] = (
    "как",
    "где",
    "что такое",
    "почему",
    "зачем",
    "кто",
    "формула",
    "метод",
    "сдать",
    "билет",
    "решить",
)
_CYR_WORD_RE = re.compile(r"^[А-ЯЁа-яё]+(?:-[А-ЯЁа-яё]+)*\.?$")
_FILE_EXT_RE = re.compile(r"\.(?:pdf|docx?|pptx?|xlsx?|txt|md|zip|rar|7z|png|jpe?g)\b", re.I)
_SURNAME_SUFFIX_RE = re.compile(
    r"^[А-ЯЁа-яё]{3,}(?:ов|ев|ёв|ин|ын|ский|цкий|ова|ева|ина|ская|цкая|енко|ич|ук|юк|ко)$",
    re.I,
)
_NON_SURNAME_WORDS = frozenset(
    {
        "как", "где", "что", "такое", "почему", "зачем", "кто", "формула", "метод",
        "сдать", "билет", "решить", "маи", "экзамен", "зачет", "зачёт", "лаба",
        "лекция", "курс", "предмет", "материал", "база", "вопрос",
    }
)


def _b():
    import sys

    return sys.modules.get("app.bot")


def _get_throttle():
    mod = _b()
    if mod is not None and getattr(mod, "search_throttle", None) is not None:
        return mod.search_throttle
    return bot_core.search_throttle


def _cur_bot():
    mod = _b()
    if mod is not None and getattr(mod, "bot", None) is not None:
        return mod.bot
    from .bot_core import bot

    return bot


def _extract_possible_surname(text: str) -> str | None:
    """Эвристика поиска фамилии в вопросе для параллельного запроса `/teachers`."""
    tokens = [re.sub(r"^[^\wА-ЯЁа-яё-]+|[^\wА-ЯЁа-яё-]+$", "", t) for t in text.split()]
    for idx, token in enumerate(tokens):
        if len(token) < 3 or not _CYR_WORD_RE.fullmatch(token):
            continue
        clean_tok = token.rstrip(".")
        low = clean_tok.lower()
        if low in _NON_SURNAME_WORDS:
            continue
        if _SURNAME_SUFFIX_RE.fullmatch(clean_tok):
            return clean_tok[:40]
        if idx > 0 and clean_tok[0].isupper() and clean_tok[1:].islower():
            return clean_tok[:40]
    return None


def _is_question(text: str, words: list[str]) -> bool:
    if "?" in text:
        return True
    if len(words) < 3:
        return False
    low = text.lower()
    return any(low == starter or low.startswith(starter + " ") for starter in _QUESTION_STARTERS)


def _is_cyrillic_name_query(text: str, words: list[str]) -> bool:
    if not (1 <= len(words) <= 3):
        return False
    if re.search(r"\d", text) or _FILE_EXT_RE.search(text):
        return False
    if not all(_CYR_WORD_RE.fullmatch(w) for w in words):
        return False
    return any(len(re.sub(r"[^А-ЯЁа-яё]", "", w)) >= 2 for w in words)


async def _fetch_groups(query: str, user_id: int) -> list[dict[str, Any]]:
    try:
        resp = await c.api_get(
            "/structure/groups",
            user_id=user_id,
            params={"q": query[:60], "limit": 10},
        )
        if resp.status_code == 200:
            return list((resp.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Omnibox: /structure/groups ошибка: %s", exc)
    return []


async def _fetch_materials(query: str, user_id: int) -> tuple[list[dict[str, Any]], int, str | None]:
    try:
        resp = await c.api_get(
            "/materials",
            user_id=user_id,
            params={"q": query[:200], "sort": "relevance", "page": 1, "page_size": 5},
        )
        if resp.status_code != 200:
            return [], resp.status_code, c.http_error_text(resp, subject="Поиск")
        payload = resp.json() or {}
        return list(payload.get("items") or []), 200, None
    except Exception as exc:  # noqa: BLE001
        logging.warning("Omnibox: /materials ошибка: %s", exc)
        return [], 503, "❌ Сервер поиска временно недоступен."


async def _fetch_teachers(query: str, user_id: int, limit: int = 5) -> list[dict[str, Any]]:
    try:
        resp = await c.api_get(
            "/teachers",
            user_id=user_id,
            params={"q": query[:80], "page": 1, "page_size": limit},
        )
        if resp.status_code == 200:
            return list((resp.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.warning("Omnibox: /teachers ошибка: %s", exc)
    return []


def _format_materials_block(
    items: list[dict[str, Any]],
) -> tuple[list[str], list[types.InlineKeyboardButton]]:
    lines: list[str] = []
    quick_row: list[types.InlineKeyboardButton] = []
    for idx, item in enumerate(items[:5], start=1):
        mid_raw = item.get("id")
        if not str(mid_raw or "").isdigit():
            continue
        mid = int(mid_raw)
        raw_title = c.sanitize_display_text(item.get("title")) or str(item.get("title") or f"Материал #{mid}")
        title = c.clip_field(raw_title, 100)
        meta: list[str] = []
        if item.get("discipline"):
            meta.append(c.esc(c.clip_field(c.sanitize_display_text(item.get("discipline")), 36)))
        if item.get("type"):
            meta.append(c.esc(c.type_name(item.get("type"))))
        lines.append(f"{idx}. 📄 <b>{c.esc(title)}</b>" + (f" · {' · '.join(meta)}" if meta else ""))
        quick_row.append(c.btn(str(idx), f"mt:{mid}"))
    return lines, quick_row


def _format_teachers_block(
    teachers: list[dict[str, Any]],
) -> tuple[list[str], list[list[types.InlineKeyboardButton]]]:
    lines: list[str] = []
    rows: list[list[types.InlineKeyboardButton]] = []
    for t in teachers[:3]:
        tid_raw = t.get("id")
        if not str(tid_raw or "").isdigit():
            continue
        tid = int(tid_raw)
        name = c.clip_field(t.get("full_name") or f"Преподаватель #{tid}", 60)
        meta: list[str] = []
        if t.get("department_code"):
            meta.append(f"каф. {c.esc(t.get('department_code'))}")
        if int(t.get("reviews_count") or 0):
            meta.append(f"отзывов {int(t.get('reviews_count') or 0)}")
        lines.append(f"• 👨‍🏫 <b>{c.esc(name)}</b>" + (f" — {', '.join(meta)}" if meta else ""))
        rows.append([c.btn(f"👨‍🏫 {c.clip_field(name, 34)}", f"tc:v:{tid}")])
    return lines, rows


async def _handle_group_query(message: types.Message, query: str, user_id: int) -> None:
    norm_query = query.translate(_GROUP_LAT_TO_CYR)
    groups = await _fetch_groups(norm_query, user_id)
    if not groups and norm_query != query:
        groups = await _fetch_groups(query, user_id)
    fallback_used = False
    if not groups and re.search(r"-(?:23|24)$", norm_query):
        prefix = norm_query.rsplit("-", 1)[0]
        groups = await _fetch_groups(prefix, user_id)
        fallback_used = bool(groups)

    if not groups:
        await c.send_html(
            message,
            f"👥 Группа по шифру <b>{c.esc(query)}</b> не найдена.\n"
            "Откройте Дерево МАИ или выберите группу в Кабинете.",
            c.kb(
                [
                    [c.btn(c.BTN_TREE, "tr:i"), c.btn("🎓 Выбрать группу", "cb:grp")],
                    c.menu_row(),
                ]
            ),
        )
        return

    lines = [f"👥 <b>Группы по шифру «{c.esc(query)}»</b>"]
    if fallback_used:
        lines.append("<i>Точный год набора не найден — показаны группы по префиксу.</i>")
    rows: list[list[types.InlineKeyboardButton]] = []
    for grp in groups[:5]:
        gid = int(grp.get("id") or 0)
        if gid <= 0:
            continue
        code = c.clip_field(grp.get("code") or f"#{gid}", 24)
        course = grp.get("course")
        lines.append(f"• <b>{c.esc(code)}</b>" + (f" ({c.esc(course)} курс)" if course else ""))
        rows.append(
            [
                c.btn(f"👥 {code} → Предметы", f"tr:s:{gid}:1"),
                c.btn("🎓 Сделать моей группой", f"cb:setg:{gid}"),
            ]
        )
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


async def _handle_question_query(
    message: types.Message, state: FSMContext, query: str, user_id: int
) -> None:
    surname = _extract_possible_surname(query)
    if surname:
        (materials, status_code, err_text), teachers = await asyncio.gather(
            _fetch_materials(query, user_id),
            _fetch_teachers(surname, user_id, limit=3),
        )
    else:
        materials, status_code, err_text = await _fetch_materials(query, user_id)
        teachers = []

    await state.update_data(pending_ai_q=query[:500])

    if status_code >= 400 and not teachers and err_text:
        await c.send_html(
            message,
            err_text,
            c.kb([[c.btn("🤖 Спросить ИИ по базе МАИ", "ai:ask_pending")], c.menu_row()]),
        )
        return

    lines = [f"🔎 <b>Подбор по вопросу:</b> {c.esc(c.clip_field(query, 120))}"]
    rows: list[list[types.InlineKeyboardButton]] = []

    if teachers:
        t_lines, t_rows = _format_teachers_block(teachers)
        lines.append("")
        lines.append("👨‍🏫 <b>Преподаватели:</b>")
        lines.extend(t_lines)
        rows.extend(t_rows)

    if materials:
        m_lines, quick_row = _format_materials_block(materials)
        lines.append("")
        lines.append("📚 <b>Материалы из базы:</b>")
        lines.extend(m_lines)
        if quick_row:
            rows.append(quick_row)
    else:
        lines.append("\nПо точному совпадению материалы не нашлись — можно спросить ИИ по всей базе МАИ.")

    rows.append([c.btn("🤖 Спросить ИИ по базе МАИ", "ai:ask_pending")])
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


async def _handle_cyrillic_name_query(
    message: types.Message, state: FSMContext, query: str, user_id: int
) -> None:
    (materials, status_code, err_text), teachers = await asyncio.gather(
        _fetch_materials(query, user_id),
        _fetch_teachers(query, user_id, limit=5),
    )

    if status_code >= 400 and not teachers and err_text:
        await c.send_html(message, err_text, c.kb([c.menu_row()]))
        return

    lines = [f"🔎 <b>Поиск: {c.esc(c.clip_field(query, 80))}</b>"]
    rows: list[list[types.InlineKeyboardButton]] = []

    if teachers:
        t_lines, t_rows = _format_teachers_block(teachers)
        lines.append("")
        lines.append("👨‍🏫 <b>Преподаватели:</b>")
        lines.extend(t_lines)
        rows.extend(t_rows)

    if materials:
        m_lines, quick_row = _format_materials_block(materials)
        lines.append("")
        lines.append("📚 <b>Материалы:</b>")
        lines.extend(m_lines)
        if quick_row:
            rows.append(quick_row)

    if not teachers and not materials:
        lines.append("\nНичего не найдено 😔 Попробуйте сформулировать вопрос для ИИ или откройте Библиотеку.")

    await state.update_data(pending_ai_q=query[:500])
    if not teachers:
        rows.append([c.btn("🤖 Спросить ИИ по теме", "ai:ask_pending")])
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


async def _handle_material_query(
    message: types.Message, state: FSMContext, query: str, user_id: int
) -> None:
    materials, status_code, err_text = await _fetch_materials(query, user_id)
    if status_code >= 400 and err_text:
        await c.send_html(message, err_text, c.kb([c.menu_row()]))
        return

    await state.update_data(pending_ai_q=query[:500])
    lines = [f"🔎 <b>Поиск материалов: {c.esc(c.clip_field(query, 100))}</b>"]
    rows: list[list[types.InlineKeyboardButton]] = []
    if materials:
        m_lines, quick_row = _format_materials_block(materials)
        lines.append("")
        lines.extend(m_lines)
        if quick_row:
            rows.append(quick_row)
    else:
        lines.append("\nМатериалы не найдены 😔 Попробуйте изменить запрос или спросить ИИ.")

    rows.append([c.btn("🤖 Спросить ИИ по теме", "ai:ask_pending")])
    rows.append(c.menu_row())
    await c.send_html(message, "\n".join(lines), c.kb(rows))


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def omnibox_text(message: types.Message, state: FSMContext) -> None:
    """Умный роутер свободного текста (0¥): шифр → вопрос → преподаватель → материал."""
    text = c.clean_text(message.text).strip()
    if not text or c.is_menu_button(text):
        return

    refusal = guard_bot_query(text)
    if refusal:
        await c.send_html(message, c.esc(refusal))
        return

    allowed, retry_after = _get_throttle().check(message.chat.id)
    if not allowed:
        await c.send_html(
            message,
            f"⏳ Слишком много поисковых запросов подряд. Попробуйте через {retry_after} с.",
        )
        return

    with suppress(Exception):
        await _cur_bot().send_chat_action(chat_id=message.chat.id, action="typing")

    user_id = c.user_id_from_message(message)
    words = [w for w in re.split(r"\s+", text) if w]

    if GROUP_CODE_RE.match(text):
        await _handle_group_query(message, text, user_id)
        return
    if _is_question(text, words):
        await _handle_question_query(message, state, text, user_id)
        return
    if _is_cyrillic_name_query(text, words):
        await _handle_cyrillic_name_query(message, state, text, user_id)
        return
    await _handle_material_query(message, state, text, user_id)


__all__ = [
    "GROUP_CODE_RE",
    "omnibox_text",
    "router",
]
