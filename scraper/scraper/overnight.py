"""Ночной автономный прогон: институты → отзывы → материалы → досье преподавателей.

Запуск в контейнере (отвязанно, лог — вне репозитория):

    docker compose exec -d scraper sh -c "python -u -m scraper overnight > /tmp/overnight.log 2>&1"

Жёсткие правила:
* всё строго последовательно — единый поток к LLM (DeepSeek) и Telethon;
* пока прогон жив, `scheduler.tick()` пропускает тики (`locks.overnight_pid`), поэтому
  нет ни двойного обхода сайтов, ни конкуренции за LLM;
* ошибка отдельного источника/преподавателя логируется и НЕ останавливает ночь;
* прогресс пишется в stdout с таймстампами (в файл его перенаправляет вызывающий).
"""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime
from typing import Any

from . import locks, repository
from .ai.client import breaker_remaining
from .crawler import run_source
from .logging_setup import get_logger, setup_logging
from .scheduler import profile_pending
from .settings import Settings, get_settings

logger = get_logger("overnight")

SOURCE_PAUSE = 3.0      # вежливая пауза между источниками, сек
PROFILE_PAUSE = 1.0     # пауза между батчами досье, сек
STALL_WAIT = 15.0       # ожидание, если LLM в паузе/ничего не сделано
MAX_STALLS = 20
MAX_BATCHES = 400


