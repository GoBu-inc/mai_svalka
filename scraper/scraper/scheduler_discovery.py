"""Планирование задач discovery (GitHub/TG/Web) и автопилота (W5-02)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .logging_setup import get_logger
from .scheduler_state import (
    _last_marker,
    _record_scheduler_state,
    _record_scheduler_status,
    interval_due,
    parse_iso_datetime,
)
from .settings import Settings

logger = get_logger("scheduler")
_AUTO_DECIDE_LOCK = threading.Lock()


def _s():
    from . import scheduler as _mod

    return _mod



def maybe_run_discovery(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Пакет D: периодический discovery-тик (GitHub-поиск + очередь находок).

    По умолчанию раз в сутки (`DISCOVERY_INTERVAL_HOURS=24`). Уважает лимиты
    GitHub (`X-RateLimit-Remaining`): при исчерпании квоты — мягкая пауза.
    """
    if not bool(getattr(settings, "discovery_enabled", True)):
        return None
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_discovery_at"),
        hours=int(getattr(settings, "discovery_interval_hours", 24) or 24),
    ):
        return None
    from .discovery import run_discovery_tick

    logger.info("DISCOVERY: старт (интервал %s ч)", settings.discovery_interval_hours)
    try:
        summary = run_discovery_tick(settings)
    except Exception as exc:  # noqa: BLE001
        logger.exception("DISCOVERY упал")
        summary = {"error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    _record_scheduler_state(
        settings,
        "last_discovery_at",
        {
            "last_discovery_status": "error" if summary.get("error") else "ok",
            "last_discovery_summary": {
                key: summary.get(key)
                for key in (
                    "proposed_count",
                    "found",
                    "queries",
                    "authors_expanded",
                    "paused",
                    "skipped",
                    "error",
                )
                if key in summary
            },
        },
    )
    return summary


