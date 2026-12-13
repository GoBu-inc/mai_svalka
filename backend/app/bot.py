import asyncio
import hashlib
import html
import os
import logging
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher, types, F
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

from .config import settings as app_settings
from .services.moderation_view import (
    callback_data,
    format_card,
    moderation_keyboard,
    parse_callback,
    subject_keyboard,
    teacher_keyboard,
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
API_URL = "http://backend:8000"
# H-6: базовый адрес сайта для ссылок в ответах бота (env `PUBLIC_WEB_URL`).
PUBLIC_WEB_URL = (os.getenv("PUBLIC_WEB_URL") or app_settings.public_web_url or "http://localhost:5173").rstrip("/")
# H-1: прокси опционален — пусто означает прямое подключение к api.telegram.org.
TG_PROXY = (os.getenv("TG_PROXY") or "").strip()

# --- Фаза 3: полуавтоматическая модерация Telegram-материалов ---
# Куда отправлять карточки (0 = модерация в боте выключена).
TG_ADMIN_CHAT_ID = int(os.getenv("TG_ADMIN_CHAT_ID") or 0)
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
dp = Dispatcher()
_BACKGROUND_TASKS: list[asyncio.Task] = []


def _user_cookie(message: types.Message) -> dict[str, str]:
    """M-10: стабильный `anon_token` бота из `from_user.id`.

    Раньше каждый вызов `POST /materials` без cookie создавал НОВУЮ запись
    `anonymous_users` (и лимиты каждая загрузка считала с нуля). Теперь у
    Telegram-пользователя один стабильный (хэшированный) токен.
    """
    user_id = getattr(getattr(message, "from_user", None), "id", None) or 0
    token = "tg" + hashlib.sha256(f"telegram-bot:{user_id}".encode()).hexdigest()[:40]
    return {"anon_token": token}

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
    kb = [
        [KeyboardButton(text="🌐 Все"), KeyboardButton(text="🧪 Лабы")],
        [KeyboardButton(text="📖 Лекции"), KeyboardButton(text="📝 Тесты")],
        [KeyboardButton(text="🔍 Фильтры"), KeyboardButton(text="📤 Загрузить файл")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True, input_field_placeholder="Введите название...")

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

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await state.update_data(active_filter="all")
    await message.answer(
        "Привет! Я бот Студенческого хаба. 🎓\n"
        "Ищи файлы или настрой фильтры, чтобы найти точную дисциплину.",
        reply_markup=get_main_keyboard()
    )

# --- ОСНОВНОЙ ОБРАБОТЧИК (Поиск и меню) ---
@dp.message(F.text, StateFilter(None))
async def handle_message(message: types.Message, state: FSMContext):
    text = message.text

    if text == "📤 Загрузить файл":
        await state.set_state(UploadStates.waiting_for_file)
        await message.answer("Отправьте мне PDF-файл, который хотите загрузить.")
        return

    if text == "🔍 Фильтры":
        data = await state.get_data()
        await message.answer("Настройте параметры поиска:", reply_markup=get_filter_keyboard(data))
        return

    if text in FILTER_MAP:
        new_filter = FILTER_MAP[text]
        await state.update_data(active_filter=new_filter)
        await message.answer(f"Раздел изменен на: {text}")
        return

    # Логика поиска
    data = await state.get_data()
    params = {"q": text}
    
    if data.get("active_filter") and data["active_filter"] != "all":
        params["type"] = data["active_filter"]
    if data.get("f_discipline"): params["discipline"] = data["f_discipline"]
    if data.get("f_teacher"): params["teacher"] = data["f_teacher"]
    if data.get("f_institute"): params["institute"] = data["f_institute"]
    if data.get("f_course"): params["course"] = data["f_course"]

    await bot.send_chat_action(chat_id=message.chat.id, action="typing")

    async with httpx.AsyncClient(trust_env=False) as client:
        try:
            resp = await client.get(
                f"{API_URL}/search", params=params, cookies=_user_cookie(message)
            )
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

            await message.answer(response_text, parse_mode="HTML", disable_web_page_preview=True)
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
@dp.message(FilterStates.waiting_for_discipline, F.text)
async def save_discipline(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_discipline=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

@dp.message(FilterStates.waiting_for_teacher, F.text)
async def save_teacher(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_teacher=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

@dp.message(FilterStates.waiting_for_institute, F.text)
async def save_institute(message: types.Message, state: FSMContext):
    val = None if message.text.lower() == "сброс" else message.text
    await state.update_data(f_institute=val)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("Фильтр обновлен.", reply_markup=get_main_keyboard())
    await message.answer("Текущие фильтры:", reply_markup=get_filter_keyboard(data))

# --- ЗАГРУЗКА ФАЙЛОВ (Без изменений) ---
@dp.message(UploadStates.waiting_for_file, F.document)
async def process_file(message: types.Message, state: FSMContext):
    doc = message.document
    if not doc.file_name.endswith(".pdf"):
        await message.answer("Пожалуйста, отправьте файл в формате PDF.")
        return
    await state.update_data(file_id=doc.file_id, file_name=doc.file_name)
    await state.set_state(UploadStates.waiting_for_title)
    await message.answer(f"Файл «{doc.file_name}» принят.\n\nШаг 1 из 3: введите название материала.")

@dp.message(UploadStates.waiting_for_title, F.text)
async def process_title(message: types.Message, state: FSMContext):
    await state.update_data(title=message.text)
    await state.set_state(UploadStates.waiting_for_discipline)
    await message.answer("Шаг 2 из 3: введите предмет / дисциплину.")

@dp.message(UploadStates.waiting_for_discipline, F.text)
async def process_discipline(message: types.Message, state: FSMContext):
    await state.update_data(discipline=message.text)
    await state.set_state(UploadStates.waiting_for_type)
    await message.answer("Шаг 3 из 3: выберите тип материала:", reply_markup=get_type_keyboard())

@dp.callback_query(UploadStates.waiting_for_type, F.data.startswith("type_"))
async def process_type(callback: types.CallbackQuery, state: FSMContext):
    mat_type = callback.data.replace("type_", "")
    data = await state.get_data()
    await callback.message.edit_text("Загрузка на сервер...")
    
    file_info = await bot.get_file(data["file_id"])
    file_bytes = await bot.download_file(file_info.file_path)
    
    async with httpx.AsyncClient(trust_env=False) as client:
        files = {'files': (data["file_name"], file_bytes.read(), 'application/pdf')}
        payload = {"title": data["title"], "discipline": data["discipline"], "type": mat_type}

        try:
            # M-10: стабильный cookie → одна запись anonymous_users на пользователя
            # и корректные лимиты загрузок (раньше каждый файл = новый аноним).
            resp = await client.post(
                f"{API_URL}/materials",
                data=payload,
                files=files,
                cookies=_user_cookie(message),
            )
            if resp.status_code == 201:
                await callback.message.edit_text(
                    f"✅ Файл «{html.escape(str(data['title']))}» успешно загружен!"
                )
            elif resp.status_code == 429:
                await callback.message.edit_text(
                    "⏳ Слишком много загрузок — попробуйте позже."
                )
            else:
                await callback.message.edit_text(f"❌ Ошибка сервера: {resp.status_code}")
        except Exception as e:
            await callback.message.edit_text(f"❌ Ошибка соединения: {html.escape(str(e))}")
            
    await state.clear()
    await message.answer("Вы вернулись в главное меню.", reply_markup=get_main_keyboard())

@dp.callback_query(F.data == "cancel_upload")
async def cancel_upload(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Загрузка отменена.")
    await callback.message.answer("Вы вернулись в главное меню.", reply_markup=get_main_keyboard())

# --- ФАЗА 3: ПОЛУАВТОМАТИЧЕСКАЯ МОДЕРАЦИЯ TELEGRAM ---------------------------


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": ADMIN_API_TOKEN} if ADMIN_API_TOKEN else {}


async def _api_call(method: str, path: str, **kwargs) -> httpx.Response:
    """Запрос к внутреннему API backend (без прокси: ALL_PROXY в compose)."""
    async with httpx.AsyncClient(trust_env=False, timeout=20) as client:
        return await client.request(
            method, f"{API_URL}{path}", headers=_admin_headers(), **kwargs
        )


def _is_admin(callback: types.CallbackQuery) -> bool:
    chat = getattr(getattr(callback, "message", None), "chat", None)
    return bool(TG_ADMIN_CHAT_ID and chat and chat.id == TG_ADMIN_CHAT_ID)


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
        if path:
            await bot.send_document(
                TG_ADMIN_CHAT_ID,
                FSInputFile(path, filename=str(item.get("filename") or "material.bin")),
                caption=_caption(text),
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


async def moderation_poll_once() -> int:
    """Один проход по очереди: ТОЛЬКО pending (авто-одобренные не спамят в чат)."""
    if not TG_ADMIN_CHAT_ID:
        return 0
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
        logging.warning("Опрос очереди модерации не удался: %s", exc)
        return 0
    if response.status_code != 200:
        logging.warning("Очередь модерации: HTTP %s", response.status_code)
        return 0

    sent = 0
    for item in response.json() or []:
        if await send_moderation_card(item):
            sent += 1
    return sent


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


async def on_startup() -> None:
    _BACKGROUND_TASKS.append(asyncio.create_task(moderation_worker()))


async def on_shutdown() -> None:
    for task in _BACKGROUND_TASKS:
        task.cancel()
    _BACKGROUND_TASKS.clear()


@dp.message(Command("mod"))
async def cmd_mod(message: types.Message) -> None:
    """Ручной опрос очереди модерации (только в админ-чате)."""
    if not TG_ADMIN_CHAT_ID or message.chat.id != TG_ADMIN_CHAT_ID:
        return
    sent = await moderation_poll_once()
    await message.answer(f"Отправлено карточек: {sent}")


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


@dp.message(ModerationStates.waiting_subject, F.text)
async def moderation_subject_text(message: types.Message, state: FSMContext) -> None:
    if not TG_ADMIN_CHAT_ID or message.chat.id != TG_ADMIN_CHAT_ID:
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


@dp.message(ModerationStates.waiting_teacher, F.text)
async def moderation_teacher_text(message: types.Message, state: FSMContext) -> None:
    if not TG_ADMIN_CHAT_ID or message.chat.id != TG_ADMIN_CHAT_ID:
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


if __name__ == "__main__":
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    logging.info("Бот запущен...")
    dp.run_polling(bot)
