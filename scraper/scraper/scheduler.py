"""Фоновый планировщик: обход по интервалам, ручной запуск, профилирование досье."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import locks, repository
from .ai.client import DeepSeekJSON, llm_health
from .ai.profiler import build_profile
from .crawler import run_source
from .db import ping as db_ping
from .http.health import start_health_server
from .logging_setup import get_logger, setup_logging
from .maintenance import maintenance_due, read_state, write_state
from .settings import Settings, get_settings

logger = get_logger("scheduler")

_state: dict[str, Any] = {
    "started_at": datetime.now(timezone.utc).isoformat(),
    "last_tick": None,
    "last_error": None,
    "runs": 0,
    "profiles": 0,
    "sources_active": 0,
    "tg_sources_active": 0,
    "queue_pending": 0,
    "overnight_pid": None,
    "maintenance": None,
    "auto_tg": None,
    "full_sync": None,
    "startup_sync_active": False,
}
_lock = threading.Lock()


def startup_sync_active() -> bool:
    """Идёт ли фоновый стартовый full-sync (тогда тик/авто-TG не стартуют)."""
    with _lock:
        return bool(_state.get("startup_sync_active"))


def parse_iso_datetime(value: Any) -> datetime | None:
    """ISO-строка/дата → aware-datetime (None при пустом/битом значении)."""
    if isinstance(value, datetime):
        moment = value
    elif value:
        try:
            moment = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def tg_sync_due(
    *,
    now: datetime,
    last_run_at: datetime | None,
    interval_minutes: int,
) -> bool:
    """Пора ли запускать автоматический инкрементальный TG-сбор."""
    return interval_due(now=now, last_run_at=last_run_at, minutes=interval_minutes)


# --- Пакет D: адаптивная частота опроса источников ---------------------------

QUIET_AFTER_DAYS = 30
EMPTY_RUNS_THRESHOLD = 10
QUIET_INTERVAL_HOURS = 168  # 7 дней


def adaptive_interval_hours(
    base_hours: int,
    *,
    last_new_item_at: datetime | None = None,
    empty_runs_count: int = 0,
    now: datetime | None = None,
    quiet_days: int = QUIET_AFTER_DAYS,
    empty_runs_threshold: int = EMPTY_RUNS_THRESHOLD,
    quiet_hours: int = QUIET_INTERVAL_HOURS,
) -> int:
    """Итоговый интервал опроса источника (часы) с учётом «тишины».

    * активный источник (`last_new_item_at` свежий и пустых прогонов мало) —
      обычный `crawl_interval_hours`;
    * `empty_runs_count >= 10` подряд ИЛИ нет новых файлов > 30 дней —
      редкий интервал `quiet_hours` (7 дней), но не меньше базового.
    """
    base = max(1, int(base_hours or 1))
    quiet = max(base, int(quiet_hours or QUIET_INTERVAL_HOURS))
    if int(empty_runs_count or 0) >= max(1, int(empty_runs_threshold)):
        return quiet
    if last_new_item_at is not None:
        moment = last_new_item_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        if (current - moment) > timedelta(days=max(1, int(quiet_days))):
            return quiet
    return base


def interval_due(
    *,
    now: datetime,
    last_run_at: datetime | None,
    minutes: int = 0,
    hours: int = 0,
    days: int = 0,
) -> bool:
    """Универсальная проверка интервала (гибкие расписания Фазы 18)."""
    seconds = max(0, int(minutes)) * 60 + max(0, int(hours)) * 3600 + max(0, int(days)) * 86400
    if last_run_at is None:
        return True
    if last_run_at.tzinfo is None:
        last_run_at = last_run_at.replace(tzinfo=now.tzinfo or timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if seconds <= 0:
        return True
    return (now - last_run_at) >= timedelta(seconds=seconds)


def _cron_field_matches(field: str, value: int, low: int, high: int) -> bool:
    """Одно поле cron (`*`, `*/5`, `1,3`, `1-5`, `4`) для значения `value`."""
    token = str(field or "").strip()
    if token in {"*", "?", ""}:
        return True
    for part in token.split(","):
        base, _, step_raw = part.strip().partition("/")
        step = int(step_raw) if step_raw.isdigit() and int(step_raw) > 0 else 1
        if base in {"*", "?", ""}:
            start, end = low, high
        elif "-" in base:
            left, right = base.split("-", 1)
            if not (left.strip().isdigit() and right.strip().isdigit()):
                continue
            start, end = int(left), int(right)
        elif base.strip().isdigit():
            start = end = int(base)
        else:
            continue
        if start > end:
            if value >= start or value <= end:
                return True
            continue
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_matches(expression: str, now: datetime) -> bool:
    """Совпадает ли момент `now` с 5-польным cron (`0 4 * * 0` — вс 04:00).

    День недели: cron `0`/`7` = воскресенье, `1` = понедельник; локальное время
    контейнера (в проде `TZ=Europe/Moscow`).
    """
    fields = str(expression or "").split()
    if len(fields) != 5:
        return False
    minute, hour, dom, month, dow = fields
    if not _cron_field_matches(minute, now.minute, 0, 59):
        return False
    if not _cron_field_matches(hour, now.hour, 0, 23):
        return False
    if not _cron_field_matches(month, now.month, 1, 12):
        return False
    dom_ok = _cron_field_matches(dom, now.day, 1, 31)
    cron_dow = (now.weekday() + 1) % 7  # Python Mon=0..Sun=6 → cron Sun=0, Mon=1..Sat=6
    dow_ok = _cron_field_matches(dow, cron_dow, 0, 6)
    if cron_dow == 0 and not dow_ok:
        dow_ok = _cron_field_matches(dow, 7, 0, 7)
    dom_restricted = dom.strip() not in {"*", "?", ""}
    dow_restricted = dow.strip() not in {"*", "?", ""}
    if dom_restricted and dow_restricted:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def cron_due(expression: str, now: datetime, last_run_at: datetime | None) -> bool:
    """Пора ли запускать cron-задачу (не чаще одного раза в минуту)."""
    if not cron_matches(expression, now):
        return False
    if last_run_at is not None:
        if last_run_at.tzinfo is None:
            last_run_at = last_run_at.replace(tzinfo=now.tzinfo or timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if abs((now - last_run_at).total_seconds()) < 60:
            return False
    return True


def health_state() -> dict[str, Any]:
    with _lock:
        state = dict(_state)
    state["overnight_pid"] = locks.overnight_pid()
    # Статус LLM: только имена провайдеров и булевы (без ключей).
    try:
        settings = get_settings()
        state["llm"] = llm_health(settings)
    except Exception:  # noqa: BLE001 — health не должен падать из-за LLM
        settings = None
        state["llm"] = {"error": "unavailable"}
    if settings is not None:
        tg_cfg = _configured_tg_channels_count(settings)
        if tg_cfg is not None:
            state["tg_sources_active"] = tg_cfg
        try:
            persisted = read_state(settings.scheduler_state)
            state["last_tg_sync_at"] = persisted.get("last_tg_sync_at")
            state["last_full_sync_at"] = persisted.get("last_full_sync_at")
            state["last_full_sync_status"] = persisted.get("last_full_sync_status")
            for key in (
                "last_github_sync_at",
                "last_web_harvest_at",
                "last_reviews_sync_at",
                "last_autoheal_fast_at",
                "last_autoheal_deep_at",
                "last_discovery_at",
                "last_discovery_status",
                "last_auto_decide_at",
                "last_auto_decide_status",
                "last_auto_decide_summary",
                # Пакет H: глобальный поиск (TG-каналы, веб/Я.Диск) и cooldown FloodWait.
                "last_tg_discovery_at",
                "last_tg_discovery_status",
                "last_tg_discovery_summary",
                "last_web_discovery_at",
                "last_web_discovery_status",
                "last_web_discovery_summary",
                "tg_discovery_cooldown_until",
            ):
                state[key] = persisted.get(key)
        except Exception:  # noqa: BLE001 — health не должен падать из-за файла состояния
            logger.debug("Не удалось прочитать состояние планировщика")
    # Пакет I: для soak-мониторинга — занятость `pipeline.lock`/`telegram.lock`
    # (проба без ожидания; на Linux flock не захватывается повторно тем же процессом).
    state["pipeline_held"] = None
    state["telegram_held"] = None
    if settings is not None:
        try:
            from pathlib import Path

            state["pipeline_held"] = locks.lock_is_held(
                locks.default_pipeline_lock_path(), kind="pipeline"
            )
            session_file = str(getattr(settings, "tg_session_file", "") or "").strip()
            tg_lock_path = (
                Path(session_file).expanduser().parent / "telegram.lock"
                if session_file
                else locks.default_telegram_lock_path()
            )
            state["telegram_held"] = locks.lock_is_held(tg_lock_path, kind="telegram")
        except Exception:  # noqa: BLE001 — health не должен падать из-за пробы лока
            logger.debug("Не удалось проверить lock-файлы scraper")
    return state


def canonical_subject_names() -> list[str]:
    """Канонические названия предметов из справочника (для промпта профилировщика).

    Без них модель не знает формулировок, которые понимает каскадный фильтр
    (`teachers.subjects_json @> jsonb_build_array(canonical_name)`).
    """
    try:
        return [
            str(item.get("canonical_name") or "").strip()
            for item in repository.list_subjects()
            if str(item.get("canonical_name") or "").strip()
        ]
    except Exception:  # noqa: BLE001 — без справочника профиль всё равно строится
        logger.exception("Не удалось прочитать справочник предметов")
        return []


def profile_pending(
    settings: Settings,
    *,
    force: bool = False,
    only_missing_subjects: bool = False,
    min_reviews: int | None = None,
) -> int:
    """Обновляет досье преподавателей, у которых появились новые отзывы.

    `force=True` пересчитывает досье даже при неизменном `reviews_hash` (нужно после
    изменения промпта: например, добавления `subjects`). `only_missing_subjects=True` —
    только досье с пустым `subjects_json`: заполняем предметы, не тратя токены зря.
    """
    ai = DeepSeekJSON(settings)
    threshold = (
        settings.min_reviews_for_profile if min_reviews is None else int(min_reviews)
    )
    teacher_ids = repository.teachers_needing_profile(
        threshold,
        limit=settings.profile_batch,
        force=force,
        only_missing_subjects=only_missing_subjects,
        min_new_reviews=int(getattr(settings, "dossier_min_new_reviews", 3) or 3),
    )
    if not teacher_ids:
        return 0

    subjects = canonical_subject_names()
    done = 0
    for teacher_id in teacher_ids:
        try:
            teacher = repository.get_teacher(teacher_id)
            if not teacher:
                continue
            reviews = repository.teacher_reviews_text(teacher_id, limit=25)
            profile = build_profile(
                ai,
                full_name=teacher["full_name"],
                department_code=teacher.get("department_code"),
                academic_degree=teacher.get("academic_degree"),
                bio=teacher.get("bio_raw"),
                reviews=reviews,
                subjects=subjects,
            )
            if not profile:
                logger.info("Досье %s пропущено: мало данных", teacher["full_name"])
                continue
            repository.save_profile(teacher_id, profile, teacher.get("reviews_hash") or "")
            done += 1
            logger.info(
                "Досье обновлено: %s (%s; предметы: %s)",
                teacher["full_name"],
                profile["teaching_style"],
                ", ".join(profile.get("subjects") or []) or "—",
            )
        except Exception:  # noqa: BLE001 — один преподаватель не должен ломать батч
            logger.exception("Досье преподавателя %s не обновлено", teacher_id)
    return done


def profile_teacher(settings: Settings, teacher_id: int) -> dict[str, Any] | None:
    """Принудительное профилирование одного преподавателя (CLI)."""
    teacher = repository.get_teacher(teacher_id)
    if not teacher:
        return None
    reviews = repository.teacher_reviews_text(teacher_id, limit=25)
    profile = build_profile(
        DeepSeekJSON(settings),
        full_name=teacher["full_name"],
        department_code=teacher.get("department_code"),
        academic_degree=teacher.get("academic_degree"),
        bio=teacher.get("bio_raw"),
        reviews=reviews,
        subjects=canonical_subject_names(),
    )
    if not profile:
        return None
    repository.save_profile(teacher_id, profile, teacher.get("reviews_hash") or "")
    return profile


def auto_tg_sync(settings: Settings) -> dict[str, Any] | None:
    """Инкрементальный `sync-tg-mai` по расписанию (approved + tg_chats.txt)."""
    if startup_sync_active():
        # Стартовый full-sync уже идёт (или вот-вот возьмёт `pipeline.lock`):
        # параллельный AUTO TG SYNC в ту же секунду только ловил `telegram.lock`.
        logger.info("AUTO TG SYNC пропущен: идёт стартовый full-sync")
        return None
    if not settings.tg_auto_sync_enabled or not settings.tg_keys_ready:
        return None
    problems = settings.tg_auth_problems()
    if problems:
        logger.info("AUTO TG SYNC пропущен: %s", "; ".join(problems))
        return None
    now = datetime.now().astimezone()
    persisted = read_state(settings.scheduler_state)
    last_run = parse_iso_datetime(persisted.get("last_tg_sync_at"))
    if not tg_sync_due(
        now=now,
        last_run_at=last_run,
        interval_minutes=settings.tg_sync_interval_minutes,
    ):
        return None
    # Если сессию прямо сейчас использует ручной запуск — не ждём lock 60 с,
    # а спокойно попробуем на следующем тике.
    try:
        from pathlib import Path

        session_file = str(getattr(settings, "tg_session_file", "") or "").strip()
        tg_lock_path = (
            Path(session_file).expanduser().parent / "telegram.lock"
            if session_file
            else locks.default_telegram_lock_path()
        )
        if locks.lock_is_held(tg_lock_path, kind="telegram"):
            logger.info("AUTO TG SYNC пропущен: Telegram-сессия занята другим процессом")
            return None
    except Exception:  # noqa: BLE001 — проверка lock не должна мешать сбору
        logger.debug("Не удалось проверить telegram lock")

    from .tg.harvester import sync_tg_channels

    logger.info(
        "AUTO TG SYNC: старт (limit=%s сообщений/канал, max_files=%s)",
        settings.tg_sync_max_messages,
        settings.tg_sync_max_files,
    )
    result: dict[str, Any] = {"started_at": now.isoformat(), "ok": False}
    # Пакет D: порционный бэкфилл — не больше `TG_SYNC_CHUNK_MESSAGES` (200)
    # сообщений на канал за тик, чтобы докачка нового канала не вешала
    # full-sync/планировщик (курсор `last_msg_id` сохраняется между тиками).
    chunk_messages = max(
        50,
        min(
            int(settings.tg_sync_max_messages),
            int(getattr(settings, "tg_sync_chunk_messages", 200) or 200),
        ),
    )
    try:
        report = asyncio.run(
            sync_tg_channels(
                settings,
                dry_run=False,
                max_messages=chunk_messages,
                max_files=settings.tg_sync_max_files,
                max_per_channel=settings.tg_sync_max_per_channel,
                resume=True,
            )
        )
        stats = report.get("stats") or {}
        result.update(
            {
                "ok": bool(report.get("ready")) and not bool(report.get("error")),
                "channels": len(report.get("channels") or []),
                "messages_scanned": int(stats.get("messages_scanned") or 0),
                "messages_processed": int(stats.get("messages_processed") or 0),
                "files_ingested": int(stats.get("files_ingested") or 0),
                "errors": int(stats.get("errors") or 0),
                "error": str(report.get("error") or ""),
            }
        )
        logger.info(
            "AUTO TG SYNC: готово | каналов=%s, сообщений=%s, залито=%s, ошибок=%s%s",
            result["channels"],
            result["messages_scanned"],
            result["files_ingested"],
            result["errors"],
            f", error={result['error']}" if result["error"] else "",
        )
    except Exception as exc:  # noqa: BLE001 — автосбор не должен ронять планировщик
        logger.exception("AUTO TG SYNC упал")
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    try:
        state = read_state(settings.scheduler_state)
        state["last_tg_sync_at"] = result["finished_at"]
        state["last_tg_sync_status"] = "ok" if result.get("ok") else "error"
        state["last_tg_sync_summary"] = {
            key: value for key, value in result.items() if key != "started_at"
        }
        write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001 — файл состояния не критичен
        logger.exception("Не удалось сохранить состояние авто-TG-сбора")
    return result


def _record_scheduler_state(settings: Settings, key: str, payload: dict[str, Any]) -> None:
    """Пишет отметку о прогоне в `scheduler_state.json` (атомарно)."""
    try:
        state = read_state(settings.scheduler_state)
        state[key] = datetime.now(timezone.utc).isoformat()
        state.update(payload)
        write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001 — состояние не должно ронять тик
        logger.exception("Не удалось сохранить состояние планировщика (%s)", key)


def _last_marker(settings: Settings, key: str) -> datetime | None:
    return parse_iso_datetime(read_state(settings.scheduler_state).get(key))


def maybe_run_github_sync(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """GitHub-сбор раз в `GITHUB_SYNC_HOURS` с предварительной проверкой SHA."""
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_github_sync_at"),
        hours=settings.github_sync_hours,
    ):
        return None
    from .full_sync import stage_sync_github

    logger.info("GITHUB SYNC: старт (интервал %s ч)", settings.github_sync_hours)
    try:
        result = stage_sync_github(settings)
    except Exception as exc:  # noqa: BLE001
        logger.exception("GITHUB SYNC упал")
        result = {"error": f"{type(exc).__name__}: {exc}"}
    result = dict(result or {})
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    _record_scheduler_state(
        settings,
        "last_github_sync_at",
        {
            "last_github_sync_status": "error"
            if result.get("error")
            else ("skipped" if result.get("skipped") else "ok"),
            "last_github_sync_summary": {
                key: result.get(key)
                for key in ("skipped", "files_ingested", "files_skipped", "ingest_failures", "error", "checked_repos")
                if key in result
            },
        },
    )
    return result


def maybe_run_web_harvest(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Сбор учебных материалов с сайтов МАИ раз в `WEB_HARVEST_HOURS`."""
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_web_harvest_at"),
        hours=settings.web_harvest_hours,
    ):
        return None
    from .full_sync import stage_harvest

    logger.info("WEB HARVEST: старт (интервал %s ч)", settings.web_harvest_hours)
    try:
        result = stage_harvest(settings)
    except Exception as exc:  # noqa: BLE001
        logger.exception("WEB HARVEST упал")
        result = {"error": f"{type(exc).__name__}: {exc}"}
    result = dict(result or {})
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    _record_scheduler_state(
        settings,
        "last_web_harvest_at",
        {
            "last_web_harvest_status": "error" if result.get("error") else "ok",
            "last_web_harvest_summary": {
                "returncode": result.get("returncode"),
                "error": result.get("error"),
            },
        },
    )
    return result