def maybe_run_auto_decide(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Пакет F1: периодический запуск автопилота источников (`discovered_sources`).

    Backend сам принимает/отсеивает кандидатов (2 ступени: решение + post-check).
    Интервал `AUTO_DECIDE_INTERVAL_MINUTES` (60), выключается `AUTO_DISCOVERY_DECIDE=false`.
    """
    if not bool(getattr(settings, "auto_discovery_decide", True)):
        return None
    if not _AUTO_DECIDE_LOCK.acquire(blocking=False):
        return None
    try:
        now = now or datetime.now().astimezone()
        minutes = int(getattr(settings, "auto_decide_interval_minutes", 60) or 60)
        if not interval_due(
            now=now,
            last_run_at=_last_marker(settings, "last_auto_decide_at"),
            minutes=minutes,
        ):
            return None
        from .discovery import apply_auto_decide

        try:
            summary = apply_auto_decide(settings)
        except Exception as exc:  # noqa: BLE001 — автопилот не должен ронять тик
            logger.exception("Автопилот источников упал")
            summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        summary = dict(summary or {})
        decide = summary.get("auto_decide") or {}
        post_check = summary.get("post_check") or {}
        if not summary.get("ok"):
            logger.warning(
                "AUTOPILOT источников недоступен (%s) — повтор на следующем тике",
                summary.get("error") or summary.get("reason") or "unknown",
            )
            return summary
        _record_scheduler_state(
            settings,
            "last_auto_decide_at",
            {
                "last_auto_decide_status": "ok",
                "last_auto_decide_summary": {
                    "approved": decide.get("approved"),
                    "rejected": decide.get("rejected"),
                    "waiting": decide.get("waiting"),
                    "scanned": decide.get("scanned"),
                    "disabled": post_check.get("disabled"),
                    "error": summary.get("error"),
                },
            },
        )
        logger.info(
            "AUTOPILOT источников: ok=%s кандидатов=%s approve=%s reject=%s waiting=%s "
            "post-check отключено=%s%s",
            summary.get("ok"),
            decide.get("scanned"),
            decide.get("approved"),
            decide.get("rejected"),
            decide.get("waiting"),
            post_check.get("disabled"),
            f" error={summary.get('error')}" if summary.get("error") else "",
        )
        return summary
    finally:
        _AUTO_DECIDE_LOCK.release()


def maybe_run_tg_discovery(
    settings: Settings, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Пакет H: глобальный поиск публичных Telegram-каналов МАИ.

    Интервал `TG_DISCOVERY_INTERVAL_HOURS=24`; `TG_DISCOVERY_ENABLED=false` —
    выкл. Уважает `tg_discovery_cooldown_until` (FloodWait) и `telegram.lock`.
    Маркер интервала двигается только при `status=ok`: при занятом lock/FloodWait
    задача повторится на следующем тике (после окончания cooldown).
    """
    if not bool(getattr(settings, "tg_discovery_enabled", True)):
        return None
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_tg_discovery_at"),
        hours=int(getattr(settings, "tg_discovery_interval_hours", 24) or 24),
    ):
        return None
    persisted = _s().read_state(settings.scheduler_state)
    cooldown = parse_iso_datetime(persisted.get("tg_discovery_cooldown_until"))
    if cooldown is not None and cooldown > now:
        logger.info("TG DISCOVERY пропущен: cooldown до %s", cooldown.isoformat())
        return None
    from .tg_discovery import run_tg_discovery

    logger.info(
        "TG DISCOVERY: старт (интервал %s ч)", getattr(settings, "tg_discovery_interval_hours", 24)
    )
    try:
        summary = run_tg_discovery(settings)
    except Exception as exc:  # noqa: BLE001 — разведка не должна ронять тик
        logger.exception("TG DISCOVERY упал")
        summary = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    status = str(summary.get("status") or ("error" if summary.get("error") else "ok"))
    payload: dict[str, Any] = {
        "last_tg_discovery_status": status,
        "last_tg_discovery_summary": {
            key: summary.get(key)
            for key in (
                "queries",
                "found",
                "previews",
                "proposed_count",
                "reason",
                "error",
                "cooldown_until",
            )
            if key in summary
        },
    }
    if summary.get("cooldown_until"):
        payload["tg_discovery_cooldown_until"] = summary["cooldown_until"]
    if status == "ok":
        _record_scheduler_state(settings, "last_tg_discovery_at", payload)
    else:
        _record_scheduler_status(settings, payload)
    return summary


