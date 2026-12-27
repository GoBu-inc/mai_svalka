"""Общие помощники, HTTP-клиент, навигационный стек и базовый роутер бота (Фаза F.5)."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar, Token
import hashlib
import logging
import os
import time
from typing import Any, Awaitable, Callable

import httpx
from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext

from ..services.tg_identity import resolve_bot_ingest_token, tg_anon_token
from ..services.tg_upload_flow import api_url as join_api_url
from . import html_formatter as _fmt
from . import keyboards as _kb
from .html_formatter import (  # noqa: F401
    MAX_MESSAGE_CHARS, MAX_TELEGRAM_TEXT, clean_text, clip, clip_field, esc,
    fmt_date, fmt_size, latex_to_unicode, md_to_tg_html, safe_edit,
    sanitize_display_text, send_html, send_text, split_html_safe, strip_html_tags,
)
from .keyboards import (  # noqa: F401
    BTN_AI, BTN_CABINET, BTN_FORUM, BTN_LIBRARY, BTN_TEACHERS, BTN_TREE, BTN_UPLOAD,
    CANCEL_CALLBACK, MAIN_MENU_BUTTONS, MAX_CALLBACK_BYTES, MENU_CALLBACK,
    NAV_BACK_CALLBACK, back_row, btn, cancel_keyboard, cancel_row,
    format_institute_label, format_institute_short, get_main_keyboard, kb,
    menu_row, pager_custom, pager_row, tma_web_app_url, url_btn, webapp_btn,
)

logger = logging.getLogger(__name__)

# --- Базовые адреса и лимиты ------------------------------------------------
API_URL = (os.getenv("BOT_BACKEND_URL") or "http://backend:8000").rstrip("/")
PUBLIC_WEB_URL = (os.getenv("PUBLIC_WEB_URL") or "http://localhost:5173").rstrip("/")
MAX_DOWNLOAD_BYTES = 45 * 1024 * 1024
DEFAULT_TIMEOUT = 30.0
AI_TIMEOUT = 180.0
DOWNLOAD_TIMEOUT = 240.0

#: Ограничение одновременных скачиваний/отгрузок файлов между ботом, backend и Telegram.
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(2)

NAV_BACK_FALLBACK = "lb:p:1:0:0:0:a:c"
BTN_SEARCH = "🔍 Поиск"  # совместимость до обновления menu_and_filters в Потоке A

_INSTITUTES_CACHE: tuple[float, list[dict]] = (0.0, [])
_INSTITUTES_CACHE_TTL = 120.0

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

TYPE_CODES: dict[str, str | None] = {
    "a": None, "l": "lecture", "b": "lab", "t": "test", "e": "exam",
    "r": "report", "h": "homework", "c": "coursework", "o": "other",
}
TYPE_LABELS: dict[str, str] = {
    "lecture": "📖 Лекция", "lab": "🧪 Лабораторная", "test": "📝 Тест",
    "exam": "🎓 Экзамен", "report": "📊 Реферат", "homework": "🏠 Домашняя работа",
    "coursework": "📐 Курсовая", "other": "📦 Другое",
}
TYPE_CODE_BY_NAME: dict[str, str] = {
    "lecture": "l", "lab": "b", "test": "t", "exam": "e",
    "report": "r", "homework": "h", "coursework": "c", "other": "o",
}

REPORT_REASONS: tuple[tuple[str, str], ...] = (
    ("brk", "📦 Битый файл"), ("wrg", "🏷 Неверный предмет"),
    ("trs", "🗑 Спам/мусор"), ("pii", "🔒 Личные данные"),
)
REPORT_CATEGORY_BY_CODE: dict[str, str] = {
    "brk": "broken_file", "wrg": "wrong_meta", "trs": "trash", "pii": "pii",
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


# --- Трекинг отвеченных CallbackQuery без мутации frozen-модели -------------
_ANSWERED_CALLBACKS: ContextVar[set[str] | None] = ContextVar("bot_answered_callbacks", default=None)


def begin_callback_tracking() -> tuple[Token[set[str] | None], set[str]]:
    """Открывает контекст отслеживания ответов `CallbackQuery` для одного апдейта."""
    bucket: set[str] = set()
    return _ANSWERED_CALLBACKS.set(bucket), bucket


def end_callback_tracking(token: Token[set[str] | None]) -> None:
    """Закрывает контекст отслеживания `CallbackQuery`."""
    _ANSWERED_CALLBACKS.reset(token)


def mark_callback_answered(cb_id: Any) -> None:
    """Отмечает `callback_query.id` как уже отвеченный в текущем контексте."""
    bucket = _ANSWERED_CALLBACKS.get()
    if bucket is not None and cb_id not in (None, ""):
        bucket.add(str(cb_id))


def is_callback_answered(cb_id: Any) -> bool:
    """Проверяет, был ли уже дан ответ на данный `callback_query.id`."""
    bucket = _ANSWERED_CALLBACKS.get()
    return bucket is not None and cb_id not in (None, "") and str(cb_id) in bucket


async def answer_callback(
    callback: types.CallbackQuery, text: str | None = None, *, alert: bool = False
) -> None:
    """`callback.answer()` с трекингом ответа и защитой от протухших callback-ов."""
    mark_callback_answered(getattr(callback, "id", None))
    try:
        if text:
            await callback.answer(str(text)[:190], show_alert=alert)
        else:
            await callback.answer()
    except Exception:  # noqa: BLE001 — Telegram может отвергнуть устаревший callback
        pass


# --- Идентификация и HTTP-клиент к backend ---------------------------------
def user_cookie_token(user_id: Any) -> str:
    """Стабильный HMAC-солёный `anon_token` бота (W1-05)."""
    return tg_anon_token(user_id if user_id not in (None, "") else 0)


def user_cookie(user_id: Any) -> dict[str, str]:
    return {"anon_token": user_cookie_token(user_id)}


def user_pseudo_ip(user_id: Any) -> str:
    """Псевдо-IP из `telegram_user_id` для изоляции per-IP лимитов backend."""
    digest = hashlib.sha256(f"mai-svalka-tg:{user_id}".encode()).digest()
    return f"198.{18 + (digest[2] & 1)}.{digest[0]}.{digest[1]}"


def internal_bot_headers(user_id: Any = None) -> dict[str, str]:
    """Заголовки для `/internal/bot/*`: всегда содержат `X-Bot-Token`."""
    headers: dict[str, str] = {}
    bot_token, _is_fb, _err = resolve_bot_ingest_token()
    if bot_token:
        headers["X-Bot-Token"] = bot_token
    if user_id not in (None, ""):
        headers["X-TG-User-Id"] = str(user_id)
        headers["X-Forwarded-For"] = user_pseudo_ip(user_id)
    return headers


def tg_headers(user_id: Any) -> dict[str, str]:
    """Заголовки запроса бота к `backend` от имени конкретного пользователя."""
    return internal_bot_headers(user_id) if user_id not in (None, "") else {}


def user_id_from_message(message: types.Message) -> int:
    return int(getattr(getattr(message, "from_user", None), "id", None) or 0)


def user_id_from_callback(callback: types.CallbackQuery) -> int:
    return int(getattr(getattr(callback, "from_user", None), "id", None) or 0)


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
        "bot_backend", client_cls=httpx.AsyncClient, trust_env=False, timeout=timeout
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
    path: str, *, user_id: Any = None, json: Any = None, params: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> httpx.Response:
    return await api_call("POST", path, user_id=user_id, json=json, params=params, timeout=timeout)


async def api_put(
    path: str, *, user_id: Any = None, json: Any = None, timeout: float = DEFAULT_TIMEOUT
) -> httpx.Response:
    return await api_call("PUT", path, user_id=user_id, json=json, timeout=timeout)


async def api_patch(
    path: str, *, user_id: Any = None, json: Any = None,
    headers: dict[str, str] | None = None, timeout: float = DEFAULT_TIMEOUT,
) -> httpx.Response:
    return await api_call("PATCH", path, user_id=user_id, json=json, headers=headers, timeout=timeout)


async def api_delete(
    path: str, *, user_id: Any = None, timeout: float = DEFAULT_TIMEOUT
) -> httpx.Response:
    return await api_call("DELETE", path, user_id=user_id, timeout=timeout)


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


# --- Разбор HTTP-ошибок -----------------------------------------------------
def response_detail(response: httpx.Response) -> str:
    """`detail` из JSON-ответа FastAPI или фрагмент текста ответа."""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        return clean_text(response.text)[:300]
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail[:300]
        if isinstance(detail, list):
            parts = [
                str(item.get("msg") or item.get("loc") or item) if isinstance(item, dict) else str(item)
                for item in detail[:3]
            ]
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
    """Понятное пользователю сообщение по HTTP-ошибке `backend` (вкл. `451`)."""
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
        minutes = max(1, (retry_after_seconds(response) + 59) // 60)
        suffix = f" ({detail})" if detail else ""
        return f"⏳ Слишком часто. Попробуйте через {minutes} мин.{suffix}"
    if status == 451:
        return f"🚫 {prefix}материал заблокирован по требованию правообладателя (451)."
    if status >= 500:
        return f"❌ Сервер временно недоступен ({status}). Попробуйте позже."
    return f"❌ Ошибка {status}: {detail or 'неизвестная ошибка'}"


def is_menu_button(text: Any) -> bool:
    """Текст совпадает с кнопкой постоянного нижнего меню?"""
    cleaned = clean_text(text).strip()
    return cleaned in MAIN_MENU_BUTTONS or cleaned == BTN_SEARCH


# --- Стек навигации (nav_stack) и общий роутер -----------------------------
_NAV_HANDLERS: dict[str, Callable[[types.CallbackQuery, FSMContext, str], Awaitable[Any]]] = {}


def register_nav_handler(
    prefix: str, handler: Callable[[types.CallbackQuery, FSMContext, str], Awaitable[Any]]
) -> None:
    """Регистрирует обработчик возврата по префиксу callback для `nav:back`."""
    _NAV_HANDLERS[str(prefix)] = handler


async def push_nav(state: FSMContext, cb: str, *, max_depth: int = 5) -> None:
    """Сохраняет целевой callback в стек возврата `state.data['nav_stack']`."""
    target = str(cb or "").strip()
    if not target:
        return
    data = await state.get_data()
    stack = [str(item) for item in (data.get("nav_stack") or []) if item]
    if stack and stack[-1] == target:
        return
    stack.append(target)
    await state.update_data(nav_stack=stack[-max(1, int(max_depth)) :])


async def pop_nav(state: FSMContext, fallback: str = NAV_BACK_FALLBACK) -> str:
    """Извлекает предыдущий callback из стека возврата (или возвращает `fallback`)."""
    data = await state.get_data()
    stack = [str(item) for item in (data.get("nav_stack") or []) if item]
    if not stack:
        return fallback
    target = stack.pop()
    await state.update_data(nav_stack=stack)
    return target or fallback


def _hub_keyboard():
    rows = []
    tma_btn = webapp_btn("📱 Открыть STUDENT DUMP", "/")
    if tma_btn is not None:
        rows.append([tma_btn])
    rows.append([btn(BTN_LIBRARY, "lb:p:1:0:0:0:a:c"), btn(BTN_TREE, "tr:i")])
    rows.append([btn(BTN_AI, "ai:open"), btn(BTN_TEACHERS, "tc:l:1")])
    rows.append([btn(BTN_FORUM, "fr:l:1"), btn(BTN_CABINET, "cb:home")])
    return kb(rows)


router = Router(name="common")


@router.callback_query(F.data == "cb:noop")
async def noop_callback(callback: types.CallbackQuery) -> None:
    """Пустой callback-счётчик — просто гасим индикатор загрузки."""
    await answer_callback(callback)


@router.callback_query(F.data == MENU_CALLBACK)
async def menu_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """«🏠 Главное меню»: сброс FSM + компактный хаб STUDENT DUMP."""
    await state.clear()
    await answer_callback(callback)
    hub_text = (
        "🎓 <b>STUDENT DUMP</b> — главное меню\n"
        "Выберите раздел ниже или введите предмет, преподавателя, шифр группы или вопрос."
    )
    hub_markup = _hub_keyboard()
    message = getattr(callback, "message", None)
    if message is None:
        return
    if getattr(message, "text", None):
        try:
            await message.edit_text(
                hub_text, parse_mode="HTML", reply_markup=hub_markup, disable_web_page_preview=True,
            )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
        except Exception:  # noqa: BLE001
            pass
    await message.answer(
        "🏠 Главное меню STUDENT DUMP. Выберите раздел на клавиатуре ниже.",
        reply_markup=get_main_keyboard(),
    )


@router.callback_query(F.data == NAV_BACK_CALLBACK)
async def nav_back_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Возврат к предыдущему экрану через `nav_stack` (с fallback в Библиотеку)."""
    target_cb = await pop_nav(state, fallback=NAV_BACK_FALLBACK)
    for prefix, handler in sorted(_NAV_HANDLERS.items(), key=lambda kv: len(kv[0]), reverse=True):
        if target_cb.startswith(prefix):
            await handler(callback, state, target_cb)
            return
    if target_cb != NAV_BACK_FALLBACK:
        for prefix, handler in sorted(_NAV_HANDLERS.items(), key=lambda kv: len(kv[0]), reverse=True):
            if NAV_BACK_FALLBACK.startswith(prefix):
                await handler(callback, state, NAV_BACK_FALLBACK)
                return
    await menu_callback(callback, state)