def maybe_run_reviews(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Обход страниц отзывов о преподавателях раз в `REVIEWS_SYNC_DAYS`."""
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_reviews_sync_at"),
        days=settings.reviews_sync_days,
    ):
        return None
    from .overnight import run_overnight

    logger.info("REVIEWS SYNC: старт (интервал %s дн.)", settings.reviews_sync_days)
    try:
        code = run_overnight(settings, max_pages=0, profile_batch=25, min_reviews=1)
        result: dict[str, Any] = {"returncode": int(code or 0)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("REVIEWS SYNC упал")
        result = {"error": f"{type(exc).__name__}: {exc}"}
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    _record_scheduler_state(
        settings,
        "last_reviews_sync_at",
        {
            "last_reviews_sync_status": "error" if result.get("error") else "ok",
            "last_reviews_sync_summary": {
                "returncode": result.get("returncode"),
                "error": result.get("error"),
            },
        },
    )
    return result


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
        # Backend ещё не поднялся/недоступен — НЕ двигаем маркер интервала,
        # чтобы автопилот повторился на следующем тике (а не через час).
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


def _record_scheduler_status(settings: Settings, payload: dict[str, Any]) -> None:
    """Пишет статус задачи БЕЗ сдвига маркера интервала (ошибка/ожидание)."""
    try:
        state = read_state(settings.scheduler_state)
        state.update(payload)
        write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001 — состояние не должно ронять тик
        logger.exception("Не удалось сохранить статус планировщика")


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
    persisted = read_state(settings.scheduler_state)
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
    """Пакет H: активный веб-поиск сайтов/Я.Диска/`t.me` (DuckDuckGo + GitLab).

    Интервал `WEB_DISCOVERY_INTERVAL_HOURS=24`; `WEB_DISCOVERY_ENABLED=false` —
    выкл. `rate_limited` (403/429/капча) не двигает маркер — мягкий повтор позже.
    """
    if not bool(getattr(settings, "web_discovery_enabled", True)):
        return None
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_web_discovery_at"),
        hours=int(getattr(settings, "web_discovery_interval_hours", 24) or 24),
    ):
        return None
    from .web_discovery import run_web_discovery

    logger.info(
        "WEB DISCOVERY: старт (интервал %s ч)",
        getattr(settings, "web_discovery_interval_hours", 24),
    )
    try:
        summary = run_web_discovery(settings)
    except Exception as exc:  # noqa: BLE001 — веб-поиск не должен ронять тик
        logger.exception("WEB DISCOVERY упал")
        summary = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    status = str(summary.get("status") or ("error" if summary.get("error") else "ok"))
    payload: dict[str, Any] = {
        "last_web_discovery_status": status,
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
    if status == "ok":
        _record_scheduler_state(settings, "last_web_discovery_at", payload)
    else:
        _record_scheduler_status(settings, payload)
    return summary


def maybe_run_autoheal_fast(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Быстрый инкрементальный автохил раз в `AUTOHEAL_FAST_MINUTES`."""
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_autoheal_fast_at"),
        minutes=settings.autoheal_fast_minutes,
    ):
        return None
    from .autoheal import run_autoheal_fast

    logger.info("AUTOHEAL FAST: старт (каждые %s мин)", settings.autoheal_fast_minutes)
    try:
        summary = run_autoheal_fast(settings, limit=25, log_path=settings.maintenance_log)
    except Exception as exc:  # noqa: BLE001
        logger.exception("AUTOHEAL FAST упал")
        summary = {"error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    _record_scheduler_state(
        settings,
        "last_autoheal_fast_at",
        {
            "last_autoheal_fast_summary": {
                key: summary.get(key)
                for key in (
                    "candidates",
                    "processed",
                    "clean",
                    "dirty",
                    "errors",
                    "error",
                    "stuck_processing",
                )
                if key in summary
            }
        },
    )
    return summary


