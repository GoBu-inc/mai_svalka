"""Telegram-бот «STUDENT DUMP» — фасад запуска, middleware и регистрации роутеров (Фаза F.5)."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx
from aiogram import Bot
from aiogram.types import MenuButtonWebApp, WebAppInfo
from aiogram.utils.backoff import BackoffConfig

from .http_clients import close_async_http_clients, use_async_http_client
from .services import tg_upload_flow as flow

from .bot_routers import (
    admin_panel as _admin_panel,
    ai_search as _ai_section,
    cabinet as _cabinet_section,
    common as bot_common,
    forum as _forum_section,
    inline_mode as _inline_mode,
    library as _library_section,
    menu_and_filters as _menu_filters,
    omnibox as _omnibox,
    teachers as _teachers_section,
    tree as _tree_section,
    ugc_upload as _ugc_upload,
)
from .bot_routers.admin_panel import (
    _add_source_command,
    _caption,
    _discovery_card_text,
    _discovery_keyboard,
    _keyboard,
    _patch_card,
    _report_card_text,
    _report_keyboard,
    _resolve,
    _send_discovery_cards,
    _send_report_cards,
    _send_ugc_cards,
    _suggest_subjects,
    _suggest_teachers,
    cmd_add_github,
    cmd_add_site,
    cmd_add_tg,
    cmd_discover,
    cmd_mod,
    cmd_reports,
    discovery_callback,
    moderation_callback,
    moderation_subject_text,
    moderation_teacher_text,
    report_callback,
    ugc_moderation_callback,
)
from .bot_routers.alerts_worker import (
    alerts_poll_once,
    alerts_worker,
    heartbeat_worker,
    touch_bot_heartbeat,
)
from .bot_routers.background_workers import (
    discovery_digest_once,
    discovery_digest_worker,
    moderation_poll_once,
    moderation_worker,
    reports_notify_worker,
    reports_poll_once,
    send_moderation_card,
)
from .bot_routers.bot_core import (
    ADMIN_API_TOKEN,
    API_URL,
    BOT_TOKEN,
    MODERATION_BATCH,
    MODERATION_POLL_SECONDS,
    PUBLIC_WEB_URL,
    TELEGRAM_BOT_USERNAME,
    TG_ADMIN_CHAT_ID,
    TG_ADMIN_USER_IDS,
    TG_PROXY,
    TG_STAGING_DIR,
    UGC_API,
    UGC_BOT_TOKEN,
    WEBAPP_URL,
    ModerationStates,
    _ADMIN_DENY_TEXT,
    _BACKGROUND_TASKS,
    _DIGEST_STATE_KEY,
    _SEEN_REPORTS_STATE_KEY,
    _admin_headers,
    _api_call,
    _command_arg,
    _is_admin,
    _msg_text_base,
    _parse_admin_user_ids,
    _session,
    _staging_file,
    _user_cookie,
    ai_section,
    bot,
    cabinet_section,
    dp,
    forum_section,
    get_bot_username,
    get_main_keyboard,
    library_section,
    logger,
    search_throttle,
    set_bot_username,
    teachers_section,
    tree_section,
)
from .bot_routers.menu_and_filters import (
    BOT_COMMANDS_LIST,
    MENU_BUTTON_HANDLERS,
    _open_search_hint,
    cmd_ai_entry,
    cmd_cabinet_entry,
    cmd_cancel_entry,
    cmd_forum_entry,
    cmd_library_entry,
    cmd_start,
    cmd_teachers_entry,
    cmd_tree_entry,
    fallback_router,
    file_in_wrong_fsm_state,
    fsm_cancel,
    main_menu_dispatch,
    non_text_in_fsm_state,
    unknown_command,
)
from .bot_routers.middlewares import (
    AutoResetFsmOnNavMiddleware,
    CallbackAnswerMiddleware,
    global_error_handler,
)
from .bot_routers.ugc_upload import (
    _send_ugc,
    _upload_help,
    cmd_settings,
    cmd_upload,
    ugc_document,
    ugc_photo,
    ugc_prefs_callback,
)

#: Явные реэкспорты контрактов для тестов (`test_bot_api_probe.py` и др.).
REPORTS_API = f"{API_URL}/reports"
UGC_MODERATION_API = f"{API_URL}/moderation"


class ThrottledWarningFilter(logging.Filter):
    """Ограничивает повторяющиеся WARNING-сообщения (не чаще 1 раза за `window_sec`)."""

    def __init__(self, window_sec: float = 60.0, max_keys: int = 256) -> None:
        super().__init__()
        self.window_sec = max(1.0, float(window_sec))
        self.max_keys = max(16, int(max_keys))
        self._last_seen: dict[str, float] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.ERROR or record.levelno < logging.WARNING:
            return True
        key = f"{record.name}:{record.levelno}:{record.msg}"
        now = time.monotonic()
        prev = self._last_seen.get(key)
        if prev is not None and (now - prev) < self.window_sec:
            return False
        if len(self._last_seen) >= self.max_keys:
            expired = [k for k, ts in self._last_seen.items() if (now - ts) >= self.window_sec]
            for k in expired:
                self._last_seen.pop(k, None)
            if len(self._last_seen) >= self.max_keys:
                oldest = min(self._last_seen.items(), key=lambda kv: kv[1])[0]
                self._last_seen.pop(oldest, None)
        self._last_seen[key] = now
        return True


def attach_aiogram_log_filters(window_sec: float = 60.0) -> ThrottledWarningFilter:
    """Вешает ThrottledWarningFilter на логгеры `aiogram.dispatcher` и `aiogram.event`."""
    filt = ThrottledWarningFilter(window_sec=window_sec)
    for name in ("aiogram.dispatcher", "aiogram.event"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, ThrottledWarningFilter) for f in lg.filters):
            lg.addFilter(filt)
    return filt


attach_aiogram_log_filters(window_sec=60.0)

# --- Middleware и глобальный error handler ----------------------------------
dp.callback_query.outer_middleware(CallbackAnswerMiddleware())
dp.callback_query.outer_middleware(AutoResetFsmOnNavMiddleware())
dp.errors.register(global_error_handler)

# --- Порядок приоритетов роутеров (SPEC F.5) --------------------------------
dp.include_router(bot_common.router)
dp.include_router(_menu_filters.pre_router)
dp.include_router(_ugc_upload.router)
dp.include_router(_admin_panel.router)
for _section_router in (
    _tree_section.router,
    _library_section.router,
    _teachers_section.router,
    _ai_section.router,
    _forum_section.router,
    _cabinet_section.router,
):
    dp.include_router(_section_router)
dp.include_router(_inline_mode.router)
dp.include_router(_omnibox.router)
dp.include_router(_ugc_upload.fsm_router)
dp.include_router(_admin_panel.callbacks_router)
dp.include_router(fallback_router)


async def setup_bot_commands(target_bot: Bot | None = None) -> bool:
    """Регистрирует команды меню Telegram (`bot.set_my_commands` при старте)."""
    use_bot = target_bot or bot
    try:
        await use_bot.set_my_commands(BOT_COMMANDS_LIST)
        return True
    except Exception as exc:  # noqa: BLE001 — сеть Telegram не должна ронять старт
        logging.warning("Не удалось установить команды меню Telegram: %s", exc)
        return False


async def wait_for_backend_ready(*, timeout_seconds: float = 30.0) -> bool:
    """Короткое ожидание `/health/live` backend перед стартом фоновых воркеров (P3-11)."""
    import time

    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    delay = 1.0
    while time.monotonic() < deadline:
        try:
            async with use_async_http_client(
                "bot_backend_health",
                client_cls=httpx.AsyncClient,
                trust_env=False,
                timeout=2.5,
            ) as (client, is_pooled):
                kwargs = {"timeout": 2.5} if is_pooled else {}
                resp = await client.get(f"{API_URL}/health/live", **kwargs)
                if resp.status_code == 200:
                    return True
        except Exception:  # noqa: BLE001 — backend ещё поднимается
            pass
        await asyncio.sleep(delay)
        delay = min(2.0, delay + 0.5)
    logging.warning("backend /health/live не ответил за %.0fс — продолжаем старт", timeout_seconds)
    return False


async def on_startup() -> None:
    await wait_for_backend_ready()
    try:
        me = await bot.get_me()
        set_bot_username(getattr(me, "username", None))
    except Exception as exc:  # noqa: BLE001
        logging.warning("Не удалось получить username бота через get_me(): %s", exc)

    await setup_bot_commands(bot)

    tma_url = bot_common.tma_web_app_url("/")
    if tma_url:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="STUDENT DUMP",
                    web_app=WebAppInfo(url=tma_url),
                )
            )
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось установить MenuButtonWebApp: %s", exc)

    _BACKGROUND_TASKS.append(asyncio.create_task(heartbeat_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(moderation_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(reports_notify_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(discovery_digest_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(alerts_worker()))


async def on_shutdown() -> None:
    wait_albums = getattr(_ugc_upload, "wait_album_tasks", None)
    if callable(wait_albums):
        try:
            await wait_albums()
        except Exception as exc:  # noqa: BLE001
            logging.warning("Ошибка ожидания фоновых задач альбомов при shutdown: %s", exc)
    tasks = list(_BACKGROUND_TASKS)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _BACKGROUND_TASKS.clear()
    await close_async_http_clients()


if __name__ == "__main__":
    attach_aiogram_log_filters(window_sec=60.0)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    logging.info("Бот STUDENT DUMP запущен...")
    dp.run_polling(
        bot,
        backoff_config=BackoffConfig(min_delay=2.0, max_delay=120.0, factor=2.0, jitter=0.2),
    )
