"""Фоновые воркеры бота: очередь модерации, жалобы и дайджест discovery (W5-02)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

from ..services import discovery_view
from ..services.moderation_view import format_card, moderation_keyboard
from . import common as bot_common
from . import storage as bot_storage
from .bot_core import (
    ADMIN_API_TOKEN,
    API_URL,
    BOT_TOKEN,
    DISCOVERY_API,
    DISCOVERY_AUTOPILOT_ENABLED,
    DISCOVERY_DIGEST_AUTO_NOTIFY,
    DISCOVERY_DIGEST_INTERVAL_SECONDS,
    DISCOVERY_POLL_SECONDS,
    FILTER_MAP,
    PUBLIC_WEB_URL,
    REPORTS_API,
    REPORT_POLL_SECONDS,
    TG_ADMIN_CHAT_ID,
    TG_ADMIN_USER_IDS,
    TG_STAGING_DIR,
    UGC_API,
    UGC_BOT_TOKEN,
    _ADMIN_DENY_TEXT,
    _ALBUM_TTL_SECONDS,
    _DIGEST_STATE_KEY,
    _MAX_ALBUM_BUFFERS,
    _MAX_MOD_FILE_BYTES,
    _SEEN_REPORTS_MAX,
    _SEEN_REPORTS_STATE_KEY,
    _STATE_TTL_WEEK,
    _UGC_BOT_TOKEN_ERR,
    _UGC_BOT_TOKEN_FALLBACK,
    _admin_headers,
    _api_call,
    _command_arg,
    _is_admin,
    _msg_text_base,
    _staging_file,
    _user_cookie,
    bot,
    dp,
    get_course_keyboard,
    get_filter_keyboard,
    get_main_keyboard,
    get_type_keyboard,
    logger,
    FilterStates,
    ModerationStates,
    UploadStates,
    MODERATION_BATCH,
    MODERATION_POLL_SECONDS,
)

from .admin_panel import (
    _caption,
    _keyboard,
    _report_card_text,
    _report_keyboard,
    _send_discovery_cards,
    _send_report_cards,
)
from .alerts_worker import alerts_poll_once, alerts_worker  # noqa: F401

_SEEN_REPORT_IDS: set[int] = set()
_REPORTS_SEEDED = False
_LAST_DISCOVERY_DIGEST_AT: float = 0.0


def _b():
    import sys

    return sys.modules.get("app.bot")


def _cur_bot():
    mod = _b()
    return mod.bot if mod is not None else bot


def _cur_api_call():
    mod = _b()
    return mod._api_call if mod is not None else _api_call


def _admin_chat_id() -> int:
    mod = _b()
    return mod.TG_ADMIN_CHAT_ID if mod is not None else TG_ADMIN_CHAT_ID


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
            await _cur_bot().send_document(
                _admin_chat_id(),
                FSInputFile(path, filename=str(item.get("filename") or "material.bin")),
                caption=_caption(text),
                reply_markup=keyboard,
            )
        elif path and os.path.exists(path):
            await _cur_bot().send_message(
                _admin_chat_id(),
                _caption(text, "📦 Файл больше 50 МБ — отправлена только карточка"),
                reply_markup=keyboard,
            )
        else:
            await _cur_bot().send_message(
                _admin_chat_id(),
                _caption(text, "⚠️ Файл не найден в staging — доступна только карточка"),
                reply_markup=keyboard,
            )
    except Exception as exc:  # noqa: BLE001 — бот не должен падать
        logging.warning("Не удалось отправить карточку %s: %s", item_id, exc)
        return False

    try:
        await _cur_api_call()("POST", f"/scraper/moderation/{item_id}/notified")
    except Exception as exc:  # noqa: BLE001
        logging.info("Не удалось отметить карточку %s отправленной: %s", item_id, exc)
    return True


async def moderation_poll_once() -> tuple[int, str | None]:
    """Один проход по очереди: ТОЛЬКО pending (авто-одобренные не спамят в чат).

    Возвращает `(отправлено, ошибка)`: ошибка API не должна выглядеть как
    «карточек 0».
    """
    if not _admin_chat_id():
        return 0, None
    try:
        response = await _cur_api_call()(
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
    if not _admin_chat_id():
        return 0
    items: list[dict] = []
    for status_value in ("open", "auto_quarantined"):
        try:
            response = await _cur_api_call()(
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
            await _cur_bot().send_message(
                _admin_chat_id(), _report_card_text(item), reply_markup=_report_keyboard(item)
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


async def discovery_digest_once(*, now: float | None = None) -> int:
    """Тихий дайджест: не чаще 1 раза в сутки, персистится в backend Redis против спама на рестарте."""
    global _LAST_DISCOVERY_DIGEST_AT
    import time

    if not _admin_chat_id():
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
        response = await _cur_api_call()("GET", f"{DISCOVERY_API}/summary", params={"hours": 24})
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
        await _cur_bot().send_message(_admin_chat_id(), text_value)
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
