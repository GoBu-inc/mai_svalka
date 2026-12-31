"""Фоновые задачи планировщика: TG, GitHub, web, отзывы, профили, autoheal (W5-02)."""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .logging_setup import get_logger
from .scheduler_pillars import maybe_run_pillars_sync
from .scheduler_state import (
    _last_marker,
    _lock,
    _record_scheduler_state,
    _state,
    cron_due,
    interval_due,
    is_startup_sync_stale,
    parse_iso_datetime,
    startup_sync_active,
    tg_sync_due,
)
from .settings import Settings

logger = get_logger("scheduler")


def _s():
    from . import scheduler as _mod

    return _mod



def canonical_subject_names() -> list[str]:
    """Канонические названия предметов из справочника (для промпта профилировщика).

    Без них модель не знает формулировок, которые понимает каскадный фильтр
    (`teachers.subjects_json @> jsonb_build_array(canonical_name)`).
    """
    try:
        return [
            str(item.get("canonical_name") or "").strip()
            for item in _s().repository.list_subjects()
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
    ai = _s().DeepSeekJSON(settings)
    threshold = (
        settings.min_reviews_for_profile if min_reviews is None else int(min_reviews)
    )
    teacher_ids = _s().repository.teachers_needing_profile(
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
            teacher = _s().repository.get_teacher(teacher_id)
            if not teacher:
                continue
            reviews = _s().repository.teacher_reviews_text(teacher_id, limit=25)
            profile = _s().build_profile(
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
            _s().repository.save_profile(teacher_id, profile, teacher.get("reviews_hash") or "")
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
    teacher = _s().repository.get_teacher(teacher_id)
    if not teacher:
        return None
    reviews = _s().repository.teacher_reviews_text(teacher_id, limit=25)
    profile = _s().build_profile(
        _s().DeepSeekJSON(settings),
        full_name=teacher["full_name"],
        department_code=teacher.get("department_code"),
        academic_degree=teacher.get("academic_degree"),
        bio=teacher.get("bio_raw"),
        reviews=reviews,
        subjects=canonical_subject_names(),
    )
    if not profile:
        return None
    _s().repository.save_profile(teacher_id, profile, teacher.get("reviews_hash") or "")
    return profile


def auto_tg_sync(
    settings: Settings,
    *,
    deadline: float | None = None,
    force: bool = False,
    ignore_startup_sync: bool = False,
) -> dict[str, Any] | None:
    """Инкрементальный `sync-tg-mai` по расписанию (approved + tg_chats.txt)."""
    if not ignore_startup_sync and _s().startup_sync_active():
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
    if not force:
        persisted = _s().read_state(settings.scheduler_state)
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
            else _s().locks.default_telegram_lock_path()
        )
        if _s().locks.lock_is_held(tg_lock_path, kind="telegram"):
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
                deadline=deadline,
            )
        )
        stats = report.get("stats") or {}
        has_more = bool(report.get("has_more") or stats.get("has_more"))
        result.update(
            {
                "ok": bool(report.get("ready")) and not bool(report.get("error")),
                "channels": len(report.get("channels") or []),
                "messages_scanned": int(stats.get("messages_scanned") or 0),
                "messages_processed": int(stats.get("messages_processed") or 0),
                "files_ingested": int(stats.get("files_ingested") or 0),
                "errors": int(stats.get("errors") or 0),
                "has_more": has_more,
                "requeued_retries": int(((report.get("retries") or {}).get("requeued")) or 0),
                "error": str(report.get("error") or ""),
            }
        )
        logger.info(
            "AUTO TG SYNC: готово | каналов=%s, сообщений=%s, залито=%s, ошибок=%s, has_more=%s%s",
            result["channels"],
            result["messages_scanned"],
            result["files_ingested"],
            result["errors"],
            has_more,
            f", error={result['error']}" if result["error"] else "",
        )
    except Exception as exc:  # noqa: BLE001 — автосбор не должен ронять планировщик
        logger.exception("AUTO TG SYNC упал")
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    try:
        def _mutate(state: dict[str, Any]) -> dict[str, Any]:
            state["last_tg_sync_at"] = result["finished_at"]
            state["last_tg_sync_status"] = "ok" if result.get("ok") else "error"
            state["last_tg_sync_summary"] = {
                key: value for key, value in result.items() if key != "started_at"
            }
            return state

        _s().update_state(settings.scheduler_state, _mutate)
    except Exception:  # noqa: BLE001 — файл состояния не критичен
        logger.exception("Не удалось сохранить состояние авто-TG-сбора")
    return result


