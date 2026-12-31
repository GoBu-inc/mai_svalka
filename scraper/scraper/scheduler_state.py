"""Состояние, расписания (interval/cron), счётчики и health планировщика (W5-02)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .logging_setup import get_logger
from .settings import Settings, get_settings

logger = get_logger("scheduler")


def _s():
    from . import scheduler as _mod

    return _mod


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
    "tg_last_tick": None,
    "github_last_tick": None,
    "web_last_tick": None,
    "tg_iterations": 0,
    "github_iterations": 0,
    "web_iterations": 0,
    "tg_items_staged": 0,
    "github_items_staged": 0,
    "web_items_staged": 0,
    "tg_has_more": False,
    "github_has_more": False,
    "web_has_more": False,
    "backpressure_active": False,
    "backpressure_pauses": 0,
    "http_2xx": 0,
    "http_3xx": 0,
    "http_429": 0,
    "http_4xx": 0,
    "http_5xx": 0,
    "dns_failures": 0,
    "sources_frozen": 0,
    "tg_loop_alive": False,
    "github_loop_alive": False,
    "web_loop_alive": False,
    "loops_started": False,
    "loops_started_at": None,
    "tg_busy": False,
    "github_busy": False,
    "web_busy": False,
    "tg_step_started_at": None,
    "github_step_started_at": None,
    "web_step_started_at": None,
    "tg_next_expected_at": None,
    "github_next_expected_at": None,
    "web_next_expected_at": None,
    "tg_error_streak": 0,
}
_lock = threading.Lock()

QUIET_AFTER_DAYS = 30
EMPTY_RUNS_THRESHOLD = 10
QUIET_INTERVAL_HOURS = 168  # 7 дней

HEALTH_CACHE_TTL_SECONDS = 5.0
_health_cache_lock = threading.Lock()
_health_cache_ts: float = 0.0
_health_cache_snapshot: dict[str, Any] = {}


def invalidate_health_cache() -> None:
    global _health_cache_ts
    with _health_cache_lock:
        _health_cache_ts = 0.0


def record_loop_step(
    prefix: str,
    *,
    items_staged: int = 0,
    has_more: bool | None = None,
    outcome_extra: dict[str, Any] | None = None,
) -> None:
    """Обновляет счётчики итераций, staged-элементов и `last_tick` для цикла."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with _lock:
        _state[f"{prefix}_iterations"] = int(_state.get(f"{prefix}_iterations") or 0) + 1
        _state[f"{prefix}_items_staged"] = int(_state.get(f"{prefix}_items_staged") or 0) + max(0, int(items_staged or 0))
        if has_more is not None:
            _state[f"{prefix}_has_more"] = bool(has_more)
        _state[f"{prefix}_last_tick"] = now_iso
        _state["last_tick"] = now_iso
        if outcome_extra:
            _state.update(outcome_extra)


def record_github_loop_step(
    gh_outcome: dict[str, Any] | None,
    *,
    gl_staged: int = 0,
    has_more: bool = False,
) -> None:
    """Атомарно обновляет счётчики и статус `github_loop`."""
    staged = int((gh_outcome or {}).get("files_ingested") or 0) + max(0, int(gl_staged or 0))
    more = bool(has_more or (gh_outcome or {}).get("has_more") or (gh_outcome or {}).get("budget_yield"))
    now_iso = datetime.now(timezone.utc).isoformat()
    extra: dict[str, Any] = {}
    if gh_outcome is not None:
        extra["sync_github"] = {
            "finished_at": now_iso,
            "skipped": gh_outcome.get("skipped"),
            "error": gh_outcome.get("error"),
        }
    record_loop_step("github", items_staged=staged, has_more=more, outcome_extra=extra or None)


def record_backpressure_pause(active: bool, *, inc: bool = False) -> None:
    """Фиксирует активность и число пауз backpressure."""
    with _lock:
        _state["backpressure_active"] = bool(active)
        if inc:
            _state["backpressure_pauses"] = int(_state.get("backpressure_pauses") or 0) + 1


