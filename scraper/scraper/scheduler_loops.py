"""Три независимых параллельных цикла планировщика + non-blocking backpressure (M4A §4.1)."""
from __future__ import annotations

import asyncio
import shutil
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import locks, repository
from .logging_setup import get_logger
from .scheduler_discovery import (
    maybe_run_auto_decide,
    maybe_run_discovery,
    maybe_run_tg_discovery,
    maybe_run_web_discovery,
)
from .scheduler_jobs import (
    _run_autoheal_tasks,
    auto_tg_sync,
    maybe_run_github_sync,
    maybe_run_reviews,
    profile_pending,
)
from .scheduler_state import (
    _last_marker,
    _lock,
    _record_scheduler_state,
    _refresh_health_counters,
    _state,
    interval_due,
    record_backpressure_pause,
    record_github_loop_step,
    record_loop_step,
)
from .settings import Settings
from .sync_queue import _get_redis_client, pop_sync_requests

logger = get_logger("scheduler.loops")

BACKPRESSURE_QUEUE_LIMIT = 250
BACKPRESSURE_MIN_FREE_BYTES = 512 * 1024 * 1024
BACKPRESSURE_SLEEP_SECONDS = 15.0

TG_CATCHUP_PAUSE_SECONDS = 8.0
TG_CAUGHT_UP_PAUSE_SECONDS = 15 * 60.0
TG_ERROR_BACKOFF_SECONDS: tuple[float, ...] = (30.0, 60.0, 180.0)
TG_CYCLE_BUDGET_SECONDS = 300.0
GITHUB_CYCLE_BUDGET_SECONDS = 600.0
WEB_CYCLE_BUDGET_SECONDS = 600.0

_GITHUB_ADAPTERS = frozenset({"github_mai", "gitlab_mai", "gitlab"})

_SYNC_BUCKET_LOCK = threading.Lock()
_SYNC_BUCKETS: dict[str, list[dict[str, Any]]] = {"tg": [], "github": [], "web": []}


def _s():
    from . import scheduler as _mod

    return _mod


def _staging_usage_target(settings: Settings, staging_path: str | Path | None = None) -> Path | None:
    target = Path(
        str(staging_path or getattr(settings, "tg_staging_dir", "") or "/staging").strip()
        or "/staging"
    )
    if target.exists():
        return target
    parent = target.parent
    if parent.exists():
        return parent
    return None


def check_batch_backpressure(
    settings: Settings,
    *,
    redis_client: Any = None,
    staging_path: str | Path | None = None,
    queue_limit: int = BACKPRESSURE_QUEUE_LIMIT,
    min_free_bytes: int = BACKPRESSURE_MIN_FREE_BYTES,
) -> tuple[bool, str]:
    """Проверяет Redis-очереди `bulk + bulk-fast` и свободное место на `/staging`."""
    try:
        client = redis_client or _get_redis_client(settings.redis_url, timeout=2.0)
        bulk_len = int(client.llen("bulk") or 0)
        fast_len = int(client.llen("bulk-fast") or 0)
        total_queued = bulk_len + fast_len
        if total_queued >= int(queue_limit):
            return True, f"celery_queue={total_queued}>={int(queue_limit)}"
    except Exception as exc:  # noqa: BLE001 — сбой Redis не останавливает цикл
        logger.debug("backpressure: Redis check skipped (%s)", exc)

    usage_target = _staging_usage_target(settings, staging_path)
    if usage_target is not None:
        try:
            free_bytes = int(shutil.disk_usage(usage_target).free)
            if free_bytes < int(min_free_bytes):
                return True, f"staging_free_mb={free_bytes // (1024 * 1024)}<{int(min_free_bytes) // (1024 * 1024)}"
        except OSError as exc:
            logger.debug("backpressure: disk_usage skipped (%s)", exc)

    return False, ""


def wait_batch_backpressure(
    settings: Settings,
    *,
    loop_name: str = "loop",
    stop_event: threading.Event | None = None,
    sleep_seconds: float = BACKPRESSURE_SLEEP_SECONDS,
    redis_client: Any = None,
    staging_path: str | Path | None = None,
    queue_limit: int = BACKPRESSURE_QUEUE_LIMIT,
    min_free_bytes: int = BACKPRESSURE_MIN_FREE_BYTES,
) -> bool:
    """Межбатчевый backpressure одного цикла: 15 с сна без удержания БД-транзакций."""
    triggered, reason = check_batch_backpressure(
        settings,
        redis_client=redis_client,
        staging_path=staging_path,
        queue_limit=queue_limit,
        min_free_bytes=min_free_bytes,
    )
    if not triggered:
        return False
    logger.info("scraper_backpressure: loop=%s reason=%s sleep=%.0fs", loop_name, reason, sleep_seconds)
    record_backpressure_pause(True, inc=True)
    try:
        if stop_event is not None:
            stop_event.wait(float(sleep_seconds))
        else:
            time.sleep(float(sleep_seconds))
    finally:
        record_backpressure_pause(False)
    return True


