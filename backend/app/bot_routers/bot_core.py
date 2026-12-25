"""Общие настройки, FSM-состояния, клавиатуры и HTTP-хелперы бота (W5-02)."""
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

from ..http_clients import close_async_http_clients, use_async_http_client
from ..services import tg_upload_flow as flow
from ..services import discovery_view
from ..services.search_guard import guard_bot_query
from ..services.tg_identity import resolve_bot_ingest_token
from ..services.throttle import ChatThrottle
from ..services.moderation_view import (
    callback_data,
    format_card,
    moderation_keyboard,
    parse_callback,
    subject_keyboard,
    teacher_keyboard,
)
# Пакет F2: разделы-двойники сайта (каждый — отдельный aiogram.Router).
from . import common as bot_common
from . import tree as tree_section
from . import library as library_section
from . import teachers as teachers_section
from . import ai_search as ai_section
from . import forum as forum_section
from . import cabinet as cabinet_section
from . import storage as bot_storage

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
logger = logging.getLogger(__name__)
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
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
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
    import sys

    _bot_mod = sys.modules.get("app.bot")
    admin_chat_id = _bot_mod.TG_ADMIN_CHAT_ID if _bot_mod is not None else TG_ADMIN_CHAT_ID
    admin_user_ids = _bot_mod.TG_ADMIN_USER_IDS if _bot_mod is not None else TG_ADMIN_USER_IDS
    if not admin_chat_id:
        return False
    chat = getattr(event, "chat", None)
    if chat is None:
        chat = getattr(getattr(event, "message", None), "chat", None)
    if not chat or chat.id != admin_chat_id:
        return False
    if admin_user_ids:
        from_user_id = getattr(getattr(event, "from_user", None), "id", None)
        return bool(from_user_id is not None and int(from_user_id) in admin_user_ids)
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


def _msg_text_base(message: types.Message) -> str:
    """Безопасная основа карточки для `edit_text` (текст или подпись)."""
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def _command_arg(message: types.Message, command: str) -> str:
    """Текст после `/command` (поддерживает и `/command@bot`)."""
    text = str(message.text or "").strip()
    parts = text.split(maxsplit=1)
    if not parts or not parts[0].lstrip("/").split("@", 1)[0].lower() == command:
        return ""
    return parts[1].strip() if len(parts) > 1 else ""
