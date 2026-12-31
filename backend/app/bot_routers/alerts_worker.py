"""Периодические Telegram-алерты администратору с cooldown/dedup (W5-04)."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import time
from typing import Any

try:
    from aiogram.exceptions import TelegramNetworkError as _TelegramNetworkError
except ImportError:  # pragma: no cover
    _TelegramNetworkError = None  # type: ignore[assignment,misc]

try:
    from aiohttp import ClientConnectorError as _ClientConnectorError
except ImportError:  # pragma: no cover
    _ClientConnectorError = None  # type: ignore[assignment,misc]

from . import storage as bot_storage
from .bot_core import TG_ADMIN_CHAT_ID

logger = logging.getLogger(__name__)

ALERT_POLL_SECONDS = max(30, int(os.getenv("TG_ALERT_POLL_SECONDS") or 120))
ALERT_COOLDOWN_SECONDS = max(60, int(os.getenv("TG_ALERT_COOLDOWN_SECONDS") or 3600))
LOCK_STALE_SECONDS = 900  # 15 минут
TG_BACKOFF_SCHEDULE: tuple[float, ...] = (60.0, 180.0, 600.0)
TG_SUMMARY_WARN_INTERVAL_SEC = 300.0

_LOCAL_COOLDOWNS: dict[str, float] = {}


def is_tg_network_error(exc: BaseException) -> bool:
    """True для сетевых/транспортных сбоев Telegram API (TelegramNetworkError/ClientConnectorError/OSError)."""
    if isinstance(exc, OSError):
        return True
    if _TelegramNetworkError is not None and isinstance(exc, _TelegramNetworkError):
        return True
    if _ClientConnectorError is not None and isinstance(exc, _ClientConnectorError):
        return True
    return False


class TelegramNetworkBackoff:
    """Общий exponential backoff / circuit-breaker (60s -> 180s -> 600s) для фоновых воркеров бота."""

    def __init__(
        self,
        delays: tuple[float, ...] = TG_BACKOFF_SCHEDULE,
        summary_interval_sec: float = TG_SUMMARY_WARN_INTERVAL_SEC,
    ) -> None:
        self.delays = tuple(float(d) for d in delays) or (60.0, 180.0, 600.0)
        self.summary_interval_sec = max(1.0, float(summary_interval_sec))
        self._failures = 0
        self._open_until = 0.0
        self._last_summary_at = 0.0
        self._suppressed = 0

    def is_open(self, *, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        return ts < self._open_until

    def remaining(self, *, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else float(now)
        return max(0.0, self._open_until - ts)

    def record_success(self) -> None:
        self._failures = 0
        self._open_until = 0.0
        self._suppressed = 0

    def reset(self) -> None:
        self.record_success()
        self._last_summary_at = 0.0

    def record_failure(
        self, exc: BaseException, *, source: str = "bot", now: float | None = None
    ) -> float:
        ts = time.monotonic() if now is None else float(now)
        if ts < self._open_until:
            self._suppressed += 1
            return self._open_until - ts
        self._failures += 1
        delay = self.delays[min(self._failures - 1, len(self.delays) - 1)]
        self._open_until = ts + delay
        if self._last_summary_at <= 0.0 or (ts - self._last_summary_at) >= self.summary_interval_sec:
            logger.warning(
                "Сеть Telegram недоступна (%s: %s); пауза %.0f с, подавлено ошибок: %d",
                source,
                type(exc).__name__,
                delay,
                self._suppressed,
            )
            self._suppressed = 0
            self._last_summary_at = ts
        else:
            self._suppressed += 1
        return delay


tg_network_backoff = TelegramNetworkBackoff()


def _b():
    import sys

    return sys.modules.get("app.bot")


def _cur_bot():
    mod = _b()
    if mod is not None:
        return mod.bot
    from .bot_core import bot

    return bot


def _cur_api_call():
    mod = _b()
    if mod is not None:
        return mod._api_call
    from .bot_core import _api_call

    return _api_call


def _admin_chat_id() -> int:
    mod = _b()
    return mod.TG_ADMIN_CHAT_ID if mod is not None else TG_ADMIN_CHAT_ID


def evaluate_alert_conditions(
    *,
    backend_ready: bool,
    backend_error: str | None = None,
    status_payload: dict[str, Any] | None = None,
    lock_stale_seconds: int = LOCK_STALE_SECONDS,
) -> list[tuple[str, str]]:
    """Возвращает список `(alert_key, text)` по критичным условиям стенда."""
    alerts: list[tuple[str, str]] = []
    if not backend_ready:
        detail = f" ({backend_error})" if backend_error else ""
        alerts.append(("backend_down", f"🚨 АЛЕРТ: backend недоступен или не готов{detail}"))
        return alerts

    data = status_payload or {}
    if data.get("scraper_ok") is False:
        err = data.get("scraper_error") or "unknown"
        alerts.append(("scraper_down", f"🚨 АЛЕРТ: scraper недоступен/не здоров ({err})"))

    dead = int(data.get("outbox_dead") or 0)
    if dead > 0:
        alerts.append(("outbox_dead", f"🚨 АЛЕРТ: в outbox_events {dead} dead-событий"))

    p_age = data.get("pipeline_lock_age_sec")
    if isinstance(p_age, (int, float)) and p_age > lock_stale_seconds:
        mins = int(p_age // 60)
        alerts.append(
            ("lock_pipeline", f"⚠️ АЛЕРТ: pipeline.lock удерживается {mins} мин (> 15 мин)")
        )

    t_age = data.get("telegram_lock_age_sec")
    if isinstance(t_age, (int, float)) and t_age > lock_stale_seconds:
        mins = int(t_age // 60)
        alerts.append(
            ("lock_telegram", f"⚠️ АЛЕРТ: telegram.lock удерживается {mins} мин (> 15 мин)")
        )

    if data.get("llm_budget_blocked"):
        reason = data.get("llm_budget_reason") or "дневной лимит"
        alerts.append(("llm_budget", f"💰 АЛЕРТ: сработал стоп-кран DeepSeek ({reason})"))

    return alerts


async def _can_send_alert(alert_key: str, *, now: float, backend_ready: bool) -> bool:
    last_local = _LOCAL_COOLDOWNS.get(alert_key)
    if last_local is not None and (now - last_local) < ALERT_COOLDOWN_SECONDS:
        return False

    state_key = f"alert:cd:{alert_key}"
    if backend_ready:
        try:
            found, saved = await bot_storage.bot_state_get(state_key)
            if found and saved is not None:
                last_ts = float(saved)
                if (now - last_ts) < ALERT_COOLDOWN_SECONDS:
                    _LOCAL_COOLDOWNS[alert_key] = last_ts
                    return False
        except (TypeError, ValueError, Exception):  # noqa: BLE001
            pass
    return True


async def _mark_alert_sent(alert_key: str, *, now: float, backend_ready: bool) -> None:
    """Фиксирует cooldown строго после успешной отправки сообщения в Telegram."""
    _LOCAL_COOLDOWNS[alert_key] = now
    if backend_ready:
        try:
            await bot_storage.bot_state_put(
                f"alert:cd:{alert_key}", now, ttl_seconds=ALERT_COOLDOWN_SECONDS
            )
        except Exception:  # noqa: BLE001
            pass


def touch_bot_heartbeat(path: str = "/tmp/bot_alive") -> None:
    """Обновляет mtime heartbeat-файла для Docker healthcheck."""
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{int(time.time())}\n", encoding="utf-8")
    except OSError as exc:
        logger.debug("touch_bot_heartbeat(%s) failed: %s", path, exc)


async def heartbeat_worker(
    interval_seconds: float = 15.0, *, path: str = "/tmp/bot_alive"
) -> None:
    """Фоновый heartbeat процесса бота (работает независимо от TG_ADMIN_CHAT_ID)."""
    sleep_sec = max(1.0, float(interval_seconds))
    while True:
        touch_bot_heartbeat(path)
        await asyncio.sleep(sleep_sec)


async def alerts_poll_once(*, now: float | None = None) -> int:
    """Один цикл проверки условий алертов с дедупом/cooldown."""
    chat_id = _admin_chat_id()
    if not chat_id or tg_network_backoff.is_open():
        return 0
    current_ts = time.time() if now is None else float(now)

    backend_ready = False
    backend_error: str | None = None
    status_payload: dict[str, Any] | None = None
    api_call = _cur_api_call()

    try:
        ready_resp = await api_call("GET", "/health/ready")
        backend_ready = ready_resp.status_code == 200
        if not backend_ready:
            backend_error = f"HTTP {ready_resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        backend_error = type(exc).__name__

    if backend_ready:
        try:
            st_resp = await api_call("GET", "/scraper/alerts-status")
            if st_resp.status_code == 200:
                status_payload = st_resp.json() or {}
        except Exception as exc:  # noqa: BLE001
            logger.debug("alerts_worker: /scraper/alerts-status недоступен: %s", exc)

    alerts = evaluate_alert_conditions(
        backend_ready=backend_ready,
        backend_error=backend_error,
        status_payload=status_payload,
    )
    sent = 0
    for key, text_msg in alerts:
        if not await _can_send_alert(key, now=current_ts, backend_ready=backend_ready):
            continue
        try:
            await _cur_bot().send_message(chat_id, text_msg)
            tg_network_backoff.record_success()
            await _mark_alert_sent(key, now=current_ts, backend_ready=backend_ready)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            if is_tg_network_error(exc):
                tg_network_backoff.record_failure(exc, source="alerts_worker")
                break
            logger.warning("alerts_worker: ошибка отправки алерта %s: %s", key, exc)
    return sent


async def alerts_worker() -> None:
    if not _admin_chat_id():
        logger.info("TG-алерты выключены: TG_ADMIN_CHAT_ID не задан")
        return
    logger.info("TG-алерты включены (poll=%ss, cooldown=%ss)", ALERT_POLL_SECONDS, ALERT_COOLDOWN_SECONDS)
    while True:
        try:
            await alerts_poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("alerts_worker: ошибка цикла")
        await asyncio.sleep(max(float(ALERT_POLL_SECONDS), tg_network_backoff.remaining()))


__all__ = [
    "ALERT_COOLDOWN_SECONDS",
    "ALERT_POLL_SECONDS",
    "LOCK_STALE_SECONDS",
    "TG_BACKOFF_SCHEDULE",
    "TG_SUMMARY_WARN_INTERVAL_SEC",
    "TelegramNetworkBackoff",
    "alerts_poll_once",
    "alerts_worker",
    "evaluate_alert_conditions",
    "heartbeat_worker",
    "is_tg_network_error",
    "tg_network_backoff",
    "touch_bot_heartbeat",
]
