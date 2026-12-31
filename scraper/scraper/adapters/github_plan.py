"""Планировщик прохода по GitHub-репозиториям, чекпоинты, tracked_repositories и run_github_source."""
from __future__ import annotations

import gc
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from .. import censorship, repository
from ..classify_index import detect_course, detect_institute_number, dominant_course, dominant_institute
from ..extract.image_dedup import PerceptualIndex
from ..extract.image_utils import IMAGE_EXT
from ..extract.page_grouping import group_images_by_dir
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..settings import Settings
from .github_api import (
    GithubApi,
    HarvestStats,
    has_pending_tracked_files,
    raw_url,
    rotated_search_queries,
    save_cache,
    save_search_cursor,
    sync_repo_progress,
)
from .github_cloud import process_readme_cloud_links
from .github_consts import (
    CHECKPOINT_PATH,
    DEFAULT_MAX_REPOS,
    DEFAULT_SEED_REPOS,
    FILES_PER_REPO_PER_RUN,
    GITHUB_API,
    MIN_REPO_SIZE_KB,
    RAW_FILE_FETCH_DELAY,
    SKIP_DIR_PARTS,
)
from .github_ingest import _RunContext, _process_file, _process_image_group
from .github_readme import build_readme_bundle, build_readme_context_map, context_for_file
from .github_scoring import (
    _is_readme_path,
    _parse_iso,
    decode_plain,
    looks_like_mai,
    mai_evidence,
    name_has_mai,
    repo_full_name,
    repo_score,
    select_files,
)

logger = get_logger("adapter.github_mai")


def _gm():
    from . import github_mai as _mod

    return _mod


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
    last_commit_sha: str = ""
    etag: str = ""
    readme_contexts: dict[str, str] = field(default_factory=dict)
    cloud_links: list[dict[str, str]] = field(default_factory=list)


def _should_skip_tree_dir(dir_name: str) -> bool:
    low = str(dir_name or "").strip().lower()
    return not low or low in SKIP_DIR_PARTS or low.startswith(".")


def fetch_full_repo_tree(
    api: GithubApi,
    full_name: str,
    branch: str,
    *,
    max_dirs: int = 120,
) -> tuple[list[dict[str, Any]], str]:
    """Читает дерево репо; при `tree.truncated=True` обходит поддеревья без `SKIP_DIR_PARTS`."""
    tree = api.get_json(f"{GITHUB_API}/repos/{full_name}/git/trees/{branch}", params={"recursive": "1"}) or {}
    root_sha = str(tree.get("sha") or "")
    raw_items = list(tree.get("tree") or [])
    if not bool(tree.get("truncated")):
        return raw_items, root_sha

    collected: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    # Сначала забираем уже полученные на верхних уровнях валидные элементы.
    stack: list[tuple[str, str]] = [("", root_sha or branch)]
    visited_shas: set[str] = set()
    dirs_fetched = 0

    for item in raw_items:
        p = str(item.get("path") or "")
        parts = [seg for seg in p.split("/") if seg]
        if any(_should_skip_tree_dir(seg) for seg in parts[:-1]):
            continue
        if item.get("type") == "blob" and p and p not in seen_paths:
            seen_paths.add(p)
            collected.append(item)

    while stack and dirs_fetched < max_dirs:
        prefix, tree_ref = stack.pop()
        if not tree_ref or tree_ref in visited_shas:
            continue
        visited_shas.add(tree_ref)
        dirs_fetched += 1
        sub = api.get_json(f"{GITHUB_API}/repos/{full_name}/git/trees/{tree_ref}") or {}
        for node in list(sub.get("tree") or []):
            name = str(node.get("path") or "").strip("/")
            if not name:
                continue
            rel_path = f"{prefix}/{name}" if prefix else name
            kind = str(node.get("type") or "")
            if kind == "tree":
                if _should_skip_tree_dir(name):
                    continue
                stack.append((rel_path, str(node.get("sha") or "")))
            elif kind == "blob":
                if rel_path not in seen_paths:
                    seen_paths.add(rel_path)
                    copied = dict(node)
                    copied["path"] = rel_path
                    collected.append(copied)
    return collected, root_sha


