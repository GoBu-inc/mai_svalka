"""Общие помощники новых разделов Telegram-бота (Пакет F2).

Модуль без импорта `app.bot`: его используют и роутеры разделов, и сам `bot.py`.
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import time
from typing import Any, Iterable

import httpx
from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from ..services.tg_identity import resolve_bot_ingest_token, tg_anon_token
from ..services.tg_upload_flow import api_url as join_api_url

# --- Базовые адреса ---------------------------------------------------------
API_URL = (os.getenv("BOT_BACKEND_URL") or "http://backend:8000").rstrip("/")
#: Публичный адрес сайта для ссылок из бота (env `PUBLIC_WEB_URL`, без импорта `app.config`).
PUBLIC_WEB_URL = (os.getenv("PUBLIC_WEB_URL") or "http://localhost:5173").rstrip("/")

#: Лимит Telegram на длину текста сообщения — держим запас.
MAX_MESSAGE_CHARS = 4000
#: Лимит Bot API на `callback_data`.
MAX_CALLBACK_BYTES = 64
#: Файлы больше этого размера в чат не отправляем (Bot API позволяет ~50 МБ).
MAX_DOWNLOAD_BYTES = 45 * 1024 * 1024

DEFAULT_TIMEOUT = 30.0
AI_TIMEOUT = 180.0
DOWNLOAD_TIMEOUT = 240.0

#: Общий TTL-кэш списка институтов для хелперов форматирования бота (W2-05 / И14).
_INSTITUTES_CACHE: tuple[float, list[dict]] = (0.0, [])
_INSTITUTES_CACHE_TTL = 120.0


async def get_institutes_cached(user_id: int | None = None) -> list[dict]:
    """Возвращает кэшированный список институтов из `/structure/institutes`."""
    global _INSTITUTES_CACHE
    now = time.monotonic()
    if _INSTITUTES_CACHE[1] and (now - _INSTITUTES_CACHE[0]) < _INSTITUTES_CACHE_TTL:
        return _INSTITUTES_CACHE[1]
    try:
        resp = await api_get("/structure/institutes", user_id=user_id)
        data = resp.json() if resp.status_code == 200 else []
    except Exception:  # noqa: BLE001
        data = []
    if isinstance(data, list) and data:
        _INSTITUTES_CACHE = (now, data)
        return data
    return _INSTITUTES_CACHE[1]


def format_institute_label(
    inst_id: int | None,
    institutes: Iterable[dict] | None = None,
    *,
    with_name: bool = False,
) -> str:
    """Человекочитаемая подпись института/ПИШ по справочнику (W2-05: НИКОГДА не сырой PK).

    Для `kind == 'school'` или `number == 14` возвращает `ПИШ (№14)` вместо `Институт №13`.
    """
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
        return f"Институт" if int(inst_id) == 13 else f"Институт №{int(inst_id)}"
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

# --- Кнопки постоянного нижнего меню ---------------------------------------
BTN_TREE = "🌳 Дерево МАИ"
BTN_LIBRARY = "📚 Библиотека"
BTN_AI = "🤖 ИИ-поиск"
BTN_TEACHERS = "👨‍🏫 Преподаватели"
BTN_FORUM = "💬 Форум"
BTN_UPLOAD = "➕ Загрузить"
BTN_CABINET = "🎓 Кабинет"
BTN_SEARCH = "🔍 Поиск"

MAIN_MENU_BUTTONS: tuple[str, ...] = (
    BTN_TREE,
    BTN_LIBRARY,
    BTN_AI,
    BTN_TEACHERS,
    BTN_FORUM,
    BTN_UPLOAD,
    BTN_CABINET,
    BTN_SEARCH,
)

#: Команды меню Telegram (`bot.set_my_commands` при старте).
BOT_COMMANDS: tuple[tuple[str, str], ...] = (
    ("start", "Главное меню"),
    ("tree", "Дерево МАИ"),
    ("library", "Библиотека материалов"),
    ("ai", "ИИ-поиск по базе знаний"),
    ("teachers", "Преподаватели и отзывы"),
    ("forum", "Студенческий форум"),
    ("upload", "Загрузить материал"),
    ("cabinet", "Моя группа и избранное"),
    ("settings", "Настройки загрузки"),
    ("cancel", "Отменить текущее действие"),
)

#: Callback общих кнопок (префикс `cb:` + действие).
MENU_CALLBACK = "cb:menu"
#: `fsm_cancel` уже обрабатывается в `bot.py` (сброс FSM + главное меню).
CANCEL_CALLBACK = "fsm_cancel"

# --- Типы материалов и причины жалоб ---------------------------------------
TYPE_CODES: dict[str, str | None] = {
    "a": None,
    "l": "lecture",
    "b": "lab",
    "t": "test",
    "e": "exam",
    "r": "report",
    "h": "homework",
    "c": "coursework",
    "o": "other",
}
TYPE_LABELS: dict[str, str] = {
    "lecture": "📖 Лекция",
    "lab": "🧪 Лабораторная",
    "test": "📝 Тест",
    "exam": "🎓 Экзамен",
    "report": "📊 Реферат",
    "homework": "🏠 Домашняя работа",
    "coursework": "📐 Курсовая",
    "other": "📦 Другое",
}
TYPE_CODE_BY_NAME: dict[str, str] = {
    "lecture": "l",
    "lab": "b",
    "test": "t",
    "exam": "e",
    "report": "r",
    "homework": "h",
    "coursework": "c",
    "other": "o",
}

#: Короткий код причины жалобы → категория `POST /reports`.
REPORT_REASONS: tuple[tuple[str, str], ...] = (
    ("brk", "📦 Битый файл"),
    ("wrg", "🏷 Неверный предмет"),
    ("trs", "🗑 Спам/мусор"),
    ("pii", "🔒 Личные данные"),
)
REPORT_CATEGORY_BY_CODE: dict[str, str] = {
    "brk": "broken_file",
    "wrg": "wrong_meta",
    "trs": "trash",
    "pii": "pii",
}


def type_code(value: str | None) -> str:
    """`lecture` → `l` (или `a` для «все типы»)."""
    return TYPE_CODE_BY_NAME.get(str(value or ""), "a")


def type_from_code(code: str | None) -> str | None:
    """`l` → `lecture` (или `None` для «все типы»)."""
    return TYPE_CODES.get(str(code or "a"), None)


def type_name(value: str | None) -> str:
    """Человеческая подпись типа материала."""
    return TYPE_LABELS.get(str(value or ""), str(value or "Другое"))


# --- Экранирование и обрезка ------------------------------------------------
def esc(value: Any) -> str:
    """Безопасный HTML: `<`, `>`, `&`, кавычки никогда не ломают `parse_mode`."""
    return html.escape(str("" if value is None else value), quote=True)


def clean_text(value: Any) -> str:
    """Строка без NUL-символов."""
    return str("" if value is None else value).replace("\x00", "")


def clip(value: Any, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Обрезка текста до лимита Telegram с многоточием."""
    text = clean_text(value)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def clip_field(value: Any, limit: int) -> str:
    """Обрезка одного поля ПЕРЕД экранированием (чтобы не резать HTML-сущности)."""
    text = clean_text(value).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def split_html_safe(text: str, limit: int = 3700) -> list[str]:
    """Режет уже экранированный HTML на куски ≤ limit, не разрывая `&...;`."""
    body = clean_text(text)
    if len(body) <= limit:
        return [body]
    chunks: list[str] = []
    remaining = body
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        piece = remaining[:cut]
        amp = piece.rfind("&")
        if amp != -1 and ";" not in piece[amp:]:
            cut = amp if amp > 0 else cut
            piece = remaining[:cut]
        chunks.append(piece.rstrip())
        remaining = remaining[cut:].lstrip("\n ")
    if remaining:
        chunks.append(remaining)
    return chunks or [""]