def dispatch_sync_requests(settings: Settings, *, limit: int = 10) -> int:
    """Распределяет точечные `sync_single_source` по 3 независимым корзинам."""
    jobs = pop_sync_requests(settings.redis_url, limit=limit)
    if not jobs:
        return 0
    with _SYNC_BUCKET_LOCK:
        for job in jobs:
            kind = str(job.get("kind") or "")
            if kind in ("tg", "tg_dialogs_refresh"):
                _SYNC_BUCKETS["tg"].append(job)
            elif kind in ("github", "gitlab"):
                _SYNC_BUCKETS["github"].append(job)
            else:
                _SYNC_BUCKETS["web"].append(job)
    return len(jobs)


def _pop_bucket_jobs(bucket: str) -> list[dict[str, Any]]:
    with _SYNC_BUCKET_LOCK:
        items = list(_SYNC_BUCKETS.get(bucket) or [])
        _SYNC_BUCKETS[bucket] = []
        return items


def _run_tg_sync_job(settings: Settings, job: dict[str, Any]) -> None:
    kind = str(job.get("kind") or "")
    try:
        if kind == "tg":
            from .tg.harvester import sync_tg_channels

            chunk = max(
                50,
                min(
                    int(settings.tg_sync_max_messages),
                    int(getattr(settings, "tg_sync_chunk_messages", 200) or 200),
                ),
            )
            asyncio.run(
                sync_tg_channels(
                    settings,
                    channels=[str(job.get("ref"))],
                    dry_run=False,
                    max_messages=chunk,
                    max_files=settings.tg_sync_max_files,
                    max_per_channel=settings.tg_sync_max_per_channel,
                    resume=True,
                )
            )
        elif kind == "tg_dialogs_refresh":
            from .tg.dialogs_export import export_tg_dialogs

            asyncio.run(export_tg_dialogs(settings))
    except Exception:  # noqa: BLE001
        logger.exception("tg_loop: sync_request %s упал", job)


def _has_due_media_retries() -> bool:
    fn = getattr(repository, "due_media_retries", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(limit=1))
    except Exception:  # noqa: BLE001
        return False


