"""Клавиатуры, кнопки, TMA-ссылки и форматирование институтов бота (Фаза F.5)."""
from __future__ import annotations

import logging
import os
from typing import Iterable
from urllib.parse import urlparse

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

logger = logging.getLogger(__name__)

MAX_CALLBACK_BYTES = 64

BTN_LIBRARY = "📚 Библиотека"
BTN_TREE = "🌳 Дерево МАИ"
BTN_AI = "🤖 ИИ-поиск"
BTN_TEACHERS = "👨‍🏫 Преподаватели"
BTN_UPLOAD = "📤 Загрузить"
BTN_CABINET = "🎓 Кабинет"
BTN_FORUM = "💬 Форум"

MAIN_MENU_BUTTONS: tuple[str, ...] = (
    BTN_LIBRARY,
    BTN_TREE,
    BTN_AI,
    BTN_TEACHERS,
    BTN_UPLOAD,
    BTN_CABINET,
)

MENU_CALLBACK = "cb:menu"
CANCEL_CALLBACK = "fsm_cancel"
NAV_BACK_CALLBACK = "nav:back"


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Постоянное компактное нижнее меню (2 ряда × 3 кнопки)."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=BTN_LIBRARY),
                KeyboardButton(text=BTN_TREE),
                KeyboardButton(text=BTN_AI),
            ],
            [
                KeyboardButton(text=BTN_TEACHERS),
                KeyboardButton(text=BTN_UPLOAD),
                KeyboardButton(text=BTN_CABINET),
            ],
        ],
        resize_keyboard=True,
        input_field_placeholder="Предмет, препод, группа или вопрос…",
    )


