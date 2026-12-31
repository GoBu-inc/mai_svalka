"""Фоновые воркеры бота: очередь модерации, жалобы и дайджест discovery (Фаза F.5)."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from aiogram.types import FSInputFile

from ..services import discovery_view
from ..services.moderation_view import format_card, moderation_keyboard
from . import storage as bot_storage
from .admin_panel import _caption, _keyboard, _report_card_text, _report_keyboard
from .alerts_worker import (  # noqa: F401
    alerts_poll_once,
    alerts_worker,
    heartbeat_worker,
    is_tg_network_error,
    tg_network_backoff,
    touch_bot_heartbeat,
)
from .bot_core import (
    DISCOVERY_API,
    DISCOVERY_AUTOPILOT_ENABLED,
    DISCOVERY_DIGEST_AUTO_NOTIFY,
    DISCOVERY_DIGEST_INTERVAL_SECONDS,
    DISCOVERY_POLL_SECONDS,
    MODERATION_BATCH,
    MODERATION_POLL_SECONDS,
    REPORTS_API,
    REPORT_POLL_SECONDS,
    TG_ADMIN_CHAT_ID,
    _DIGEST_STATE_KEY,
    _MAX_MOD_FILE_BYTES,
    _SEEN_REPORTS_MAX,
    _SEEN_REPORTS_STATE_KEY,
    _STATE_TTL_WEEK,
    _api_call,
    _staging_file,
    bot,
)

_SEEN_REPORT_IDS: set[int] = set()
_REPORTS_SEEDED = False
_LAST_DISCOVERY_DIGEST_AT: float = 0.0

#: Временный TTL-кэш на случай, если карточка уже ушла в TG, а `/notified` дал сбой.
_RECENTLY_NOTIFIED: dict[int, float] = {}
_RECENTLY_NOTIFIED_TTL_SECONDS = 300.0
_RECENTLY_NOTIFIED_MAX = 500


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


def _prune_recently_notified(now_mono: float) -> None:
    expired = [
        item_id
        for item_id, ts in _RECENTLY_NOTIFIED.items()
        if (now_mono - ts) >= _RECENTLY_NOTIFIED_TTL_SECONDS
    ]
    for item_id in expired:
        _RECENTLY_NOTIFIED.pop(item_id, None)
    if len(_RECENTLY_NOTIFIED) > _RECENTLY_NOTIFIED_MAX:
        overflow = sorted(_RECENTLY_NOTIFIED.items(), key=lambda kv: kv[1])
        for item_id, _ts in overflow[: len(_RECENTLY_NOTIFIED) - _RECENTLY_NOTIFIED_MAX]:
            _RECENTLY_NOTIFIED.pop(item_id, None)


async def send_moderation_card(item: dict) -> bool:
    """Отправляет карточку в TG_ADMIN_CHAT_ID и помечает её как уведомлённую."""
    item_id = int(item.get("id") or 0)
    if not item_id or tg_network_backoff.is_open():
        return False
    now_mono = time.monotonic()
    _prune_recently_notified(now_mono)
    if item_id in _RECENTLY_NOTIFIED:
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
        tg_network_backoff.record_success()
    except Exception as exc:  # noqa: BLE001 — бот не должен падать
        if is_tg_network_error(exc):
            tg_network_backoff.record_failure(exc, source="moderation_worker")
        else:
            logging.warning("Не удалось отправить карточку %s: %s", item_id, exc)
        return False

    notified_ok = False
    try:
        resp = await _cur_api_call()("POST", f"/scraper/moderation/{item_id}/notified")
        status_code = int(getattr(resp, "status_code", 200) or 200)
        notified_ok = status_code < 400
        if not notified_ok:
            logging.warning(
                "Не удалось отметить карточку %s отправленной: HTTP %s", item_id, status_code
            )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Не удалось отметить карточку %s отправленной: %s", item_id, exc)
    if not notified_ok:
        _RECENTLY_NOTIFIED[item_id] = time.monotonic()
        _prune_recently_notified(_RECENTLY_NOTIFIED[item_id])
    return True


async def moderation_poll_once() -> tuple[int, str | None]:
    """Один проход по очереди: ТОЛЬКО pending (авто-одобренные не спамят в чат)."""
    if not _admin_chat_id() or tg_network_backoff.is_open():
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
        elif tg_network_backoff.is_open():
            break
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
        await asyncio.sleep(max(float(MODERATION_POLL_SECONDS), tg_network_backoff.remaining()))


async def reports_poll_once(*, notify: bool = True) -> int:
    """Опрос новых обращений и уведомление в `TG_ADMIN_CHAT_ID`."""
    global _REPORTS_SEEDED, _SEEN_REPORT_IDS
    if not _admin_chat_id() or (notify and tg_network_backoff.is_open()):
        return 0
    items: list[dict[str, Any]] = []
    any_fetch_ok = False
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
        any_fetch_ok = True
        items.extend(response.json() or [])

    if not any_fetch_ok:
        return 0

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
    fresh: list[dict[str, Any]] = []
    seen_changed = False
    for item in items:
        try:
            rid = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not rid or rid in _SEEN_REPORT_IDS:
            continue
        if not seeded and item.get("status") != "auto_quarantined":
            _SEEN_REPORT_IDS.add(rid)
            seen_changed = True
            continue
        fresh.append(item)

    _REPORTS_SEEDED = True
    sent = 0
    if not notify:
        for item in fresh:
            try:
                rid = int(item.get("id") or 0)
            except (TypeError, ValueError):
                rid = 0
            if rid:
                _SEEN_REPORT_IDS.add(rid)
                seen_changed = True
        sent = len(fresh)
    else:
        for item in fresh:
            try:
                rid = int(item.get("id") or 0)
            except (TypeError, ValueError):
                rid = 0
            try:
                await _cur_bot().send_message(
                    _admin_chat_id(), _report_card_text(item), reply_markup=_report_keyboard(item)
                )
                tg_network_backoff.record_success()
                sent += 1
                if rid:
                    _SEEN_REPORT_IDS.add(rid)
                    seen_changed = True
            except Exception as exc:  # noqa: BLE001
                if is_tg_network_error(exc):
                    tg_network_backoff.record_failure(exc, source="reports_notify_worker")
                    break
                logging.warning("Не удалось отправить уведомление %s: %s", item.get("id"), exc)

    if len(_SEEN_REPORT_IDS) > _SEEN_REPORTS_MAX:
        _SEEN_REPORT_IDS = set(sorted(_SEEN_REPORT_IDS)[-_SEEN_REPORTS_MAX:])
        seen_changed = True
    if seen_changed:
        trimmed = sorted(_SEEN_REPORT_IDS)[-_SEEN_REPORTS_MAX:]
        await bot_storage.bot_state_put(
            _SEEN_REPORTS_STATE_KEY, trimmed, ttl_seconds=_STATE_TTL_WEEK
        )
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
        await asyncio.sleep(max(float(REPORT_POLL_SECONDS), tg_network_backoff.remaining()))


async def discovery_digest_once(*, now: float | None = None) -> int:
    """Тихий дайджест: не чаще 1 раза в сутки, персистится в backend Redis после отправки."""
    global _LAST_DISCOVERY_DIGEST_AT
    if not _admin_chat_id() or tg_network_backoff.is_open():
        return 0
    current = time.time() if now is None else float(now)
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
        tg_network_backoff.record_success()
    except Exception as exc:  # noqa: BLE001
        if is_tg_network_error(exc):
            tg_network_backoff.record_failure(exc, source="discovery_digest_worker")
        else:
            logging.warning("Не удалось отправить дайджест находок: %s", exc)
        return 0

    _LAST_DISCOVERY_DIGEST_AT = current
    await bot_storage.bot_state_put(
        _DIGEST_STATE_KEY, current, ttl_seconds=_STATE_TTL_WEEK
    )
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
        await asyncio.sleep(max(float(DISCOVERY_POLL_SECONDS), tg_network_backoff.remaining()))
