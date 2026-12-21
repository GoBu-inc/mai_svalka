import asyncio
import html
import os
import logging
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher, Router, types, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    FSInputFile,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from .http_clients import close_async_http_clients, use_async_http_client
from .services import tg_upload_flow as flow
from .services import discovery_view
from .services.search_guard import guard_bot_query
from .services.tg_identity import resolve_bot_ingest_token
from .services.throttle import ChatThrottle
from .services.moderation_view import (
    callback_data,
    format_card,
    moderation_keyboard,
    parse_callback,
    subject_keyboard,
    teacher_keyboard,
)
# Пакет F2: разделы-двойники сайта (каждый — отдельный aiogram.Router).
from .bot_routers import common as bot_common
from .bot_routers import tree as tree_section
from .bot_routers import library as library_section
from .bot_routers import teachers as teachers_section
from .bot_routers import ai_search as ai_section
from .bot_routers import forum as forum_section
from .bot_routers import cabinet as cabinet_section
from .bot_routers import storage as bot_storage

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
API_URL = (os.getenv("BOT_BACKEND_URL") or "http://backend:8000").rstrip("/")
# H-6: базовый адрес сайта для ссылок в ответах бота (env `PUBLIC_WEB_URL`, без импорта `app.config`).
PUBLIC_WEB_URL = (os.getenv("PUBLIC_WEB_URL") or "http://localhost:5173").rstrip("/")
# H-1: прокси опционален — пусто означает прямое подключение к api.telegram.org.
TG_PROXY = (os.getenv("TG_PROXY") or "").strip()

# --- Фаза 3: полуавтоматическая модерация Telegram-материалов ---
# Куда отправлять карточки (0 = модерация в боте выключена).
TG_ADMIN_CHAT_ID = int(os.getenv("TG_ADMIN_CHAT_ID") or 0)


