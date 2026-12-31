"""Ежедневное автоструктурирование («самохил») базы знаний МАИ — фасад (Фаза 14, F.2)."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import locks, pii_sanitizer, privacy, repository, storage
from .logging_setup import get_logger
from .settings import Settings, get_settings

logger = get_logger("maintenance")

MODULES: tuple[str, ...] = ("tree", "pii", "dossiers", "storage", "reports")
DEFAULT_LOG = "/app/.state/maintenance.log"
DEFAULT_STATE = "/app/.state/maintenance_state.json"
#: Осиротевший объект моложе этого возраста не удаляем (защита от гонки с ingest).
ORPHAN_MIN_AGE_HOURS = 24
#: Зависший `processing` — материал без обновления дольше часа.
STALE_PROCESSING_HOURS = 1
#: Фаза 16: строгий лимит обрабатываемых жалоб за один прогон `--only reports`.
REPORTS_BATCH_LIMIT = 20


class ProgressReporter:
    """Пишет в лог строку на каждые `step_percent` процентов обработки."""

    def __init__(
        self,
        module: str,
        total: int,
        log_path: str | Path | None = None,
        *,
        step_percent: int = 10,
        echo: bool = False,
        prefix: str = "",
    ) -> None:
        self.module = module
        self.prefix = prefix
        self.total = max(0, int(total))
        self.done = 0
        self.step_percent = max(1, int(step_percent))
        self.log_path = Path(log_path) if log_path else None
        self.echo = echo
        self.lines: list[str] = []
        self._last_bucket = -1

    def percent(self) -> int:
        """Текущий процент (вниз до кратного `step_percent`); пустой объём = 0 %."""
        if self.total <= 0:
            return 100 if self.done else 0
        raw = min(100, int(self.done * 100 / self.total))
        return (raw // self.step_percent) * self.step_percent

    def line(self, extra: str = "", *, percent: int | None = None) -> str:
        value = self.percent() if percent is None else percent
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tag = f"[{self.module}{(':' + self.prefix) if self.prefix else ''}]"
        text = (
            f"[{stamp}] {tag} {value}% выполнено | осталось {100 - value}% "
            f"({self.done}/{self.total})"
        )
        return f"{text}, {extra}" if extra else text

    def advance(self, step: int = 1, extra: str = "") -> None:
        """Увеличивает счётчик и логирует строку при переходе границы 10 %."""
        self.done += max(0, int(step))
        bucket = self.percent()
        if bucket > self._last_bucket and (self.done > 0 or self.total == 0):
            self._last_bucket = bucket
            self.write(self.line(extra))

    def finish(self, extra: str = "") -> None:
        """Гарантирует финальную строку (100 %) даже при неполном шаге."""
        if self.total == 0 and self._last_bucket >= 100:
            return
        self._last_bucket = 100
        self.write(self.line(extra, percent=100))

    def write(self, line: str) -> None:
        self.lines.append(line)
        if self.echo:
            print(line, flush=True)
        if self.log_path is not None:
            append_log(self.log_path, line)


def append_log(log_path: str | Path | None, line: str) -> None:
    """Дописывает строку в лог (UTF-8, LF) — сбой лога не роняет прогон."""
    if not log_path:
        return
    path = Path(log_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line.rstrip("\n") + "\n")
    except OSError as exc:  # noqa: BLE001 — отчёт важнее, чем сам лог
        logger.warning("Не удалось записать %s: %s", path, exc)


# Импорт подмодулей строго ПОСЛЕ объявления repository/storage/locks/time/констант/ProgressReporter.
from .maintenance_pii import run_anonymous_pii, run_pii  # noqa: E402
from .maintenance_reports import (  # noqa: E402
    _REPORT_ALLOWED_TYPES,
    _REPORT_NOISE_MARKERS,
    _REPORT_NOISE_TITLE_RE,
    _REPORT_SYSTEM,
    _UNTRUSTED_REPORT_TAG_RE,
    _report_prompt,
    _strip_report_tags,
    classify_report_row,
    metadata_updates_from_report,
    report_looks_like_noise,
    run_reports,
)
from .maintenance_storage import (  # noqa: E402
    maintenance_due,
    needs_dossier,
    orphan_objects,
    run_dossiers,
    run_storage,
)
from .maintenance_tree import (  # noqa: E402
    GroupRef,
    TreeMatch,
    TreeResolver,
    _row_text,
    run_tree,
)


def read_state(path: str | Path | None) -> dict[str, Any]:
    """Читает JSON-состояние самохила (битый/отсутствующий файл → `{}`)."""
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state_unlocked(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
            newline="\n",
        )
        tmp.replace(target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def write_state(path: str | Path | None, payload: dict[str, Any]) -> None:
    """Атомарно пишет состояние под `FileLock` (`.tmp.<pid>.<tid>` + `replace`)."""
    if not path:
        return
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with locks.FileLock(f"{target}.lock", reentrant=True, timeout=5.0):
            _write_state_unlocked(target, payload)
    except OSError as exc:  # noqa: BLE001
        logger.warning("Не удалось записать состояние %s: %s", target, exc)


def update_state(
    path: str | Path | None,
    mutator_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> dict[str, Any]:
    """Читает-обновляет-пишет JSON-состояние атомарно под `FileLock(f'{path}.lock')`."""
    if not path:
        return {}
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with locks.FileLock(f"{target}.lock", reentrant=True, timeout=5.0):
            current = read_state(target)
            updated = mutator_fn(current)
            final = dict(updated) if isinstance(updated, dict) else current
            _write_state_unlocked(target, final)
            return final
    except OSError as exc:  # noqa: BLE001
        logger.warning("Не удалось обновить состояние %s: %s", target, exc)
        return {}


def last_run_at(path: str | Path | None) -> datetime | None:
    """Время последнего завершённого прогона (для интервала 24 ч)."""
    raw = read_state(path).get("finished_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def run_maintenance(
    settings: Settings | None = None,
    *,
    limit: int = 0,
    dossier_limit: int | None = None,
    only: str | None = None,
    dry_run: bool = False,
    log_path: str | Path | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Один прогон самохила: выбранные модули, прогресс в лог, состояние на диск."""
    settings = settings or get_settings()
    target_log = str(log_path or settings.maintenance_log)
    modules = [only] if only else list(MODULES)
    unknown = [module for module in modules if module not in MODULES]
    if unknown:
        raise ValueError(
            f"неизвестный модуль: {unknown[0]} (доступно: {', '.join(MODULES)})"
        )

    lock_file = str(Path(target_log).with_name("maintenance.lock"))
    with locks.maintenance_lock(lock_file, timeout=0.0) as mlock:
        if not mlock.acquired:
            append_log(target_log, "[skip] самохил уже выполняется другим процессом")
            return {"skipped": "locked", "log": target_log}

        started = datetime.now(timezone.utc)
        append_log(
            target_log,
            "=== autonomous_maintenance"
            f"{' (dry-run)' if dry_run else ''} | modules={','.join(modules)} "
            f"limit={limit or 'all'} "
            f"dossier_limit={dossier_limit or settings.maintenance_dossier_limit} ===",
        )
        summary: dict[str, Any] = {
            "started_at": started.isoformat(),
            "dry_run": dry_run,
            "modules": {},
            "log": target_log,
        }
        from .ai import budget as llm_budget

        budget_before = llm_budget.snapshot(settings)
        for module in modules:
            if deadline is not None and time.monotonic() >= deadline:
                summary["budget_yield"] = True
                append_log(target_log, f"[yield] бюджет времени исчерпан перед модулем {module}")
                break
            try:
                if module == "tree":
                    result = run_tree(limit=limit, dry_run=dry_run, log_path=target_log)
                elif module == "pii":
                    result = run_pii(limit=limit, dry_run=dry_run, log_path=target_log)
                elif module == "dossiers":
                    result = run_dossiers(
                        settings, limit=dossier_limit, dry_run=dry_run, log_path=target_log
                    )
                elif module == "reports":
                    result = run_reports(
                        settings, limit=limit or None, dry_run=dry_run, log_path=target_log
                    )
                else:
                    result = run_storage(limit=limit, dry_run=dry_run, log_path=target_log)
            except Exception as exc:  # noqa: BLE001 — модуль не должен ронять прогон
                logger.exception("Модуль %s упал", module)
                result = {"error": f"{type(exc).__name__}: {exc}"}
            summary["modules"][module] = result

    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        llm_budget.log_cycle_summary(
            settings, budget_before, llm_budget.snapshot(settings), label="maintenance"
        )
        write_state(
            settings.maintenance_state,
            {
                "finished_at": summary["finished_at"],
                "modules": summary["modules"],
                "log": target_log,
            },
        )
    append_log(
        target_log,
        "=== итоги: "
        + json.dumps(summary["modules"], ensure_ascii=False, default=str)
        + " ===",
    )
    return summary