def log(message: str) -> None:
    """Единый формат прогресса: таймстамп + сообщение (flush для `python -u`)."""
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def _classify(sources: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Делит активные источники на три фазы: преподаватели → отзывы → материалы."""
    groups: dict[str, list[dict[str, Any]]] = {"teachers": [], "reviews": [], "materials": []}
    for source in sources:
        source_type = str(source.get("source_type") or "")
        adapter = str(source.get("adapter_name") or "")
        if source_type == "teacher_reviews":
            groups["reviews"].append(source)
        elif adapter == "mai_official":
            groups["teachers"].append(source)
        else:
            groups["materials"].append(source)
    return groups


def _run_sources(
    label: str,
    sources: list[dict[str, Any]],
    settings: Settings,
    max_pages: int = 0,
    *,
    deadline: float | None = None,
) -> bool:
    """Последовательно обходит источники, логируя прирост счётчиков по каждому.

    Возвращает `True`, если прогон прерван по `deadline` (`budget_yield`).
    """
    if not sources:
        log(f"{label}: нет активных источников — пропуск")
        return False
    for index, source in enumerate(sources, start=1):
        if deadline is not None and time.monotonic() >= deadline:
            log(f"{label}: бюджет времени исчерпан перед [{index}/{len(sources)}] — уступаю")
            return True
        item = dict(source)
        if max_pages:
            item["max_pages"] = int(max_pages)
        before = repository.global_counters()
        log(
            f"{label} [{index}/{len(sources)}] старт: {item.get('name')} "
            f"(id={item.get('id')}, adapter={item.get('adapter_name')}, "
            f"max_pages={item.get('max_pages')})"
        )
        started = time.monotonic()
        try:
            stats = run_source(settings, item, trigger="manual", deadline=deadline)
            after = repository.global_counters()
            log(
                f"{label} [{index}/{len(sources)}] готово за {time.monotonic() - started:.0f} c: "
                f"страниц={stats.pages_scanned}, изменено={stats.pages_changed}, "
                f"элементов={stats.items_created}, пропущено={stats.items_skipped} | "
                f"преподавателей {before['teachers']}→{after['teachers']}, "
                f"отзывов {before['reviews']}→{after['reviews']}, "
                f"материалов {before['materials']}→{after['materials']}"
            )
            if getattr(stats, "budget_yield", False):
                log(f"{label}: бюджет времени исчерпан — уступаю тик")
                return True
        except Exception as exc:  # noqa: BLE001 — один источник не должен ронять ночь
            logger.exception("Источник %s упал", item.get("id"))
            log(f"{label} [{index}/{len(sources)}] ОШИБКА {type(exc).__name__}: {exc}")
        if deadline is not None and time.monotonic() >= deadline:
            return True
        time.sleep(SOURCE_PAUSE)
    return False


def _llm_wait(settings: Settings) -> float:
    """Сколько ждать, если основной LLM-провайдер в circuit-breaker'е."""
    left = breaker_remaining(settings.llm_provider)
    return (left + 10.0) if left > 0 else 0.0


def _profile_pass(
    settings: Settings,
    *,
    label: str,
    force: bool,
    only_missing_subjects: bool,
    min_reviews: int,
    batch: int,
    deadline: float | None = None,
) -> int:
    """Проходит батчами по досье, устойчиво к 429 и паузам LLM."""
    scoped = replace(settings, profile_batch=batch, min_reviews_for_profile=min_reviews)
    total = 0
    stalls = 0
    # Защита от «карусели»: `--only-missing-subjects` выбирает преподавателей с
    # пустым `subjects_json`, а модель может так и не вернуть дисциплины — тогда тот
    # же батч `teacher_id` приходил снова и снова (ночь 11.12.2026: 400 батчей).
    seen: set[int] = set()
    remaining = repository.count_teachers_needing_profile(
        min_reviews, force=force, only_missing_subjects=only_missing_subjects
    )
    log(f"{label}: к обработке {remaining} досье (батч {batch}, min_reviews={min_reviews})")
    if remaining <= 0:
        return 0

    for index in range(1, MAX_BATCHES + 1):
        if deadline is not None and time.monotonic() >= deadline:
            log(f"{label}: бюджет времени исчерпан перед батчем {index} — уступаю")
            break
        try:
            candidate_ids = set(
                repository.teachers_needing_profile(
                    min_reviews,
                    limit=batch,
                    force=force,
                    only_missing_subjects=only_missing_subjects,
                )
            )
        except Exception:  # noqa: BLE001 — сбой выборки не должен ломать ночь
            logger.exception("Не удалось получить батч досье")
            candidate_ids = set()

        if candidate_ids and candidate_ids <= seen:
            log(
                f"{label}: батч {index} — те же {len(candidate_ids)} teacher_id, что уже "
                f"обработаны ({len(seen)} всего) → выходим, чтобы не крутиться по кругу"
            )
            break

        try:
            done = profile_pending(
                scoped,
                force=force,
                only_missing_subjects=only_missing_subjects,
                min_reviews=min_reviews,
            )
        except Exception as exc:  # noqa: BLE001 — не роняем ночь из-за одного батча
            logger.exception("Батч досье упал")
            log(f"{label}: батч {index} — ошибка {type(exc).__name__}: {exc}")
            done = 0
        seen.update(candidate_ids)

        remaining = repository.count_teachers_needing_profile(
            min_reviews, force=force, only_missing_subjects=only_missing_subjects
        )
        if done > 0:
            total += done
            log(f"{label}: батч {index} → +{done} (всего {total}, осталось {remaining})")
            stalls = 0
            if remaining <= 0:
                break
            time.sleep(PROFILE_PAUSE)
            continue

        if remaining <= 0:
            break
        stalls += 1
        if stalls > MAX_STALLS:
            log(f"{label}: нет прогресса {stalls} батчей подряд (осталось {remaining}) — выходим")
            break
        wait = max(STALL_WAIT, _llm_wait(settings))
        log(
            f"{label}: пустой батч (осталось {remaining}), ждём {wait:.0f} c "
            f"(LLM cooldown={breaker_remaining(settings.llm_provider):.0f} c)"
        )
        time.sleep(wait)
    return total


def coverage_report() -> str:
    """Текстовая сводка покрытия по институтам №1–12."""
    rows = repository.coverage_by_institute()
    lines = [
        "№ | институт                                | каф. | преп. | отз. | досье | отзывов | матер."
    ]
    for row in rows:
        lines.append(
            f"{row['number']:>2} | {str(row['name'])[:38]:<38} | "
            f"{row['departments']:>4} | {row['teachers']:>5} | {row['with_reviews']:>4} | "
            f"{row['with_profile']:>5} | {row['reviews']:>7} | {row['materials']:>5}"
        )
    return "\n".join(lines)


def run_overnight(
    settings: Settings,
    *,
    max_pages: int = 0,
    profile_batch: int = 25,
    min_reviews: int = 1,
    skip_crawl: bool = False,
    skip_profile: bool = False,
    deadline: float | None = None,
    use_pipeline_lock: bool = True,
) -> int:
    """Полный ночной прогон (под `pipeline.lock` при ручном запуске)."""
    if not use_pipeline_lock:
        return _run_overnight_locked(
            settings,
            max_pages=max_pages,
            profile_batch=profile_batch,
            min_reviews=min_reviews,
            skip_crawl=skip_crawl,
            skip_profile=skip_profile,
            deadline=deadline,
        )
    plock = locks.pipeline_lock(timeout=0.0)
    if not plock.acquire():
        log("Ночной прогон не запущен: pipeline lock занят другим процессом")
        return 1
    try:
        return _run_overnight_locked(
            settings,
            max_pages=max_pages,
            profile_batch=profile_batch,
            min_reviews=min_reviews,
            skip_crawl=skip_crawl,
            skip_profile=skip_profile,
            deadline=deadline,
        )
    finally:
        plock.release()


def _run_overnight_locked(
    settings: Settings,
    *,
    max_pages: int = 0,
    profile_batch: int = 25,
    min_reviews: int = 1,
    skip_crawl: bool = False,
    skip_profile: bool = False,
    deadline: float | None = None,
) -> int:
    """Полный ночной прогон. Возвращает код выхода (0 — дошёл до конца)."""
    started = time.monotonic()
    if not locks.acquire():
        log("Ночной прогон уже идёт (lock занят живым процессом) — выходим")
        return 1
    try:
        counters = repository.global_counters()
        rule = "=" * 78
        log(rule)
        log(
            f"НОЧНОЙ СБОР МАИ: старт. LLM={settings.llm_provider} "
            f"(резерв: {settings.llm_fallback_provider or 'нет'}), "
            f"max_ingest={settings.max_ingest_per_run}"
        )
        log(f"До старта: {counters}")
        log(rule)

        sources = repository.list_crawlable_sources()
        groups = _classify(sources)
        log(
            f"Активных источников: {len(sources)} (преподаватели="
            f"{len(groups['teachers'])}, отзывы={len(groups['reviews'])}, "
            f"материалы={len(groups['materials'])})"
        )

        if skip_crawl:
            log("Обход сайтов пропущен (--skip-crawl)")
        else:
            log("--- Фаза 1/4: преподаватели институтов №1–12 ---")
            yielded = _run_sources("институты", groups["teachers"], settings, max_pages, deadline=deadline)
            if not yielded:
                log("--- Фаза 2/4: отзывы (mai-sten, studzona) ---")
                yielded = _run_sources("отзывы", groups["reviews"], settings, max_pages, deadline=deadline)
            if not yielded:
                log("--- Фаза 3/4: учебные материалы и методички ---")
                # Ночью бюджет ингеста выше (15 файлов за прогон вместо 5): worker
                # индексирует PDF по одному, а источников материалов немного — темп вежливый.
                yielded = _run_sources(
                    "материалы",
                    groups["materials"],
                    replace(settings, max_ingest_per_run=max(settings.max_ingest_per_run, 15)),
                    max_pages,
                    deadline=deadline,
                )

        if skip_profile or (deadline is not None and time.monotonic() >= deadline):
            log("Профилирование пропущено (--skip-profile или бюджет времени)")
        else:
            log("--- Фаза 4/4: досье преподавателей на DeepSeek ---")
            _profile_pass(
                settings,
                label="предметы в готовых досье",
                force=True,
                only_missing_subjects=True,
                min_reviews=min_reviews,
                batch=profile_batch,
                deadline=deadline,
            )
            _profile_pass(
                settings,
                label="все досье с отзывами",
                force=False,
                only_missing_subjects=False,
                min_reviews=min_reviews,
                batch=profile_batch,
                deadline=deadline,
            )

        log(rule)
        log(f"ИТОГИ ночного сбора ({time.monotonic() - started:.0f} c): {repository.global_counters()}")
        log("Покрытие по институтам:")
        for line in coverage_report().splitlines():
            log(line)
        log(rule)
        return 0
    finally:
        locks.release()
        log("Ночной прогон завершён, блокировка снята")