__all__ = [
    *_fmt.__all__, *_kb.__all__,
    "AI_TIMEOUT", "API_URL", "BOT_COMMANDS", "BTN_SEARCH", "DEFAULT_TIMEOUT",
    "DOWNLOAD_SEMAPHORE", "DOWNLOAD_TIMEOUT", "MAX_DOWNLOAD_BYTES", "NAV_BACK_FALLBACK",
    "PUBLIC_WEB_URL", "REPORT_CATEGORY_BY_CODE", "REPORT_REASONS", "TYPE_CODES",
    "TYPE_CODE_BY_NAME", "TYPE_LABELS", "answer_callback", "api_call", "api_delete",
    "api_get", "api_patch", "api_post", "api_put", "begin_callback_tracking",
    "build_api_url", "end_callback_tracking", "get_institutes_cached", "http_error_text",
    "internal_bot_headers", "is_callback_answered", "is_menu_button", "mark_callback_answered",
    "menu_callback", "nav_back_callback", "noop_callback", "pop_nav", "push_nav",
    "register_nav_handler", "response_detail", "retry_after_seconds", "router", "tg_headers",
    "type_code", "type_from_code", "type_name", "user_cookie", "user_cookie_token",
    "user_id_from_callback", "user_id_from_message", "user_pseudo_ip",
]