def kb(rows: Iterable[Iterable[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Инлайн-клавиатура без пустых рядов."""
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows if row])


def btn(text: str, callback_data: str) -> InlineKeyboardButton:
    """Кнопка с жёсткой проверкой лимита `callback_data` ≤ 64 байт UTF-8."""
    data = str(callback_data)
    raw = data.encode("utf-8")
    if len(raw) > MAX_CALLBACK_BYTES:
        logger.warning("callback_data длиннее 64 байт (%s B): %s", len(raw), data[:80])
        strict = (os.getenv("BOT_STRICT_CALLBACK_LIMIT") or "").strip().lower()
        if strict in {"1", "true", "yes", "on"}:
            raise ValueError(f"callback_data exceeds 64 bytes: {len(raw)} bytes ({data[:80]!r})")
        data = raw[:MAX_CALLBACK_BYTES].decode("utf-8", "ignore")
    return InlineKeyboardButton(text=str(text)[:64] or "•", callback_data=data)


def url_btn(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=str(text)[:64], url=str(url))


def tma_web_app_url(path: str = "/") -> str | None:
    """Возвращает HTTPS-URL для кнопки Telegram Mini App (`WebAppInfo`) или `None`.

    Приоритет у `WEBAPP_URL` над `PUBLIC_WEB_URL`. При локальном HTTP или
    `ENABLE_TMA=false` возвращает `None`, чтобы Bot API не падал на HTTPS-валидации.
    """
    enabled = (os.getenv("ENABLE_TMA") or "true").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    base = (os.getenv("WEBAPP_URL") or os.getenv("PUBLIC_WEB_URL") or "").strip().rstrip("/")
    if not base.startswith("https://"):
        return None
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0"):
        return None
    suffix = path if path.startswith("/") else f"/{path}"
    return f"{base}{suffix}"


def webapp_btn(text: str, path: str = "/") -> InlineKeyboardButton | None:
    """Inline-кнопка открытия Telegram Mini App (если задан публичный HTTPS URL)."""
    url = tma_web_app_url(path)
    if not url:
        return None
    return InlineKeyboardButton(text=str(text)[:64], web_app=WebAppInfo(url=url))


def menu_row() -> list[InlineKeyboardButton]:
    """Ряд с кнопкой «🏠 Главное меню»."""
    return [btn("🏠 Главное меню", MENU_CALLBACK)]


def cancel_row() -> list[InlineKeyboardButton]:
    """Ряд с кнопкой «❌ Отмена» (`fsm_cancel`)."""
    return [btn("❌ Отмена", CANCEL_CALLBACK)]


def cancel_keyboard() -> InlineKeyboardMarkup:
    return kb([cancel_row()])


def back_row(fallback_cb: str = NAV_BACK_CALLBACK) -> list[InlineKeyboardButton]:
    """Ряд с кнопкой «⬅️ Назад» (по умолчанию через стек навигации `nav:back`)."""
    return [btn("⬅️ Назад", fallback_cb)]


def pager_row(prefix: str, page: int, pages: int, extra: str = "") -> list[InlineKeyboardButton]:
    """Ряд пагинации: `⬅️ | стр. X/Y | ➡️` (callback `prefix<page><extra>`)."""
    total = max(1, int(pages))
    current = min(max(1, int(page)), total)
    row: list[InlineKeyboardButton] = []
    if current > 1:
        row.append(btn("⬅️", f"{prefix}{current - 1}{extra}"))
    row.append(btn(f"стр. {current}/{total}", "cb:noop"))
    if current < total:
        row.append(btn("➡️", f"{prefix}{current + 1}{extra}"))
    return row


def pager_custom(make_cb, page: int, pages: int) -> list[InlineKeyboardButton]:
    """Ряд пагинации с произвольной сборкой callback: `make_cb(page) -> str`."""
    total = max(1, int(pages))
    current = min(max(1, int(page)), total)
    row: list[InlineKeyboardButton] = []
    if current > 1:
        row.append(btn("⬅️", str(make_cb(current - 1))))
    row.append(btn(f"стр. {current}/{total}", "cb:noop"))
    if current < total:
        row.append(btn("➡️", str(make_cb(current + 1))))
    return row


def format_institute_label(
    inst_id: int | None,
    institutes: Iterable[dict] | None = None,
    *,
    with_name: bool = False,
) -> str:
    """Человекочитаемая подпись института/ПИШ по справочнику (без сырого PK)."""
    if inst_id is None:
        return "Институт"
    target = None
    for row in institutes or ():
        try:
            if int(row.get("id") or 0) == int(inst_id):
                target = row
                break
        except (TypeError, ValueError):
            continue
    if target is None:
        return "Институт" if int(inst_id) == 13 else f"Институт №{int(inst_id)}"
    number = int(target.get("number") or inst_id)
    kind = str(target.get("kind") or "institute").lower()
    base = f"ПИШ (№{number})" if (kind == "school" or number == 14) else f"Институт №{number}"
    if with_name:
        short = str(target.get("short_name") or target.get("name") or "").strip()
        if short and short != f"И{number}":
            return f"{base} — {short}"
        full = str(target.get("name") or "").strip()
        if full:
            return f"{base} — {full}"
    return base


def format_institute_short(inst: dict) -> str:
    """Короткая подпись института для 2-колоночной сетки (`И1 · Авиатехника`, `ПИШ №14`)."""
    raw_id = inst.get("id") or 0
    try:
        number = int(inst.get("number") or raw_id or 0)
    except (TypeError, ValueError):
        number = 0
    kind = str(inst.get("kind") or "institute").lower()
    if kind == "school" or number == 14:
        return f"ПИШ №{number or 14}"
    short = str(inst.get("short_name") or "").strip()
    if short and short != f"И{number}":
        return f"И{number} · {short}"
    name = str(inst.get("name") or "").strip()
    if name:
        return f"И{number} · {name[:16]}"
    return f"Институт №{number}"


__all__ = [
    "BTN_AI",
    "BTN_CABINET",
    "BTN_FORUM",
    "BTN_LIBRARY",
    "BTN_TREE",
    "BTN_UPLOAD",
    "CANCEL_CALLBACK",
    "MAIN_MENU_BUTTONS",
    "MAX_CALLBACK_BYTES",
    "MENU_CALLBACK",
    "NAV_BACK_CALLBACK",
    "back_row",
    "btn",
    "cancel_keyboard",
    "cancel_row",
    "format_institute_label",
    "format_institute_short",
    "get_main_keyboard",
    "kb",
    "menu_row",
    "pager_custom",
    "pager_row",
    "tma_web_app_url",
    "url_btn",
    "webapp_btn",
]