def _parse_admin_user_ids(raw: str | None) -> frozenset[int]:
    result: set[int] = set()
    for part in str(raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        try:
            result.add(int(token))
        except ValueError:
            logging.warning("TG_ADMIN_USER_IDS: игнорируется некорректный ID %r", token)
    return frozenset(result)


# W1-05 (P3-04): опциональный белый список user_id админов внутри группового админ-чата.
TG_ADMIN_USER_IDS = _parse_admin_user_ids(os.getenv("TG_ADMIN_USER_IDS"))
MODERATION_POLL_SECONDS = max(10, int(os.getenv("TG_MODERATION_POLL_SECONDS") or 30))
MODERATION_BATCH = 5
# Общий том с tg_collector: файл для карточки берём с диска, а не из Telegram.
TG_STAGING_DIR = os.getenv("TG_STAGING_DIR", "/staging")
# Если в окружении задан ADMIN_API_TOKEN — передаём его в админские ручки.
ADMIN_API_TOKEN = os.getenv("ADMIN_API_TOKEN", "")

logging.basicConfig(level=logging.INFO)
# H-1: без мёртвого SOCKS5-прокси по умолчанию. Если TG_PROXY задан — используем.
_session = AiohttpSession(proxy=TG_PROXY) if TG_PROXY else AiohttpSession()
bot = Bot(token=BOT_TOKEN, session=_session)
dp = Dispatcher(storage=bot_storage.BackendHttpStorage())
_BACKGROUND_TASKS: list[asyncio.Task] = []
_ADMIN_DENY_TEXT = "⛔ Команда доступна только администратору."
_MAX_ALBUM_BUFFERS = 50
_ALBUM_TTL_SECONDS = 60.0
_MAX_MOD_FILE_BYTES = 50 * 1024 * 1024
_DIGEST_STATE_KEY = "digest:last_sent_at"
_SEEN_REPORTS_STATE_KEY = "reports:seen_ids"
_SEEN_REPORTS_MAX = 500
_STATE_TTL_WEEK = 7 * 86_400


def _user_cookie(message: types.Message) -> dict[str, str]:
    """Стабильный HMAC-солёный `anon_token` бота из `from_user.id` (W1-05 / P1-26)."""
    user_id = getattr(getattr(message, "from_user", None), "id", None) or 0
    return bot_common.user_cookie(user_id)

# --- Состояния ---
class UploadStates(StatesGroup):
    waiting_for_file = State()
    waiting_for_title = State()
    waiting_for_discipline = State()
    waiting_for_type = State()


class FilterStates(StatesGroup):
    waiting_for_discipline = State()
    waiting_for_teacher = State()
    waiting_for_institute = State()


class ModerationStates(StatesGroup):
    """Уточнение предмета/преподавателя для карточки из Telegram."""

    waiting_subject = State()
    waiting_teacher = State()

FILTER_MAP = {
    "🌐 Все": "all",
    "🧪 Лабы": "lab",
    "📖 Лекции": "lecture",
    "📝 Тесты": "test"
}

def get_main_keyboard():
    """Постоянное нижнее меню (Пакет F2): 8 разделов-двойников сайта."""
    return bot_common.get_main_keyboard()

def get_filter_keyboard(data: dict):
    """Создает меню фильтров с отображением текущих значений."""
    disc = data.get("f_discipline", "Любой")
    teacher = data.get("f_teacher", "Любой")
    inst = data.get("f_institute", "Любая")
    course = data.get("f_course", "Любой")
    
    kb = [
        [InlineKeyboardButton(text=f"Предмет: {disc}", callback_data="set_f_discipline")],
        [InlineKeyboardButton(text=f"Преподаватель: {teacher}", callback_data="set_f_teacher")],
        [InlineKeyboardButton(text=f"Кафедра: {inst}", callback_data="set_f_institute")],
        [InlineKeyboardButton(text=f"Курс: {course}", callback_data="set_f_course")],
        [InlineKeyboardButton(text="❌ Сбросить фильтры", callback_data="reset_filters")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_course_keyboard():
    kb = [
        [InlineKeyboardButton(text="1", callback_data="c_1"), InlineKeyboardButton(text="2", callback_data="c_2"), InlineKeyboardButton(text="3", callback_data="c_3")],
        [InlineKeyboardButton(text="4", callback_data="c_4"), InlineKeyboardButton(text="5", callback_data="c_5"), InlineKeyboardButton(text="6", callback_data="c_6")],
        [InlineKeyboardButton(text="Назад", callback_data="back_to_filters")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_type_keyboard():
    kb = [
        [InlineKeyboardButton(text="Лабораторная", callback_data="type_lab")],
        [InlineKeyboardButton(text="Лекция", callback_data="type_lecture")],
        [InlineKeyboardButton(text="Тест", callback_data="type_test")],
        [InlineKeyboardButton(text="Отмена", callback_data="cancel_upload")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)

# --- UGC: мгновенная загрузка файлов и фото (5 слоёв защиты на backend) ------
# Тот же пайплайн, что у сайта: лимиты, magic bytes, дедуп (sha256+dHash),
# санитайзер ПДн и карантин `pending`. Бот только скачивает файл и показывает
# понятный статус.
UGC_BOT_TOKEN, _UGC_BOT_TOKEN_FALLBACK, _UGC_BOT_TOKEN_ERR = resolve_bot_ingest_token()
if not UGC_BOT_TOKEN:
    logging.warning("BOT_INGEST_TOKEN не настроен (%s): UGC-загрузка из бота будет отклонена (503).", _UGC_BOT_TOKEN_ERR)
UGC_API = f"{API_URL}/internal/ugc/materials"
UGC_PREFS_API = f"{API_URL}/internal/upload-prefs"
UGC_MODERATION_API = f"{API_URL}/moderation"
#: Фаза 16: жалобы на материалы и баг-репорты (админ-ручки backend).
REPORTS_API = f"{API_URL}/reports"
REPORT_POLL_SECONDS = max(10, int(os.getenv("TG_REPORT_POLL_SECONDS") or 60))
# --- Пакет D: единая очередь находок источников (`discovered_sources`) ---
DISCOVERY_API = "/scraper/discovered"
#: Тихий дайджест: не чаще 1 раза в сутки и только при наличии новых candidate.
DISCOVERY_DIGEST_INTERVAL_SECONDS = max(
    60, int(os.getenv("TG_DISCOVERY_DIGEST_SECONDS") or 24 * 3600)
)
#: Пакет F1: при автопилоте (`AUTO_DISCOVERY_DECIDE=true`) не зовём в `/discover`,
#: а шлём тихую сводку «Автопилот: +N источников, -M отсеяно» (не чаще раза в сутки).
#: `TG_DISCOVERY_DIGEST_AUTO_NOTIFY=true` возвращает старое напоминание про /discover.
DISCOVERY_DIGEST_AUTO_NOTIFY = (
    os.getenv("TG_DISCOVERY_DIGEST_AUTO_NOTIFY", "false").strip().lower()
    in {"1", "true", "yes", "on"}
)
#: Сам автопилот источников (по умолчанию включён; `AUTO_DISCOVERY_DECIDE=false` — ручной).
DISCOVERY_AUTOPILOT_ENABLED = (
    os.getenv("AUTO_DISCOVERY_DECIDE", "true").strip().lower()
    in {"1", "true", "yes", "on"}
)
#: Как часто фоновая задача проверяет сводку (по умолчанию раз в 30 минут).
DISCOVERY_POLL_SECONDS = max(30, int(os.getenv("TG_DISCOVERY_POLL_SECONDS") or 1800))
#: Telegram Bot API не отдаёт боту файлы больше 20 МБ — предупреждаем честно.
TG_DOWNLOAD_LIMIT_MB = 20
#: Фаза 18: единый лимит загрузки на сайте (веб-форма /upload).
MAX_UPLOAD_MB = max(1, int(os.getenv("MAX_UPLOAD_MB") or 100))
WEB_UPLOAD_URL = f"{PUBLIC_WEB_URL}/upload"

#: Фаза 24 (аудит P1-4): антиспам текстового поиска — не чаще N запросов в минуту
#: на чат. Раньше любой текст уходил в `GET /search` без ограничений.
BOT_SEARCH_RATE_PER_MINUTE = max(1, int(os.getenv("BOT_SEARCH_RATE_PER_MINUTE") or 10))
search_throttle = ChatThrottle(per_minute=BOT_SEARCH_RATE_PER_MINUTE)


def _too_big_text() -> str:
    """Понятный ответ на лимит Bot API 20 МБ (не падаем исключением)."""
    return (
        "📦 Файл больше 20 МБ: Telegram Bot API не отдаёт боту такие файлы.\n"
        f"Загрузите его через веб-форму {WEB_UPLOAD_URL} — там доступно до "
        f"{MAX_UPLOAD_MB} МБ на файл."
    )

_ALBUM_BUFFER: dict[str, dict] = {}
_ALBUM_TASKS: dict[str, "asyncio.Task"] = {}


def _ugc_headers(user_id: int | None) -> dict[str, str]:
    headers = {"X-Bot-Token": UGC_BOT_TOKEN}
    if user_id:
        headers["X-TG-User-Id"] = str(int(user_id))
        # W1-05 (P2-11): изолируем per-IP лимиты UGC между пользователями бота.
        headers["X-Forwarded-For"] = bot_common.user_pseudo_ip(int(user_id))
    return headers


async def _ugc_call(method: str, url: str, user_id: int | None, **kwargs) -> httpx.Response:
    """Запрос к внутреннему UGC-API с токеном бота (без прокси, до 3 минут)."""
    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=180,
    ) as (client, is_pooled):
        if is_pooled:
            kwargs.setdefault("timeout", 180)
        return await client.request(method, url, headers=_ugc_headers(user_id), **kwargs)


async def _fetch_prefs(user_id: int | None) -> dict | None:
    try:
        response = await _ugc_call("GET", UGC_PREFS_API, user_id)
        if response.status_code == 200:
            return response.json()
    except Exception as exc:  # noqa: BLE001
        logging.info("Настройки загрузки недоступны: %s", exc)
    return None


async def _save_prefs(user_id: int | None, **values) -> bool:
    try:
        response = await _ugc_call("PUT", UGC_PREFS_API, user_id, json=values)
        return response.status_code == 200
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось сохранить настройки загрузки: %s", exc)
        return False


async def _download_document(document: types.Document) -> tuple[str, bytes, str] | None:
    size_mb = int(document.file_size or 0) / (1024 * 1024)
    if size_mb > TG_DOWNLOAD_LIMIT_MB:
        return None
    try:
        info = await bot.get_file(document.file_id)
    except TelegramBadRequest as exc:
        if "too big" in str(exc).lower():
            return None
        raise
    info_size = int(getattr(info, "file_size", 0) or 0) / (1024 * 1024)
    if info_size > TG_DOWNLOAD_LIMIT_MB:
        return None
    buffer = await bot.download_file(info.file_path)
    return (
        document.file_name or "file.bin",
        buffer.read(),
        document.mime_type or "application/octet-stream",
    )


async def _download_photo(photo: types.PhotoSize) -> tuple[str, bytes, str]:
    info = await bot.get_file(photo.file_id)
    buffer = await bot.download_file(info.file_path)
    return (f"photo-{photo.file_unique_id}.jpg", buffer.read(), "image/jpeg")


def _remember_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=flow.REMEMBER_BUTTON, callback_data="ugcpref:on")],
            [InlineKeyboardButton(text=flow.FORGET_BUTTON, callback_data="ugcpref:menu")],
            [InlineKeyboardButton(text=flow.SKIP_BUTTON, callback_data="ugcpref:skip")],
        ]
    )


async def _send_ugc(
    chat_id: int,
    user_id: int | None,
    files: list[tuple[str, bytes, str]],
    caption: str,
    *,
    discipline: str = "",
    type_: str = "other",
) -> bool:
    """Отправляет набор файлов в UGC-API и показывает статус по-русски.

    Возвращает `True`, если backend принял загрузку (`200`), и `False` при
    ошибке сети/валидации — вызывающий код не должен делать вид, что всё прошло
    успешно (Фаза 24: `process_type` обязан проверять результат).
    """
    data = {
        "title": (caption or "").strip()[:200],
        "type": type_ or "other",
        "use_prefs": "1",
    }
    if discipline.strip():
        data["discipline"] = discipline.strip()[:200]
    multipart = [("files", (name, payload, mime)) for name, payload, mime in files]
    try:
        async with use_async_http_client(
            "bot_backend",
            client_cls=httpx.AsyncClient,
            trust_env=False,
            timeout=180,
        ) as (client, is_pooled):
            req_kwargs = {"timeout": 180} if is_pooled else {}
            response = await client.post(
                UGC_API, data=data, files=multipart, headers=_ugc_headers(user_id), **req_kwargs
            )
    except Exception as exc:  # noqa: BLE001 — сеть бота не должна ронять процесс
        await bot.send_message(
            chat_id, f"❌ Не удалось связаться с сервером: {html.escape(str(exc))}"
        )
        return False

    if response.status_code == 200:
        result = response.json() or {}
        await bot.send_message(chat_id, flow.status_text(result, public_url=PUBLIC_WEB_URL))
        prefs = await _fetch_prefs(user_id)
        if result.get("status") == "pending" and not flow.prefs_ready(prefs):
            await bot.send_message(chat_id, flow.remember_prompt(), reply_markup=_remember_keyboard())
        return True

    detail = ""
    try:
        detail = str((response.json() or {}).get("detail") or "")
    except Exception:  # noqa: BLE001
        detail = response.text[:200]
    await bot.send_message(chat_id, flow.http_error_text(response.status_code, detail))
    return False


async def _album_add(message: types.Message, item: tuple[str, bytes, str]) -> None:
    """Склеивает альбом (`media_group_id`) с коротким дебаунсом и лимитами памяти."""
    import time

    now_mono = time.monotonic()
    stale_keys = [
        k for k, v in _ALBUM_BUFFER.items()
        if (now_mono - float(v.get("ts") or 0.0)) > _ALBUM_TTL_SECONDS
    ]
    for k in stale_keys:
        task = _ALBUM_TASKS.pop(k, None)
        if task is not None:
            task.cancel()
        _ALBUM_BUFFER.pop(k, None)
    while len(_ALBUM_BUFFER) >= _MAX_ALBUM_BUFFERS:
        oldest_key = min(
            _ALBUM_BUFFER.keys(),
            key=lambda k: float(_ALBUM_BUFFER[k].get("ts") or 0.0),
        )
        task = _ALBUM_TASKS.pop(oldest_key, None)
        if task is not None:
            task.cancel()
        _ALBUM_BUFFER.pop(oldest_key, None)

    group = str(message.media_group_id or "")
    if not group:
        await _send_ugc(
            message.chat.id,
            getattr(message.from_user, "id", None),
            [item],
            message.caption or "",
        )
        return

    entry = _ALBUM_BUFFER.setdefault(
        group,
        {
            "items": [],
            "chat_id": message.chat.id,
            "user_id": getattr(message.from_user, "id", None),
            "caption": "",
            "ts": now_mono,
        },
    )
    entry["ts"] = now_mono
    if len(entry["items"]) < flow.MAX_ALBUM_PHOTOS:
        entry["items"].append(item)
    if not entry["caption"] and message.caption:
        entry["caption"] = message.caption

    previous = _ALBUM_TASKS.pop(group, None)
    if previous is not None:
        previous.cancel()
    _ALBUM_TASKS[group] = asyncio.create_task(_album_flush_later(group))


async def _album_flush_later(group: str) -> None:
    try:
        await asyncio.sleep(flow.MEDIA_GROUP_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return
    _ALBUM_TASKS.pop(group, None)
    entry = _ALBUM_BUFFER.pop(group, None)
    if not entry or not entry["items"]:
        return
    await _send_ugc(entry["chat_id"], entry["user_id"], entry["items"], entry["caption"])


# --- Пакет F2: главное меню, /cancel, /upload, команды меню Telegram ---------
async def _upload_help(message: types.Message) -> None:
    text_value = (
        "➕ <b>Загрузка материалов</b>\n"
        "Просто отправьте файл (PDF, DOCX, PPTX, TXT, MD), фото или альбом фото — "
        "фото склеятся в один PDF.\n"
        "Название и предмет можно указать в подписи к файлу.\n"
        f"📦 Файлы больше {TG_DOWNLOAD_LIMIT_MB} МБ лучше загрузить через веб-форму: "
        f"{WEB_UPLOAD_URL}\n"
        "После отправки файл уходит на автоматическую проверку и появляется в "
        "библиотеке сразу после авто-аудита."
    )
    await message.answer(
        text_value,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=get_main_keyboard(),
    )


async def _open_search_hint(message: types.Message) -> None:
    await message.answer(
        "🔍 Просто напишите название материала или предмет в чат — найду в библиотеке.",
        reply_markup=get_main_keyboard(),
    )


MENU_BUTTON_HANDLERS = {
    bot_common.BTN_TREE: tree_section.open_tree,
    bot_common.BTN_LIBRARY: library_section.open_library,
    bot_common.BTN_AI: ai_section.open_ai,
    bot_common.BTN_TEACHERS: teachers_section.open_teachers,
    bot_common.BTN_FORUM: forum_section.open_forum,
    bot_common.BTN_CABINET: cabinet_section.open_cabinet,
}


@dp.message(StateFilter("*"), F.text.in_(bot_common.MAIN_MENU_BUTTONS))
async def main_menu_dispatch(message: types.Message, state: FSMContext) -> None:
    """Кнопка нижнего меню В ЛЮБОМ FSM-состоянии: сброс FSM + открытие раздела.

    Объявлен ДО FSM-хэндлеров текста и ДО общего поиска: текст кнопки меню
    никогда не улетает в ИИ, заголовок ветки или фильтр.
    """
    text_value = (message.text or "").strip()
    await state.clear()
    if text_value == bot_common.BTN_UPLOAD:
        await _upload_help(message)
        return
    if text_value == bot_common.BTN_SEARCH:
        await _open_search_hint(message)
        return
    handler = MENU_BUTTON_HANDLERS.get(text_value)
    if handler is not None:
        await handler(message, state)


@dp.message(StateFilter("*"), Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext) -> None:
    """`/cancel` в любом состоянии: сброс FSM и возврат в главное меню."""
    await state.clear()
    await state.update_data(active_filter="all")
    await message.answer(
        "❌ Действие отменено. Вы в главном меню.", reply_markup=get_main_keyboard()
    )


@dp.message(Command("upload"))
async def cmd_upload(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await _upload_help(message)


# Команды разделов объявлены на `dp` (собственные хэндлеры Dispatcher имеют
# приоритет над подключёнными роутерами — иначе их перехватил бы catch-all
# `unknown_command`). Роутеры при этом остаются самодостаточными модулями.
@dp.message(StateFilter("*"), Command("tree"))
async def cmd_tree_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await tree_section.open_tree(message, state)


@dp.message(StateFilter("*"), Command("library"))
async def cmd_library_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await library_section.open_library(message, state)


@dp.message(StateFilter("*"), Command("ai"))
async def cmd_ai_entry(message: types.Message, state: FSMContext) -> None:
    parts = (message.text or "").strip().split(maxsplit=1)
    question = parts[1].strip() if len(parts) > 1 else ""
    await state.clear()
    await ai_section.open_ai(message, state, question)


@dp.message(StateFilter("*"), Command("teachers"))
async def cmd_teachers_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await teachers_section.open_teachers(message, state)


@dp.message(StateFilter("*"), Command("forum"))
async def cmd_forum_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await forum_section.open_forum(message, state)


@dp.message(StateFilter("*"), Command("cabinet"))
async def cmd_cabinet_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await cabinet_section.open_cabinet(message, state)


BOT_COMMANDS_LIST = [
    types.BotCommand(command=name, description=desc)
    for name, desc in bot_common.BOT_COMMANDS
]


async def setup_bot_commands(target_bot: Bot | None = None) -> bool:
    """Регистрирует команды меню Telegram (`bot.set_my_commands` при старте)."""
    use_bot = target_bot or bot
    try:
        await use_bot.set_my_commands(BOT_COMMANDS_LIST)
        return True
    except Exception as exc:  # noqa: BLE001 — сеть Telegram не должна ронять старт
        logging.warning("Не удалось установить команды меню Telegram: %s", exc)
        return False


# --- FSM-устойчивость: нетекст в состояниях фильтров (Фаза 24, P3) -----------
# Хэндлеры объявлены ДО глобальных `F.photo`/`F.document`: иначе стикер/фото/файл
# проваливался в загрузку UGC или молча терялся, а пользователь «застревал» в
# состоянии фильтра до `/start`.
@dp.message(StateFilter(FilterStates), ~F.text)
async def filter_state_non_text(message: types.Message, state: FSMContext) -> None:
    await message.answer(
        "⚠️ Сейчас ожидается текст: введите название (например, «физика») "
        "или нажмите «Отмена», чтобы вернуться в меню.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="fsm_cancel")]]
        ),
    )


@dp.callback_query(F.data == "fsm_cancel")
async def fsm_cancel(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Выход из FSM-состояния (фильтры/уточнения) без `/start`."""
    await state.set_state(None)
    await state.update_data(active_filter="all")
    try:
        await callback.answer("Отменено")
    except Exception:  # noqa: BLE001 — callbacks Telegram могут отвалиться
        pass
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
    await bot.send_message(
        callback.from_user.id, "Вы вернулись в главное меню.", reply_markup=get_main_keyboard()
    )


@dp.message(StateFilter(None), F.photo)
async def ugc_photo(message: types.Message) -> None:
    """Фото и альбомы принимаются сразу: одно фото → 1 стр., альбом → N стр."""
    try:
        item = await _download_photo(message.photo[-1])
    except Exception as exc:  # noqa: BLE001
        await message.answer(
            f"❌ Не удалось скачать фото: {html.escape(str(exc))}", parse_mode="HTML"
        )
        return
    await _album_add(message, item)


@dp.message(StateFilter(None), F.document)
async def ugc_document(message: types.Message) -> None:
    """Документ (PDF/DOCX/PPTX/TXT/MD) — один шаг, без вопросов о названии."""
    document = message.document
    try:
        item = await _download_document(document)
    except Exception as exc:  # noqa: BLE001
        if "too big" in str(exc).lower():
            tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
            kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
            await message.answer(_too_big_text(), reply_markup=kb_up)
            return
        await message.answer(
            f"❌ Не удалось скачать файл: {html.escape(str(exc))}", parse_mode="HTML"
        )
        return
    if item is None:
        tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
        kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
        await message.answer(_too_big_text(), reply_markup=kb_up)
        return
    await _send_ugc(
        message.chat.id, getattr(message.from_user, "id", None), [item], message.caption or ""
    )


async def _prefs_keyboard(prefs: dict | None) -> InlineKeyboardMarkup:
    """Все активные институты МАИ (сеткой по 2 в ряд) для `/settings` + сброс режима."""
    rows: list[list[InlineKeyboardButton]] = []
    try:
        response = await _api_call("GET", "/structure/institutes")
        if response.status_code == 200:
            current = (prefs or {}).get("institute_id")
            items = [
                inst for inst in (response.json() or [])
                if inst.get("is_active_schedule", True)
            ]
            pair: list[InlineKeyboardButton] = []
            for inst in items:
                inst_id = int(inst["id"])
                mark = "✅ " if current and inst_id == int(current) else "🏫 "
                number = inst.get("number") or inst_id
                short = str(inst.get("short_name") or "").strip()
                label = f"{mark}ПИШ (№{number})" if (str(inst.get("kind") or "").lower() == "school" or int(number) == 14) else f"{mark}№{number} {short}".strip()
                pair.append(
                    InlineKeyboardButton(
                        text=label[:32],
                        callback_data=f"ugcpref:inst:{inst_id}",
                    )
                )
                if len(pair) == 2:
                    rows.append(pair)
                    pair = []
            if pair:
                rows.append(pair)
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник институтов недоступен: %s", exc)
    rows.append(
        [InlineKeyboardButton(text="♻️ Сбросить настройки", callback_data="ugcpref:reset")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("settings"))
async def cmd_settings(message: types.Message, state: FSMContext) -> None:
    """Настройки загрузки: институт по умолчанию и режим «больше не спрашивать»."""
    await state.clear()
    user_id = getattr(message.from_user, "id", None)
    prefs = await _fetch_prefs(user_id)
    await message.answer(flow.settings_text(prefs), reply_markup=await _prefs_keyboard(prefs))


@dp.callback_query(F.data.startswith("ugcpref:"))
async def ugc_prefs_callback(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = getattr(callback.from_user, "id", None)

    if action == "on":
        ok = await _save_prefs(user_id, skip_prompts=True)
        await callback.answer("Включено" if ok else "Не удалось")
        if ok and callback.message:
            await callback.message.edit_text(
                "✅ Режим «больше не спрашивать» включён: файлы принимаются сразу."
            )
        return
    if action == "skip":
        await callback.answer("Ок")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
        return
    if action == "menu":
        prefs = await _fetch_prefs(user_id)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                flow.settings_text(prefs), reply_markup=await _prefs_keyboard(prefs)
            )
        return
    if action == "inst" and len(parts) > 2 and parts[2].isdigit():
        ok = await _save_prefs(user_id, institute_id=int(parts[2]), skip_prompts=True)
        await callback.answer("Сохранено" if ok else "Ошибка")
        if ok and callback.message:
            await callback.message.edit_text(
                "✅ Институт сохранён, режим «больше не спрашивать» включён."
            )
        return
    if action == "reset":
        try:
            await _ugc_call("DELETE", UGC_PREFS_API, user_id)
            await callback.answer("Сброшено")
            if callback.message:
                await callback.message.edit_text("♻️ Настройки загрузки сброшены.")
        except Exception:  # noqa: BLE001
            await callback.answer("Не удалось сбросить", show_alert=True)
        return
    await callback.answer()


async def _send_ugc_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Карточки `pending`-материалов из UGC-карантина с ✅/❌ (+ список ошибок)."""
    try:
        response = await _api_call(
            "GET",
            f"{UGC_MODERATION_API}/queue",
            params={"status": "pending", "limit": max(1, int(limit))},
        )
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"
        logging.warning("Очередь UGC недоступна: %s", message)
        return 0, [message[:200]]
    if response.status_code != 200:
        message = f"HTTP {response.status_code}: {response.text[:120]}"
        logging.warning("Очередь UGC: %s", message)
        return 0, [message[:200]]

    sent = 0
    errors: list[str] = []
    for item in response.json() or []:
        size_mb = float(item.get("size") or 0) / (1024 * 1024)
        text = (
            f"📥 Студенческая загрузка #{item.get('id')}\n"
            f"📄 {str(item.get('title') or '')[:200]}\n"
            f"🏷 Тип: {item.get('type') or 'other'}\n"
            f"📚 Предмет: {item.get('discipline') or '—'}\n"
            f"🏫 Институт: {item.get('institute') or '—'}\n"
            f"👤 Преподаватель: {item.get('teacher') or '—'}\n"
            f"📦 {size_mb:.1f} МБ · источник: {item.get('uploader_kind') or '—'}"
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Одобрить", callback_data=f"ugcmod:approve:{int(item['id'])}"
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить", callback_data=f"ugcmod:reject:{int(item['id'])}"
                    ),
                ]
            ]
        )
        try:
            await bot.send_message(chat_id, text[:4000], reply_markup=keyboard)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            message = f"#{item.get('id')}: {type(exc).__name__}: {exc}"
            logging.warning("Не удалось отправить карточку UGC %s", message)
            errors.append(message[:200])
    return sent, errors