def maybe_run_autoheal_deep(settings: Settings, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Глубокая ревизия по cron `AUTOHEAL_DEEP_CRON` (по умолчанию вс 04:00 МСК)."""
    now = now or datetime.now().astimezone()
    if not cron_due(
        settings.autoheal_deep_cron,
        now,
        _last_marker(settings, "last_autoheal_deep_at"),
    ):
        return None
    from .autoheal import run_autoheal_deep

    logger.info("AUTOHEAL DEEP: старт (cron `%s`)", settings.autoheal_deep_cron)
    try:
        summary = run_autoheal_deep(settings, log_path=settings.maintenance_log)
    except Exception as exc:  # noqa: BLE001
        logger.exception("AUTOHEAL DEEP упал")
        summary = {"error": f"{type(exc).__name__}: {exc}"}
    summary = dict(summary or {})
    _record_scheduler_state(
        settings,
        "last_autoheal_deep_at",
        {
            "last_autoheal_deep_summary": {
                key: summary.get(key)
                for key in ("errors", "duplicates", "error")
                if key in summary
            }
        },
    )
    return summary


def process_sync_requests(settings: Settings) -> list[dict[str, Any]]:
    """Мгновенный триггер: точечные задачи `sync_single_source` из Redis-очереди."""
    from .sync_queue import pop_sync_requests

    results: list[dict[str, Any]] = []
    for job in pop_sync_requests(settings.redis_url, limit=3):
        kind = str(job.get("kind") or "")
        result: dict[str, Any] = {"job": job, "ok": False}
        try:
            if kind == "tg":
                from .tg.harvester import sync_tg_channels

                report = asyncio.run(
                    sync_tg_channels(
                        settings,
                        channels=[str(job.get("ref"))],
                        dry_run=False,
                        max_messages=max(
                            50,
                            min(
                                int(settings.tg_sync_max_messages),
                                int(getattr(settings, "tg_sync_chunk_messages", 200) or 200),
                            ),
                        ),
                        max_files=settings.tg_sync_max_files,
                        max_per_channel=settings.tg_sync_max_per_channel,
                        resume=True,
                    )
                )
                result.update(
                    {
                        "ok": bool(report.get("ready")) and not bool(report.get("error")),
                        "channels": report.get("channels"),
                        "stats": report.get("stats"),
                        "error": report.get("error"),
                    }
                )
            elif kind == "github":
                from .full_sync import sync_single_github

                report = sync_single_github(settings, str(job.get("repo")))
                result.update(
                    {
                        "ok": not bool(report.get("error")),
                        "files_ingested": report.get("files_ingested"),
                        "files_skipped": report.get("files_skipped"),
                        "error": report.get("error"),
                    }
                )
            elif kind == "site":
                source = (
                    repository.get_source(int(job.get("source_id") or 0))
                    if job.get("source_id")
                    else None
                )
                if source:
                    run_source(settings, source, trigger="manual")
                    result.update({"ok": True, "source_id": source.get("id")})
                else:
                    result["error"] = "source_not_found"
            logger.info("SYNC SINGLE SOURCE: %s → %s", job, result.get("ok"))
        except Exception as exc:  # noqa: BLE001 — одна задача не роняет тик
            logger.exception("SYNC SINGLE SOURCE упал: %s", job)
            result["error"] = f"{type(exc).__name__}: {exc}"
        results.append(result)
    return results


def is_startup_sync_stale(settings: Settings, *, now: datetime | None = None) -> bool:
    """Нужен ли стартовый сбор: полного прогона не было дольше N часов."""
    hours = int(getattr(settings, "startup_sync_if_stale_hours", 0) or 0)
    if hours <= 0:
        return False
    now = now or datetime.now().astimezone()
    persisted = read_state(settings.scheduler_state)
    last_full = parse_iso_datetime(persisted.get("last_full_sync_at"))
    if last_full is None:
        return True
    if last_full.tzinfo is None:
        last_full = last_full.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - last_full) >= timedelta(hours=hours)


def _startup_sync_worker(settings: Settings) -> None:
    """Фоновый стартовый сбор по всем источникам + автохил под `pipeline.lock`."""
    from .full_sync import run_full_sync

    lock = locks.pipeline_lock(timeout=0.0)
    acquired = False
    try:
        acquired = lock.acquire(timeout=120.0)
        summary = run_full_sync(settings, trigger="startup")
        with _lock:
            _state["startup_sync"] = {
                "ok": summary.get("ok"),
                "skipped": summary.get("skipped"),
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }
    except Exception:  # noqa: BLE001 — фоновый поток не должен ронять процесс
        logger.exception("Стартовый сбор упал")
    finally:
        if acquired:
            lock.release()
        with _lock:
            _state["startup_sync_active"] = False


def start_startup_sync_if_stale(settings: Settings) -> bool:
    """Запускает стартовый сбор в фоне (не блокирует цикл планировщика)."""
    if not is_startup_sync_stale(settings):
        logger.info("Стартовый сбор не требуется: свежий full-sync есть")
        return False
    logger.info(
        "Стартовый сбор: полного прогона не было дольше %s ч — запускаю в фоне",
        settings.startup_sync_if_stale_hours,
    )
    with _lock:
        _state["startup_sync_active"] = True
    thread = threading.Thread(
        target=_startup_sync_worker, args=(settings,), name="startup-sync", daemon=True
    )
    try:
        thread.start()
    except Exception:
        with _lock:
            _state["startup_sync_active"] = False
        raise
    return True


def _run_autoheal_tasks(
    settings: Settings, *, names: tuple[str, ...] = ("autoheal_fast", "autoheal_deep")
) -> dict[str, Any]:
    """Запускает задачи автохила по именам (`maybe_run_*`), не роняя тик."""
    runners = {
        "autoheal_fast": maybe_run_autoheal_fast,
        "autoheal_deep": maybe_run_autoheal_deep,
    }
    outcomes: dict[str, Any] = {}
    for name in names:
        runner = runners.get(name)
        if runner is None:
            continue
        try:
            outcome = runner(settings)
            if outcome is not None:
                with _lock:
                    _state[name] = {
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "errors": outcome.get("errors"),
                    }
                outcomes[name] = outcome
        except Exception:  # noqa: BLE001 — автохил не должен ломать тик
            logger.exception("Автохил %s не выполнен", name)
    return outcomes


def _configured_tg_channels_count(settings: Settings | None) -> int | None:
    """Фактическое число уникальных TG-каналов, обходимых `auto_tg_sync`."""
    if settings is None:
        return None
    try:
        from .tg.harvester import collect_channel_refs

        refs = collect_channel_refs(settings)
        return len(refs)
    except Exception:
        pass
    try:
        from pathlib import Path
        import yaml  # type: ignore[import-untyped]

        refs_set: set[str] = set()
        seed_path = Path(str(getattr(settings, "tg_channels_seed", "/app/seed/tg_channels.yaml")))
        if seed_path.is_file():
            data = yaml.safe_load(seed_path.read_text(encoding="utf-8")) or {}
            items = data.get("channels") if isinstance(data, dict) else data
            for item in items or []:
                if isinstance(item, dict) and str(item.get("status") or "approved").lower() == "approved":
                    ref = str(item.get("username") or item.get("ref") or item.get("id") or "").strip().lstrip("@").lower()
                    if ref:
                        refs_set.add(ref)
        chats_path = Path(str(getattr(settings, "tg_chats_file", "/app/.state/tg_chats.txt")))
        if chats_path.is_file():
            for line in chats_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    refs_set.add(line.lstrip("@").lower())
        return len(refs_set)
    except Exception:
        return None


def _refresh_health_counters(settings: Settings | None = None) -> None:
    """Обновляет счётчики БД и `tg_sources_active` (без зависания при раннем return)."""
    try:
        counters = repository.health_counters()
        tg_cfg = _configured_tg_channels_count(settings)
        if tg_cfg is not None:
            counters["tg_sources_active"] = tg_cfg
        with _lock:
            _state.update(counters)
    except Exception:  # noqa: BLE001 — health не должен ломать тик
        logger.debug("Не удалось получить счётчики для health")


def tick(settings: Settings) -> None:
    if startup_sync_active():
        # Стартовый full-sync держит Telethon-сессию (`telegram.lock`) и
        # `pipeline.lock`: AUTO TG SYNC и обход сайтов ждут его окончания.
        # Фаза 23 (P1-3): автохил (Vision-аудит + watchdog зависших `processing`)
        # Telethon не использует и обязан крутиться по своему расписанию даже
        # во время стартового сбора — иначе 465+ медиа и зависшие материалы
        # ждут конца многочасового full-sync.
        logger.info("startup sync active, skipping tick (autoheal-fast выполняется)")
        try:
            _run_autoheal_tasks(settings, names=("autoheal_fast",))
        except Exception:  # noqa: BLE001 — фоновый сбой не должен ронять процесс
            logger.exception("Автохил во время стартового сбора не выполнен")
        with _lock:
            _state["last_tick"] = datetime.now(timezone.utc).isoformat()
        _refresh_health_counters(settings)
        return

    active_pid = locks.overnight_pid()
    if active_pid is not None and active_pid != os.getpid():
        # Ночной прогон уже работает: не дублируем обход и не занимаем поток LLM.
        logger.info("overnight job active (pid=%s), skipping tick", active_pid)
        with _lock:
            _state["overnight_pid"] = active_pid
            _state["last_tick"] = datetime.now(timezone.utc).isoformat()
        _refresh_health_counters(settings)
        return

    with locks.pipeline_lock(timeout=0.0) as plock:
        if not plock.acquired:
            # Пакет F1: пока тяжёлый сбор (обход сайтов/TG) держит pipeline.lock,
            # быстрый автохил + watchdog зависших `processing` всё равно обязаны
            # крутиться по своему расписанию (не ждать часами окончания обхода).
            logger.info("pipeline lock busy (%s), running autoheal-fast only", plock.path)
            try:
                _run_autoheal_tasks(settings, names=("autoheal_fast",))
            except Exception:  # noqa: BLE001 — фоновый сбой не должен ронять процесс
                logger.exception("Автохил при занятом pipeline lock не выполнен")
            with _lock:
                _state["last_tick"] = datetime.now(timezone.utc).isoformat()
            _refresh_health_counters(settings)
            return
        _tick_locked(settings)

    with _lock:
        _state["last_tick"] = datetime.now(timezone.utc).isoformat()
        _state["last_error"] = None
    _refresh_health_counters(settings)


def _tick_locked(settings: Settings) -> None:
    """Работа тика под удержанным `pipeline.lock` (Telethon/полный цикл не параллелятся).

    Пакет F1: тяжёлая часть тика ограничена бюджетом `SCRAPER_TICK_BUDGET_SECONDS`
    (по умолчанию 600 с), а быстрый автохил/Watchdog (`_run_autoheal_tasks`) и
    автопилот источников выполняются В НАЧАЛЕ тика — 2-часовой обход 31 сайта
    больше не откладывает их на часы.
    """
    started = time.monotonic()
    budget_seconds = max(60, int(getattr(settings, "tick_budget_seconds", 600) or 600))
    deadline = started + budget_seconds

    # Фаза 18/23: быстрый автохил (Vision-аудит + watchdog `processing`) и
    # автопилот источников — первыми, до долгого обхода сайтов/TG.
    _run_autoheal_tasks(settings)
    try:
        maybe_run_auto_decide(settings)
    except Exception:  # noqa: BLE001 — автопилот не должен ломать тик
        logger.exception("Автопилот источников не выполнен")

    # Ночной полный цикл: TG → GitHub → сайты МАИ → overnight → автохил.
    if settings.full_sync_enabled:
        now = datetime.now().astimezone()
        persisted = read_state(settings.scheduler_state)
        last_full = parse_iso_datetime(persisted.get("last_full_sync_at"))
        if maintenance_due(
            now=now,
            hour_from=settings.full_sync_hour_from,
            hour_to=settings.full_sync_hour_to,
            interval_hours=settings.full_sync_interval_hours,
            last_run_at=last_full,
        ):
            logger.info(
                "FULL SYNC: ночное окно (%s-%s), запуск полного цикла",
                settings.full_sync_hour_from,
                settings.full_sync_hour_to,
            )
            try:
                from .full_sync import run_full_sync

                summary = run_full_sync(settings, trigger="nightly")
                with _lock:
                    _state["full_sync"] = {
                        "ok": summary.get("ok"),
                        "skipped": summary.get("skipped"),
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "elapsed_sec": summary.get("elapsed_sec"),
                    }
            except Exception:  # noqa: BLE001 — полный цикл не должен ронять процесс
                logger.exception("FULL SYNC упал")
            return

    # Фаза 18: мгновенный триггер — точечные задачи `/add_tg`/`/add_github`/`/add_site`.
    try:
        sync_results = process_sync_requests(settings)
        if sync_results:
            with _lock:
                _state["sync_requests"] = sync_results[-3:]
    except Exception:  # noqa: BLE001 — очередь задач не должна ломать тик
        logger.exception("Обработка точечных задач sync_single_source не удалась")

    due = repository.due_sources(limit=settings.max_runs_per_tick)
    crawled = 0
    budget_exhausted = False
    for source in due:
        if time.monotonic() >= deadline:
            budget_exhausted = True
            break
        trigger = "manual" if source.get("run_requested_at") else "schedule"
        try:
            run_source(settings, source, trigger=trigger)
        except Exception:  # noqa: BLE001 — планировщик не должен падать
            logger.exception("Обход источника %s упал", source.get("id"))
        with _lock:
            _state["runs"] += 1
        crawled += 1
    if budget_exhausted:
        logger.warning(
            "Бюджет тика исчерпан (%ss): обойдено источников %s из %s, остальные — "
            "на следующем тике (автохил/watchdog уже отработали в начале тика)",
            budget_seconds,
            crawled,
            len(due),
        )

    try:
        if time.monotonic() < deadline:
            profiles = profile_pending(settings)
            with _lock:
                _state["profiles"] += profiles
    except Exception:  # noqa: BLE001
        logger.exception("Профилирование досье не удалось")

    # Фаза 3: до-ингест одобренных Telegram-элементов из staging.
    # Не зависит от обхода сайтов (иначе ручное одобрение ждало бы до 168 ч).
    try:
        from .pipeline.staged import ingest_approved_staged

        ingested = ingest_approved_staged(settings)
        with _lock:
            _state["ingested"] = _state.get("ingested", 0) + ingested
    except Exception:  # noqa: BLE001 — staging может быть не смонтирован
        logger.exception("До-ингест одобренных Telegram-элементов не удался")

    # Автоматический инкрементальный Telegram-сбор (каждые TG_SYNC_INTERVAL_MINUTES).
    try:
        if time.monotonic() < deadline:
            tg_result = auto_tg_sync(settings)
            if tg_result:
                with _lock:
                    _state["auto_tg"] = tg_result
        else:
            logger.warning("Авто-TG-сбор отложен: бюджет тика исчерпан (обход сайтов занял >%ss)", budget_seconds)
    except Exception:  # noqa: BLE001 — автосбор не должен ломать тик
        logger.exception("Авто-TG-сбор не выполнен")

    # Фаза 18: гибкие расписания — GitHub (SHA-пречек), сайты, отзывы.
    # Пакет D: + discovery-тик (автопоиск новых источников раз в сутки).
    for name, runner in (
        ("github", maybe_run_github_sync),
        ("web", maybe_run_web_harvest),
        ("reviews", maybe_run_reviews),
        ("discovery", maybe_run_discovery),
        # Пакет H: глобальный поиск TG-каналов и веб/Я.Диска (свои интервалы 24 ч).
        ("tg_discovery", maybe_run_tg_discovery),
        ("web_discovery", maybe_run_web_discovery),
    ):
        if time.monotonic() >= deadline:
            logger.warning("Плановая задача %s отложена: бюджет тика исчерпан", name)
            break
        try:
            outcome = runner(settings)
            if outcome is not None:
                with _lock:
                    _state[f"sync_{name}"] = {
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "skipped": outcome.get("skipped"),
                        "error": outcome.get("error"),
                    }
        except Exception:  # noqa: BLE001 — одна задача не должна ломать тик
            logger.exception("Плановая задача %s не выполнена", name)

    # Фаза 14: ежедневный «самохил» — только ночью и не чаще раза в 24 часа.
    # Внутри свои блокировки: пока идёт ночной прогон, тик и так пропускается.
    try:
        from .maintenance import maybe_run_nightly

        summary = maybe_run_nightly(settings)
        if summary:
            with _lock:
                _state["maintenance"] = summary.get("finished_at")
    except Exception:  # noqa: BLE001 — самохил не должен ломать тик
        logger.exception("Самохил (autonomous_maintenance) не выполнен")


def run_forever() -> None:
    setup_logging()
    settings = get_settings()

    if settings.health_enabled:
        start_health_server(settings.health_port, health_state, db_ping)
        logger.info("Health-сервер слушает :%s", settings.health_port)

    logger.info(
        "Планировщик запущен: tick=%ss, источников за тик=%s, llm_provider=%s, "
        "auto_approve>=%.2f, max_ingest=%s",
        settings.tick_seconds,
        settings.max_runs_per_tick,
        settings.llm_provider,
        settings.auto_approve_confidence,
        settings.max_ingest_per_run,
    )
    logger.info(
        "LLM: провайдер=%s (%s), резерв=%s, breaker=%ss, reasoning_effort=%s, "
        "вход<=%s симв., выход<=%s ток., лимит=%s выз./%s¥ в сутки",
        settings.llm_provider,
        settings.llm_model,
        settings.llm_fallback_provider or "нет",
        settings.llm_cooldown_seconds,
        settings.deepseek_autoheal_reasoning_effort,
        settings.llm_max_input_chars,
        settings.llm_max_output_tokens,
        settings.llm_max_calls_per_day,
        settings.llm_max_daily_yuan,
    )
    logger.info(
        "Автоматика (Фаза 18): TG=%s каждые %s мин (лимит %s сообщений/канал), "
        "GitHub=%s ч (SHA-пречек), сайты=%s ч, отзывы=%s дн., "
        "автохил fast=%s мин / deep cron=`%s`, стартовый сбор при простое=%s ч, state=%s",
        settings.tg_auto_sync_enabled,
        settings.tg_sync_interval_minutes,
        settings.tg_sync_max_messages,
        settings.github_sync_hours,
        settings.web_harvest_hours,
        settings.reviews_sync_days,
        settings.autoheal_fast_minutes,
        settings.autoheal_deep_cron,
        settings.startup_sync_if_stale_hours,
        settings.scheduler_state,
    )

    # Фаза 18: если полного прогона не было дольше STARTUP_SYNC_IF_STALE_HOURS —
    # стартовый сбор (все источники + автохил) в фоне под pipeline.lock.
    try:
        start_startup_sync_if_stale(settings)
    except Exception:  # noqa: BLE001 — стартовый триггер не должен ронять процесс
        logger.exception("Не удалось запустить стартовый сбор")

    while True:
        try:
            tick(settings)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Тик планировщика упал")
            with _lock:
                _state["last_error"] = f"{type(exc).__name__}: {exc}"
        time.sleep(settings.tick_seconds)
