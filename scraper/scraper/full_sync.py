"""Единый полный цикл сбора и автохила под межпроцессным lock.

Последовательность (строго один поток, без параллелизма — LLM и Telethon
не любят конкуренцию):

1. `sync-tg-mai` — инкрементальный сбор Telegram (approved-каналы + `tg_chats.txt`);
2. `sync-github-mai` — студенческие архивы МАИ на GitHub (`--resume` по чекпоинту);
3. `harvest-materials` — сайты/кафедры МАИ (GitHub уже собран на шаге 2);
4. `overnight` — институты → отзывы → материалы → досье;
5. `autonomous_maintenance` — автохил: дерево, ПДн, досье, хранилище, жалобы.

CLI: `python -m scraper full-sync`. Планировщик вызывает `run_full_sync`
в ночном окне (`SCRAPER_FULL_SYNC_HOUR_FROM/TO`, раз в сутки).
Lock: `/app/.state/pipeline.lock` (`flock`, reentrant для вложенных вызовов).
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import locks
from .logging_setup import get_logger
from .maintenance import read_state, write_state
from .settings import Settings

logger = get_logger("full_sync")

STAGES: tuple[str, ...] = (
    "sync-tg-mai",
    "sync-github-mai",
    "harvest-materials",
    "overnight",
    "autonomous_maintenance",
)

#: Фаза 23 (P1-3): ключ прогресса этапов в `scheduler_state.json`.
PROGRESS_STATE_KEY = "full_sync_progress"
#: Сколько раз этап стартового сбора может быть прерван (рестарт контейнера),
#: прежде чем он будет отложен до следующего прогона — иначе бесконечный
#: `[1/5] sync-tg-mai` после каждого рестарта.
STAGE_MAX_INTERRUPTED_ATTEMPTS = 2
#: Через сколько часов незавершённый прогресс считается устаревшим.
PROGRESS_MAX_AGE_HOURS = 12


def _load_progress(
    settings: Settings, trigger: str, *, max_age_hours: float = PROGRESS_MAX_AGE_HOURS
) -> dict[str, Any]:
    """Незавершённый прогресс прошлого прогона того же триггера (или `{}`)."""
    try:
        state = read_state(settings.scheduler_state)
    except Exception:  # noqa: BLE001 — состояние не должно ронять цикл
        return {}
    progress = state.get(PROGRESS_STATE_KEY)
    if not isinstance(progress, dict) or str(progress.get("trigger") or "") != str(trigger):
        return {}
    try:
        moment = datetime.fromisoformat(str(progress.get("updated_at") or ""))
    except (TypeError, ValueError):
        return {}
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - moment
    if age > timedelta(hours=max(0.1, float(max_age_hours))):
        return {}
    return dict(progress)


def _save_progress(settings: Settings, progress: dict[str, Any]) -> None:
    """Пишет прогресс этапов в `scheduler_state.json` (атомарно)."""
    progress["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        state = read_state(settings.scheduler_state)
        state[PROGRESS_STATE_KEY] = dict(progress)
        write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось сохранить прогресс full-sync")


def _clear_progress(settings: Settings) -> None:
    try:
        state = read_state(settings.scheduler_state)
        if PROGRESS_STATE_KEY in state:
            state.pop(PROGRESS_STATE_KEY, None)
            write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось очистить прогресс full-sync")


#: Разумные дефолты автоматического ночного цикла (не «залп» на сотни файлов).
GH_MAX_REPOS = 120
GH_MAX_FILES = 200
GH_MAX_PER_REPO = 12
HARVEST_BUDGET = 80


def _log(settings: Settings, message: str, *, log_path: str | Path | None = None) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    target = Path(log_path) if log_path else Path(settings.full_sync_log)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except OSError as exc:  # noqa: BLE001 — лог не должен ронять цикл
        logger.warning("Не удалось записать %s: %s", target, exc)


def stage_sync_tg(settings: Settings) -> dict[str, Any]:
    """Этап 1: инкрементальный `sync-tg-mai` (approved + tg_chats.txt)."""
    from .tg.harvester import sync_tg_channels

    return asyncio.run(
        sync_tg_channels(
            settings,
            dry_run=False,
            max_messages=settings.tg_sync_max_messages,
            max_files=settings.tg_sync_max_files,
            max_per_channel=settings.tg_sync_max_per_channel,
            resume=True,
        )
    )


def github_sources() -> list[dict[str, Any]]:
    """Источники `github_mai` из `web_sources`."""
    from . import repository

    return [
        source
        for source in repository.list_sources()
        if str(source.get("adapter_name") or "").strip().lower() == "github_mai"
    ]


def github_repos_to_check(source: dict[str, Any], limit: int = 40) -> list[str]:
    """`seed_repos` из конфига GitHub-источника (без дублей, до `limit`)."""
    config = dict(source.get("config_json") or {})
    repos: list[str] = []
    seen: set[str] = set()
    for item in config.get("seed_repos") or []:
        repo = str(item or "").strip().strip("/")
        if repo and repo.lower() not in seen:
            seen.add(repo.lower())
            repos.append(repo)
        if len(repos) >= max(1, int(limit)):
            break
    return repos


def changed_repos(known: dict[str, str], current: dict[str, str]) -> list[str]:
    """Репозитории, у которых SHA последнего коммита изменился/появился впервые."""
    return [
        repo
        for repo, sha in (current or {}).items()
        if str((known or {}).get(repo) or "") != str(sha)
    ]


def fetch_repo_head_shas(
    settings: Settings, repos: list[str], *, timeout: float = 10.0
) -> dict[str, str]:
    """Последний SHA коммита (`/repos/{repo}/commits?per_page=1`) для каждого репозитория.

    Ошибка сети/лимита GitHub по конкретному репо пропускается: проверка SHA —
    оптимизация «не скачивать, если ничего не изменилось», а не блокер.
    """
    if not repos:
        return {}
    import httpx

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": settings.user_agent,
    }
    token = str(getattr(settings, "tg_github_token", "") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    result: dict[str, str] = {}
    try:
        with httpx.Client(timeout=timeout, headers=headers) as client:
            for repo in repos:
                try:
                    response = client.get(
                        f"https://api.github.com/repos/{repo}/commits",
                        params={"per_page": 1},
                    )
                except httpx.HTTPError:
                    continue
                if response.status_code != 200:
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    continue
                if isinstance(payload, list) and payload:
                    sha = str((payload[0] or {}).get("sha") or "").strip()
                    if sha:
                        result[repo] = sha
    except Exception:  # noqa: BLE001 — проверка SHA не должна ронять цикл
        logger.exception("Проверка SHA GitHub недоступна")
    return result


def _github_precheck(
    settings: Settings, source: dict[str, Any]
) -> tuple[bool, list[str], dict[str, str]]:
    """Стоит ли запускать GitHub-сбор: (changed, changed_repos, fresh_shas)."""
    repos = github_repos_to_check(source)
    fresh = fetch_repo_head_shas(settings, repos)
    if not repos or not fresh:
        return True, repos, fresh
    state = read_state(settings.scheduler_state)
    known = dict(state.get("github_repo_shas") or {})
    if not known:
        return True, repos, fresh
    diff = changed_repos(known, fresh)
    return bool(diff), diff, fresh


def _store_github_shas(settings: Settings, fresh: dict[str, str]) -> None:
    if not fresh:
        return
    try:
        state = read_state(settings.scheduler_state)
        state["github_repo_shas"] = dict(fresh)
        state["github_shas_checked_at"] = datetime.now(timezone.utc).isoformat()
        write_state(settings.scheduler_state, state)
    except Exception:  # noqa: BLE001 — состояние не должно ронять сбор
        logger.exception("Не удалось сохранить SHA GitHub")


def stage_sync_github(
    settings: Settings,
    *,
    repos_override: list[str] | None = None,
    skip_precheck: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Этап 2: `sync-github-mai --resume` с предварительной проверкой SHA коммитов."""
    from .adapters.github_mai import run_github_source

    sources = github_sources()
    if not sources:
        return {"skipped": "нет источника adapter_name=github_mai"}
    source = dict(sources[0])
    fresh_shas: dict[str, str] = {}
    if repos_override:
        config = dict(source.get("config_json") or {})
        config["seed_repos"] = list(repos_override)
        config["search_repositories"] = False
        source["config_json"] = config
    elif not skip_precheck:
        has_changes, diff, fresh_shas = _github_precheck(settings, source)
        if not has_changes:
            return {
                "skipped": "sha_unchanged",
                "checked_repos": len(fresh_shas),
                "message": "SHA последних коммитов не изменились — скачивание не требуется",
            }
        logger.info("GitHub SHA изменились: %s", ", ".join(diff[:10]) or "нет данных")
    checkpoint = Path(settings.scheduler_state).with_name("github_mai_sync_checkpoint.json")
    stats = run_github_source(
        settings,
        source,
        trigger="manual",
        max_repos=1 if repos_override else GH_MAX_REPOS,
        max_files=GH_MAX_FILES,
        max_per_repo=GH_MAX_PER_REPO,
        resume=not bool(repos_override),
        checkpoint=str(checkpoint),
        deadline=deadline,
    )
    report = stats.report()
    if getattr(stats, "budget_yield", False):
        report["budget_yield"] = True
    if not repos_override and not report.get("error"):
        _store_github_shas(settings, fresh_shas)
    return report


