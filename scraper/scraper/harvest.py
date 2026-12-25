"""Массовый сбор учебных материалов МАИ — CLI `python -m scraper harvest-materials`.

Порядок: кафедры МАИ (`files.mai.ru` + `institutes.mai.ru`) → `mai904.ru` / `strela.mai.ru`
→ студенческие GitHub-архивы (`github_mai`, строгая анонимизация).

Правила:
* блокировка `/tmp/overnight.lock` общая с ночным прогоном: планировщик в это время
  тики пропускает, LLM получает строго один поток;
* ошибка отдельного источника логируется и НЕ останавливает сбор;
* между источниками и файлами держим очередь индексации короткой
  (`wait_for_worker_slot`) — `worker` не падает по OOM на PDF-пособиях;
* бюджет ингеста на источник — 25 файлов (ночью было 15, на тике 5).
"""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime
from typing import Any

from . import locks, repository
from .crawler import run_source
from .logging_setup import get_logger, setup_logging
from .pipeline.materials import wait_for_worker_slot
from .settings import Settings, get_settings

logger = get_logger("harvest")

#: Вежливая пауза между источниками (сек).
SOURCE_PAUSE = 5.0
#: Сколько файлов заливать за прогон одного источника.
#: Фаза 6.1: 25 → 80. Очередь индексации держится ≤ 3 файлов (`wait_for_worker_slot`),
#: поэтому `worker` не падает по OOM даже на больших PDF-пособиях.
DEFAULT_INGEST_BUDGET = 80
#: Сколько файлов `worker` может держать в работе одновременно.
MAX_PROCESSING = 3
#: Типы источников, из которых берутся именно учебные файлы.
MATERIAL_SOURCE_TYPES = ("edu_archive", "department", "wiki_guide", "official_mai")
GITHUB_ADAPTER = "github_mai"
OFFICIAL_DOMAINS = ("institutes.mai.ru", "files.mai.ru", "mai.ru", "mai904.ru", "strela.mai.ru")


def log(message: str) -> None:
    """Единый формат прогресса (в файл перенаправляет вызывающий)."""
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def material_sources(skip_github: bool = False) -> list[dict[str, Any]]:
    """Активные источники учебных материалов в приоритетном порядке."""
    picked: list[dict[str, Any]] = []
    for source in repository.list_crawlable_sources():
        adapter = str(source.get("adapter_name") or "").strip().lower()
        source_type = str(source.get("source_type") or "").strip().lower()
        if adapter == GITHUB_ADAPTER:
            if not skip_github:
                picked.append(source)
            continue
        if adapter == "universal" and source_type in MATERIAL_SOURCE_TYPES:
            picked.append(source)
    return sorted(picked, key=_order_key)


def _order_key(source: dict[str, Any]) -> tuple[int, str]:
    """Кафедры МАИ → прочие открытые порталы → GitHub."""
    adapter = str(source.get("adapter_name") or "").strip().lower()
    if adapter == GITHUB_ADAPTER:
        return (3, str(source.get("name") or ""))
    domains = " ".join(str(d) for d in source.get("allowed_domains") or [])
    if any(domain in domains for domain in OFFICIAL_DOMAINS[:3]):
        return (1, str(source.get("name") or ""))
    return (2, str(source.get("name") or ""))


def _coverage_lines() -> list[str]:
    """Компактная сводка «институт → сколько материалов в библиотеке»."""
    try:
        rows = repository.coverage_by_institute()
    except Exception as exc:  # noqa: BLE001 — сводка не должна ломать отчёт
        logger.warning("Не удалось посчитать покрытие: %s", exc)
        return []
    return [
        f"{row['number']:>2} | {str(row['name'])[:38]:<38} | материалов: {row['materials']}"
        for row in rows
    ]