def _query_http_dns_counters() -> dict[str, int]:
    """Читает сводные HTTP/429/5xx/DNS счётчики из `crawled_pages` и `web_sources`."""
    out: dict[str, int] = {}
    try:
        from sqlalchemy import text
        from .db import session

        with session() as db:
            http_row = db.execute(
                text(
                    "SELECT "
                    "  COUNT(*) FILTER (WHERE http_status BETWEEN 200 AND 299) AS http_2xx, "
                    "  COUNT(*) FILTER (WHERE http_status BETWEEN 300 AND 399) AS http_3xx, "
                    "  COUNT(*) FILTER (WHERE http_status = 429) AS http_429, "
                    "  COUNT(*) FILTER (WHERE http_status BETWEEN 400 AND 499) AS http_4xx, "
                    "  COUNT(*) FILTER (WHERE http_status >= 500) AS http_5xx "
                    "FROM crawled_pages"
                )
            ).mappings().first()
            if http_row:
                for k, v in http_row.items():
                    out[k] = int(v or 0)
            dns_row = db.execute(
                text(
                    "SELECT "
                    "  COALESCE(SUM(COALESCE(consecutive_dns_failures, 0)), 0) AS dns_failures, "
                    "  COUNT(*) FILTER (WHERE frozen_reason IS NOT NULL) AS sources_frozen "
                    "FROM web_sources"
                )
            ).mappings().first()
            if dns_row:
                for k, v in dns_row.items():
                    out[k] = int(v or 0)
    except Exception:  # noqa: BLE001 — безопасно без БД в unit-тестах
        pass
    return out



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


def _cached_health_extras(settings: Settings) -> dict[str, Any]:
    """Кэширует тяжёлые чтения (YAML/JSON/llm_health) на 5 с (`SCR-011`)."""
    global _health_cache_ts, _health_cache_snapshot
    now = time.monotonic()
    with _health_cache_lock:
        if _health_cache_snapshot and (now - _health_cache_ts) < HEALTH_CACHE_TTL_SECONDS:
            return dict(_health_cache_snapshot)

    extras: dict[str, Any] = {}
    try:
        extras["llm"] = _s().llm_health(settings)
    except Exception:  # noqa: BLE001 — health не должен падать из-за LLM
        extras["llm"] = {"error": "unavailable"}

    tg_cfg = _configured_tg_channels_count(settings)
    if tg_cfg is not None:
        extras["tg_sources_active"] = tg_cfg
    try:
        persisted = _s().read_state(settings.scheduler_state)
        extras["last_tg_sync_at"] = persisted.get("last_tg_sync_at")
        extras["last_full_sync_at"] = persisted.get("last_full_sync_at")
        extras["last_full_sync_status"] = persisted.get("last_full_sync_status")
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
            "last_tg_discovery_at",
            "last_tg_discovery_status",
            "last_tg_discovery_summary",
            "last_web_discovery_at",
            "last_web_discovery_status",
            "last_web_discovery_summary",
            "web_discovery_cooldown_until",
            "web_discovery_backoff_level",
            "last_gitlab_discovery_at",
            "tg_discovery_cooldown_until",
        ):
            extras[key] = persisted.get(key)
    except Exception:  # noqa: BLE001 — health не должен падать из-за файла состояния
        logger.debug("Не удалось прочитать состояние планировщика")
    http_dns = _query_http_dns_counters()
    if http_dns:
        extras.update(http_dns)

    with _health_cache_lock:
        _health_cache_ts = now
        _health_cache_snapshot = dict(extras)
    return extras


_MANDATORY_LOOPS: tuple[tuple[str, str, str, str, str, str, float], ...] = (
    ("tg", "tg_loop_alive", "tg_last_tick", "tg_busy", "tg_step_started_at", "tg_next_expected_at", 300.0),
    ("github", "github_loop_alive", "github_last_tick", "github_busy", "github_step_started_at", "github_next_expected_at", 600.0),
    ("web", "web_loop_alive", "web_last_tick", "web_busy", "web_step_started_at", "web_next_expected_at", 600.0),
)


def loops_health_status(
    state: dict[str, Any],
    *,
    now: datetime | None = None,
    stall_seconds: float = 120.0,
) -> tuple[bool, str]:
    """Проверяет, что все 3 обязательных цикла живы и не зависли дольше `stall_seconds`."""
    if not any(spec[1] in state for spec in _MANDATORY_LOOPS):
        return True, ""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if "loops_started" in state and not bool(state.get("loops_started")):
        started = parse_iso_datetime(state.get("started_at"))
        if started is not None and (current - started).total_seconds() < stall_seconds:
            return True, ""
        if started is None:
            return True, ""
        return False, "loops_not_started"

    for name, alive_key, last_key, busy_key, step_key, next_key, budget in _MANDATORY_LOOPS:
        if not bool(state.get(alive_key)):
            return False, f"{name}_loop_dead"
        if bool(state.get(busy_key)) and state.get(step_key):
            step_started = parse_iso_datetime(state.get(step_key))
            if step_started is not None and (current - step_started).total_seconds() > (budget + stall_seconds):
                return False, f"{name}_loop_stalled"
        elif state.get(next_key):
            next_at = parse_iso_datetime(state.get(next_key))
            if next_at is not None and (current - next_at).total_seconds() > stall_seconds:
                return False, f"{name}_loop_stalled"
        elif state.get(last_key) and busy_key not in state and next_key not in state:
            last_at = parse_iso_datetime(state.get(last_key))
            if last_at is not None and (current - last_at).total_seconds() > stall_seconds:
                return False, f"{name}_loop_stalled"
    return True, ""