def maybe_run_nightly(
    settings: Settings,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> dict[str, Any] | None:
    """Триггер из планировщика: раз в 24 ч в ночное окно."""
    if not settings.maintenance_enabled:
        return None
    moment = now or datetime.now().astimezone()
    if not maintenance_due(
        now=moment,
        hour_from=settings.maintenance_hour_from,
        hour_to=settings.maintenance_hour_to,
        interval_hours=settings.maintenance_interval_hours,
        last_run_at=last_run_at(settings.maintenance_state),
    ):
        return None
    logger.info("Самохил: ночное окно, запуск (%s)", moment.strftime("%Y-%m-%d %H:%M"))
    return run_maintenance(
        settings,
        limit=settings.maintenance_limit,
        dossier_limit=settings.maintenance_dossier_limit,
        deadline=deadline,
    )


__all__ = [
    "DEFAULT_LOG",
    "DEFAULT_STATE",
    "MODULES",
    "ORPHAN_MIN_AGE_HOURS",
    "REPORTS_BATCH_LIMIT",
    "STALE_PROCESSING_HOURS",
    "GroupRef",
    "ProgressReporter",
    "TreeMatch",
    "TreeResolver",
    "_REPORT_ALLOWED_TYPES",
    "_REPORT_NOISE_MARKERS",
    "_REPORT_NOISE_TITLE_RE",
    "_REPORT_SYSTEM",
    "_UNTRUSTED_REPORT_TAG_RE",
    "_report_prompt",
    "_row_text",
    "_strip_report_tags",
    "append_log",
    "classify_report_row",
    "last_run_at",
    "locks",
    "maintenance_due",
    "maybe_run_nightly",
    "metadata_updates_from_report",
    "needs_dossier",
    "orphan_objects",
    "pii_sanitizer",
    "privacy",
    "read_state",
    "report_looks_like_noise",
    "repository",
    "run_anonymous_pii",
    "run_dossiers",
    "run_maintenance",
    "run_pii",
    "run_reports",
    "run_storage",
    "run_tree",
    "storage",
    "time",
    "update_state",
    "write_state",
]