def maybe_run_web_discovery(
    settings: Settings, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Пакет H + W5-01 (P1-35): активный веб-поиск (DuckDuckGo + отдельный GitLab).

    При `status == "rate_limited"` (HTTP 202/403/429/капча) выставляет
    `web_discovery_cooldown_until` с экспоненциальным backoff (6 ч → 12 ч → 24 ч,
    от `WEB_DISCOVERY_COOLDOWN_HOURS`). Суточный GitLab (`last_gitlab_discovery_at`)
    отделён от cooldown'а DuckDuckGo, чтобы не долбить ни DDG, ни GitLab каждую минуту.
    """
    if not bool(getattr(settings, "web_discovery_enabled", True)):
        return None
    now = now or datetime.now().astimezone()
    now_utc = (
        now.replace(tzinfo=timezone.utc)
        if now.tzinfo is None
        else now.astimezone(timezone.utc)
    )
    persisted = _s().read_state(settings.scheduler_state)
    interval_hours = int(getattr(settings, "web_discovery_interval_hours", 24) or 24)
    base_cooldown_hours = max(
        1, int(getattr(settings, "web_discovery_cooldown_hours", 6) or 6)
    )

    cooldown_dt = parse_iso_datetime(persisted.get("web_discovery_cooldown_until"))
    if cooldown_dt is not None and cooldown_dt.tzinfo is None:
        cooldown_dt = cooldown_dt.replace(tzinfo=timezone.utc)
    ddg_in_cooldown = cooldown_dt is not None and now_utc < cooldown_dt

    ddg_due = (not ddg_in_cooldown) and interval_due(
        now=now,
        last_run_at=parse_iso_datetime(persisted.get("last_web_discovery_at")),
        hours=interval_hours,
    )
    gitlab_enabled = bool(getattr(settings, "web_discovery_gitlab_enabled", True))
    gitlab_due = gitlab_enabled and interval_due(
        now=now,
        last_run_at=parse_iso_datetime(persisted.get("last_gitlab_discovery_at")),
        hours=interval_hours,
    )
    if not ddg_due and not gitlab_due:
        return None

    from .web_discovery import run_web_discovery

    logger.info(
        "WEB DISCOVERY: старт (ddg_due=%s, gitlab_due=%s, интервал %s ч)",
        ddg_due,
        gitlab_due,
        interval_hours,
    )
    try:
        try:
            summary = run_web_discovery(settings, run_ddg=ddg_due, gitlab=gitlab_due)
        except TypeError:
            # Обратная совместимость со старыми 1-аргументными моками в тестах.
            summary = run_web_discovery(settings)
    except Exception as exc:  # noqa: BLE001 — веб-поиск не должен ронять тик
        logger.exception("WEB DISCOVERY упал")
        summary = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    status = str(summary.get("status") or ("error" if summary.get("error") else "ok"))
    payload: dict[str, Any] = {
        "last_web_discovery_summary": {
            key: summary.get(key)
            for key in (
                "queries",
                "results",
                "verified",
                "gitlab_projects",
                "proposed_count",
                "reason",
                "error",
            )
            if key in summary
        },
    }
    if gitlab_due:
        payload["last_gitlab_discovery_at"] = now_utc.isoformat()

    if ddg_due:
        payload["last_web_discovery_status"] = status
        if status == "rate_limited":
            if str(summary.get("reason") or "") == "duckduckgo_http_202":
                cooldown_until = (now_utc + timedelta(minutes=30)).isoformat()
                payload["web_discovery_cooldown_until"] = cooldown_until
                payload["web_discovery_backoff_level"] = int(
                    persisted.get("web_discovery_backoff_level") or 0
                )
                payload["last_web_discovery_summary"]["cooldown_until"] = cooldown_until
                logger.warning(
                    "WEB DISCOVERY: DuckDuckGo HTTP 202 — короткий cooldown на 30 мин (до %s)",
                    cooldown_until,
                )
                _record_scheduler_status(settings, payload)
            else:
                level = max(0, int(persisted.get("web_discovery_backoff_level") or 0))
                cooldown_hours = min(
                    max(24, base_cooldown_hours), base_cooldown_hours * (2 ** min(level, 2))
                )
                cooldown_until = (now_utc + timedelta(hours=cooldown_hours)).isoformat()
                payload["web_discovery_cooldown_until"] = cooldown_until
                payload["web_discovery_backoff_level"] = level + 1
                payload["last_web_discovery_summary"]["cooldown_until"] = cooldown_until
                logger.warning(
                    "WEB DISCOVERY: DuckDuckGo rate_limited — cooldown на %s ч (до %s, level=%s)",
                    cooldown_hours,
                    cooldown_until,
                    level + 1,
                )
                _record_scheduler_status(settings, payload)
        elif status == "ok":
            payload["web_discovery_cooldown_until"] = None
            payload["web_discovery_backoff_level"] = 0
            payload["last_web_discovery_at"] = now_utc.isoformat()
            _record_scheduler_status(settings, payload)
        else:
            cooldown_until = (
                now_utc + timedelta(hours=min(base_cooldown_hours, 1))
            ).isoformat()
            payload["web_discovery_cooldown_until"] = cooldown_until
            payload["last_web_discovery_summary"]["cooldown_until"] = cooldown_until
            _record_scheduler_status(settings, payload)
    elif gitlab_due:
        _record_scheduler_status(settings, payload)
    return summary
