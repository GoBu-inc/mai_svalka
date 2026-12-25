"""Планировщик прохода по GitHub-репозиториям, чекпоинты и run_github_source (W5-02)."""


from __future__ import annotations

from dataclasses import dataclass, field
import gc
import io
import json
import os
import re
import time
from typing import Any


from .. import censorship, material_naming, photo_marking, privacy, repository
from ..classify_index import detect_course, detect_institute_number, dominant_course, dominant_institute
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_utils import IMAGE_EXT, image_problem, order_image_items
from ..extract.page_grouping import ImageGroup, group_images_by_dir
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url

logger = get_logger("adapter.github_mai")



def _gm():
    from . import github_mai as _mod

    return _mod



from .github_consts import *  # noqa: F403
from .github_consts import (
    _THEMATIC_QUERIES,
    _GROUP_CODE_QUERIES,
    _STRONG_MAI_RE,
    _GROUP_CODE_RE,
    _STRONG_SLUG_RE,
    _WEAK_MAI_RE,
    _EDU_MARKER_RE,
    _FALSE_POSITIVE_RE,
    _NON_EDU_REPO_RE,
    _CYRILLIC_RE,
    _TEACHER_LABEL_RE,
    _A_NS,
    _TECHNICAL_STEM_RE,
    _PLAIN_TEXT_EXTS,
)



from .github_api import GithubApi, HarvestStats, save_cache
from .github_ingest import _RunContext, _process_file, _process_image_group, _skip_files
from .github_scoring import (
    _parse_iso,
    _safe_call,
    _safe_index,
    looks_like_mai,
    mai_evidence,
    name_has_mai,
    repo_full_name,
    repo_score,
    select_files,
)



@dataclass
class PlanEntry:
    """Принятый к обработке репозиторий: файлы, привязка и скор полезности."""

    full_name: str
    owner: str
    name: str
    branch: str
    files: list[dict[str, Any]]
    institute_number: int | None
    course: int | None
    score: float
    stars: int = 0
    seed: bool = False
    description: str = ""


