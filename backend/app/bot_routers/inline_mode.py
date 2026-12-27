"""Inline-режим бота (`@student_dump_bot <запрос>`) — Фаза F.5."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlparse

from aiogram import Router, types
from aiogram.types import InlineQueryResultArticle, InputTextMessageContent

from ..services.search_guard import guard_bot_query
from . import common as c
from . import bot_core

logger = logging.getLogger(__name__)

router = Router(name="inline_mode")

_TEACHER_PREFIX_RE = re.compile(r"^(?:препод(?:аватель)?|п)\s+(.+)$", re.I)
_HAS_CYRILLIC_RE = re.compile(r"[А-ЯЁа-яё]")


def _public_web_link(path: str) -> str | None:
    base = (c.PUBLIC_WEB_URL or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    host = (urlparse(base).hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0"):
        return None
    suffix = path if path.startswith("/") else f"/{path}"
    return f"{base}{suffix}"


def _build_article_markup(deep_link_param: str, web_path: str) -> types.InlineKeyboardMarkup | None:
    row: list[types.InlineKeyboardButton] = []
    username = bot_core.get_bot_username()
    if username:
        row.append(c.url_btn("🤖 Открыть в боте", f"https://t.me/{username}?start={deep_link_param}"))
    web_url = _public_web_link(web_path)
    if web_url:
        row.append(c.url_btn("🌐 На сайте", web_url))
    return c.kb([row]) if row else None


async def _search_teachers(query: str, user_id: int | None, limit: int = 5) -> list[dict[str, Any]]:
    try:
        resp = await c.api_get(
            "/teachers",
            user_id=user_id,
            params={"q": query[:80], "page": 1, "page_size": limit},
            timeout=10.0,
        )
        if resp.status_code == 200:
            return list((resp.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.debug("Inline /teachers ошибка: %s", exc)
    return []


async def _search_materials(query: str, user_id: int | None, limit: int = 8) -> list[dict[str, Any]]:
    try:
        resp = await c.api_get(
            "/materials",
            user_id=user_id,
            params={"q": query[:150], "sort": "relevance", "page": 1, "page_size": limit},
            timeout=10.0,
        )
        if resp.status_code == 200:
            return list((resp.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.debug("Inline /materials ошибка: %s", exc)
    return []


def _teacher_article(teacher: dict[str, Any]) -> InlineQueryResultArticle | None:
    tid_raw = teacher.get("id")
    if not str(tid_raw or "").isdigit():
        return None
    tid = int(tid_raw)
    name = c.clip_field(teacher.get("full_name") or f"Преподаватель #{tid}", 80)
    meta: list[str] = []
    if teacher.get("department_code"):
        meta.append(f"каф. {teacher.get('department_code')}")
    if teacher.get("institute_number"):
        inst_no = int(teacher.get("institute_number"))
        meta.append("ПИШ №14" if inst_no == 14 else f"И{inst_no}")
    if teacher.get("avg_rating") is not None:
        meta.append(f"⭐ {float(teacher['avg_rating']):.1f}/5")
    if int(teacher.get("reviews_count") or 0):
        meta.append(f"отзывов: {int(teacher['reviews_count'])}")
    desc = c.clip_field(" · ".join(meta) or "Преподаватель МАИ", 120)

    text_lines = [f"👨‍🏫 <b>{c.esc(name)}</b>"]
    if meta:
        text_lines.append(c.esc(" · ".join(meta)))
    subjects = [c.clip_field(s, 30) for s in (teacher.get("subjects_json") or [])[:4] if s]
    if subjects:
        text_lines.append("📚 Предметы: " + c.esc(", ".join(subjects)))
    text_lines.append(f"🔗 {c.esc(c.PUBLIC_WEB_URL)}/teachers/{tid}")

    return InlineQueryResultArticle(
        id=f"t:{tid}",
        title=f"👨‍🏫 {name}",
        description=desc,
        input_message_content=InputTextMessageContent(
            message_text=c.clip("\n".join(text_lines), c.MAX_MESSAGE_CHARS),
            parse_mode="HTML",
            disable_web_page_preview=True,
        ),
        reply_markup=_build_article_markup(f"t_{tid}", f"/teachers/{tid}"),
    )


def _material_article(item: dict[str, Any]) -> InlineQueryResultArticle | None:
    mid_raw = item.get("id")
    if not str(mid_raw or "").isdigit():
        return None
    mid = int(mid_raw)
    raw_title = c.sanitize_display_text(item.get("title")) or str(item.get("title") or f"Материал #{mid}")
    title = c.clip_field(raw_title, 90)
    meta: list[str] = []
    if item.get("discipline"):
        meta.append(c.clip_field(c.sanitize_display_text(item.get("discipline")), 40))
    if item.get("type"):
        meta.append(c.type_name(item.get("type")))
    if item.get("teacher"):
        meta.append(c.clip_field(item.get("teacher"), 30))
    desc = c.clip_field(" · ".join(meta) or "Учебный материал STUDENT DUMP", 120)

    text_lines = [f"📄 <b>{c.esc(title)}</b>"]
    if meta:
        text_lines.append(c.esc(" · ".join(meta)))
    text_lines.append(f"🔗 {c.esc(c.PUBLIC_WEB_URL)}/m/{mid}")

    return InlineQueryResultArticle(
        id=f"m:{mid}",
        title=f"📄 {title}",
        description=desc,
        input_message_content=InputTextMessageContent(
            message_text=c.clip("\n".join(text_lines), c.MAX_MESSAGE_CHARS),
            parse_mode="HTML",
            disable_web_page_preview=True,
        ),
        reply_markup=_build_article_markup(f"m_{mid}", f"/m/{mid}"),
    )


@router.inline_query()
async def inline_search(inline_query: types.InlineQuery) -> None:
    """Мгновенный поиск материалов и преподавателей через `@student_dump_bot`."""
    raw_query = c.clean_text(inline_query.query).strip()[:150]
    if not raw_query:
        await inline_query.answer(
            [],
            cache_time=30,
            is_personal=True,
            switch_pm_text="Открыть STUDENT DUMP",
            switch_pm_parameter="start",
        )
        return

    refusal = guard_bot_query(raw_query)
    if refusal:
        await inline_query.answer(
            [],
            cache_time=10,
            is_personal=True,
            switch_pm_text="Открыть STUDENT DUMP",
            switch_pm_parameter="start",
        )
        return

    user_id = getattr(getattr(inline_query, "from_user", None), "id", None)
    match = _TEACHER_PREFIX_RE.match(raw_query)
    if match:
        teacher_q = match.group(1).strip()
        teachers, materials = await asyncio.gather(
            _search_teachers(teacher_q, user_id, limit=8),
            _search_materials(teacher_q, user_id, limit=4),
        )
    elif _HAS_CYRILLIC_RE.search(raw_query):
        teachers, materials = await asyncio.gather(
            _search_teachers(raw_query, user_id, limit=5),
            _search_materials(raw_query, user_id, limit=8),
        )
    else:
        teachers = []
        materials = await _search_materials(raw_query, user_id, limit=10)

    results: list[InlineQueryResultArticle] = []
    seen_ids: set[str] = set()
    for t in teachers:
        art = _teacher_article(t)
        if art is not None and art.id not in seen_ids:
            seen_ids.add(art.id)
            results.append(art)
    for m in materials:
        art = _material_article(m)
        if art is not None and art.id not in seen_ids:
            seen_ids.add(art.id)
            results.append(art)
        if len(results) >= 15:
            break

    try:
        await inline_query.answer(results[:15], cache_time=30, is_personal=False)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Inline answer ошибка: %s", exc)


__all__ = [
    "inline_search",
    "router",
]