def _fetch_nested_readme(api: GithubApi, full_name: str, branch: str, path: str, *, limit: int = 16_000) -> str:
    """Читает вложенный README через raw.githubusercontent.com или GitHub API."""
    client = getattr(api, "_client", None)
    owner, _, name = full_name.partition("/")
    if client is not None and owner and name and hasattr(api, "_get_with_redirects"):
        try:
            resp = api._get_with_redirects(raw_url(owner, name, branch, path))
            if resp is not None and resp.status_code == 200:
                return decode_plain(resp.content)[:limit]
        except Exception:  # noqa: BLE001
            pass
    if hasattr(api, "get_json"):
        data = api.get_json(f"{GITHUB_API}/repos/{full_name}/contents/{path}", params={"ref": branch})
        if isinstance(data, dict) and data.get("content"):
            try:
                import base64

                return decode_plain(base64.b64decode(str(data["content"]), validate=False))[:limit]
            except Exception:  # noqa: BLE001
                return ""
    return ""


def _collect_repo_readmes(
    api: GithubApi,
    full_name: str,
    branch: str,
    paths: list[str],
    *,
    cached_root_readme: str = "",
    max_readmes: int = 8,
) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    readme_paths = [p for p in paths if _is_readme_path(p.lower())]
    root_path = next((p for p in readme_paths if "/" not in p.strip("/")), "")
    root_text = cached_root_readme
    if not root_text and root_path and hasattr(api, "readme_head"):
        root_text = api.readme_head(full_name, limit=16_000)
    entries: list[tuple[str, str]] = []
    if root_text:
        entries.append((root_path or "README.md", root_text))
    for rpath in readme_paths:
        if rpath == root_path:
            continue
        if len(entries) >= max_readmes:
            break
        nested_text = _fetch_nested_readme(api, full_name, branch, rpath)
        if nested_text:
            entries.append((rpath, nested_text))
    contexts, cloud_links = build_readme_bundle(entries)
    return root_text, contexts, cloud_links


