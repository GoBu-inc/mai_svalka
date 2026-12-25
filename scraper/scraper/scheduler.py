"""Фоновый планировщик: фасад тика, блокировок и реэкспорт подмодулей (W5-02)."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import locks, repository
from .ai.client import DeepSeekJSON, llm_health
from .ai.profiler import build_profile
from .crawler import run_source
from .db import ping as db_ping
from .http.health import start_health_server
from .logging_setup import get_logger, setup_logging
from .maintenance import maintenance_due, read_state, write_state
from .scheduler_discovery import (
    maybe_run_auto_decide,
    maybe_run_discovery,
    maybe_run_tg_discovery,
    maybe_run_web_discovery,
)
from .scheduler_jobs import (
    _run_autoheal_tasks,
    _startup_sync_worker,
    auto_tg_sync,
    canonical_subject_names,
    maybe_run_autoheal_deep,
    maybe_run_autoheal_fast,
    maybe_run_github_sync,
    maybe_run_reviews,
    maybe_run_web_harvest,
    process_sync_requests,
    profile_pending,
    profile_teacher,
    start_startup_sync_if_stale,
)
from .scheduler_state import (
    EMPTY_RUNS_THRESHOLD,
    QUIET_AFTER_DAYS,
    QUIET_INTERVAL_HOURS,
    _configured_tg_channels_count,
    _cron_field_matches,
    _last_marker,
    _lock,
    _record_scheduler_state,
    _record_scheduler_status,
    _refresh_health_counters,
    _state,
    adaptive_interval_hours,
    cron_due,
    cron_matches,
    health_state,
    interval_due,
    is_startup_sync_stale,
    parse_iso_datetime,
    startup_sync_active,
    tg_sync_due,
)
from .settings import Settings, get_settings

logger = get_logger("scheduler")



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


def _heartbeat(settings: Settings) -> None:
    """W5-01 (P1-34): обновляет `last_tick` и лёгкие счётчики между подзадачами."""
    with _lock:
        _state["last_tick"] = datetime.now(timezone.utc).isoformat()
    _refresh_health_counters(settings)


def _tick_locked(settings: Settings) -> None:
    """Работа тика под удержанным `pipeline.lock` (Telethon/полный цикл не параллелятся).

    Пакет F1 + W5-01: тяжёлая часть тика ограничена бюджетом
    `SCRAPER_TICK_BUDGET_SECONDS` (600 с), `deadline` пробрасывается внутрь
    циклов, а `_heartbeat()` обновляет `/health` между подзадачами.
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
    _heartbeat(settings)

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
            run_source(settings, source, trigger=trigger, deadline=deadline)
        except Exception:  # noqa: BLE001 — планировщик не должен падать
            logger.exception("Обход источника %s упал", source.get("id"))
        with _lock:
            _state["runs"] += 1
        crawled += 1
        _heartbeat(settings)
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
            tg_result = auto_tg_sync(settings, deadline=deadline)
            if tg_result:
                with _lock:
                    _state["auto_tg"] = tg_result
        else:
            logger.warning("Авто-TG-сбор отложен: бюджет тика исчерпан (обход сайтов занял >%ss)", budget_seconds)
    except Exception:  # noqa: BLE001 — автосбор не должен ломать тик
        logger.exception("Авто-TG-сбор не выполнен")
    _heartbeat(settings)

    # Фаза 18: гибкие расписания — GitHub (SHA-пречек), сайты, отзывы.
    # Пакет D: + discovery-тик (автопоиск новых источников раз в сутки).
    for name, runner, pass_deadline in (
        ("github", maybe_run_github_sync, True),
        ("web", maybe_run_web_harvest, True),
        ("reviews", maybe_run_reviews, True),
        ("discovery", maybe_run_discovery, False),
        # Пакет H: глобальный поиск TG-каналов и веб/Я.Диска (свои интервалы 24 ч).
        ("tg_discovery", maybe_run_tg_discovery, False),
        ("web_discovery", maybe_run_web_discovery, False),
    ):
        if time.monotonic() >= deadline:
            logger.warning("Плановая задача %s отложена: бюджет тика исчерпан", name)
            break
        try:
            outcome = runner(settings, deadline=deadline) if pass_deadline else runner(settings)
            if outcome is not None:
                with _lock:
                    _state[f"sync_{name}"] = {
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "skipped": outcome.get("skipped"),
                        "error": outcome.get("error"),
                    }
        except Exception:  # noqa: BLE001 — одна задача не должна ломать тик
            logger.exception("Плановая задача %s не выполнена", name)
        _heartbeat(settings)

    # Фаза 14: ежедневный «самохил» — только ночью и не чаще раза в 24 часа.
    # Внутри свои блокировки: пока идёт ночной прогон, тик и так пропускается.
    if time.monotonic() < deadline:
        try:
            from .maintenance import maybe_run_nightly

            summary = maybe_run_nightly(settings, deadline=deadline)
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