def health_state() -> dict[str, Any]:
    with _lock:
        state = dict(_state)
    state["overnight_pid"] = _s().locks.overnight_pid()
    loops_ok, loops_reason = loops_health_status(state)
    state["loops_ok"] = loops_ok
    if not loops_ok:
        state["ok"] = False
        state["loops_error"] = loops_reason
    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001 — health не должен падать из-за настроек
        settings = None
        state["llm"] = {"error": "unavailable"}
    if settings is not None:
        state.update(_cached_health_extras(settings))
    # Пакет I: для soak-мониторинга — занятость `pipeline.lock`/`telegram.lock`
    # проверяется живо без кэша (один дешёвый flock), чтобы тесты/мониторинг видели мгновенно.
    state["pipeline_held"] = None
    state["telegram_held"] = None
    state["github_held"] = None
    state["web_held"] = None
    state["maintenance_held"] = None
    state["pipeline_lock_age_sec"] = None
    state["telegram_lock_age_sec"] = None
    if settings is not None:
        try:
            from pathlib import Path

            p_path = _s().locks.default_pipeline_lock_path()
            state["pipeline_held"] = _s().locks.lock_is_held(p_path, kind="pipeline")
            if state["pipeline_held"] and Path(p_path).is_file():
                state["pipeline_lock_age_sec"] = round(
                    max(0.0, time.time() - Path(p_path).stat().st_mtime), 1
                )
            session_file = str(getattr(settings, "tg_session_file", "") or "").strip()
            tg_lock_path = (
                Path(session_file).expanduser().parent / "telegram.lock"
                if session_file
                else _s().locks.default_telegram_lock_path()
            )
            state["telegram_held"] = _s().locks.lock_is_held(tg_lock_path, kind="telegram")
            if state["telegram_held"] and Path(tg_lock_path).is_file():
                state["telegram_lock_age_sec"] = round(
                    max(0.0, time.time() - Path(tg_lock_path).stat().st_mtime), 1
                )
            state["github_held"] = _s().locks.lock_is_held(kind="github")
            state["web_held"] = _s().locks.lock_is_held(kind="web")
            state["maintenance_held"] = _s().locks.lock_is_held(kind="maintenance")
        except Exception:  # noqa: BLE001 — health не должен падать из-за пробы лока
            logger.debug("Не удалось проверить lock-файлы scraper")
    return state


def _record_scheduler_state(settings: Settings, key: str, payload: dict[str, Any]) -> None:
    """Пишет отметку о прогоне в `scheduler_state.json` (атомарно через `update_state`)."""
    try:
        stamp = datetime.now(timezone.utc).isoformat()

        def _mutate(state: dict[str, Any]) -> dict[str, Any]:
            state[key] = stamp
            state.update(payload)
            return state

        _s().update_state(settings.scheduler_state, _mutate)
        invalidate_health_cache()
    except Exception:  # noqa: BLE001 — состояние не должно ронять тик
        logger.exception("Не удалось сохранить состояние планировщика (%s)", key)


def _record_scheduler_status(settings: Settings, payload: dict[str, Any]) -> None:
    """Пишет статус задачи БЕЗ сдвига маркера интервала (ошибка/ожидание)."""
    try:
        def _mutate(state: dict[str, Any]) -> dict[str, Any]:
            state.update(payload)
            return state

        _s().update_state(settings.scheduler_state, _mutate)
        invalidate_health_cache()
    except Exception:  # noqa: BLE001 — состояние не должно ронять тик
        logger.exception("Не удалось сохранить статус планировщика")


def _last_marker(settings: Settings, key: str) -> datetime | None:
    return parse_iso_datetime(_s().read_state(settings.scheduler_state).get(key))


def is_startup_sync_stale(settings: Settings, *, now: datetime | None = None) -> bool:
    """Нужен ли стартовый сбор: полного прогона не было дольше N часов."""
    hours = int(getattr(settings, "startup_sync_if_stale_hours", 0) or 0)
    if hours <= 0:
        return False
    now = now or datetime.now().astimezone()
    persisted = _s().read_state(settings.scheduler_state)
    last_full = parse_iso_datetime(persisted.get("last_full_sync_at"))
    if last_full is None:
        return True
    if last_full.tzinfo is None:
        last_full = last_full.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - last_full) >= timedelta(hours=hours)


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
        counters = _s().repository.health_counters()
        tg_cfg = _configured_tg_channels_count(settings)
        if tg_cfg is not None:
            counters["tg_sources_active"] = tg_cfg
        with _lock:
            _state.update(counters)
    except Exception:  # noqa: BLE001 — health не должен ломать тик
        logger.debug("Не удалось получить счётчики для health")