def collect_repo_rows(
    api: GithubApi, config: dict[str, Any], settings: Any = None
) -> list[dict[str, Any]]:
    """Seed-репозитории + автопоиск с круговой ротацией DEFAULT_SEARCH_QUERIES."""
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
    max_found = int(config.get("max_search_repos", 50))
    queries, cursor, state_path = rotated_search_queries(config, settings)
    found, queries_used = 0, 0
    for query in queries:
        if found >= max_found:
            break
        queries_used += 1
        if hasattr(api, "search"):
            items = api.search(str(query), per_page=20)
        else:
            data = api.get_json(
                f"{GITHUB_API}/search/repositories",
                params={"q": str(query), "sort": "stars", "order": "desc", "per_page": 10},
            )
            items = list((data or {}).get("items") or [])
        for row in items:
            if found >= max_found:
                break
            if row.get("fork") or int(row.get("size") or 0) < min_size or not looks_like_mai(row):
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
    save_search_cursor(state_path, cursor, queries_used, len(queries))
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
    except OSError as exc:  # noqa: BLE001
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
    """Поиск -> скоринг -> двухуровневый антишум -> список репозиториев к обработке."""
    stats = stats or HarvestStats()
    rows = collect_repo_rows(api, config, getattr(ctx, "settings", None))
    stats.repos_found = len(rows)
    target = max_repos if max_repos and max_repos > 0 else DEFAULT_MAX_REPOS
    scan_budget = max(target, 1) * 2
    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    rare = getattr(ctx, "rare_surnames", set()) or set()
    institute_map = getattr(ctx, "institute_map", {}) or {}
    institute_counts = getattr(ctx, "institute_material_counts", {}) or {}
    group_index = getattr(ctx, "group_index", None)
    accepted: list[PlanEntry] = []
    scanned, cache_dirty = 0, False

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
        meta_etag = str(cached.get("meta_etag") or "")
        if meta is None:
            if meta_etag and hasattr(api, "get_json_conditional"):
                cond_status, cond_data, cond_etag = api.get_json_conditional(f"{GITHUB_API}/repos/{full}", meta_etag)
                if cond_status == 304:
                    if not has_pending_tracked_files("github", full):
                        stats.repos_resumed += 1
                        decide(full, "not_modified", etag=meta_etag)
                        continue
                    meta = {
                        "default_branch": cached.get("branch") or "master",
                        "size": min_size,
                        "description": row.get("description") or "",
                    }
                    decide(full, "resume_pending_on_304", etag=meta_etag)
                elif cond_status == 200 and isinstance(cond_data, dict):
                    meta, meta_etag = cond_data, cond_etag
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
            category, _ = censor_gate.verdict_detail(repo_verdict)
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
        last_commit_sha = str(cached.get("commit_sha") or "")
        if bool(config.get("images_only")) or (isinstance(files, list) and files and not all("sha" in item for item in files)):
            files = None
        readme = str(cached.get("readme") or "")
        readme_contexts = cached.get("readme_contexts") if isinstance(cached.get("readme_contexts"), dict) else {}
        cloud_links = list(cached.get("cloud_links") or [])

        if not isinstance(files, list):
            tree_items, sha_from_tree = fetch_full_repo_tree(api, full, branch)
            last_commit_sha = sha_from_tree or last_commit_sha
            paths = [str(item.get("path") or "") for item in tree_items if item.get("type") == "blob"]
            paths_hint = " ".join(paths[:300])[:6000]
            readme, readme_contexts, cloud_links = _collect_repo_readmes(
                api, full, branch, paths, cached_root_readme=readme
            )
            files = select_files(tree_items, config, repo_name=full, readme_contexts=readme_contexts)
            cache[full] = {
                **cached, "branch": branch, "commit_sha": last_commit_sha, "files": files,
                "paths": paths_hint, "readme": readme, "readme_contexts": readme_contexts,
                "cloud_links": cloud_links, "checked_at": time.time(),
            }
            cache_dirty = True

        if not files and not cloud_links:
            stats.repos_rejected += 1
            decide(full, "reject_no_educational_files")
            continue
        if not bool(row.get("seed")) and len(files) < 3 and _gm()._NON_EDU_REPO_RE.search(full.rsplit("/", 1)[-1]):
            stats.repos_rejected += 1
            decide(full, "reject_not_educational_repo")
            continue
        if not readme and mai_evidence(row, paths_hint, rare_surnames=rare) != "strong":
            readme = api.readme_head(full) if hasattr(api, "readme_head") else ""
            if readme:
                readme_contexts = build_readme_context_map(readme)
                cache[full] = {**cache.get(full, cached), "readme": readme, "readme_contexts": readme_contexts}
                cache_dirty = True
        evidence = mai_evidence(row, paths_hint, readme, rare_surnames=rare)
        if evidence == "none":
            stats.repos_rejected += 1
            decide(full, "reject_not_mai")
            continue
        if evidence == "weak" and not bool(row.get("seed")):
            if not (name_has_mai(row) and _gm().has_cyrillic(f"{row.get('description') or ''} {readme} {paths_hint}")):
                stats.repos_rejected += 1
                decide(full, "reject_weak_evidence")
                continue

        file_paths = [str(item.get("path") or "") for item in files]
        institute_number = dominant_institute(file_paths, group_index) or detect_institute_number(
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
            stars=stars, pushed_at=meta.get("pushed_at") or row.get("pushed_at"),
            file_count=len(files), seed=bool(row.get("seed")), institute_number=institute_number,
            institute_counts=institute_counts, institute_map=institute_map,
        )
        owner, _, name = full.partition("/")
        accepted.append(
            PlanEntry(
                full_name=full, owner=owner, name=name, branch=branch, files=list(files),
                institute_number=institute_number, course=course, score=score, stars=stars,
                seed=bool(row.get("seed")), description=repo_description,
                last_commit_sha=last_commit_sha, etag=meta_etag,
                readme_contexts=dict(readme_contexts or {}),
                cloud_links=list(cloud_links or []),
            )
        )
        decide(full, "accept", institute=institute_number, course=course, files=len(files), score=score)
    if cache_dirty:
        save_cache(cache)
    accepted.sort(key=lambda entry: (-entry.score, entry.full_name.lower()))
    stats.repos_accepted = len(accepted)
    stats.files_selected = sum(len(entry.files) for entry in accepted)
    logger.info("GitHub-план: найдено %s, принято %s, файлов %s", stats.repos_found, len(accepted), stats.files_selected)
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
    """Прогон GitHub-архива с инкрементальными чекпоинтами `FILES_PER_REPO_PER_RUN=20`."""
    source_id = int(source.get("id") or 0)
    config = dict(source.get("config_json") or {})
    config["max_file_mb"] = max(1, min(100, int(getattr(settings, "github_max_file_mb", 100) or 100)))
    if max_per_repo:
        config["max_files_per_repo"] = int(max_per_repo)
    if images_only:
        config["images_only"] = True
    stats = HarvestStats()
    run_id = _gm().repository.create_run(source_id, trigger) if not dry_run and source_id else None
    status, error_summary = "ok", None
    try:
        ctx = _RunContext(settings, config, source_id=source_id, run_id=run_id, deadline=deadline)
        budget = int(max_files) if max_files and max_files > 0 else max(1, int(settings.max_ingest_per_run))
        cache = _gm().load_cache()
        with make_client(settings, follow_redirects=False) as client:
            api = GithubApi(client, settings.tg_github_token)
            plan = _gm().build_plan(
                ctx, api, config, cache, max_repos=max_repos, institutes=institutes, stats=stats
            )
            if dry_run:
                return stats
            done: set[str] = set()
            if resume:
                done = {str(item) for item in (_gm().load_checkpoint(checkpoint).get("done_repos") or [])}
            checkpoint_path = checkpoint or CHECKPOINT_PATH
            checkpoint_state: dict[str, Any] = {
                "done_repos": sorted(done), "ingested": 0,
                "files_selected": stats.files_selected, "updated_at": time.time(),
            }
            per_run = max(1, int(config.get("max_files_per_repo") or FILES_PER_REPO_PER_RUN))
            try:
                phash: PerceptualIndex | None = PerceptualIndex(
                    settings.image_hash_path, max_distance=settings.image_phash_distance
                )
            except Exception:  # noqa: BLE001
                phash = None
            ingested = 0
            for index, entry in enumerate(plan, start=1):
                if deadline is not None and time.monotonic() >= deadline:
                    stats.budget_yield = True
                    break
                if ingested >= budget:
                    break
                if entry.full_name in done:
                    stats.repos_resumed += 1
                    continue
                all_docs = [
                    item for item in entry.files
                    if not (str(item.get("kind") or "") == "image" or str(item.get("path") or "").lower().endswith(IMAGE_EXT))
                ]
                find_blob = getattr(_gm().repository, "find_queue_by_blob_sha", None)
                uningested_docs = [
                    item for item in all_docs
                    if not (item.get("sha") and callable(find_blob) and find_blob(str(item["sha"])))
                ]
                todo_docs = uningested_docs[:per_run]
                images = [
                    item for item in entry.files
                    if str(item.get("kind") or "") == "image" or str(item.get("path") or "").lower().endswith(IMAGE_EXT)
                ]
                image_by_path = {str(item.get("path")): item for item in images}
                image_groups = group_images_by_dir(
                    [str(item.get("path")) for item in images], max_pages=settings.gh_max_images_per_group
                )[: max(1, settings.gh_max_image_groups_per_repo)]
                stats.pages_changed += 1
                processed_docs = 0
                for item in todo_docs:
                    if deadline is not None and time.monotonic() >= deadline or ingested >= budget:
                        if deadline is not None and time.monotonic() >= deadline:
                            stats.budget_yield = True
                        break
                    processed_docs += 1
                    outcome = _gm()._process_file(
                        ctx, client, item, entry.owner, entry.name, entry.branch, stats,
                        repo_description=entry.description,
                        readme_context=context_for_file(entry.readme_contexts, str(item.get("path") or "")),
                    )
                    if outcome == "ingested":
                        ingested += 1
                        checkpoint_state["ingested"] = ingested
                    elif outcome == "budget_yield":
                        stats.budget_yield = True
                        break
                    time.sleep(RAW_FILE_FETCH_DELAY)
                    gc.collect()
                if not stats.budget_yield and entry.cloud_links and ingested < budget:
                    cloud_ing = process_readme_cloud_links(
                        ctx,
                        client,
                        entry.cloud_links,
                        owner=entry.owner,
                        name=entry.name,
                        stats=stats,
                        repo_description=entry.description,
                        provider="github",
                    )
                    if cloud_ing:
                        ingested += cloud_ing
                        checkpoint_state["ingested"] = ingested
                if not stats.budget_yield:
                    for group in image_groups:
                        if deadline is not None and time.monotonic() >= deadline or ingested >= budget:
                            if deadline is not None and time.monotonic() >= deadline:
                                stats.budget_yield = True
                            break
                        group_entries = [image_by_path[p] for p in group.paths if p in image_by_path]
                        outcome = _gm()._process_image_group(
                            ctx, client, group_entries, owner=entry.owner, name=entry.name,
                            branch=entry.branch, folder=group.key, part=group.part, parts=group.parts,
                            stats=stats, phash=phash,
                        )
                        if outcome == "ingested":
                            ingested += 1
                            checkpoint_state["ingested"] = ingested
                        elif outcome == "budget_yield":
                            stats.budget_yield = True
                            break
                        time.sleep(0.5)
                        gc.collect()

                pending_count = max(0, len(uningested_docs) - processed_docs)
                sync_repo_progress(
                    provider="github", full_name=entry.full_name,
                    html_url=f"https://github.com/{entry.full_name}", branch=entry.branch,
                    last_commit_sha="" if stats.budget_yield else entry.last_commit_sha,
                    etag=entry.etag,
                    last_status="ok" if pending_count == 0 and not stats.budget_yield else "partial",
                    files_total=len(all_docs), files_ingested=len(all_docs) - pending_count,
                    pending_files_count=pending_count, institute_number=entry.institute_number,
                )
                if not stats.budget_yield and pending_count == 0:
                    done.add(entry.full_name)
                checkpoint_state["done_repos"] = sorted(done)
                checkpoint_state["updated_at"] = time.time()
                _gm().save_checkpoint(checkpoint_state, checkpoint_path)
                if stats.budget_yield:
                    break
            if phash is not None:
                phash.save()
    except Exception as exc:  # noqa: BLE001
        logger.exception("GitHub-сбор источника %s упал", source_id)
        status, error_summary = "failed", f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and stats.ingest_failures:
        status, error_summary = "partial", f"ingest failures: {stats.ingest_failures}"
    if run_id is not None:
        _gm().repository.finish_run(run_id, status=status, **stats.as_dict(), error_summary=error_summary)
        _gm().repository.update_source_state(
            source_id, status=status, error=error_summary,
            clear_request=(trigger == "manual"),
            new_items=int(stats.items_created or 0),
            budget_yield=bool(stats.budget_yield),
        )
    return stats
