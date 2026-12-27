"""GitHub/GitLab-этап полного цикла сбора и проверка HEAD SHA (сплит F.3, SCR-008)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from . import ssrf
from .logging_setup import get_logger
from .maintenance import read_state, update_state
from .settings import Settings

logger = get_logger("full_sync")

GH_MAX_REPOS = 120
GH_MAX_FILES = 200
GH_MAX_PER_REPO = 12
GITHUB_ALLOWED_HOSTS = frozenset({
    "api.github.com", "github.com", "raw.githubusercontent.com",
    "objects.githubusercontent.com", "codeload.github.com",
})
_REDIRECT_STATUSES = frozenset({301, 302, 307, 308})
_MAX_HEAD_REDIRECTS = 4


def github_sources() -> list[dict[str, Any]]:
    """Источники `github_mai` из `web_sources`."""
    from . import repository

    return [
        src for src in repository.list_sources()
        if str(src.get("adapter_name") or "").strip().lower() == "github_mai"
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
        repo for repo, sha in (current or {}).items()
        if str((known or {}).get(repo) or "") != str(sha)
    ]


def _get_github_commits_with_redirects(
    client: Any, url: str, headers: dict[str, str], *, allow_local: bool = False
) -> Any | None:
    """GET к GitHub API с ручным следованием 301/302/307/308 по allowlist + SSRF."""
    current = str(url)
    for hop in range(_MAX_HEAD_REDIRECTS + 1):
        try:
            ssrf.assert_public_url(current, allow_local=allow_local)
        except ssrf.SsrfError:
            return None
        host = (urlsplit(current).hostname or "").lower()
        if host not in GITHUB_ALLOWED_HOSTS:
            return None
        req_headers = dict(headers)
        if host != "api.github.com":
            req_headers.pop("Authorization", None)
        response = client.get(
            current,
            params={"per_page": 1} if hop == 0 else None,
            headers=req_headers,
            follow_redirects=False,
        )
        if response.status_code in _REDIRECT_STATUSES:
            location = response.headers.get("location")
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
            if not location:
                return None
            current = urljoin(current, location)
            continue
        return response
    return None


def fetch_repo_head_shas(
    settings: Settings, repos: list[str], *, timeout: float = 10.0
) -> dict[str, str]:
    """Последний SHA коммита (`/repos/{repo}/commits?per_page=1`) для каждого репозитория."""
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
    allow_local = bool(getattr(settings, "allow_local_domains", False))
    result: dict[str, str] = {}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            for repo in repos:
                try:
                    response = _get_github_commits_with_redirects(
                        client,
                        f"https://api.github.com/repos/{repo}/commits",
                        headers,
                        allow_local=allow_local,
                    )
                except httpx.HTTPError:
                    continue
                if response is None or response.status_code != 200:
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


def _github_precheck(settings: Settings, source: dict[str, Any]) -> tuple[bool, list[str], dict[str, str]]:
    """Стоит ли запускать GitHub-сбор: (changed, changed_repos, fresh_shas)."""
    repos = github_repos_to_check(source)
    fresh = fetch_repo_head_shas(settings, repos)
    if not repos or not fresh:
        return True, repos, fresh
    known = dict(read_state(settings.scheduler_state).get("github_repo_shas") or {})
    if not known:
        return True, repos, fresh
    diff = changed_repos(known, fresh)
    return bool(diff), diff, fresh


def _store_github_shas(settings: Settings, fresh: dict[str, str]) -> None:
    if not fresh:
        return
    try:
        stamp = datetime.now(timezone.utc).isoformat()
        update_state(
            settings.scheduler_state,
            lambda st: {**st, "github_repo_shas": dict(fresh), "github_shas_checked_at": stamp},
        )
    except Exception:  # noqa: BLE001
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
        settings, source, trigger="manual",
        max_repos=1 if repos_override else GH_MAX_REPOS,
        max_files=GH_MAX_FILES, max_per_repo=GH_MAX_PER_REPO,
        resume=not bool(repos_override), checkpoint=str(checkpoint), deadline=deadline,
    )
    report = stats.report()
    if getattr(stats, "budget_yield", False):
        report["budget_yield"] = True
    if not repos_override and not report.get("error"):
        _store_github_shas(settings, fresh_shas)
    return report


def sync_single_github(settings: Settings, repo: str) -> dict[str, Any]:
    """Точечный сбор одного GitHub-репозитория (мгновенный триггер)."""
    return stage_sync_github(settings, repos_override=[repo])


def sync_single_gitlab(
    settings: Settings, repo: str, *, deadline: float | None = None
) -> dict[str, Any]:
    """Точечный сбор одного GitLab-репозитория через `adapters.gitlab_mai` (SCR-008)."""
    from . import repository
    from .adapters import gitlab_mai

    sources = [
        src for src in repository.list_sources()
        if str(src.get("adapter_name") or "").strip().lower() in {"gitlab_mai", "gitlab"}
    ] or github_sources()
    base_source = dict(sources[0]) if sources else {"id": 0, "name": "gitlab_mai", "config_json": {}}
    config = dict(base_source.get("config_json") or {})
    config["seed_repos"] = [str(repo).strip().strip("/")]
    config["search_repositories"] = False
    base_source["adapter_name"] = "gitlab_mai"
    base_source["config_json"] = config
    stats = gitlab_mai.run_gitlab_source(
        settings, base_source, trigger="manual",
        max_repos=1, max_files=GH_MAX_FILES, max_per_repo=GH_MAX_PER_REPO, deadline=deadline,
    )
    report = stats.report() if hasattr(stats, "report") else dict(stats or {})
    if getattr(stats, "budget_yield", False):
        report["budget_yield"] = True
    return report


__all__ = [
    "GITHUB_ALLOWED_HOSTS", "GH_MAX_FILES", "GH_MAX_PER_REPO", "GH_MAX_REPOS",
    "_github_precheck", "_store_github_shas", "changed_repos", "fetch_repo_head_shas",
    "github_repos_to_check", "github_sources", "stage_sync_github",
    "sync_single_github", "sync_single_gitlab",
]