def sync_single_github(settings: Settings, repo: str) -> dict[str, Any]:
    """Точечный сбор одного репозитория (мгновенный триггер из `/add_github`)."""
    return stage_sync_github(settings, repos_override=[repo])


def stage_harvest(settings: Settings, *, deadline: float | None = None) -> dict[str, Any]:
    """Этап 3: `harvest-materials` по сайтам МАИ (GitHub пропускаем — шаг 2)."""
    from .harvest import run_harvest

    code = run_harvest(
        settings,
        max_pages=0,
        ingest_budget=HARVEST_BUDGET,
        skip_github=True,
        deadline=deadline,
    )
    return {"returncode": int(code or 0)}


def stage_overnight(settings: Settings, *, deadline: float | None = None) -> dict[str, Any]:
    """Этап 4: `overnight` (институты → отзывы → материалы → досье)."""
    from .overnight import run_overnight

    code = run_overnight(
        settings,
        max_pages=0,
        profile_batch=25,
        min_reviews=1,
        deadline=deadline,
    )
    return {"returncode": int(code or 0)}


def stage_maintenance(settings: Settings, *, deadline: float | None = None) -> dict[str, Any]:
    """Этап 5: `autonomous_maintenance` — переразметка дерева, ПДн, досье, хранилище."""
    from .maintenance import run_maintenance

    return run_maintenance(
        settings,
        limit=settings.maintenance_limit,
        dossier_limit=settings.maintenance_dossier_limit,
        deadline=deadline,
    )


