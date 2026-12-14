"""Фоновый планировщик: обход по интервалам, ручной запуск, профилирование досье."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import locks, repository
from .ai.client import GigaChatJSON, llm_health
from .ai.profiler import build_profile
from .crawler import run_source
from .db import ping as db_ping
from .http.health import start_health_server
from .logging_setup import get_logger, setup_logging
from .settings import Settings, get_settings

logger = get_logger("scheduler")

_state: dict[str, Any] = {
    "started_at": datetime.now(timezone.utc).isoformat(),
    "last_tick": None,
    "last_error": None,
    "runs": 0,
    "profiles": 0,
    "sources_active": 0,
    "queue_pending": 0,
    "overnight_pid": None,
    "maintenance": None,
}
_lock = threading.Lock()


def health_state() -> dict[str, Any]:
    with _lock:
        state = dict(_state)
    state["overnight_pid"] = locks.overnight_pid()
    # Статус LLM: только имена провайдеров и булевы (без ключей).
    try:
        state["llm"] = llm_health(get_settings())
    except Exception:  # noqa: BLE001 — health не должен падать из-за LLM
        state["llm"] = {"error": "unavailable"}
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
    ai = GigaChatJSON(settings)
    threshold = (
        settings.min_reviews_for_profile if min_reviews is None else int(min_reviews)
    )
    teacher_ids = repository.teachers_needing_profile(
        threshold,
        limit=settings.profile_batch,
        force=force,
        only_missing_subjects=only_missing_subjects,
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
        GigaChatJSON(settings),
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


def tick(settings: Settings) -> None:
    active_pid = locks.overnight_pid()
    if active_pid is not None and active_pid != os.getpid():
        # Ночной прогон уже работает: не дублируем обход и не занимаем поток GigaChat.
        logger.info("overnight job active (pid=%s), skipping tick", active_pid)
        with _lock:
            _state["overnight_pid"] = active_pid
            _state["last_tick"] = datetime.now(timezone.utc).isoformat()
        return

    due = repository.due_sources(limit=settings.max_runs_per_tick)
    for source in due:
        trigger = "manual" if source.get("run_requested_at") else "schedule"
        try:
            run_source(settings, source, trigger=trigger)
        except Exception:  # noqa: BLE001 — планировщик не должен падать
            logger.exception("Обход источника %s упал", source.get("id"))
        with _lock:
            _state["runs"] += 1

    try:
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

    with _lock:
        _state["last_tick"] = datetime.now(timezone.utc).isoformat()
        _state["last_error"] = None

    try:
        counters = repository.health_counters()
        with _lock:
            _state.update(counters)
    except Exception:  # noqa: BLE001 — health не должен ломать тик
        logger.debug("Не удалось получить счётчики для health")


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
        "LLM: основная=%s (%s), резерв=%s, breaker=%ss — GigaChat строго 1 поток",
        settings.llm_provider,
        settings.llm_model,
        settings.llm_fallback_provider or "нет",
        settings.llm_cooldown_seconds,
    )

    while True:
        try:
            tick(settings)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Тик планировщика упал")
            with _lock:
                _state["last_error"] = f"{type(exc).__name__}: {exc}"
        time.sleep(settings.tick_seconds)