@dp.message(Command("mod"))
async def cmd_mod(message: types.Message) -> None:
    """Ручной опрос очередей модерации (только в админ-чате)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    ugc_sent, ugc_errors = await _send_ugc_cards(message.chat.id)
    parser_sent, parser_error = await moderation_poll_once()
    summary = f"Карточек UGC: {ugc_sent}, из Telegram-сбора: {parser_sent}"
    problems = list(ugc_errors)
    if parser_error:
        problems.append(f"telegram: {parser_error}")
    if problems:
        summary += f"\nОшибок: {len(problems)}\n" + "\n".join(
            f"• {item}" for item in problems[:3]
        )
    await message.answer(summary)


@dp.callback_query(F.data.startswith("ugcmod:"))
async def ugc_moderation_callback(callback: types.CallbackQuery) -> None:
    action, material_id, _ = flow.parse_callback("ugcmod", callback.data or "")
    if material_id is None:
        await callback.answer()
        return
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return

    try:
        if action == "approve":
            response = await _api_call(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/approve",
                data={"note": "ok in bot"},
            )
        else:
            response = await _api_call(
                "POST",
                f"{UGC_MODERATION_API}/{material_id}/reject",
                data={"reason": "reject in bot"},
            )
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return

    if response.status_code >= 400:
        await callback.answer(
            f"API {response.status_code}: {response.text[:120]}", show_alert=True
        )
        return
    await callback.answer("Готово")
    done = flow.moderation_result_text(action)
    message = callback.message
    if message is not None:
        base = message.text or message.caption or f"Материал #{material_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


# --- Фаза 16: жалобы на материалы и баг-репорты --------------------------------

_SEEN_REPORT_IDS: set[int] = set()
_REPORTS_SEEDED = False


def _report_card_text(item: dict) -> str:
    is_bug = item.get("kind") == "bug_report"
    log = item.get("auto_action_log") if isinstance(item.get("auto_action_log"), dict) else {}
    lines = [
        f"🚩 {'Баг' if is_bug else 'Жалоба'} #{item.get('id')} · "
        f"{item.get('category')} · {item.get('status')}"
    ]
    if item.get("material_id"):
        lines.append(
            f"📄 Материал #{item.get('material_id')}: "
            f"{str(item.get('material_title') or '')[:150]}"
        )
    if item.get("description"):
        lines.append(f"📝 {str(item.get('description'))[:300]}")
    if item.get("page_url"):
        lines.append(f"🌐 {str(item.get('page_url'))[:200]}")
    if log.get("subsystem"):
        lines.append(f"🧩 Подсистема: {log['subsystem']}")
    if log.get("action"):
        lines.append(f"⚙️ Авто: {log.get('action')} ({log.get('trigger') or '—'})")
    return "\n".join(lines)[:4000]


def _report_keyboard(item: dict) -> InlineKeyboardMarkup:
    report_id = int(item.get("id"))
    rows = [
        [InlineKeyboardButton(text="✅ Закрыть", callback_data=f"rep:resolve:{report_id}")]
    ]
    if item.get("material_id"):
        if item.get("status") == "auto_quarantined":
            rows.append(
                [
                    InlineKeyboardButton(
                        text="↩️ Вернуть из карантина",
                        callback_data=f"rep:restore:{report_id}",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Удалить материал",
                    callback_data=f"rep:delete:{report_id}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_report_cards(chat_id: int, limit: int = 5) -> tuple[int, list[str]]:
    """Последние `open` и `auto_quarantined` обращения с кнопками действий.

    Возвращает `(отправлено, ошибки)`: сбой API/Telegram больше не выглядит как
    «обращений 0» — админ видит причину и в ответе, и в логах.
    """
    sent = 0
    errors: list[str] = []
    for status_value in ("open", "auto_quarantined"):
        try:
            response = await _api_call(
                "GET",
                REPORTS_API,
                params={"status": status_value, "limit": max(1, int(limit))},
            )
        except Exception as exc:  # noqa: BLE001
            message = f"{status_value}: {type(exc).__name__}: {exc}"
            logging.warning("Список обращений недоступен (%s)", message)
            errors.append(message[:200])
            continue
        if response.status_code != 200:
            message = f"{status_value}: HTTP {response.status_code} {response.text[:120]}"
            logging.warning("Список обращений: %s", message)
            errors.append(message[:200])
            continue
        for item in response.json() or []:
            try:
                await bot.send_message(
                    chat_id, _report_card_text(item), reply_markup=_report_keyboard(item)
                )
                sent += 1
            except Exception as exc:  # noqa: BLE001
                message = f"#{item.get('id')}: {type(exc).__name__}: {exc}"
                logging.warning("Не удалось отправить обращение %s", message)
                errors.append(message[:200])
    return sent, errors


@dp.message(Command("reports"))
async def cmd_reports(message: types.Message) -> None:
    """Ручной список жалоб и багов (только админ-чат)."""
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    sent, errors = await _send_report_cards(message.chat.id)
    if errors:
        await message.answer(
            f"Обращений отправлено: {sent}. Ошибок: {len(errors)}\n"
            + "\n".join(f"• {item}" for item in errors[:3])
        )
        return
    await message.answer(f"Обращений отправлено: {sent}")


@dp.callback_query(F.data.startswith("rep:"))
async def report_callback(callback: types.CallbackQuery) -> None:
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        report_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректное обращение", show_alert=True)
        return
    if action == "resolve":
        payload = {"status": "resolved", "resolution_note": "Закрыто из бота"}
        done = "✅ Закрыто"
    elif action == "restore":
        payload = {
            "status": "resolved",
            "resolution_note": "Возвращено из карантина (бот)",
            "restore_material": True,
        }
        done = "↩️ Возвращено из карантина"
    elif action == "delete":
        payload = {
            "status": "resolved",
            "resolution_note": "Материал удалён из бота",
            "delete_material": True,
        }
        done = "🗑 Материал удалён"
    else:
        await callback.answer()
        return
    try:
        response = await _api_call("PATCH", f"{REPORTS_API}/{report_id}", json=payload)
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return
    if response.status_code >= 400:
        await callback.answer(
            f"API {response.status_code}: {response.text[:120]}", show_alert=True
        )
        return
    await callback.answer("Готово")
    message = callback.message
    if message is not None:
        base = message.text or f"Обращение #{report_id}"
        try:
            await message.edit_text(f"{base[:3500]}\n\n{done}", reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


# --- Фаза 18: мгновенное добавление источников из админ-бота -------------------
# Строго только авторизованный админ (админ-чат). Команда сохраняет источник в
# конфиг scraper и ставит точечную задачу sync_single_source в Redis-очередь.


def _command_arg(message: types.Message, command: str) -> str:
    """Текст после `/command` (поддерживает и `/command@bot`)."""
    text = str(message.text or "").strip()
    parts = text.split(maxsplit=1)
    if not parts or not parts[0].lstrip("/").split("@", 1)[0].lower() == command:
        return ""
    return parts[1].strip() if len(parts) > 1 else ""


async def _add_source_command(
    message: types.Message, command: str, endpoint: str, hint: str
) -> None:
    if not _is_admin(message):
        await message.answer(_ADMIN_DENY_TEXT)
        return
    arg = _command_arg(message, command)
    if not arg:
        await message.answer(hint)
        return
    try:
        response = await _api_call(
            "POST", f"/scraper/sources/{endpoint}", json={"value": arg}
        )
    except Exception as exc:  # noqa: BLE001
        await message.answer(f"❌ Ошибка API: {html.escape(str(exc))}", parse_mode="HTML")
        return
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            detail = str((response.json() or {}).get("detail") or detail)
        except Exception:  # noqa: BLE001
            pass
        await message.answer(f"❌ {html.escape(detail)}", parse_mode="HTML")
        return
    payload = response.json() or {}
    queued = "🚀 сбор запущен" if payload.get("queued") else "⏳ в очереди Redis не отправлено"
    await message.answer(
        f"✅ {html.escape(str(payload.get('message') or 'Источник добавлен.'))}\n{queued}",
        parse_mode="HTML",
    )


@dp.message(Command("add_tg"))
async def cmd_add_tg(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_tg",
        "add-tg",
        "Формат: /add_tg @handle | t.me/channel | -1001234567890",
    )


@dp.message(Command("add_github"))
async def cmd_add_github(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_github",
        "add-github",
        "Формат: /add_github owner/repo или https://github.com/owner/repo",
    )


@dp.message(Command("add_site"))
async def cmd_add_site(message: types.Message) -> None:
    await _add_source_command(
        message,
        "add_site",
        "add-site",
        "Формат: /add_site https://example.ru/materials",
    )


@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await state.update_data(active_filter="all")
    await message.answer(
        "Привет! Я бот Студенческого хаба. 🎓\n"
        "Это карманная версия сайта: Дерево МАИ, Библиотека с фильтрами и скачиванием "
        "файлов, ИИ-поиск, Преподаватели и отзывы, Форум, загрузка материалов и личный "
        "кабинет с избранным.\n"
        "Выберите раздел на клавиатуре ниже или просто напишите название материала.",
        reply_markup=get_main_keyboard(),
    )
    tma_btn = bot_common.webapp_btn("📱 Открыть приложение STUDENT DUMP", "/")
    if tma_btn is not None:
        await message.answer(
            "Быстрый запуск веб-версии прямо в Telegram:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]),
        )

# --- Пакет E: `/discover` (админ-команда) --------------------------------------
# ВАЖНО: команда объявлена ВЫШЕ общего текстового поиска `handle_message`
# (`F.text, StateFilter(None)`), иначе `/discover` перехватывался поиском
# («🔎 Поиск: /discover») и обработчик команды был недостижим.
@dp.message(Command("discover"))
async def cmd_discover(message: types.Message) -> None:
    """`/discover` — очередь кандидатов источников (только админ-чат)."""
    if not _is_admin(message):
        await message.answer("⛔ Команда доступна только администратору.")
        return
    sent, error = await _send_discovery_cards(message.chat.id)
    if error:
        await message.answer(
            f"❌ Очередь находок недоступна: {html.escape(error[:200])}", parse_mode="HTML"
        )
        return
    if sent == 0:
        return
    await message.answer(f"Кандидатов показано: {sent}")


# --- Пакет F2: подключаем роутеры разделов ВЫШЕ поиска/unknown_command ---------
# Порядок важен: команды и кнопки разделов должны матчиться раньше общего
# текстового поиска (`StateFilter(None)`) и catch-all `unknown_command`.
for _section_router in (
    bot_common.router,
    tree_section.router,
    library_section.router,
    teachers_section.router,
    ai_section.router,
    forum_section.router,
    cabinet_section.router,
):
    dp.include_router(_section_router)

# --- ОСНОВНОЙ ОБРАБОТЧИК (Поиск и меню) ---
# Пакет E: `~F.text.startswith("/")` — ни одна `/команда` (известная, неизвестная
# или отклонённая по `chat_id`) не должна улетать в поиск по базе.
@dp.message(F.text, ~F.text.startswith("/"), StateFilter(None))
async def handle_message(message: types.Message, state: FSMContext):
    text = message.text

    # Логика поиска
    # Пакет C (Контур 4): цензура запроса ДО отправки в backend (мат/жёсткий блок).
    refusal = guard_bot_query(text)
    if refusal:
        await message.answer(refusal)
        return
    # Фаза 24 (аудит P1-4): троттлинг на чат — не чаще N поисков в минуту.
    allowed, retry_after = search_throttle.check(message.chat.id)
    if not allowed:
        await message.answer(
            f"⏳ Слишком много поисковых запросов подряд. "
            f"Попробуйте через {retry_after} с — так бот не спамит сервер и Telegram."
        )
        return
    data = await state.get_data()
    # W4-04 (P2-26): единый поиск с сайтом и library.py — GET /materials?q=...&sort=relevance.
    params: dict = {"q": text[:200], "sort": "relevance", "page": 1, "page_size": 8}

    if data.get("active_filter") and data["active_filter"] != "all":
        params["type"] = data["active_filter"]
    if data.get("f_discipline"): params["discipline"] = data["f_discipline"]
    if data.get("f_teacher"): params["teacher"] = data["f_teacher"]
    if data.get("f_institute"): params["institute"] = data["f_institute"]
    if data.get("f_course"): params["course"] = data["f_course"]

    await bot.send_chat_action(chat_id=message.chat.id, action="typing")

    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=bot_common.DEFAULT_TIMEOUT,
    ) as (client, is_pooled):
        try:
            req_kwargs = {"timeout": bot_common.DEFAULT_TIMEOUT} if is_pooled else {}
            user_id = getattr(getattr(message, "from_user", None), "id", None)
            resp = await client.get(
                f"{API_URL}/materials",
                params=params,
                headers=bot_common.tg_headers(user_id),
                cookies=_user_cookie(message),
                **req_kwargs,
            )
            if resp.status_code != 200:
                logging.warning("Поиск /search вернул HTTP %s", resp.status_code)
                await message.answer(
                    bot_common.http_error_text(resp, subject="Поиск"),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                return
            data = resp.json()
            items = data.get("items", [])
            warning_msg = data.get("message", "") # Получаем сообщение об отмене фильтров

            # H-6: HTML вместо Markdown + html.escape пользовательских строк
            # (в названии мог оказаться `<`, `&`, `*` — Markdown падал с
            # TelegramBadRequest и ответ не доходил).
            response_text = f"🔎 Поиск: <b>{html.escape(str(text))}</b>\n"

            # Выводим активные фильтры
            active_filters = []
            if params.get("discipline"): active_filters.append(f"Предмет: {html.escape(str(params['discipline']))}")
            if params.get("teacher"): active_filters.append(f"Препод: {html.escape(str(params['teacher']))}")
            if params.get("course"): active_filters.append(f"Курс: {html.escape(str(params['course']))}")
            if params.get("type"): active_filters.append(f"Тип: {html.escape(str(params['type']))}")

            if active_filters:
                response_text += " | ".join(active_filters) + "\n\n"
            else:
                response_text += "\n"

            # Если бэкенд вернул предупреждение (что это не 100% совпадение)
            if warning_msg and items:
                response_text += "ℹ️ <i>Совпадение не по всем параметрам, показаны ближайшие варианты.</i>\n\n"

            if not items:
                response_text += html.escape(warning_msg) if warning_msg else "Ничего не найдено 😔"
            else:
                for i, item in enumerate(items[:5], 1):
                    web_url = f"{PUBLIC_WEB_URL}/m/{item['id']}"
                    response_text += (
                        f"{i}. 📄 <b>{html.escape(str(item['title']))}</b>\n"
                        f"   🔗 {html.escape(web_url)}\n\n"
                    )

            # Пакет F2: быстрые кнопки 1–5 → карточка материала с «📥 Скачать».
            quick_buttons = [
                InlineKeyboardButton(text=str(i), callback_data=f"mt:{int(item['id'])}")
                for i, item in enumerate(items[:5], 1)
                if str(item.get("id") or "").isdigit()
            ]
            result_markup = (
                InlineKeyboardMarkup(inline_keyboard=[quick_buttons]) if quick_buttons else None
            )
            await message.answer(
                response_text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=result_markup,
            )
        except TelegramBadRequest as exc:
            # Экранирование не спасло (например, слишком длинный текст) — не роняем бота.
            logging.error("Telegram отклонил сообщение: %s", exc)
            await message.answer("Не удалось отформатировать ответ — попробуйте короче.")
        except Exception as e:
            logging.error(f"Ошибка API: {e}")
            await message.answer("Ошибка сервера.")

# --- ОБРАБОТЧИКИ ФИЛЬТРОВ (Инлайн-кнопки) ---
@dp.callback_query(F.data.startswith("set_f_"))
async def choose_filter_text(callback: types.CallbackQuery, state: FSMContext):
    filter_type = callback.data.replace("set_f_", "")
    
    prompts = {
        "discipline": ("Введите название предмета (или напишите 'Сброс'):", FilterStates.waiting_for_discipline),
        "teacher": ("Введите ФИО преподавателя (или 'Сброс'):", FilterStates.waiting_for_teacher),
        "institute": ("Введите название кафедры (или 'Сброс'):", FilterStates.waiting_for_institute)
    }
    
    if filter_type in prompts:
        text, next_state = prompts[filter_type]
        await state.set_state(next_state)
        await callback.message.edit_text(text)
    elif filter_type == "course":
        await callback.message.edit_text("Выберите курс:", reply_markup=get_course_keyboard())

@dp.callback_query(F.data.startswith("c_"))
async def save_course(callback: types.CallbackQuery, state: FSMContext):
    course = int(callback.data.split("_")[1])
    await state.update_data(f_course=course)
    data = await state.get_data()
    await callback.message.edit_text("Фильтры обновлены:", reply_markup=get_filter_keyboard(data))

@dp.callback_query(F.data == "back_to_filters")
async def back_to_filters(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await callback.message.edit_text("Настройте параметры поиска:", reply_markup=get_filter_keyboard(data))

@dp.callback_query(F.data == "reset_filters")
async def reset_filters(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(f_discipline=None, f_teacher=None, f_institute=None, f_course=None)
    data = await state.get_data()
    await callback.message.edit_text("Все фильтры сброшены:", reply_markup=get_filter_keyboard(data))

# Обработка текстового ввода для фильтров
@dp.message(FilterStates.waiting_for_discipline, F.text, ~F.text.startswith("/"))
async def save_discipline(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_discipline=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

@dp.message(FilterStates.waiting_for_teacher, F.text, ~F.text.startswith("/"))
async def save_teacher(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_teacher=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

@dp.message(FilterStates.waiting_for_institute, F.text, ~F.text.startswith("/"))
async def save_institute(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_institute=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

# --- ЗАГРУЗКА ФАЙЛОВ (пошаговый режим для тех, кто хочет уточнить метаданные) ---
@dp.message(UploadStates.waiting_for_file, F.document)
async def process_file(message: types.Message, state: FSMContext):
    doc = message.document
    file_size = int(getattr(doc, "file_size", 0) or 0)
    if file_size > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        tma_btn = bot_common.webapp_btn("📱 Загрузить через приложение", "/upload")
        kb_up = InlineKeyboardMarkup(inline_keyboard=[[tma_btn]]) if tma_btn else None
        await message.answer(_too_big_text(), reply_markup=kb_up)
        return
    allowed = (".pdf", ".docx", ".pptx", ".txt", ".md")
    if not (doc.file_name or "").lower().endswith(allowed):
        await message.answer(
            "Поддерживаются PDF, DOCX, PPTX, TXT и MD. "
            "Фото можно просто отправить в чат — они склеятся в один PDF."
        )
        return
    await state.update_data(file_id=doc.file_id, file_name=doc.file_name)
    await state.set_state(UploadStates.waiting_for_title)
    await message.answer(
        f"Файл «{html.escape(str(doc.file_name or ''))}» принят.\n\n"
        "Шаг 1 из 3: введите название материала.",
        parse_mode="HTML",
    )

@dp.message(UploadStates.waiting_for_title, F.text, ~F.text.startswith("/"))
async def process_title(message: types.Message, state: FSMContext):
    await state.update_data(title=message.text)
    await state.set_state(UploadStates.waiting_for_discipline)
    await message.answer("Шаг 2 из 3: введите предмет / дисциплину.")

@dp.message(UploadStates.waiting_for_discipline, F.text, ~F.text.startswith("/"))
async def process_discipline(message: types.Message, state: FSMContext):
    await state.update_data(discipline=message.text)
    await state.set_state(UploadStates.waiting_for_type)
    await message.answer("Шаг 3 из 3: выберите тип материала:", reply_markup=get_type_keyboard())

@dp.callback_query(UploadStates.waiting_for_type, F.data.startswith("type_"))
async def process_type(callback: types.CallbackQuery, state: FSMContext):
    """Пошаговая загрузка: тот же внутренний UGC-эндпоинт, что у фото/файлов."""
    mat_type = (callback.data or "").replace("type_", "") or "other"
    data = await state.get_data()
    await callback.message.edit_text("Загрузка на сервер...")

    try:
        file_info = await bot.get_file(data["file_id"])
        if int(getattr(file_info, "file_size", 0) or 0) > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
            await state.clear()
            await callback.message.edit_text(_too_big_text())
            return
        file_bytes = await bot.download_file(file_info.file_path)
    except TelegramBadRequest as exc:
        await state.clear()
        await callback.message.edit_text(
            _too_big_text() if "too big" in str(exc).lower() else f"❌ Не удалось скачать файл: {html.escape(str(exc))}"
        )
        return
    payload_bytes = file_bytes.read()
    if len(payload_bytes) > TG_DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await state.clear()
        await callback.message.edit_text(_too_big_text())
        return

    # H-11: единый путь — `/internal/ugc/materials` с `X-Bot-Token`
    # (`uploader_kind=bot`), а не публичный `/ugc/materials` по cookie.
    sent = await _send_ugc(
        callback.message.chat.id,
        getattr(callback.from_user, "id", None),
        [
            (
                data.get("file_name") or "file.bin",
                payload_bytes,
                "application/octet-stream",
            )
        ],
        data.get("title") or "",
        discipline=data.get("discipline") or "",
        type_=mat_type,
    )

    await state.clear()
    # Фаза 24: результат `_send_ugc` больше не игнорируется — пользователь видит
    # честный итог (при ошибке `_send_ugc` уже показал причину).
    if sent:
        await bot.send_message(
            callback.message.chat.id,
            "Вы вернулись в главное меню.",
            reply_markup=get_main_keyboard(),
        )
    else:
        await bot.send_message(
            callback.message.chat.id,
            "Загрузка не завершилась — отправьте файл ещё раз или воспользуйтесь веб-формой "
            f"{WEB_UPLOAD_URL}.",
            reply_markup=get_main_keyboard(),
        )

@dp.callback_query(F.data == "cancel_upload")
async def cancel_upload(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Загрузка отменена.")
    await callback.message.answer("Вы вернулись в главное меню.", reply_markup=get_main_keyboard())

# --- ФАЗА 3: ПОЛУАВТОМАТИЧЕСКАЯ МОДЕРАЦИЯ TELEGRAM ---------------------------


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": ADMIN_API_TOKEN} if ADMIN_API_TOKEN else {}


async def _api_call(method: str, path: str, **kwargs) -> httpx.Response:
    """Запрос к внутреннему API backend (без прокси: ALL_PROXY в compose).

    `path` может быть относительным (`/scraper/moderation`) или уже абсолютным
    (`REPORTS_API`, `UGC_MODERATION_API`) — склейку делает `flow.api_url`.
    """
    async with use_async_http_client(
        "bot_backend",
        client_cls=httpx.AsyncClient,
        trust_env=False,
        timeout=20,
    ) as (client, is_pooled):
        if is_pooled:
            kwargs.setdefault("timeout", 20)
        return await client.request(
            method, flow.api_url(API_URL, path), headers=_admin_headers(), **kwargs
        )


def _is_admin(event: types.CallbackQuery | types.Message) -> bool:
    """Проверка админа: `chat.id == TG_ADMIN_CHAT_ID` и (если задан) `from_user.id in TG_ADMIN_USER_IDS`."""
    if not TG_ADMIN_CHAT_ID:
        return False
    chat = getattr(event, "chat", None)
    if chat is None:
        chat = getattr(getattr(event, "message", None), "chat", None)
    if not chat or chat.id != TG_ADMIN_CHAT_ID:
        return False
    if TG_ADMIN_USER_IDS:
        from_user_id = getattr(getattr(event, "from_user", None), "id", None)
        return bool(from_user_id is not None and int(from_user_id) in TG_ADMIN_USER_IDS)
    return True


def _staging_file(payload: dict | None) -> str | None:
    """Абсолютный путь файла в общем томе tg_staging (path-traversal запрещён)."""
    relative = str((payload or {}).get("staging_path") or "")
    if not relative:
        return None
    try:
        base = Path(TG_STAGING_DIR).resolve()
        candidate = (base / relative).resolve()
        candidate.relative_to(base)
    except (OSError, ValueError):
        return None
    return str(candidate) if candidate.is_file() else None


def _keyboard(rows: list[list[dict]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=str(btn["text"]), callback_data=str(btn["callback_data"])
                )
                for btn in row
            ]
            for row in rows
            if row
        ]
    )


def _caption(text: str, extra: str = "") -> str:
    """Лимит подписи Telegram — 1024 символа."""
    body = f"{extra}\n\n{text}" if extra else text
    return body[:1020]


async def _patch_card(callback: types.CallbackQuery, status_line: str) -> None:
    """Обновляет карточку: у документа — подпись, у текста — текст."""
    message = callback.message
    if message is None:
        return
    base = message.caption or message.text or ""
    text = _caption(base, status_line)
    try:
        if message.caption is not None:
            await message.edit_caption(caption=text, reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except Exception as exc:  # noqa: BLE001 — карточка могла быть удалена
        logging.info("Не удалось обновить карточку %s: %s", message.message_id, exc)


async def _suggest_subjects(query: str) -> list[dict]:
    try:
        response = await _api_call(
            "GET", "/directory/subjects", params={"q": query.strip(), "limit": 6}
        )
        if response.status_code == 200:
            return list(response.json() or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник предметов недоступен: %s", exc)
    return []


async def _suggest_teachers(query: str) -> list[dict]:
    try:
        response = await _api_call(
            "GET", "/teachers", params={"q": query.strip(), "page_size": 6}
        )
        if response.status_code == 200:
            return list((response.json() or {}).get("items") or [])
    except Exception as exc:  # noqa: BLE001
        logging.info("Справочник преподавателей недоступен: %s", exc)
    return []


async def _resolve(
    callback: types.CallbackQuery,
    state: FSMContext,
    item_id: int,
    payload: dict,
) -> None:
    """Фиксирует решение модератора через POST /scraper/moderation/{id}/resolve."""
    body = dict(payload)
    decision = body.pop("decision", "approve")
    body["decision"] = decision
    body.setdefault("note", "moderated in bot")
    try:
        response = await _api_call("POST", f"/scraper/moderation/{item_id}/resolve", json=body)
    except Exception as exc:  # noqa: BLE001
        await state.clear()
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return
    await state.clear()
    if response.status_code >= 400:
        await callback.answer(
            f"API {response.status_code}: {response.text[:150]}", show_alert=True
        )
        return

    data = response.json() if response.content else {}
    if decision == "approve":
        status = "✅ Одобрено — материал уйдёт в библиотеку в ближайшем тике"
    else:
        status = "❌ Отклонено (в библиотеку не попадёт)"
    override = ((data.get("ai_classification") or {}).get("manual_override") or {})
    if override.get("discipline"):
        status += f"\n📚 Предмет: {override['discipline']}"
    if override.get("teacher"):
        status += f"\n👤 Преподаватель: {override['teacher']}"
    await callback.answer("Готово")
    await _patch_card(callback, status)


async def send_moderation_card(item: dict) -> bool:
    """Отправляет карточку в TG_ADMIN_CHAT_ID и помечает её как уведомлённую."""
    item_id = int(item.get("id") or 0)
    if not item_id:
        return False
    text = format_card(item)
    keyboard = _keyboard(moderation_keyboard(item_id))
    path = _staging_file(item.get("payload_json"))
    try:
        if path and os.path.exists(path) and os.path.getsize(path) <= _MAX_MOD_FILE_BYTES:
            await bot.send_document(
                TG_ADMIN_CHAT_ID,
                FSInputFile(path, filename=str(item.get("filename") or "material.bin")),
                caption=_caption(text),
                reply_markup=keyboard,
            )
        elif path and os.path.exists(path):
            await bot.send_message(
                TG_ADMIN_CHAT_ID,
                _caption(text, "📦 Файл больше 50 МБ — отправлена только карточка"),
                reply_markup=keyboard,
            )
        else:
            await bot.send_message(
                TG_ADMIN_CHAT_ID,
                _caption(text, "⚠️ Файл не найден в staging — доступна только карточка"),
                reply_markup=keyboard,
            )
    except Exception as exc:  # noqa: BLE001 — бот не должен падать
        logging.warning("Не удалось отправить карточку %s: %s", item_id, exc)
        return False

    try:
        await _api_call("POST", f"/scraper/moderation/{item_id}/notified")
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось отметить карточку %s отправленной: %s", item_id, exc)
    return True


async def moderation_poll_once() -> tuple[int, str | None]:
    """Один проход по очереди: ТОЛЬКО pending (авто-одобренные не спамят в чат).

    Возвращает `(отправлено, ошибка)`: ошибка API не должна выглядеть как
    «карточек 0».
    """
    if not TG_ADMIN_CHAT_ID:
        return 0, None
    try:
        response = await _api_call(
            "GET",
            "/scraper/moderation",
            params={
                "status": "pending",
                "source_type": "telegram",
                "notified": "false",
                "limit": MODERATION_BATCH,
            },
        )
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"
        logging.warning("Опрос очереди модерации не удался: %s", message)
        return 0, message[:200]
    if response.status_code != 200:
        message = f"HTTP {response.status_code}: {response.text[:120]}"
        logging.warning("Очередь модерации: %s", message)
        return 0, message[:200]

    sent = 0
    for item in response.json() or []:
        if await send_moderation_card(item):
            sent += 1
    return sent, None


async def moderation_worker() -> None:
    if not TG_ADMIN_CHAT_ID:
        logging.info("Модерация Telegram выключена: TG_ADMIN_CHAT_ID не задан")
        return
    logging.info(
        "Модерация Telegram включена: админ-чат %s, опрос каждые %s c",
        TG_ADMIN_CHAT_ID,
        MODERATION_POLL_SECONDS,
    )
    while True:
        try:
            await moderation_poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — цикл не должен умирать
            logging.exception("Ошибка в цикле модерации")
        await asyncio.sleep(MODERATION_POLL_SECONDS)


async def reports_poll_once(*, notify: bool = True) -> int:
    """Опрос новых обращений и уведомление в `TG_ADMIN_CHAT_ID`."""
    global _REPORTS_SEEDED
    if not TG_ADMIN_CHAT_ID:
        return 0
    items: list[dict] = []
    for status_value in ("open", "auto_quarantined"):
        try:
            response = await _api_call(
                "GET", REPORTS_API, params={"status": status_value, "limit": 20}
            )
        except Exception as exc:  # noqa: BLE001
            logging.warning("Опрос обращений (%s) не удался: %s", status_value, exc)
            continue
        if response.status_code != 200:
            logging.warning(
                "Опрос обращений (%s): HTTP %s %s",
                status_value,
                response.status_code,
                response.text[:120],
            )
            continue
        items.extend(response.json() or [])

    # W4-04: персистентный список просмотренных жалоб (против спама на рестарте).
    if not _REPORTS_SEEDED:
        found_seen, persisted_seen = await bot_storage.bot_state_get(_SEEN_REPORTS_STATE_KEY)
        if found_seen and isinstance(persisted_seen, list):
            for raw_id in persisted_seen:
                try:
                    _SEEN_REPORT_IDS.add(int(raw_id))
                except (TypeError, ValueError):
                    pass
            if _SEEN_REPORT_IDS:
                _REPORTS_SEEDED = True

    seeded = _REPORTS_SEEDED
    fresh: list[dict] = []
    seen_changed = False
    for item in items:
        try:
            rid = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not rid or rid in _SEEN_REPORT_IDS:
            continue
        _SEEN_REPORT_IDS.add(rid)
        seen_changed = True
        # Первый проход не спамит чат open-тикетами, но `auto_quarantined`
        # показываем сразу: материал уже скрыт от студентов после рестарта бота.
        if not seeded and item.get("status") != "auto_quarantined":
            continue
        fresh.append(item)
    _REPORTS_SEEDED = True
    if seen_changed:
        trimmed = sorted(_SEEN_REPORT_IDS)[-_SEEN_REPORTS_MAX:]
        await bot_storage.bot_state_put(
            _SEEN_REPORTS_STATE_KEY, trimmed, ttl_seconds=_STATE_TTL_WEEK
        )
    if not notify:
        return len(fresh)
    sent = 0
    for item in fresh:
        try:
            await bot.send_message(
                TG_ADMIN_CHAT_ID, _report_card_text(item), reply_markup=_report_keyboard(item)
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось отправить уведомление %s: %s", item.get("id"), exc)
    return sent


async def reports_notify_worker() -> None:
    if not TG_ADMIN_CHAT_ID:
        logging.info("Уведомления о жалобах выключены: TG_ADMIN_CHAT_ID не задан")
        return
    logging.info(
        "Уведомления о жалобах включены: админ-чат %s, опрос каждые %s c",
        TG_ADMIN_CHAT_ID,
        REPORT_POLL_SECONDS,
    )
    while True:
        try:
            await reports_poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — цикл не должен умирать
            logging.exception("Ошибка в цикле уведомлений о жалобах")
        await asyncio.sleep(REPORT_POLL_SECONDS)


# --- Пакет D: `/discover` и тихий дайджест находок источников -----------------

_LAST_DISCOVERY_DIGEST_AT: float = 0.0


def _discovery_card_text(item: dict) -> str:
    """Короткая карточка кандидата (чистая функция в `services/discovery_view.py`)."""
    return discovery_view.card_text(item)


def _discovery_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return _keyboard(discovery_view.keyboard_rows(item_id))


async def _send_discovery_cards(chat_id: int, limit: int = 5) -> tuple[int, str | None]:
    """Показывает топ кандидатов `discovered_sources` с кнопками approve/reject."""
    try:
        response = await _api_call(
            "GET", DISCOVERY_API, params={"status": "candidate", "limit": max(1, int(limit))}
        )
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return 0, f"HTTP {response.status_code}: {response.text[:120]}"
    items = list(response.json() or [])
    if not items:
        await bot.send_message(chat_id, "🕸 Новых кандидатов источников нет.")
        return 0, None
    sent = 0
    for item in items:
        try:
            await bot.send_message(
                chat_id,
                _discovery_card_text(item),
                reply_markup=_discovery_keyboard(int(item.get("id") or 0)),
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось отправить кандидата %s: %s", item.get("id"), exc)
    return sent, None


def _msg_text_base(message: types.Message) -> str:
    """Безопасная основа карточки для `edit_text` (текст или подпись)."""
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


@dp.callback_query(F.data.startswith("disc:"))
async def discovery_callback(callback: types.CallbackQuery) -> None:
    """Кнопки карточки `/discover`: approve / reject / skip (только админ-чат)."""
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parsed = discovery_view.parse_callback(callback.data or "")
    if parsed is None:
        await callback.answer("Некорректный кандидат", show_alert=True)
        return
    action, item_id = parsed
    if action == "skip":
        await callback.answer("Пропущено")
        message = callback.message
        if message is not None:
            try:
                await message.edit_text(
                    f"{_msg_text_base(message)[:3500]}\n\n{discovery_view.result_text('skip')}"
                )
            except Exception:  # noqa: BLE001 — карточка могла быть удалена
                pass
        return
    endpoint = "approve" if action == "approve" else "reject"
    try:
        response = await _api_call("POST", f"{DISCOVERY_API}/{item_id}/{endpoint}")
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка API: {exc}", show_alert=True)
        return
    if response.status_code >= 400:
        detail = response.text[:150]
        try:
            detail = str((response.json() or {}).get("detail") or detail)
        except Exception:  # noqa: BLE001
            pass
        await callback.answer(f"API {response.status_code}: {detail}", show_alert=True)
        return
    await callback.answer("Готово")
    done = discovery_view.result_text(action)
    message = callback.message
    if message is not None:
        try:
            await message.edit_text(
                f"{_msg_text_base(message)[:3500]}\n\n{done}", reply_markup=None
            )
        except Exception:  # noqa: BLE001 — карточка могла быть удалена
            pass


async def discovery_digest_once(*, now: float | None = None) -> int:
    """Тихий дайджест: не чаще 1 раза в сутки, персистится в backend Redis против спама на рестарте."""
    global _LAST_DISCOVERY_DIGEST_AT
    import time

    if not TG_ADMIN_CHAT_ID:
        return 0
    current = time.time() if now is None else float(now)
    # Если локальный кэш пуст (например после рестарта контейнера) — читаем из backend Redis.
    if not _LAST_DISCOVERY_DIGEST_AT and now is None:
        found, saved_ts = await bot_storage.bot_state_get(_DIGEST_STATE_KEY)
        if found:
            try:
                _LAST_DISCOVERY_DIGEST_AT = float(saved_ts or 0.0)
            except (TypeError, ValueError):
                pass
    if _LAST_DISCOVERY_DIGEST_AT and (
        current - _LAST_DISCOVERY_DIGEST_AT
    ) < DISCOVERY_DIGEST_INTERVAL_SECONDS:
        return 0
    try:
        response = await _api_call("GET", f"{DISCOVERY_API}/summary", params={"hours": 24})
    except Exception as exc:  # noqa: BLE001
        logging.info("Сводка находок недоступна: %s", exc)
        return 0
    if response.status_code != 200:
        return 0
    payload = response.json() or {}
    new_count = int(payload.get("new_candidates") or 0)
    _LAST_DISCOVERY_DIGEST_AT = current
    await bot_storage.bot_state_put(
        _DIGEST_STATE_KEY, current, ttl_seconds=_STATE_TTL_WEEK
    )
    # Пакет F1: при включённом автопилоте не требуем ручных действий —
    # только короткая тихая сводка «что автопилот сделал за сутки».
    if DISCOVERY_AUTOPILOT_ENABLED and not DISCOVERY_DIGEST_AUTO_NOTIFY:
        approved = int(payload.get("auto_approved") or 0)
        rejected = int(payload.get("auto_rejected") or 0)
        if approved <= 0 and rejected <= 0:
            return 0
        text_value = discovery_view.autopilot_digest_text(approved, rejected)
    else:
        if new_count <= 0:
            return 0
        text_value = discovery_view.digest_text(new_count)
    try:
        await bot.send_message(TG_ADMIN_CHAT_ID, text_value)
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось отправить дайджест находок: %s", exc)
        return 0
    return 1


async def discovery_digest_worker() -> None:
    if not TG_ADMIN_CHAT_ID:
        logging.info("Дайджест находок выключен: TG_ADMIN_CHAT_ID не задан")
        return
    while True:
        try:
            await discovery_digest_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — цикл не должен умирать
            logging.exception("Ошибка в цикле дайджеста находок")
        await asyncio.sleep(DISCOVERY_POLL_SECONDS)


async def on_startup() -> None:
    # Пакет F2: команды меню Telegram (`/start`, `/tree`, `/library`, …).
    await setup_bot_commands(bot)
    _BACKGROUND_TASKS.append(asyncio.create_task(moderation_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(reports_notify_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(discovery_digest_worker()))


async def on_shutdown() -> None:
    for task in _BACKGROUND_TASKS:
        task.cancel()
    _BACKGROUND_TASKS.clear()
    await close_async_http_clients()


@dp.callback_query(F.data.startswith("tgmod:"))
async def moderation_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = parse_callback(callback.data or "")
    if parsed is None:
        await callback.answer()
        return
    if not _is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return

    action, item_id, extra = parsed

    if action == "approve":
        await _resolve(callback, state, item_id, {"decision": "approve"})
    elif action == "reject":
        await _resolve(callback, state, item_id, {"decision": "reject"})
    elif action == "subject":
        await state.set_state(ModerationStates.waiting_subject)
        await state.update_data(mod_item_id=item_id, mod_subject_id=None)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "🏷 Отправьте название предмета (можно часть: «матан», «физика»)."
            )
    elif action == "subject_set":
        subject_id = int(extra) if extra.isdigit() else 0
        await state.update_data(mod_item_id=item_id, mod_subject_id=subject_id)
        await state.set_state(ModerationStates.waiting_teacher)
        await callback.answer("Предмет сохранён")
        if callback.message:
            await callback.message.answer(
                "Шаг 2/2: отправьте ФИО преподавателя или нажмите «Без преподавателя».",
                reply_markup=_keyboard(teacher_keyboard(item_id, [])),
            )
    elif action == "teacher":
        await state.set_state(ModerationStates.waiting_teacher)
        await state.update_data(mod_item_id=item_id)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "👩‍🏫 Отправьте ФИО преподавателя (достаточно фамилии).",
                reply_markup=_keyboard(teacher_keyboard(item_id, [])),
            )
    elif action == "teacher_set":
        teacher_id = int(extra) if extra.isdigit() else 0
        data = await state.get_data()
        payload: dict = {"decision": "approve", "teacher_id": teacher_id}
        if data.get("mod_subject_id"):
            payload["subject_id"] = int(data["mod_subject_id"])
        await _resolve(callback, state, item_id, payload)
    elif action == "skip_teacher":
        data = await state.get_data()
        payload = {"decision": "approve"}
        if data.get("mod_subject_id"):
            payload["subject_id"] = int(data["mod_subject_id"])
        await _resolve(callback, state, item_id, payload)
    elif action == "cancel":
        await state.clear()
        await callback.answer("Отменено")
    else:
        await callback.answer()


@dp.message(ModerationStates.waiting_subject, F.text, ~F.text.startswith("/"))
async def moderation_subject_text(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message):
        return
    data = await state.get_data()
    item_id = int(data.get("mod_item_id") or 0)
    query = (message.text or "").strip()
    if not item_id:
        await state.clear()
        return
    if len(query) < 2:
        await message.answer("Слишком короткий запрос — пришлите название предмета.")
        return

    subjects = await _suggest_subjects(query)
    if not subjects:
        await message.answer(
            "Предмет не найден в справочнике. Уточните запрос или одобрьте без предмета.",
            reply_markup=_keyboard(subject_keyboard(item_id, [])),
        )
        return
    await message.answer(
        "Выберите предмет:", reply_markup=_keyboard(subject_keyboard(item_id, subjects))
    )


@dp.message(ModerationStates.waiting_teacher, F.text, ~F.text.startswith("/"))
async def moderation_teacher_text(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message):
        return
    data = await state.get_data()
    item_id = int(data.get("mod_item_id") or 0)
    query = (message.text or "").strip()
    if not item_id:
        await state.clear()
        return

    teachers = await _suggest_teachers(query) if query else []
    if not teachers:
        await message.answer(
            "Преподаватель не найден. Можно одобрить без него или уточнить фамилию.",
            reply_markup=_keyboard(teacher_keyboard(item_id, [])),
        )
        return
    await message.answer(
        "Выберите преподавателя:",
        reply_markup=_keyboard(teacher_keyboard(item_id, teachers)),
    )


# --- Fallback-роутер (подключается ПОСЛЕДНИМ) -------------------------------
fallback_router = Router(name="fallback")


@fallback_router.message(StateFilter("*"), F.photo | F.document)
async def file_in_wrong_fsm_state(message: types.Message) -> None:
    """Фото/документ внутри чужого FSM-шага не уходят в UGC (W4-04 P1-33)."""
    await message.answer(
        "⚠️ Сейчас бот ожидает текстовый ответ.\n"
        "Отправьте текст или нажмите /cancel, чтобы отменить текущий шаг."
    )


@fallback_router.message(F.text, F.text.startswith("/"))
async def unknown_command(message: types.Message) -> None:
    command = ((message.text or "").split(maxsplit=1) or [""])[0][:64]
    await message.answer(
        f"🤖 Неизвестная команда {html.escape(command)}.\n"
        "Доступны: /start, /tree, /library, /ai, /teachers, /forum, /upload, "
        "/cabinet, /cancel, /settings. Для администратора: /mod, /reports, /discover, "
        "/add_tg, /add_github, /add_site.",
        parse_mode="HTML",
    )


dp.include_router(fallback_router)


if __name__ == "__main__":
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    logging.info("Бот запущен...")
    dp.run_polling(bot)