def fmt_size(size: Any) -> str:
    """Размер файла по-человечески: `1.2 МБ` / `512 КБ`."""
    try:
        value = int(size or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "—"
    if value < 1024:
        return f"{value} Б"
    if value < 1024 * 1024:
        return f"{max(1, round(value / 1024))} КБ"
    return f"{value / (1024 * 1024):.1f} МБ"


def fmt_date(value: Any, *, with_time: bool = False) -> str:
    """`2026-12-16T12:34:56+00:00` → `2026-12-16` (или с `HH:MM`)."""
    text = clean_text(value).strip()
    if not text:
        return ""
    if "T" in text:
        date_part, time_part = text.split("T", 1)
        return f"{date_part} {time_part[:5]}" if with_time else date_part
    return text[:16] if with_time else text[:10]


# --- Клавиатуры -------------------------------------------------------------
def kb(rows: Iterable[Iterable[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Инлайн-клавиатура без пустых рядов."""
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows if row])


def btn(text: str, callback_data: str) -> InlineKeyboardButton:
    """Кнопка с проверкой лимита `callback_data` ≤ 64 байт."""
    data = str(callback_data)
    raw = data.encode("utf-8")
    if len(raw) > MAX_CALLBACK_BYTES:
        logging.warning("callback_data длиннее 64 байт: %s", data[:80])
        data = raw[:MAX_CALLBACK_BYTES].decode("utf-8", "ignore")
    return InlineKeyboardButton(text=str(text)[:64] or "•", callback_data=data)


def url_btn(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=str(text)[:64], url=str(url))


def menu_row() -> list[InlineKeyboardButton]:
    """Ряд с кнопкой «🏠 Главное меню»."""
    return [btn("🏠 Главное меню", MENU_CALLBACK)]


def cancel_row() -> list[InlineKeyboardButton]:
    """Ряд с кнопкой «❌ Отмена» (общий `fsm_cancel` из `bot.py`)."""
    return [btn("❌ Отмена", CANCEL_CALLBACK)]


def cancel_keyboard() -> InlineKeyboardMarkup:
    return kb([cancel_row()])


def pager_row(prefix: str, page: int, pages: int, extra: str = "") -> list[InlineKeyboardButton]:
    """Ряд пагинации: `⬅️ | стр. X/Y | ➡️` (callback `prefix<page><extra>`)."""
    pages = max(1, int(pages))
    page = min(max(1, int(page)), pages)
    row: list[InlineKeyboardButton] = []
    if page > 1:
        row.append(btn("⬅️", f"{prefix}{page - 1}{extra}"))
    row.append(btn(f"стр. {page}/{pages}", "cb:noop"))
    if page < pages:
        row.append(btn("➡️", f"{prefix}{page + 1}{extra}"))
    return row


def pager_custom(
    make_cb, page: int, pages: int
) -> list[InlineKeyboardButton]:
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


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Постоянное нижнее меню бота (4 ряда по 2 кнопки)."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_TREE), KeyboardButton(text=BTN_LIBRARY)],
            [KeyboardButton(text=BTN_AI), KeyboardButton(text=BTN_TEACHERS)],
            [KeyboardButton(text=BTN_FORUM), KeyboardButton(text=BTN_UPLOAD)],
            [KeyboardButton(text=BTN_CABINET), KeyboardButton(text=BTN_SEARCH)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Напишите название материала или вопрос…",
    )


# --- Детерминированный клиент Telegram-пользователя -------------------------
def user_cookie_token(user_id: Any) -> str:
    """Стабильный HMAC-солёный `anon_token` бота (W1-05 / P1-26).

    Бэкенд хранит sha256 от cookie: профиль, избранное, форум и лимиты каждого
    Telegram-пользователя изолированы друг от друга и не угадываются по `user_id`.
    """
    return tg_anon_token(user_id if user_id not in (None, "") else 0)


def user_cookie(user_id: Any) -> dict[str, str]:
    return {"anon_token": user_cookie_token(user_id)}


def md_to_tg_html(text: Any) -> str:
    """Безопасное преобразование простого Markdown ответа ИИ в Telegram HTML.

    Сначала экранируются ВСЕ спецсимволы `<`, `>`, `&`, затем преобразуются
    fenced code blocks, inline code, `**жирный**` и списки `- `.
    """
    raw = clean_text(text)
    if not raw:
        return ""
    safe = html.escape(raw, quote=True)

    # Защищаем блоки кода плейсхолдерами, чтобы не трогать разметку внутри них.
    placeholders: list[str] = []

    def _stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x00CODE{idx}\x00"

    def _replace_fence(match: re.Match[str]) -> str:
        inner = match.group(1)
        if "\n" in inner:
            first, rest = inner.split("\n", 1)
            if re.fullmatch(r"[a-zA-Z0-9_+-]{1,20}", first.strip()):
                inner = rest
        return _stash(f"<pre>{inner.strip()}</pre>")

    safe = re.sub(r"```([\s\S]*?)```", _replace_fence, safe)
    safe = re.sub(r"`([^`\n]+)`", lambda m: _stash(f"<code>{m.group(1)}</code>"), safe)
    safe = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", safe)
    safe = re.sub(r"(?m)^-\s+", "• ", safe)

    for idx, fragment in enumerate(placeholders):
        safe = safe.replace(f"\x00CODE{idx}\x00", fragment)
    return safe


def tma_web_app_url(path: str = "/") -> str | None:
    """Возвращает HTTPS-URL для кнопки Telegram Mini App (`WebAppInfo`) или `None`.

    В dev (`http://localhost:5173`) или при `ENABLE_TMA=false` возвращает `None`,
    чтобы Bot API не падал с ошибкой `Web App URL must use HTTPS`.
    """
    from urllib.parse import urlparse

    enabled = (os.getenv("ENABLE_TMA") or "true").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    base = (os.getenv("PUBLIC_WEB_URL") or "").strip().rstrip("/")
    if not base.startswith("https://"):
        return None
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0"):
        return None
    suffix = path if path.startswith("/") else f"/{path}"
    return f"{base}{suffix}"


def webapp_btn(text: str, path: str = "/") -> InlineKeyboardButton | None:
    """Inline-кнопка открытия Telegram Mini App (если задан HTTPS `PUBLIC_WEB_URL`)."""
    from aiogram.types import WebAppInfo

    url = tma_web_app_url(path)
    if not url:
        return None
    return InlineKeyboardButton(text=str(text)[:64], web_app=WebAppInfo(url=url))


def user_pseudo_ip(user_id: Any) -> str:
    """Псевдо-IP из `telegram_user_id` для изоляции per-IP лимитов бэкенда.

    Контейнер `bot` — доверенный прокси (`TRUSTED_PROXIES`), поэтому бэкенд берёт
    адрес из `X-Forwarded-For`. Диапазон `198.18.0.0/15` не входит в доверенные
    сети — значение возвращается как есть и становится отдельным ключом `rl:*`.
    """
    digest = hashlib.sha256(f"mai-svalka-tg:{user_id}".encode()).digest()
    return f"198.{18 + (digest[2] & 1)}.{digest[0]}.{digest[1]}"


def tg_headers(user_id: Any) -> dict[str, str]:
    """Заголовки запроса бота к `backend` (изоляция лимитов + доверенная миграция HMAC)."""
    if user_id in (None, ""):
        return {}
    headers = {
        "X-TG-User-Id": str(user_id),
        "X-Forwarded-For": user_pseudo_ip(user_id),
    }
    bot_token, _is_fb, _err = resolve_bot_ingest_token()
    if bot_token:
        headers["X-Bot-Token"] = bot_token
    return headers


def user_id_from_message(message: types.Message) -> int:
    return int(getattr(getattr(message, "from_user", None), "id", None) or 0)


def user_id_from_callback(callback: types.CallbackQuery) -> int:
    return int(getattr(getattr(callback, "from_user", None), "id", None) or 0)


# --- HTTP-клиент к backend --------------------------------------------------
def build_api_url(path: str) -> str:
    return join_api_url(API_URL, path)


async def api_call(
    method: str,
    path: str,
    *,
    user_id: Any = None,
    params: dict | None = None,
    json: Any = None,
    data: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Запрос к внутреннему HTTP API `backend` от имени Telegram-пользователя."""
    request_headers = tg_headers(user_id)
    if headers:
        request_headers.update(headers)
    from ..http_clients import use_async_http_client

    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=timeout,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": timeout} if is_pooled else {}
        return await client.request(
            method,
            build_api_url(path),
            params=params,
            json=json,
            data=data,
            headers=request_headers,
            cookies=user_cookie(user_id) if user_id not in (None, "") else None,
            **req_kwargs,
        )


async def api_get(
    path: str, *, user_id: Any = None, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT
) -> httpx.Response:
    return await api_call("GET", path, user_id=user_id, params=params, timeout=timeout)


async def api_post(
    path: str,
    *,
    user_id: Any = None,
    json: Any = None,
    params: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> httpx.Response:
    return await api_call("POST", path, user_id=user_id, json=json, params=params, timeout=timeout)


async def api_put(
    path: str, *, user_id: Any = None, json: Any = None, timeout: float = DEFAULT_TIMEOUT
) -> httpx.Response:
    return await api_call("PUT", path, user_id=user_id, json=json, timeout=timeout)


async def api_delete(
    path: str, *, user_id: Any = None, timeout: float = DEFAULT_TIMEOUT
) -> httpx.Response:
    return await api_call("DELETE", path, user_id=user_id, timeout=timeout)


# --- Разбор ошибок ----------------------------------------------------------
def response_detail(response: httpx.Response) -> str:
    """`detail` из JSON-ответа FastAPI или текст ответа (для сообщений в чат)."""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 — не JSON
        return clean_text(response.text)[:300]
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail[:300]
        if isinstance(detail, list):
            parts = []
            for item in detail[:3]:
                if isinstance(item, dict):
                    parts.append(str(item.get("msg") or item.get("loc") or item))
                else:
                    parts.append(str(item))
            return "; ".join(parts)[:300]
        if detail:
            return str(detail)[:300]
    return clean_text(response.text)[:300]


def retry_after_seconds(response: httpx.Response) -> int:
    try:
        return max(1, int(response.headers.get("retry-after") or 1))
    except (TypeError, ValueError):
        return 30


def http_error_text(response: httpx.Response, *, subject: str = "") -> str:
    """Понятное пользователю сообщение по HTTP-ошибке `backend`."""
    status = int(response.status_code)
    detail = esc(response_detail(response))
    prefix = f"{subject}: " if subject else ""
    if status == 404:
        return f"❌ {prefix}не найдено (возможно, запись скрыта модерацией)."
    if status == 409:
        return f"⚠️ {prefix}{detail or 'уже существует'}."
    if status == 422:
        return f"🚫 {prefix}отклонено — {detail or 'проверьте текст'}."
    if status == 429:
        wait = retry_after_seconds(response)
        minutes = max(1, (wait + 59) // 60)
        suffix = f" ({detail})" if detail else ""
        return f"⏳ Слишком часто. Попробуйте через {minutes} мин.{suffix}"
    if status >= 500:
        return f"❌ Сервер временно недоступен ({status}). Попробуйте позже."
    return f"❌ Ошибка {status}: {detail or 'неизвестная ошибка'}"


# --- Безопасные ответы/редактирование --------------------------------------
async def answer_callback(
    callback: types.CallbackQuery, text: str | None = None, *, alert: bool = False
) -> None:
    """`callback.answer()` с защитой от протухших callback-ов."""
    try:
        if text:
            await callback.answer(str(text)[:190], show_alert=alert)
        else:
            await callback.answer()
    except Exception:  # noqa: BLE001 — Telegram может отвергнуть устаревший callback
        pass


async def safe_edit(
    callback: types.CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Редактирует сообщение карточки, игнорируя `message is not modified`."""
    message = getattr(callback, "message", None)
    if message is None:
        return
    body = clip(text, MAX_MESSAGE_CHARS)
    try:
        await message.edit_text(
            body,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        try:
            await message.answer(
                body,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        except Exception:  # noqa: BLE001 — сообщение могли удалить
            logging.info("Не удалось обновить сообщение: %s", exc)
    except Exception as exc:  # noqa: BLE001 — сообщение могли удалить
        logging.info("Не удалось обновить сообщение: %s", exc)


async def send_html(
    message: types.Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Отправляет HTML-сообщение; при отказе Telegram повторяет как plain text."""
    body = clip(text, MAX_MESSAGE_CHARS)
    try:
        await message.answer(
            body,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        logging.warning("HTML-сообщение отклонено Telegram (%s) — шлём как текст", exc)
        plain = re.sub(r"<[^>]+>", "", body)[:MAX_MESSAGE_CHARS]
        await message.answer(plain, reply_markup=reply_markup, disable_web_page_preview=True)


async def send_text(
    message: types.Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Обычный текст (без HTML)."""
    await message.answer(clip(text, MAX_MESSAGE_CHARS), reply_markup=reply_markup)


def is_menu_button(text: Any) -> bool:
    """Текст совпадает с кнопкой постоянного нижнего меню?"""
    return clean_text(text).strip() in MAIN_MENU_BUTTONS


# --- Общий роутер: «🏠 Главное меню» и пустые callback-и --------------------
router = Router(name="common")


@router.callback_query(F.data == "cb:noop")
async def noop_callback(callback: types.CallbackQuery) -> None:
    """Кнопка-счётчик страниц (`стр. X/Y`) — просто гасим «крутилку»."""
    await answer_callback(callback)


@router.callback_query(F.data == MENU_CALLBACK)
async def menu_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """«🏠 Главное меню» из любой карточки: сброс FSM + нижнее меню."""
    await state.clear()
    await answer_callback(callback)
    message = getattr(callback, "message", None)
    if message is not None:
        await message.answer(
            "🏠 Главное меню. Выберите раздел на клавиатуре ниже.",
            reply_markup=get_main_keyboard(),
        )


__all__ = [
    "AI_TIMEOUT",
    "API_URL",
    "BOT_COMMANDS",
    "BTN_AI",
    "BTN_CABINET",
    "BTN_FORUM",
    "BTN_LIBRARY",
    "BTN_SEARCH",
    "BTN_TEACHERS",
    "BTN_TREE",
    "BTN_UPLOAD",
    "CANCEL_CALLBACK",
    "DEFAULT_TIMEOUT",
    "DOWNLOAD_TIMEOUT",
    "MAIN_MENU_BUTTONS",
    "MAX_CALLBACK_BYTES",
    "MAX_DOWNLOAD_BYTES",
    "MAX_MESSAGE_CHARS",
    "MENU_CALLBACK",
    "PUBLIC_WEB_URL",
    "REPORT_CATEGORY_BY_CODE",
    "REPORT_REASONS",
    "TYPE_CODES",
    "TYPE_CODE_BY_NAME",
    "TYPE_LABELS",
    "answer_callback",
    "api_call",
    "api_delete",
    "api_get",
    "api_post",
    "api_put",
    "btn",
    "build_api_url",
    "cancel_keyboard",
    "cancel_row",
    "clean_text",
    "clip",
    "clip_field",
    "esc",
    "fmt_date",
    "fmt_size",
    "get_main_keyboard",
    "http_error_text",
    "is_menu_button",
    "kb",
    "menu_callback",
    "menu_row",
    "noop_callback",
    "pager_custom",
    "pager_row",
    "response_detail",
    "router",
    "retry_after_seconds",
    "safe_edit",
    "send_html",
    "send_text",
    "split_html_safe",
    "tg_headers",
    "type_code",
    "type_from_code",
    "type_name",
    "url_btn",
    "user_cookie",
    "user_cookie_token",
    "user_id_from_callback",
    "user_id_from_message",
    "user_pseudo_ip",
]

