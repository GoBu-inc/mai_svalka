"""Адаптер студенческих учебных архивов МАИ на GitLab (SCR-008 / ADP-002 / CAT-012)."""
from __future__ import annotations

import gc
import time
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .. import censorship, repository
from ..classify_index import detect_course, detect_institute_number, dominant_course, dominant_institute
from ..extract.image_utils import IMAGE_EXT
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url
from .base import BaseSiteAdapter
from .github_api import HarvestStats
from .github_cloud import process_readme_cloud_links
from .github_consts import (
    FILES_PER_REPO_PER_RUN,
    GITHUB_MAX_REDIRECTS,
    GITHUB_REDIRECT_STATUSES,
    MIN_FILE_BYTES,
    RAW_FILE_FETCH_DELAY,
)
from .github_ingest import _RunContext, _process_file
from .github_readme import build_readme_bundle, context_for_file
from .github_scoring import _is_readme_path, decode_plain, select_files

logger = get_logger("adapter.gitlab_mai")

GITLAB_API = "https://gitlab.com/api/v4"
GITLAB_ALLOWED_HOSTS = frozenset({"gitlab.com", "www.gitlab.com"})


def gitlab_repo_path(value: str) -> str:
    """`https://gitlab.com/owner/sub/repo/-/tree/main` -> `owner/sub/repo`."""
    cleaned = str(value or "").strip().strip("/")
    for prefix in ("https://gitlab.com/", "http://gitlab.com/", "https://www.gitlab.com/", "gitlab.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    if "/-/" in cleaned:
        cleaned = cleaned.split("/-/", 1)[0]
    cleaned = cleaned.removesuffix(".git").strip("/")
    parts = [p for p in cleaned.split("/") if p]
    return "/".join(parts) if len(parts) >= 2 else ""


class GitlabApi:
    """Клиент GitLab REST API v4 с SSRF-защитой и ретраями."""

    def __init__(self, client: httpx.Client, token: str = "") -> None:
        self._client = client
        self._token = (token or "").strip()

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["PRIVATE-TOKEN"] = self._token
        return headers

    def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response | None:
        current = str(url or "").strip()
        cur_params = params
        for hop in range(GITHUB_MAX_REDIRECTS + 1):
            assert_public_url(current)
            parts = urlsplit(current)
            host = (parts.hostname or "").lower()
            if (parts.scheme or "").lower() != "https" or host not in GITLAB_ALLOWED_HOSTS:
                raise SsrfError(f"gitlab host not allowed: {host or current[:120]}")
            resp = self._client.get(
                current, params=cur_params, headers=self._headers(), follow_redirects=False
            )
            cur_params = None
            if resp.status_code not in GITHUB_REDIRECT_STATUSES:
                return resp
            location = resp.headers.get("location")
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
            if not location or hop >= GITHUB_MAX_REDIRECTS:
                raise SsrfError(f"gitlab redirect limit: {url[:120]}")
            current = urljoin(current, str(location))
        return None

    def get_json_with_headers(
        self, url: str, params: dict[str, Any] | None = None
    ) -> tuple[Any, dict[str, str]]:
        for attempt in range(1, 4):
            try:
                resp = self._get(url, params=params)
            except SsrfError as exc:
                logger.warning("GitLab API SSRF (%s): %s", url, exc)
                return None, {}
            except httpx.HTTPError as exc:
                logger.warning("GitLab API ошибка (%s): %s", url, exc)
                if attempt < 3:
                    time.sleep(2**attempt)
                    continue
                return None, {}
            if resp is None:
                return None, {}
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                retry_after = resp.headers.get("retry-after")
                delay = 2**attempt
                if retry_after:
                    try:
                        delay = max(1.0, min(60.0, float(str(retry_after).strip())))
                    except ValueError:
                        pass
                time.sleep(delay)
                continue
            if resp.status_code >= 400:
                logger.info("GitLab API HTTP %s на %s", resp.status_code, url)
                return None, {}
            try:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.json(), headers
            except ValueError:
                return None, {}
        return None, {}

    def project_meta(self, project_path: str) -> dict[str, Any]:
        encoded = quote(project_path, safe="")
        data, _ = self.get_json_with_headers(f"{GITLAB_API}/projects/{encoded}")
        return dict(data) if isinstance(data, dict) else {}

    def repo_tree(
        self, project_path: str, ref: str = "main", *, max_pages: int = 10
    ) -> list[dict[str, Any]]:
        encoded = quote(project_path, safe="")
        url = f"{GITLAB_API}/projects/{encoded}/repository/tree"
        items: list[dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            data, headers = self.get_json_with_headers(
                url,
                params={"recursive": "true", "per_page": 100, "page": page, "ref": ref},
            )
            if not isinstance(data, list) or not data:
                break
            for row in data:
                if not isinstance(row, dict):
                    continue
                path = str(row.get("path") or "")
                kind = str(row.get("type") or "")
                size = row.get("size")
                if size is None and kind == "blob":
                    size = 12 * 1024 if path.lower().endswith(IMAGE_EXT) else max(MIN_FILE_BYTES, 2048)
                items.append(
                    {
                        "type": kind,
                        "path": path,
                        "sha": str(row.get("id") or ""),
                        "size": int(size or 0),
                    }
                )
            next_page = str(headers.get("x-next-page") or "").strip()
            if not next_page or not next_page.isdigit() or int(next_page) <= page:
                break
            page = int(next_page)
        return items

    @staticmethod
    def raw_file_url(project_path: str, branch: str, file_path: str) -> str:
        proj_enc = quote(project_path, safe="")
        file_enc = quote(file_path, safe="")
        return f"{GITLAB_API}/projects/{proj_enc}/repository/files/{file_enc}/raw?ref={quote(branch, safe='')}"

    @staticmethod
    def blob_html_url(project_path: str, branch: str, file_path: str) -> str:
        return f"https://gitlab.com/{project_path}/-/blob/{quote(branch)}/{quote(file_path)}"

    def fetch_readme(self, project_path: str, branch: str, readme_path: str) -> str:
        url = self.raw_file_url(project_path, branch, readme_path)
        try:
            resp = self._get(url)
        except Exception:  # noqa: BLE001
            return ""
        if resp is None or resp.status_code != 200:
            return ""
        return decode_plain(resp.content)[:16_000]


def _collect_gitlab_projects(source: dict[str, Any], repos: list[str] | None) -> list[str]:
    candidates: list[str] = []
    if repos:
        candidates.extend(repos)
    config = source.get("config_json") or {}
    for raw in config.get("repos") or config.get("seed_repos") or []:
        candidates.append(str(raw))
    list_tracked = getattr(repository, "list_tracked_repos", None)
    if callable(list_tracked) and not repos:
        try:
            for item in list_tracked(provider="gitlab", only_active=True) or []:
                if item.get("full_name"):
                    candidates.append(str(item["full_name"]))
        except Exception:  # noqa: BLE001
            pass
    base_url = str(source.get("base_url") or "")
    if "gitlab.com/" in base_url.lower():
        candidates.append(base_url)

    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        slug = gitlab_repo_path(raw)
        if slug and slug.lower() not in seen:
            seen.add(slug.lower())
            result.append(slug)
    return result


def run_gitlab_source(
    settings: Settings,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    repos: list[str] | None = None,
    max_repos: int = 0,
    max_files: int = 0,
    max_per_repo: int = 0,
    dry_run: bool = False,
    deadline: float | None = None,
) -> HarvestStats:
    """Прогон GitLab-проектов: API дерева -> README-связка -> анонимный ingest."""
    source_id = int(source.get("id") or 0)
    config = dict(source.get("config_json") or {})
    config["max_file_mb"] = max(1, min(100, int(getattr(settings, "github_max_file_mb", 100) or 100)))
    if max_per_repo:
        config["max_files_per_repo"] = int(max_per_repo)

    stats = HarvestStats()
    run_id = repository.create_run(source_id, trigger) if not dry_run and source_id else None
    status = "ok"
    error_summary: str | None = None
    project_paths = _collect_gitlab_projects(source, repos)
    if max_repos and max_repos > 0:
        project_paths = project_paths[:max_repos]
    stats.repos_found = len(project_paths)

    try:
        ctx = _RunContext(settings, config, source_id=source_id, run_id=run_id, deadline=deadline)
        budget = int(max_files) if max_files and max_files > 0 else max(1, int(settings.max_ingest_per_run))
        per_run = max(1, int(config.get("max_files_per_repo") or FILES_PER_REPO_PER_RUN))
        ingested = 0

        with make_client(settings, follow_redirects=False) as client:
            api = GitlabApi(client, str(getattr(settings, "tg_gitlab_token", "") or ""))
            for full_name in project_paths:
                if deadline is not None and time.monotonic() >= deadline:
                    stats.budget_yield = True
                    break
                if ingested >= budget:
                    break
                meta = api.project_meta(full_name)
                if not meta:
                    stats.repos_rejected += 1
                    stats.reject("gitlab_meta_unavailable")
                    continue
                if meta.get("forked_from_project"):
                    stats.repos_rejected += 1
                    stats.reject("reject_fork")
                    continue
                description = str(meta.get("description") or "")
                verdict = censorship.check_parts(description, full_name)
                if censor_gate.is_hard_or_profanity(verdict):
                    stats.repos_rejected += 1
                    stats.reject("reject_censored")
                    continue
                branch = str(meta.get("default_branch") or "main")
                tree_items = api.repo_tree(full_name, ref=branch)
                if not tree_items:
                    stats.repos_rejected += 1
                    stats.reject("reject_empty_tree")
                    continue

                paths = [str(i["path"]) for i in tree_items if i.get("type") == "blob"]
                readme_paths = [p for p in paths if _is_readme_path(p.lower())][:8]
                readme_entries: list[tuple[str, str]] = []
                for rpath in readme_paths:
                    rtext = api.fetch_readme(full_name, branch, rpath)
                    if rtext:
                        readme_entries.append((rpath, rtext))
                readme_text = readme_entries[0][1] if readme_entries else ""
                readme_contexts, cloud_links = build_readme_bundle(readme_entries)
                selected = select_files(
                    tree_items, config, repo_name=full_name, readme_contexts=readme_contexts
                )
                docs = [
                    i for i in selected
                    if str(i.get("kind") or "") != "image"
                    and not str(i.get("path") or "").lower().endswith(IMAGE_EXT)
                ]
                if not docs and not cloud_links:
                    stats.repos_rejected += 1
                    stats.reject("reject_no_educational_files")
                    continue

                stats.repos_accepted += 1
                stats.files_selected += len(docs)
                if dry_run:
                    continue

                find_blob = getattr(repository, "find_queue_by_blob_sha", None)
                uningested = [
                    item for item in docs
                    if not (item.get("sha") and callable(find_blob) and find_blob(str(item["sha"])))
                ]
                todo = uningested[:per_run]
                owner, _, repo_name = full_name.rpartition("/")
                if not owner:
                    owner, repo_name = full_name.split("/", 1)[0], full_name.split("/", 1)[-1]
                inst_num = dominant_institute(
                    [str(i["path"]) for i in docs], getattr(ctx, "group_index", None)
                ) or detect_institute_number(
                    full_name, readme_text[:2000], group_index=getattr(ctx, "group_index", None)
                )
                _ = dominant_course([str(i["path"]) for i in docs]) or detect_course(full_name)

                stats.pages_changed += 1
                processed_now = 0
                for item in todo:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats.budget_yield = True
                        break
                    if ingested >= budget:
                        break
                    processed_now += 1
                    file_path = str(item.get("path") or "")
                    if str(item.get("kind") or "") == "code_bundle":
                        for sub in item.get("files") or []:
                            sub["raw_url"] = api.raw_file_url(full_name, branch, str(sub.get("path") or ""))
                    outcome = _process_file(
                        ctx,
                        client,
                        item,
                        owner,
                        repo_name,
                        branch,
                        stats,
                        repo_description=description,
                        readme_context=context_for_file(readme_contexts, file_path),
                        provider="gitlab",
                        raw_url_override=api.raw_file_url(full_name, branch, file_path),
                        file_html_url=api.blob_html_url(full_name, branch, file_path),
                        allowed_hosts=GITLAB_ALLOWED_HOSTS,
                    )
                    if outcome == "ingested":
                        ingested += 1
                    elif outcome == "budget_yield":
                        stats.budget_yield = True
                        break
                    time.sleep(RAW_FILE_FETCH_DELAY)
                    gc.collect()
                if not stats.budget_yield and cloud_links and ingested < budget:
                    ingested += process_readme_cloud_links(
                        ctx,
                        client,
                        cloud_links,
                        owner=owner,
                        name=repo_name,
                        stats=stats,
                        repo_description=description,
                        provider="gitlab",
                    )

                pending_count = max(0, len(uningested) - processed_now)
                upsert = getattr(repository, "upsert_tracked_repo_state", None)
                if callable(upsert):
                    try:
                        upsert_kw: dict[str, Any] = {
                            "html_url": f"https://gitlab.com/{full_name}",
                            "default_branch": branch,
                            "last_status": "ok" if pending_count == 0 and not stats.budget_yield else "partial",
                            "files_total": len(docs),
                            "files_ingested": len(docs) - pending_count,
                            "pending_files_count": pending_count,
                            "institute_number": inst_num,
                        }
                        if stats.budget_yield:
                            upsert_kw["last_commit_sha"] = None
                        upsert("gitlab", full_name, **upsert_kw)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("upsert_tracked_repo_state недоступен: %s", exc)
                if stats.budget_yield:
                    break
    except Exception as exc:  # noqa: BLE001
        logger.exception("GitLab-сбор источника %s упал", source_id)
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {stats.ingest_failures}"
    if run_id is not None:
        repository.finish_run(run_id, status=status, **stats.as_dict(), error_summary=error_summary)
        repository.update_source_state(
            source_id,
            status=status,
            error=error_summary,
            clear_request=(trigger == "manual"),
            new_items=int(stats.items_created or 0),
            budget_yield=bool(stats.budget_yield),
        )
    return stats


class GitlabMaiAdapter(BaseSiteAdapter):
    """Адаптер GitLab-репозиториев (обход идёт через `run_gitlab_source`)."""

    name = "gitlab_mai"

    def seed_urls(self) -> list[str]:
        return []


__all__ = [
    "GITLAB_ALLOWED_HOSTS",
    "GITLAB_API",
    "GitlabApi",
    "GitlabMaiAdapter",
    "gitlab_repo_path",
    "run_gitlab_source",
]
