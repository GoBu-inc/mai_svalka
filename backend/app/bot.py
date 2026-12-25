"""Telegram-бот «MAI Student Dump» — фасад запуска и регистрации роутеров (W5-02)."""
from __future__ import annotations

import asyncio
import logging

import httpx
from aiogram import Bot
from aiogram.types import BotCommand

from .http_clients import close_async_http_clients, use_async_http_client

from .bot_routers import (
    admin_panel as _admin_panel,
    background_workers as _bg_workers,
    menu_and_filters as _menu_filters,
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
from .bot_routers.background_workers import (
    alerts_poll_once,
    alerts_worker,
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
    FILTER_MAP,
    MODERATION_BATCH,
    MODERATION_POLL_SECONDS,
    PUBLIC_WEB_URL,
    TG_ADMIN_CHAT_ID,
    TG_ADMIN_USER_IDS,
    TG_PROXY,
    TG_STAGING_DIR,
    UGC_API,
    UGC_BOT_TOKEN,
    FilterStates,
    ModerationStates,
    UploadStates,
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
    dp,
    get_course_keyboard,
    get_filter_keyboard,
    get_main_keyboard,
    get_type_keyboard,
    logger,
    search_throttle,
    teachers_section,
)
from .bot_routers.menu_and_filters import (
    BOT_COMMANDS_LIST,
    MENU_BUTTON_HANDLERS,
    _open_search_hint,
    back_to_filters,
    choose_filter_text,
    cmd_ai_entry,
    cmd_cabinet_entry,
    cmd_forum_entry,
    cmd_library_entry,
    cmd_start,
    cmd_teachers_entry,
    cmd_tree_entry,
    fallback_router,
    file_in_wrong_fsm_state,
    filter_state_non_text,
    fsm_cancel,
    handle_message,
    main_menu_dispatch,
    reset_filters,
    save_course,
    save_discipline,
    save_institute,
    save_teacher,
    unknown_command,
)
from .bot_routers.ugc_upload import (
    _album_add,
    _album_flush_later,
    _download_document,
    _download_photo,
    _fetch_prefs,
    _prefs_keyboard,
    _remember_keyboard,
    _save_prefs,
    _send_ugc,
    _too_big_text,
    _ugc_call,
    _ugc_headers,
    _upload_help,
    cancel_upload,
    cmd_cancel,
    cmd_settings,
    cmd_upload,
    process_discipline,
    process_file,
    process_title,
    process_type,
    ugc_document,
    ugc_photo,
    ugc_prefs_callback,
)

# Строгий порядок приоритетов (аналогичен монолитному bot.py):
# 1) меню/команды/UGC/админка → 2) секции bot_routers → 3) текстовый поиск/FSM → 4) fallback.
from .bot_routers import (
    ai_search as _ai_section,
    cabinet as _cabinet_section,
    forum as _forum_section,
    library as _library_section,
    teachers as _teachers_section,
    tree as _tree_section,
)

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
dp.include_router(_menu_filters.router)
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
    # Пакет F2: команды меню Telegram (`/start`, `/tree`, `/library`, …).
    await setup_bot_commands(bot)
    _BACKGROUND_TASKS.append(asyncio.create_task(moderation_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(reports_notify_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(discovery_digest_worker()))
    _BACKGROUND_TASKS.append(asyncio.create_task(alerts_worker()))


async def on_shutdown() -> None:
    for task in _BACKGROUND_TASKS:
        task.cancel()
    _BACKGROUND_TASKS.clear()
    await close_async_http_clients()


if __name__ == "__main__":
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    logging.info("Бот запущен...")
    dp.run_polling(bot)