def collect_repo_rows(api: GithubApi, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Seed-репозитории + автопоиск: метаданные нужны для скоринга (Фаза 8)."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    for raw in config.get("seed_repos") or list(DEFAULT_SEED_REPOS):
        full = repo_full_name(str(raw))
        if full and full.lower() not in seen:
            seen.add(full.lower())
            rows.append({"full_name": full, "seed": True, "stars": 0, "size": 0})

    if not bool(config.get("search_repositories", True)):
        return rows

    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    max_found = int(config.get("max_search_repos", 15))
    queries = config.get("search_queries") or list(DEFAULT_SEARCH_QUERIES)
    found = 0
    for query in queries:
        if found >= max_found:
            break
        if hasattr(api, "search"):
            items = api.search(str(query), per_page=20)
        else:  # совместимость с тестовыми заглушками без `search()`
            data = api.get_json(
                f"{GITHUB_API}/search/repositories",
                params={"q": str(query), "sort": "stars", "order": "desc", "per_page": 10},
            )
            items = list((data or {}).get("items") or [])
        for row in items:
            if found >= max_found:
                break
            if row.get("fork"):
                continue
            if int(row.get("size") or 0) < min_size:
                continue
            # GitHub ищет по подстроке: «mai labs» приносит MainLoop.js и MailGen.ps1.
            if not looks_like_mai(row):
                continue
            full = repo_full_name(str(row.get("full_name") or ""))
            if not full or full.lower() in seen:
                continue
            seen.add(full.lower())
            enriched = dict(row)
            enriched["full_name"] = full
            enriched.setdefault("seed", False)
            rows.append(enriched)
            found += 1
    return rows


def collect_repos(api: GithubApi, config: dict[str, Any]) -> list[str]:
    """Seed-репозитории + автопоиск по `/search/repositories` без мусора."""
    return [str(row["full_name"]) for row in collect_repo_rows(api, config)]


def load_checkpoint(path: str | None = None) -> dict[str, Any]:
    target = path or CHECKPOINT_PATH
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_checkpoint(data: dict[str, Any], path: str | None = None) -> None:
    target = path or CHECKPOINT_PATH
    tmp = f"{target}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp, target)
    except OSError as exc:  # noqa: BLE001 — чекпоинт не должен ронять прогон
        logger.warning("Не удалось сохранить чекпоинт %s: %s", target, exc)


def build_plan(
    ctx: Any,
    api: GithubApi,
    config: dict[str, Any],
    cache: dict[str, dict[str, Any]],
    *,
    max_repos: int = 0,
    institutes: set[int] | None = None,
    stats: HarvestStats | None = None,
) -> list[PlanEntry]:
    """Поиск → скоринг → двухуровневый антишум → список репозиториев к обработке."""
    stats = stats or HarvestStats()
    rows = collect_repo_rows(api, config)
    stats.repos_found = len(rows)
    target = max_repos if max_repos and max_repos > 0 else DEFAULT_MAX_REPOS
    scan_budget = max(target, 1) * 2
    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    rare = getattr(ctx, "rare_surnames", set()) or set()
    institute_map = getattr(ctx, "institute_map", {}) or {}
    institute_counts = getattr(ctx, "institute_material_counts", {}) or {}
    group_index = getattr(ctx, "group_index", None)
    accepted: list[PlanEntry] = []
    scanned = 0
    cache_dirty = False

    def decide(full: str, decision: str, **extra: Any) -> None:
        stats.decisions.append({"repo": full, "decision": decision, **extra})
        if decision.startswith("reject_"):
            stats.reject(decision)
        logger.info("repo_plan %s: %s %s", full, decision, extra or "")

    for row in rows:
        if len(accepted) >= target or scanned >= scan_budget:
            break
        scanned += 1
        full = str(row["full_name"])
        cached = cache.get(full) or {}
        meta = cached.get("meta") if isinstance(cached.get("meta"), dict) else None
        if meta is None:
            # Пакет D: условный запрос метаданных (`If-None-Match`):
            # 304 Not Modified → репозиторий не изменился, пропускаем без
            # перекачивания и без расхода квоты.
            meta_etag = str(cached.get("meta_etag") or "")
            if meta_etag and hasattr(api, "get_json_conditional"):
                cond_status, cond_data, cond_etag = api.get_json_conditional(
                    f"{GITHUB_API}/repos/{full}", meta_etag
                )
                if cond_status == 304:
                    stats.repos_resumed += 1
                    decide(full, "not_modified", etag=meta_etag)
                    continue
                if cond_status == 200 and isinstance(cond_data, dict):
                    meta = cond_data
                    cache[full] = {**cached, "meta": meta, "meta_etag": cond_etag}
                    cache_dirty = True
                elif cond_status == 0:
                    decide(full, "paused_rate_limit")
                    continue
            if meta is None:
                meta = api.get_json(f"{GITHUB_API}/repos/{full}") or {}
                cache[full] = {**cached, "meta": meta}
                cache_dirty = True
        repo_description = str(meta.get("description") or row.get("description") or "")
        repo_verdict = censorship.check_parts(repo_description, full)
        if censor_gate.is_hard_or_profanity(repo_verdict):
            category, _fragment = censor_gate.verdict_detail(repo_verdict)
            stats.repos_rejected += 1
            decide(full, f"reject_censored:{category}")
            continue
        if meta.get("fork"):
            stats.repos_rejected += 1
            decide(full, "reject_fork")
            continue
        if int(meta.get("size") or row.get("size") or 0) < min_size:
            stats.repos_rejected += 1
            decide(full, "reject_small")
            continue
        branch = str(meta.get("default_branch") or cached.get("branch") or "master")
        files = cached.get("files")
        paths_hint = str(cached.get("paths") or "")
        # `--images-only` требует свежее дерево: старый кэш (Фаза 11) не содержал
        # изображений, иначе добор фото молча не увидел бы ни одной картинки.
        if bool(config.get("images_only")):
            files = None
        if isinstance(files, list) and files and not all("sha" in item for item in files):
            files = None  # старый кэш без blob SHA: перечитываем дерево
        if not isinstance(files, list):
            tree = api.get_json(
                f"{GITHUB_API}/repos/{full}/git/trees/{branch}", params={"recursive": "1"}
            ) or {}
            tree_items = list(tree.get("tree") or [])
            files = select_files(tree_items, config)
            paths = [
                str(item.get("path") or "")
                for item in tree_items
                if item.get("type") == "blob"
            ]
            paths_hint = " ".join(paths[:300])[:6000]
            cache[full] = {
                **cached,
                "branch": branch,
                "files": files,
                "paths": paths_hint,
                "checked_at": time.time(),
            }
            cache_dirty = True
        if not files:
            stats.repos_rejected += 1
            decide(full, "reject_no_educational_files")
            continue
        if (
            not bool(row.get("seed"))
            and len(files) < 3
            and _NON_EDU_REPO_RE.search(full.rsplit("/", 1)[-1])
        ):
            stats.repos_rejected += 1
            decide(full, "reject_not_educational_repo")
            continue
        readme = str(cached.get("readme") or "")
        if not readme and mai_evidence(row, paths_hint, rare_surnames=rare) != "strong":
            readme = api.readme_head(full) if hasattr(api, "readme_head") else ""
            if readme:
                cache[full] = {**cache.get(full, cached), "readme": readme}
                cache_dirty = True
        evidence = mai_evidence(row, paths_hint, readme, rare_surnames=rare)
        if evidence == "none":
            stats.repos_rejected += 1
            decide(full, "reject_not_mai")
            continue
        if evidence == "weak" and not bool(row.get("seed")):
            # Слабое совпадение принимаем только при «mai» в имени И русском контексте.
            russian_context = has_cyrillic(
                f"{row.get('description') or ''} {readme} {paths_hint}"
            )
            if not (name_has_mai(row) and russian_context):
                stats.repos_rejected += 1
                decide(full, "reject_weak_evidence")
                continue
        file_paths = [str(item.get("path") or "") for item in files]
        institute_number = dominant_institute(
            file_paths, group_index
        ) or detect_institute_number(
            full, paths_hint, readme[:2000], group_index=group_index
        )
        if institutes and (institute_number is None or institute_number not in institutes):
            stats.repos_rejected += 1
            decide(full, "reject_institute_filter", institute=institute_number)
            continue
        course = dominant_course(file_paths, group_index) or detect_course(
            full, paths_hint, readme[:2000], group_index=group_index
        )
        stars = int(row.get("stargazers_count") or meta.get("stargazers_count") or 0)
        score = repo_score(
            stars=stars,
            pushed_at=meta.get("pushed_at") or row.get("pushed_at"),
            file_count=len(files),
            seed=bool(row.get("seed")),
            institute_number=institute_number,
            institute_counts=institute_counts,
            institute_map=institute_map,
        )
        owner, _, name = full.partition("/")
        accepted.append(
            PlanEntry(
                full_name=full,
                owner=owner,
                name=name,
                branch=branch,
                files=list(files),
                institute_number=institute_number,
                course=course,
                score=score,
                stars=stars,
                seed=bool(row.get("seed")),
                description=repo_description,
            )
        )
        decide(
            full,
            "accept",
            institute=institute_number,
            course=course,
            files=len(files),
            score=score,
            evidence=evidence,
        )
    if cache_dirty:
        save_cache(cache)
    accepted.sort(key=lambda entry: (-entry.score, entry.full_name.lower()))
    stats.repos_accepted = len(accepted)
    stats.files_selected = sum(len(entry.files) for entry in accepted)
    logger.info(
        "GitHub-план: найдено %s, принято %s, файлов %s",
        stats.repos_found,
        len(accepted),
        stats.files_selected,
    )
    return accepted


def run_github_source(
    settings: Settings,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    max_repos: int = 0,
    max_files: int = 0,
    max_per_repo: int = 0,
    institutes: set[int] | None = None,
    dry_run: bool = False,
    checkpoint: str | None = None,
    resume: bool = False,
    images_only: bool = False,
    deadline: float | None = None,
) -> HarvestStats:
    """Прогон GitHub-архива: поиск → антишум → скоринг → анонимный ingest.

    `dry_run=True` — только план и отчёт, без записи в БД/MinIO (Шаг A).
    `resume=True` — продолжить по чекпоинту, обработанные репозитории не трогать.
    """
    source_id = int(source.get("id") or 0)
    config = dict(source.get("config_json") or {})
    # Фаза 18: единый лимит 100 МБ из GITHUB_MAX_FILE_MB (не из устаревшего конфига).
    config["max_file_mb"] = max(
        1, min(100, int(getattr(settings, "github_max_file_mb", 100) or 100))
    )
    if max_per_repo:
        config["max_files_per_repo"] = int(max_per_repo)
    if images_only:
        config["images_only"] = True
    stats = HarvestStats()
    run_id = None
    if not dry_run and source_id:
        run_id = _gm().repository.create_run(source_id, trigger)
    status = "ok"
    error_summary: str | None = None
    logger.info(
        "Старт GitHub-сбора #%s (dry_run=%s, max_repos=%s, max_files=%s)",
        run_id or "-",
        dry_run,
        max_repos,
        max_files,
    )
    try:
        ctx = _RunContext(settings, config, source_id=source_id, run_id=run_id, deadline=deadline)
        budget = (
            int(max_files)
            if max_files and max_files > 0
            else max(1, int(settings.max_ingest_per_run))
        )
        cache = _gm().load_cache()
        # W0-05 (P1-27): редиректы GitHub API обрабатываются вручную в GithubApi
        # (`GITHUB_ALLOWED_HOSTS`, `assert_public_url`, снятие `Authorization` на CDN).
        with make_client(settings, follow_redirects=False) as client:
            api = GithubApi(client, settings.tg_github_token)
            if not api.has_token:
                logger.warning(
                    "GITHUB_TOKEN не задан: лимит 60 запросов/час — сбор может не дойти до файлов"
                )
            plan = _gm().build_plan(
                ctx,
                api,
                config,
                cache,
                max_repos=max_repos,
                institutes=institutes,
                stats=stats,
            )
            if dry_run:
                logger.info(
                    "DRY-RUN: запись в БД/MinIO не выполняется (репозиториев %s, файлов %s)",
                    len(plan),
                    stats.files_selected,
                )
                return stats
            logger.info(
                "GitHub-сбор: принято репозиториев %s, файлов к обработке %s, бюджет %s",
                len(plan),
                stats.files_selected,
                budget,
            )
            done: set[str] = set()
            if resume:
                state = _gm().load_checkpoint(checkpoint)
                done = {str(item) for item in state.get("done_repos") or []}
                logger.info("Resume: уже обработано репозиториев %s", len(done))
            checkpoint_path = checkpoint or CHECKPOINT_PATH
            checkpoint_state: dict[str, Any] = {
                "done_repos": sorted(done),
                "ingested": 0,
                "files_selected": stats.files_selected,
                "updated_at": time.time(),
            }
            per_repo = int(config.get("max_files_per_repo", MAX_FILES_PER_REPO))
            try:
                phash: PerceptualIndex | None = PerceptualIndex(
                    settings.image_hash_path,
                    max_distance=settings.image_phash_distance,
                )
            except Exception as exc:  # noqa: BLE001 — дедуп по sha256 продолжит работать
                logger.warning("dHash-индекс недоступен: %s", exc)
                phash = None
            ingested = 0
            for index, entry in enumerate(plan, start=1):
                if deadline is not None and time.monotonic() >= deadline:
                    stats.budget_yield = True
                    logger.info("Бюджет тика исчерпан — сохраняю чекпоинт GitHub и уступаю")
                    break
                if ingested >= budget:
                    logger.info("Бюджет ингеста исчерпан (%s) — прогон завершён досрочно", budget)
                    break
                if entry.full_name in done:
                    stats.repos_resumed += 1
                    continue
                all_files = list(entry.files)
                documents = [
                    item
                    for item in all_files
                    if not (
                        str(item.get("kind") or "") == "image"
                        or str(item.get("path") or "").lower().endswith(IMAGE_EXT)
                    )
                ][: max(1, per_repo)]
                images = [
                    item
                    for item in all_files
                    if str(item.get("kind") or "") == "image"
                    or str(item.get("path") or "").lower().endswith(IMAGE_EXT)
                ]
                image_by_path = {str(item.get("path")): item for item in images}
                image_groups = group_images_by_dir(
                    [str(item.get("path")) for item in images],
                    max_pages=settings.gh_max_images_per_group,
                )[: max(1, settings.gh_max_image_groups_per_repo)]
                logger.info(
                    "[%s/%s] %s: институт %s, курс %s, документов %s, фото-групп %s, score %.1f",
                    index,
                    len(plan),
                    entry.full_name,
                    entry.institute_number,
                    entry.course,
                    len(documents),
                    len(image_groups),
                    entry.score,
                )
                stats.pages_changed += 1
                for item in documents:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats.budget_yield = True
                        break
                    if ingested >= budget:
                        break
                    outcome = _gm()._process_file(
                        ctx,
                        client,
                        item,
                        entry.owner,
                        entry.name,
                        entry.branch,
                        stats,
                        repo_description=entry.description,
                    )
                    if outcome == "ingested":
                        ingested += 1
                        checkpoint_state["ingested"] = ingested
                    elif outcome == "budget_yield":
                        stats.budget_yield = True
                        break
                    # Вежливая пауза к raw.githubusercontent.com + освобождение памяти
                    # после больших PDF (цель Фазы 8: scraper < 200 МБ).
                    time.sleep(1.0)
                    gc.collect()
                if not stats.budget_yield:
                    for group in image_groups:
                        if deadline is not None and time.monotonic() >= deadline:
                            stats.budget_yield = True
                            break
                        if ingested >= budget:
                            break
                        group_entries = [
                            image_by_path[path]
                            for path in group.paths
                            if path in image_by_path
                        ]
                        outcome = _gm()._process_image_group(
                            ctx,
                            client,
                            group_entries,
                            owner=entry.owner,
                            name=entry.name,
                            branch=entry.branch,
                            folder=group.key,
                            part=group.part,
                            parts=group.parts,
                            stats=stats,
                            phash=phash,
                        )
                        if outcome == "ingested":
                            ingested += 1
                            checkpoint_state["ingested"] = ingested
                        elif outcome == "budget_yield":
                            stats.budget_yield = True
                            break
                        time.sleep(0.5)
                        gc.collect()
                logger.info(
                    "[%s/%s] %s: залито всего %s", index, len(plan), entry.full_name, ingested
                )
                if not stats.budget_yield:
                    done.add(entry.full_name)
                checkpoint_state["done_repos"] = sorted(done)
                checkpoint_state["updated_at"] = time.time()
                _gm().save_checkpoint(checkpoint_state, checkpoint_path)
                if stats.budget_yield:
                    break
            if phash is not None:
                phash.save()

    except Exception as exc:  # noqa: BLE001 — источник не должен ронять ночь/сбор
        logger.exception("GitHub-сбор источника %s упал", source_id)
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {stats.ingest_failures}"

    if run_id is not None:
        _gm().repository.finish_run(
            run_id, status=status, **stats.as_dict(), error_summary=error_summary
        )
        _gm().repository.update_source_state(
            source_id,
            status=status,
            error=error_summary,
            clear_request=(trigger == "manual"),
            new_items=int(stats.items_created or 0),
            budget_yield=bool(stats.budget_yield),
        )
    logger.info(
        "GitHub-сбор #%s завершён: status=%s, репо принято %s из %s, файлов отобрано %s, "
        "залито %s, дублей %s, отказов %s",
        run_id or "-",
        status,
        stats.repos_accepted,
        stats.repos_found,
        stats.files_selected,
        stats.files_ingested,
        stats.files_deduped,
        stats.files_rejected,
    )
    return stats