def run_harvest(
    settings: Settings,
    *,
    max_pages: int = 0,
    ingest_budget: int = DEFAULT_INGEST_BUDGET,
    skip_github: bool = False,
    deadline: float | None = None,
) -> int:
    """Последовательный сбор материалов под `pipeline.lock` (общий с full-sync)."""
    plock = locks.pipeline_lock(timeout=0.0)
    if not plock.acquire():
        log("Сбор материалов не запущен: pipeline lock занят другим процессом")
        return 1
    try:
        return _run_harvest_locked(
            settings,
            max_pages=max_pages,
            ingest_budget=ingest_budget,
            skip_github=skip_github,
            deadline=deadline,
        )
    finally:
        plock.release()


def _run_harvest_locked(
    settings: Settings,
    *,
    max_pages: int = 0,
    ingest_budget: int = DEFAULT_INGEST_BUDGET,
    skip_github: bool = False,
    deadline: float | None = None,
) -> int:
    """Последовательный сбор материалов по всем подключённым источникам."""
    started = time.monotonic()
    if not locks.acquire():
        log("Сбор материалов не запущен: активен другой прогон (/tmp/overnight.lock)")
        return 1

    scoped = replace(
        settings,
        max_ingest_per_run=max(1, int(ingest_budget)),
        max_processing_materials=max(1, int(settings.max_processing_materials)),
    )
    try:
        rule = "=" * 78
        log(rule)
        log(
            f"СБОР МАТЕРИАЛОВ МАИ: старт. LLM={scoped.llm_provider} "
            f"(резерв: {scoped.llm_fallback_provider or 'нет'}), "
            f"бюджет ингеста на источник={scoped.max_ingest_per_run}, "
            f"очередь worker ≤ {MAX_PROCESSING}"
        )
        log(f"До старта: {repository.global_counters()}")

        sources = material_sources(skip_github=skip_github)
        if not sources:
            log("Нет активных источников материалов — нечего собирать")
            return 0
        log(f"Источников материалов: {len(sources)}")
        log(rule)

        for index, source in enumerate(sources, start=1):
            if deadline is not None and time.monotonic() >= deadline:
                log(f"Бюджет времени исчерпан перед [{index}/{len(sources)}] — уступаю тик")
                break
            item = dict(source)
            if max_pages:
                item["max_pages"] = int(max_pages)
            before = repository.global_counters()
            log(
                f"[{index}/{len(sources)}] старт: {item.get('name')} "
                f"(id={item.get('id')}, adapter={item.get('adapter_name')}, "
                f"max_pages={item.get('max_pages')})"
            )
            source_started = time.monotonic()
            try:
                stats = run_source(scoped, item, trigger="manual", deadline=deadline)
                after = repository.global_counters()
                log(
                    f"[{index}/{len(sources)}] готово за {time.monotonic() - source_started:.0f} c: "
                    f"страниц={stats.pages_scanned}, файлов-в-очереди={stats.items_created}, "
                    f"пропущено={stats.items_skipped} | "
                    f"материалов {before['materials']}→{after['materials']} "
                    f"(готовых {before['materials_ready']}→{after['materials_ready']})"
                )
                if getattr(stats, "budget_yield", False):
                    log("Бюджет времени исчерпан внутри источника — уступаю тик")
                    break
            except Exception as exc:  # noqa: BLE001 — один источник не рвёт сбор
                logger.exception("Источник материалов %s упал", item.get("id"))
                log(f"[{index}/{len(sources)}] ОШИБКА {type(exc).__name__}: {exc}")

            # Держим очередь индексации короткой: следующий источник стартует только
            # когда worker разгрёб предыдущие файлы (защита RAM).
            if deadline is not None and time.monotonic() >= deadline:
                break
            wait_for_worker_slot(scoped, max_processing=MAX_PROCESSING, deadline=deadline)
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(SOURCE_PAUSE)

        log(rule)
        log(f"ИТОГИ сбора ({time.monotonic() - started:.0f} c): {repository.global_counters()}")
        log("Покрытие по институтам:")
        for line in _coverage_lines():
            log(line)
        log(rule)
        return 0
    finally:
        locks.release()
        log("Сбор материалов завершён, блокировка снята")


def main() -> int:
    """Точка входа для `python -m scraper.harvest` (дублирует CLI-команду)."""
    setup_logging()
    return run_harvest(get_settings(), ingest_budget=DEFAULT_INGEST_BUDGET)