def _evaluate(name: str, result: Any) -> tuple[str, str]:
    """Короткий вердикт этапа: ok | skipped | failed и строка-деталь."""
    if not isinstance(result, dict):
        return "ok", str(result)[:200]
    if result.get("skipped"):
        return "skipped", str(result.get("skipped"))
    if result.get("error"):
        return "failed", str(result.get("error"))[:300]
    if name == "sync-tg-mai":
        if not result.get("ready"):
            problems = "; ".join(str(item) for item in result.get("problems") or [])
            return "skipped", f"Telegram не настроен: {problems or 'нет сессии'}"
        stats = result.get("stats") or {}
        return "ok", (
            f"каналов={stats.get('channels_done', 0)}/{stats.get('channels_total', 0)}, "
            f"сообщений={stats.get('messages_scanned', 0)}, "
            f"фото-групп={stats.get('photo_groups', 0)}, "
            f"залито={stats.get('files_ingested', 0)}, "
            f"ошибок={stats.get('errors', 0)}, топиков={stats.get('topics_seen', 0)}"
        )
    if name == "sync-github-mai":
        failures = int(result.get("ingest_failures") or 0)
        detail = (
            f"файлов={result.get('files_ingested', 0)}, "
            f"пропущено={result.get('files_skipped', 0)}, ошибок={failures}"
        )
        return ("failed" if failures else "ok"), detail
    if name in ("harvest-materials", "overnight"):
        code = int(result.get("returncode") or 0)
        return ("ok" if code == 0 else "skipped"), f"returncode={code}"
    if name == "autonomous_maintenance":
        errors = sum(
            int(stats.get("errors") or 0)
            for stats in (result.get("modules") or {}).values()
            if isinstance(stats, dict)
        )
        modules = ",".join((result.get("modules") or {}).keys()) or "—"
        return ("failed" if errors else "ok"), f"модули={modules}, ошибок={errors}"
    return "ok", ""