def maybe_run_github_sync(
    settings: Settings,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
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
        result = stage_sync_github(settings, deadline=deadline)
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


def maybe_run_web_harvest(
    settings: Settings,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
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
        result = stage_harvest(settings, deadline=deadline)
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


def maybe_run_reviews(
    settings: Settings,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    """Обход страниц отзывов о преподавателях раз в `REVIEWS_SYNC_DAYS` (порциями)."""
    now = now or datetime.now().astimezone()
    if not interval_due(
        now=now,
        last_run_at=_last_marker(settings, "last_reviews_sync_at"),
        days=settings.reviews_sync_days,
    ):
        return None
    from . import overnight as overnight_mod

    max_pages = max(1, int(getattr(settings, "reviews_max_pages_per_tick", 40) or 40))
    logger.info(
        "REVIEWS SYNC: старт (интервал %s дн., max_pages=%s)",
        settings.reviews_sync_days,
        max_pages,
    )
    orig_classify = getattr(overnight_mod, "_classify", None)
    try:
        if callable(orig_classify):
            def _reviews_only_classify(sources: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
                filtered = [
                    src for src in sources
                    if str(src.get("adapter_name") or "").strip().lower()
                    not in {"github_mai", "gitlab_mai", "gitlab"}
                ]
                return orig_classify(filtered)

            overnight_mod._classify = _reviews_only_classify  # type: ignore[attr-defined]
        code = overnight_mod.run_overnight(
            settings,
            max_pages=max_pages,
            profile_batch=25,
            min_reviews=1,
            deadline=deadline,
            use_pipeline_lock=False,
        )
        result: dict[str, Any] = {"returncode": int(code or 0)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("REVIEWS SYNC упал")
        result = {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        if callable(orig_classify):
            overnight_mod._classify = orig_classify  # type: ignore[attr-defined]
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
            elif kind == "gitlab":
                from .full_sync_repos import sync_single_gitlab

                report = sync_single_gitlab(settings, str(job.get("repo")))
                result.update(
                    {
                        "ok": not bool(report.get("error")),
                        "files_ingested": report.get("files_ingested"),
                        "files_skipped": report.get("files_skipped"),
                        "error": report.get("error"),
                    }
                )
            elif kind == "tg_dialogs_refresh":
                from .tg.dialogs_export import export_tg_dialogs

                report = asyncio.run(export_tg_dialogs(settings))
                result.update(
                    {
                        "ok": bool(report.get("ok", not report.get("error"))),
                        "exported": report.get("exported"),
                        "chats": report.get("chats"),
                        "topics": report.get("topics"),
                        "error": report.get("error"),
                    }
                )
            elif kind == "site":
                source = (
                    _s().repository.get_source(int(job.get("source_id") or 0))
                    if job.get("source_id")
                    else None
                )
                if source:
                    _s().run_source(settings, source, trigger="manual")
                    result.update({"ok": True, "source_id": source.get("id")})
                else:
                    result["error"] = "source_not_found"
            logger.info("SYNC SINGLE SOURCE: %s → %s", job, result.get("ok"))
        except Exception as exc:  # noqa: BLE001 — одна задача не роняет тик
            logger.exception("SYNC SINGLE SOURCE упал: %s", job)
            result["error"] = f"{type(exc).__name__}: {exc}"
        results.append(result)
    return results


def _startup_sync_worker(settings: Settings) -> None:
    """Фоновый стартовый сбор по всем источникам + автохил БЕЗ глобального `pipeline.lock`."""
    from .full_sync import run_full_sync

    try:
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
    settings: Settings,
    *,
    names: tuple[str, ...] = ("autoheal_fast", "autoheal_deep", "pillars_sync"),
) -> dict[str, Any]:
    """Запускает задачи автохила и синхронизации столпов, не роняя тик."""
    runners = {
        "autoheal_fast": _s().maybe_run_autoheal_fast,
        "autoheal_deep": _s().maybe_run_autoheal_deep,
        "pillars_sync": getattr(_s(), "maybe_run_pillars_sync", maybe_run_pillars_sync),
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