def run_tg_loop_step(
    settings: Settings,
    *,
    stop_event: threading.Event | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Один цикл `tg_loop`: адаптивный обход по курсорам + staging + retries."""
    dispatch_sync_requests(settings)
    for job in _pop_bucket_jobs("tg"):
        _run_tg_sync_job(settings, job)

    tg_ingested_staged = 0
    try:
        from .pipeline.staged import ingest_approved_staged

        ingested = ingest_approved_staged(settings)
        tg_ingested_staged = int(ingested or 0)
        with _lock:
            _state["ingested"] = _state.get("ingested", 0) + ingested
    except Exception:  # noqa: BLE001
        logger.exception("tg_loop: ingest_approved_staged не удался")

    wait_batch_backpressure(settings, loop_name="tg_loop", stop_event=stop_event)
    if stop_event is not None and stop_event.is_set():
        return {"skipped": "stopped", "has_more": False, "next_pause": TG_CATCHUP_PAUSE_SECONDS}

    effective_deadline = deadline if deadline is not None else (time.monotonic() + TG_CYCLE_BUDGET_SECONDS)
    tg_result = auto_tg_sync(
        settings,
        deadline=effective_deadline,
        force=True,
        ignore_startup_sync=True,
    )
    has_more = bool((tg_result or {}).get("has_more"))
    due_retries = _has_due_media_retries()
    if due_retries:
        has_more = True

    if tg_result is None:
        next_pause = TG_CATCHUP_PAUSE_SECONDS if due_retries else 60.0
    elif tg_result.get("ok") is False:
        with _lock:
            streak = int(_state.get("tg_error_streak") or 0) + 1
            _state["tg_error_streak"] = streak
        next_pause = TG_ERROR_BACKOFF_SECONDS[min(streak - 1, len(TG_ERROR_BACKOFF_SECONDS) - 1)]
        if due_retries:
            next_pause = min(next_pause, 30.0)
    else:
        with _lock:
            _state["tg_error_streak"] = 0
        if has_more:
            next_pause = TG_CATCHUP_PAUSE_SECONDS
        elif int((tg_result or {}).get("requeued_retries") or 0) > 0:
            next_pause = min(TG_CAUGHT_UP_PAUSE_SECONDS, 300.0)
        else:
            next_pause = TG_CAUGHT_UP_PAUSE_SECONDS

    tg_staged = tg_ingested_staged + int((tg_result or {}).get("files_ingested") or 0)
    record_loop_step(
        "tg",
        items_staged=tg_staged,
        has_more=has_more,
        outcome_extra=({"auto_tg": tg_result} if tg_result is not None else None),
    )

    return {
        "ok": bool((tg_result or {}).get("ok")) if tg_result is not None else None,
        "skipped": None if tg_result is not None else "disabled_or_locked",
        "has_more": has_more,
        "due_retries": due_retries,
        "next_pause": next_pause,
        "result": tg_result,
    }


def _run_github_sync_job(settings: Settings, job: dict[str, Any]) -> None:
    kind = str(job.get("kind") or "")
    try:
        if kind == "github":
            from .full_sync_repos import sync_single_github

            sync_single_github(settings, str(job.get("repo")))
        elif kind == "gitlab":
            from .full_sync_repos import sync_single_gitlab

            sync_single_gitlab(settings, str(job.get("repo")))
    except Exception:  # noqa: BLE001
        logger.exception("github_loop: sync_request %s упал", job)


def run_github_loop_step(
    settings: Settings,
    *,
    stop_event: threading.Event | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Один цикл `github_loop` под изолированным `github.lock`."""
    with locks.github_lock(timeout=0.0) as glock:
        if not glock.acquired:
            return {"skipped": "github_locked"}

        effective_deadline = deadline if deadline is not None else (time.monotonic() + GITHUB_CYCLE_BUDGET_SECONDS)
        dispatch_sync_requests(settings)
        for job in _pop_bucket_jobs("github"):
            if time.monotonic() >= effective_deadline:
                break
            _run_github_sync_job(settings, job)

        gh_outcome = None
        if time.monotonic() < effective_deadline:
            gh_outcome = maybe_run_github_sync(settings, deadline=effective_deadline)

        wait_batch_backpressure(settings, loop_name="github_loop", stop_event=stop_event)

        gl_staged, gl_more = 0, False
        if time.monotonic() < effective_deadline:
            try:
                due_gl = repository.due_sources(limit=4, adapters=["gitlab_mai", "gitlab"])
                for src in due_gl:
                    if str(src.get("adapter_name") or "").strip().lower() not in {"gitlab_mai", "gitlab"}:
                        continue
                    if time.monotonic() >= effective_deadline:
                        gl_more = True
                        break
                    gl_res = _s().run_source(
                        settings,
                        src,
                        trigger="manual" if src.get("run_requested_at") else "schedule",
                        deadline=effective_deadline,
                    )
                    gl_staged += int(getattr(gl_res, "items_created", 0) or 0)
                    gl_more = gl_more or bool(getattr(gl_res, "budget_yield", False))
                    wait_batch_backpressure(settings, loop_name="github_loop", stop_event=stop_event)
            except Exception:  # noqa: BLE001
                logger.exception("github_loop: обход GitLab-источников не удался")

        disc_outcome = maybe_run_discovery(settings) if time.monotonic() < effective_deadline else None
        decide_outcome = maybe_run_auto_decide(settings) if time.monotonic() < effective_deadline else None
        record_github_loop_step(gh_outcome, gl_staged=gl_staged, has_more=gl_more)
        return {
            "ok": True,
            "github": gh_outcome,
            "discovery": disc_outcome,
            "auto_decide": decide_outcome,
        }


def _run_web_harvest_no_pipeline_lock(
    settings: Settings, *, deadline: float | None = None
) -> dict[str, Any] | None:
    now = datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_web_harvest_at"),
        hours=settings.web_harvest_hours,
    ):
        return None
    from .full_sync import HARVEST_BUDGET
    from .harvest import run_harvest

    logger.info("WEB HARVEST (web_loop): старт (интервал %s ч)", settings.web_harvest_hours)
    try:
        code = run_harvest(
            settings,
            max_pages=0,
            ingest_budget=HARVEST_BUDGET,
            skip_github=True,
            deadline=deadline,
            use_pipeline_lock=False,
        )
        result: dict[str, Any] = {"returncode": int(code or 0)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("WEB HARVEST упал")
        result = {"error": f"{type(exc).__name__}: {exc}"}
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


def run_web_discovery_loop_step(
    settings: Settings,
    *,
    stop_event: threading.Event | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Один цикл `web_discovery_loop` под `web.lock` и `maintenance.lock`."""
    effective_deadline = deadline if deadline is not None else (time.monotonic() + WEB_CYCLE_BUDGET_SECONDS)

    with locks.maintenance_lock(timeout=0.0) as mlock:
        if mlock.acquired:
            _run_autoheal_tasks(settings)
            if time.monotonic() < effective_deadline:
                try:
                    from .maintenance import maybe_run_nightly

                    summary = maybe_run_nightly(settings, deadline=effective_deadline)
                    if summary:
                        with _lock:
                            _state["maintenance"] = summary.get("finished_at")
                except Exception:  # noqa: BLE001
                    logger.exception("web_discovery_loop: maybe_run_nightly упал")

    with locks.web_lock(timeout=0.0) as wlock:
        if not wlock.acquired:
            return {"skipped": "web_locked"}

        dispatch_sync_requests(settings)
        web_staged, web_more = 0, False
        for job in _pop_bucket_jobs("web"):
            if time.monotonic() >= effective_deadline:
                web_more = True
                break
            if str(job.get("kind") or "") == "site" and job.get("source_id"):
                try:
                    src = repository.get_source(int(job["source_id"]))
                    if src:
                        res = _s().run_source(settings, src, trigger="manual", deadline=effective_deadline)
                        web_staged += int(getattr(res, "items_created", 0) or 0)
                        web_more = web_more or bool(getattr(res, "budget_yield", False))
                except Exception:  # noqa: BLE001
                    logger.exception("web_discovery_loop: site job %s упал", job)

        try:
            due = repository.due_sources(
                limit=max(2, int(settings.max_runs_per_tick)),
                exclude_adapters=list(_GITHUB_ADAPTERS),
            )
        except Exception:  # noqa: BLE001
            due = []
        for source in due:
            if time.monotonic() >= effective_deadline:
                web_more = True
                break
            adapter = str(source.get("adapter_name") or "").strip().lower()
            if adapter in _GITHUB_ADAPTERS:
                continue
            trigger = "manual" if source.get("run_requested_at") else "schedule"
            try:
                res = _s().run_source(settings, source, trigger=trigger, deadline=effective_deadline)
                web_staged += int(getattr(res, "items_created", 0) or 0)
                web_more = web_more or bool(getattr(res, "budget_yield", False))
            except Exception:  # noqa: BLE001
                logger.exception("web_discovery_loop: источник %s упал", source.get("id"))
            with _lock:
                _state["runs"] = _state.get("runs", 0) + 1
            wait_batch_backpressure(settings, loop_name="web_discovery_loop", stop_event=stop_event)

        if time.monotonic() < effective_deadline:
            try:
                profiles = profile_pending(settings)
                with _lock:
                    _state["profiles"] = _state.get("profiles", 0) + profiles
            except Exception:  # noqa: BLE001
                logger.exception("web_discovery_loop: profile_pending упал")

        if time.monotonic() < effective_deadline:
            _run_web_harvest_no_pipeline_lock(settings, deadline=effective_deadline)
        if time.monotonic() < effective_deadline:
            maybe_run_reviews(settings, deadline=effective_deadline)
        if time.monotonic() < effective_deadline:
            maybe_run_web_discovery(settings)
        if time.monotonic() < effective_deadline:
            maybe_run_tg_discovery(settings)
        if time.monotonic() < effective_deadline:
            maybe_run_auto_decide(settings)

        record_loop_step("web", items_staged=web_staged, has_more=web_more)
        return {"ok": True}


_LOOP_META: dict[str, tuple[str, str]] = {
    "tg-loop": ("tg_loop_alive", "tg"),
    "github-loop": ("github_loop_alive", "github"),
    "web-discovery-loop": ("web_loop_alive", "web"),
}


def _loop_worker(
    name: str,
    step_fn: Any,
    settings: Settings,
    stop_event: threading.Event,
    default_sleep: float,
) -> None:
    alive_key, prefix = _LOOP_META[name]
    with _lock:
        _state[alive_key] = True
    try:
        while not stop_event.is_set():
            pause = float(default_sleep)
            with _lock:
                _state[f"{prefix}_busy"] = True
                _state[f"{prefix}_step_started_at"] = datetime.now(timezone.utc).isoformat()
            try:
                outcome = step_fn(settings, stop_event=stop_event)
                if isinstance(outcome, dict) and outcome.get("next_pause") is not None:
                    pause = max(1.0, float(outcome["next_pause"]))
                with _lock:
                    cur_err = str(_state.get("last_error") or "")
                    if cur_err.startswith(f"{name}:") and not (
                        isinstance(outcome, dict) and outcome.get("ok") is False
                    ):
                        _state["last_error"] = None
            except Exception as exc:  # noqa: BLE001
                logger.exception("Цикл %s упал", name)
                with _lock:
                    _state["last_error"] = f"{name}: {type(exc).__name__}: {exc}"
            finally:
                next_wake = (datetime.now(timezone.utc) + timedelta(seconds=pause)).isoformat()
                with _lock:
                    _state[f"{prefix}_busy"] = False
                    _state[f"{prefix}_next_expected_at"] = next_wake
            stop_event.wait(pause)
    finally:
        with _lock:
            _state[alive_key] = False
            _state[f"{prefix}_busy"] = False


def start_three_loops(
    settings: Settings, *, stop_event: threading.Event | None = None
) -> tuple[threading.Event, list[threading.Thread]]:
    """Запускает 3 независимых потока: `tg_loop`, `github_loop`, `web_discovery_loop`."""
    event = stop_event or threading.Event()
    with _lock:
        _state["loops_started"] = True
        _state["loops_started_at"] = datetime.now(timezone.utc).isoformat()
    tick_pause = max(10.0, float(getattr(settings, "tick_seconds", 60) or 60))
    specs = (
        ("tg-loop", run_tg_loop_step, TG_CATCHUP_PAUSE_SECONDS),
        ("github-loop", run_github_loop_step, tick_pause),
        ("web-discovery-loop", run_web_discovery_loop_step, tick_pause),
    )
    threads: list[threading.Thread] = []
    for name, fn, default_sleep in specs:
        th = threading.Thread(
            target=_loop_worker,
            args=(name, fn, settings, event, default_sleep),
            name=name,
            daemon=True,
        )
        th.start()
        threads.append(th)
    return event, threads


def run_loops_forever(settings: Settings) -> None:
    """Супервизор 3 независимых циклов (без глобального `pipeline.lock`)."""
    stop_event, threads = start_three_loops(settings)
    prev_sigterm = None
    prev_sigint = None
    in_main = threading.current_thread() is threading.main_thread()
    if in_main:
        def _on_signal(signum: int, _frame: Any) -> None:
            logger.info("Получен сигнал %s — остановка 3 циклов", signum)
            stop_event.set()

        prev_sigterm = signal.signal(signal.SIGTERM, _on_signal)
        prev_sigint = signal.signal(signal.SIGINT, _on_signal)

    tick_pause = max(10.0, float(getattr(settings, "tick_seconds", 60) or 60))
    specs = (
        ("tg-loop", run_tg_loop_step, TG_CATCHUP_PAUSE_SECONDS),
        ("github-loop", run_github_loop_step, tick_pause),
        ("web-discovery-loop", run_web_discovery_loop_step, tick_pause),
    )
    try:
        while not stop_event.is_set():
            for idx, (name, fn, default_sleep) in enumerate(specs):
                if not threads[idx].is_alive() and not stop_event.is_set():
                    logger.warning("Поток %s остановился — перезапуск", name)
                    th = threading.Thread(
                        target=_loop_worker,
                        args=(name, fn, settings, stop_event, default_sleep),
                        name=name,
                        daemon=True,
                    )
                    th.start()
                    threads[idx] = th
            _refresh_health_counters(settings)
            with _lock:
                _state["last_tick"] = datetime.now(timezone.utc).isoformat()
            stop_event.wait(tick_pause)
    finally:
        stop_event.set()
        for th in threads:
            th.join(timeout=5.0)
        if in_main:
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)


__all__ = [
    "BACKPRESSURE_MIN_FREE_BYTES",
    "BACKPRESSURE_QUEUE_LIMIT",
    "BACKPRESSURE_SLEEP_SECONDS",
    "GITHUB_CYCLE_BUDGET_SECONDS",
    "TG_CATCHUP_PAUSE_SECONDS",
    "TG_CAUGHT_UP_PAUSE_SECONDS",
    "TG_CYCLE_BUDGET_SECONDS",
    "WEB_CYCLE_BUDGET_SECONDS",
    "check_batch_backpressure",
    "dispatch_sync_requests",
    "run_github_loop_step",
    "run_loops_forever",
    "run_tg_loop_step",
    "run_web_discovery_loop_step",
    "start_three_loops",
    "wait_batch_backpressure",
]