def _stage_max_minutes(settings: Settings, trigger: str) -> int:
    """Watchdog-лимит длительности полного цикла (минуты; 0 — без лимита)."""
    if str(trigger or "") != "startup":
        return 0
    try:
        return max(0, int(getattr(settings, "startup_sync_max_minutes", 60) or 0))
    except (TypeError, ValueError):
        return 60


def run_full_sync(
    settings: Settings,
    *,
    trigger: str = "manual",
    stage_functions: dict[str, Callable[[Settings], Any]] | None = None,
) -> dict[str, Any]:
    """Полный цикл под `pipeline.lock`; возвращает сводку по этапам.

    Фаза 23 (P1-3): прогресс по этапам пишется в `scheduler_state.json`
    (`full_sync_progress`). После рестарта контейнера уже выполненные этапы не
    повторяются, а этап, дважды прерванный посередине (`[1/5] sync-tg-mai`),
    откладывается до следующего прогона — бесконечного цикла нет. Для
    `trigger="startup"` действует watchdog-лимит `STARTUP_SYNC_MAX_MINUTES`.
    """
    functions: dict[str, Callable[[Settings], Any]] = {
        "sync-tg-mai": stage_sync_tg,
        "sync-github-mai": stage_sync_github,
        "harvest-materials": stage_harvest,
        "overnight": stage_overnight,
        "autonomous_maintenance": stage_maintenance,
    }
    if stage_functions:
        functions.update(stage_functions)

    started = time.monotonic()
    state_path = settings.scheduler_state
    max_minutes = _stage_max_minutes(settings, trigger)
    deadline_seconds = max_minutes * 60
    with locks.pipeline_lock(timeout=0.0) as plock:
        if not plock.acquired:
            line = f"full-sync пропущен: pipeline lock занят ({plock.path})"
            _log(settings, line)
            return {"ok": False, "skipped": "pipeline_locked", "stages": {}, "message": line}
        other_pid = locks.overnight_pid()
        if other_pid is not None and other_pid != os.getpid():
            line = f"full-sync пропущен: активен overnight (pid={other_pid})"
            _log(settings, line)
            return {
                "ok": False,
                "skipped": f"overnight_active:{other_pid}",
                "stages": {},
                "message": line,
            }

        total = len(STAGES)
        progress = _load_progress(settings, trigger)
        progress_started_at = str(
            progress.get("started_at") or datetime.now(timezone.utc).isoformat()
        )
        completed: list[str] = [
            name for name in (progress.get("completed") or []) if name in STAGES
        ]
        attempts: dict[str, int] = {
            str(name): int(value or 0)
            for name, value in dict(progress.get("stage_attempts") or {}).items()
            if str(name) in STAGES
        }
        resumed = bool(completed or attempts)
        if resumed:
            _log(
                settings,
                "full-sync: продолжаю с прогресса прошлого прогона | готовы: "
                f"{','.join(completed) or '—'} | попытки: {attempts}",
            )
        _log(settings, f"=== FULL-SYNC START ({trigger}) | этапов={total} ===")
        results: dict[str, Any] = {}
        failed = 0
        yielded_count = 0
        deadline_hit = False
        remaining_stages = max(1, sum(1 for n in STAGES if n not in completed))
        overall_deadline = (started + deadline_seconds) if deadline_seconds else None
        for index, name in enumerate(STAGES, start=1):
            if name in completed:
                detail = "этап выполнен в прерванном прогоне (resume)"
                results[name] = {
                    "status": "skipped",
                    "elapsed_sec": 0.0,
                    "detail": detail,
                    "result": {},
                }
                _log(settings, f"[{index}/{total}] {name}: SKIPPED ({detail})")
                continue
            stage_attempts = int(attempts.get(name) or 0)
            if stage_attempts >= STAGE_MAX_INTERRUPTED_ATTEMPTS:
                detail = (
                    f"watchdog: этап прерывался {stage_attempts} раз — отложен "
                    "до следующего прогона"
                )
                results[name] = {
                    "status": "skipped",
                    "elapsed_sec": 0.0,
                    "detail": detail,
                    "result": {},
                }
                failed += 1
                _log(settings, f"[{index}/{total}] {name}: SKIPPED ({detail})")
                continue
            if overall_deadline is not None and time.monotonic() >= overall_deadline:
                detail = (
                    "watchdog (budget_yield): остаток стартового сбора отложен на инкрементальные тики "
                    f"({max_minutes} мин)"
                )
                if not deadline_hit:
                    deadline_hit = True
                    _log(settings, f"full-sync: {detail}")
                results[name] = {
                    "status": "budget_yield",
                    "elapsed_sec": 0.0,
                    "detail": detail,
                    "result": {},
                }
                yielded_count += 1
                continue

            stage_deadline: float | None = None
            if overall_deadline is not None:
                left = max(30.0, overall_deadline - time.monotonic())
                stages_left = max(1, remaining_stages)
                stage_deadline = min(overall_deadline, time.monotonic() + left / stages_left)

            attempts[name] = stage_attempts + 1
            _save_progress(
                settings,
                {
                    "trigger": trigger,
                    "started_at": progress_started_at,
                    "current_stage": name,
                    "completed": list(completed),
                    "stage_attempts": dict(attempts),
                    "elapsed_sec": round(time.monotonic() - started, 1),
                },
            )
            _log(settings, f"[{index}/{total}] {name}: START")
            stage_started = time.monotonic()
            try:
                fn = functions[name]
                if stage_deadline is not None and stage_functions is None:
                    result = fn(settings, deadline=stage_deadline)  # type: ignore[call-arg]
                else:
                    result = fn(settings)
            except TypeError:
                result = functions[name](settings)
            except Exception as exc:  # noqa: BLE001 — этап не должен ронять весь цикл
                logger.exception("Этап %s упал", name)
                result = {"error": f"{type(exc).__name__}: {exc}"}
            elapsed = round(time.monotonic() - stage_started, 1)
            remaining_stages = max(1, remaining_stages - 1)
            status, detail = _evaluate(name, result)
            if isinstance(result, dict) and result.get("budget_yield"):
                yielded_count += 1
                if status != "failed":
                    detail = f"{detail}; budget_yield=true"
            if status == "failed":
                failed += 1
            results[name] = {
                "status": status,
                "elapsed_sec": elapsed,
                "detail": detail,
                "result": result,
            }
            completed.append(name)
            _save_progress(
                settings,
                {
                    "trigger": trigger,
                    "started_at": progress_started_at,
                    "current_stage": None,
                    "completed": list(completed),
                    "stage_attempts": dict(attempts),
                    "elapsed_sec": round(time.monotonic() - started, 1),
                },
            )
            _log(
                settings,
                f"[{index}/{total}] {name}: {status.upper()} за {elapsed} c | {detail}",
            )

        elapsed_total = round(time.monotonic() - started, 1)
        ok = failed == 0
        executed_count = sum(1 for item in results.values() if item["status"] in ("ok", "failed"))
        if ok:
            final_status = "ok"
        elif executed_count > 0 and failed >= executed_count:
            final_status = "failed"
        else:
            final_status = "partial"
        summary = {
            "ok": ok,
            "status": final_status,
            "budget_yield": yielded_count > 0,
            "trigger": trigger,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_sec": elapsed_total,
            "failed_stages": failed,
            "resumed": resumed,
            "stages": results,
        }
        try:
            state = read_state(state_path)
            state.pop(PROGRESS_STATE_KEY, None)
            state["last_full_sync_at"] = datetime.now(timezone.utc).isoformat()
            state["last_full_sync_status"] = final_status
            state["last_full_sync_elapsed_sec"] = elapsed_total
            state["last_full_sync_stages"] = {
                name: {"status": item["status"], "detail": item["detail"]}
                for name, item in results.items()
            }
            write_state(state_path, state)
        except Exception:  # noqa: BLE001 — состояние не должно маскировать итог
            logger.exception("Не удалось записать состояние планировщика")
        _log(
            settings,
            f"=== FULL-SYNC DONE | status={final_status} | ok={ok} | ошибок этапов={failed} | {elapsed_total} c ===",
        )
        return summary


__all__ = [
    "GH_MAX_FILES",
    "GH_MAX_PER_REPO",
    "GH_MAX_REPOS",
    "HARVEST_BUDGET",
    "STAGES",
    "changed_repos",
    "fetch_repo_head_shas",
    "github_repos_to_check",
    "github_sources",
    "run_full_sync",
    "stage_harvest",
    "stage_maintenance",
    "stage_overnight",
    "stage_sync_github",
    "stage_sync_tg",
    "sync_single_github",
]

