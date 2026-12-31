"""GitHub-поиск и фильтрация кандидатов для автообнаружения источников (F.3)."""
from __future__ import annotations

import re
from typing import Any, Iterable

from .logging_setup import get_logger

logger = get_logger("discovery")

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_MAI_TOKEN_RE = re.compile(r"(?<![a-z])mai(?![a-z])", re.I)
_GROUP_CODE_RE = re.compile(
    r"(?<![a-zа-яё0-9])[мm](?:1[0-24]|[1-9])\s*[оозвo0]"
    r"(?:[-–—_]?\d{1,3}[а-яёa-z]{0,3}(?:[-–—_]?\d{2})?)?(?![a-zа-яё0-9])",
    re.I,
)
_MAI_WORD_RE = re.compile(
    r"(?<![a-zа-яё])маи(?![a-zа-яё])|(?<![a-zа-яё])май(?![a-zа-яё])|"
    r"московск\w*\s+авиационн|moscow\s*aviation\s*institute",
    re.I,
)
_STRICT_EDU_RE = re.compile(
    r"lab|labs|lectur|notes?|homework|coursework|course|semester|exam|study|"
    r"graduate|practice|practise|operating\s+systems|operation\s+systems|"
    r"colloquium|коллоквиум|kursov|lab\d+|sem\d+|hw\d+|kerbal|struct|graphics|112bv|123bv|"
    r"(?<![a-zа-яё])(?:oop|ооп|ads|аисд|varkt|варкт|pioa|пиоа|vkr|вкр|ksp|alg|os|db|bd)(?![a-zа-яё])|"
    r"лекц|конспект|лаба|лабы|лаборатор|курсов|курс|практик|билет|экзамен|семестр|"
    r"учебн|методичк|шпор|материал",
    re.I,
)
_FOREIGN_NOISE_RE = re.compile(
    r"modern\s+ai|\bai\s+pro\b|strategy\s+architect|solutions?\s+architect|\bfde\b|"
    r"chiang\s+mai|olympiad|olympic|computer\s+camp|bootcamp|hackathon|skeleton|"
    r"calder\s*&\s*rowe|\bmcp\b|\bmovies\b",
    re.I,
)
_FOREIGN_UNI_RE = re.compile(
    r"(?<![a-zа-яё])(?:itmo|итмо|bmstu|мгту|mirea|мирэа|hse|вшэ|mipt|мфти|spbu|спбгу|leti|лэти)(?![a-zа-яё])",
    re.I,
)
MAX_REPOS_PER_AUTHOR = 4


def _disc():
    from . import discovery as _mod

    return _mod


def strict_github_filter(repo: dict[str, Any]) -> tuple[bool, str]:
    """Строгий фильтр качества GitHub/GitLab-кандидата."""
    parts = [
        str(repo.get("full_name") or repo.get("name") or ""),
        str(repo.get("description") or ""),
        " ".join(str(item) for item in (repo.get("topics") or [])),
        " ".join(str(item) for item in (repo.get("sample_files") or [])),
    ]
    body = " ".join(part for part in parts if part)
    if not body.strip():
        return False, "empty"
    if _FOREIGN_NOISE_RE.search(body):
        return False, "foreign_false_positive"
    has_strong = bool(_GROUP_CODE_RE.search(body) or _MAI_WORD_RE.search(body))
    has_mai_token = bool(_MAI_TOKEN_RE.search(body))
    if _FOREIGN_UNI_RE.search(body) and not (has_strong or has_mai_token):
        return False, "foreign_false_positive"
    has_edu = bool(_STRICT_EDU_RE.search(body))
    has_cyr = bool(_CYRILLIC_RE.search(body))
    if has_strong or has_mai_token or (has_cyr and has_edu):
        return True, "mai_markers"
    return False, "no_mai_markers"


def _qualify_repo(row: dict[str, Any]) -> tuple[int, int]:
    """Приоритет репозитория: звёзды и размер."""
    try:
        stars = int(row.get("stargazers_count") or 0)
    except (TypeError, ValueError):
        stars = 0
    try:
        size = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return stars, size


def _repo_markers(repo: dict[str, Any]) -> list[str]:
    parts = [
        str(repo.get("full_name") or ""),
        str(repo.get("name") or ""),
        str(repo.get("description") or ""),
        " ".join(str(item) for item in (repo.get("topics") or [])),
    ]
    return _disc().marker_hits(" ".join(parts))


def _repo_is_educational(repo: dict[str, Any]) -> bool:
    from .adapters.github_mai import looks_like_mai

    if repo.get("fork") or bool(repo.get("private")):
        return False
    if looks_like_mai(repo):
        return True
    return bool(_repo_markers(repo))


def author_public_repos(api: Any, owner: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """Публичные репозитории автора (`/users/{owner}/repos`) без форков/приватных."""
    owner_value = str(owner or "").strip().strip("/")
    if not owner_value:
        return []
    data = api.get_json(
        f"https://api.github.com/users/{owner_value}/repos",
        params={"per_page": max(1, min(int(limit), 100)), "type": "owner", "sort": "updated"},
    )
    if not isinstance(data, list):
        return []
    return [
        dict(item)
        for item in data
        if isinstance(item, dict)
        and not item.get("fork")
        and not item.get("private")
        and item.get("full_name")
    ]


def _repo_files_preview(api: Any, repo: dict[str, Any], full_name: str) -> tuple[int, list[str]]:
    """Возвращает `(files_count, sample_files[:20])` из словаря репо или GitHub Tree API."""
    from .adapters.github_consts import SKIP_DIR_PARTS

    existing_samples = [str(p) for p in (repo.get("sample_files") or []) if str(p).strip()]
    if existing_samples or repo.get("files_count") is not None or repo.get("files") is not None:
        try:
            count = int(repo.get("files_count") if repo.get("files_count") is not None else (repo.get("files") or len(existing_samples)))
        except (TypeError, ValueError):
            count = len(existing_samples)
        return max(count, len(existing_samples)), existing_samples[:20]

    tree_items = list(repo.get("tree") or [])
    if not tree_items and api is not None and hasattr(api, "get_json") and getattr(api, "remaining", 1) > 0:
        branches = [str(repo.get("default_branch"))] if repo.get("default_branch") else ["main", "master"]
        for branch in branches:
            data = api.get_json(
                f"https://api.github.com/repos/{full_name}/git/trees/{branch}",
                params={"recursive": "1"},
            )
            if isinstance(data, dict) and isinstance(data.get("tree"), list):
                tree_items = list(data["tree"])
                break

    blob_paths: list[str] = []
    for item in tree_items:
        if not isinstance(item, dict) or item.get("type") != "blob":
            continue
        p = str(item.get("path") or "").strip("/")
        if not p:
            continue
        parts = [seg.lower() for seg in p.split("/") if seg]
        if any(seg in SKIP_DIR_PARTS or seg.startswith(".") for seg in parts[:-1]):
            continue
        blob_paths.append(p)
    return len(blob_paths), blob_paths[:20]


def propose_github_candidates(
    repos: Iterable[dict[str, Any]],
    *,
    discovered_from: str = "",
    dry_run: bool = False,
    max_candidates: int = 20,
    known: Iterable[str] | None = None,
    blacklisted: Iterable[str] | None = None,
    max_per_author: int | None = None,
    api: Any = None,
) -> list[dict[str, Any]]:
    """Репозитории GitHub -> `discovered_sources(github)` с дедупом и лимитом на автора."""
    from .adapters.github_mai import looks_like_mai

    disc = _disc()
    known_set = {str(item).strip().lower() for item in (known or ()) if str(item).strip()}
    blocked_set = {str(item).strip().lower() for item in (blacklisted or ()) if str(item).strip()}
    per_author_limit = max(
        1, int(max_per_author if max_per_author is not None else MAX_REPOS_PER_AUTHOR)
    )
    author_counts: dict[str, int] = {}
    results: list[dict[str, Any]] = []
    for repo in repos or []:
        if len(results) >= max(1, int(max_candidates)):
            break
        if not isinstance(repo, dict):
            continue
        full_name = str(repo.get("full_name") or repo.get("full") or "").strip().strip("/")
        if "/" not in full_name:
            continue
        identifier = full_name.lower()
        if identifier in known_set or identifier in blocked_set:
            continue
        if not (looks_like_mai(repo) or _repo_is_educational(repo)):
            continue
        allowed, _reason = disc.strict_github_filter(repo)
        if not allowed:
            continue
        owner = identifier.split("/", 1)[0]
        if author_counts.get(owner, 0) >= per_author_limit:
            continue
        markers = _repo_markers(repo)
        description = str(repo.get("description") or "")
        if disc.looks_like_spam(f"{full_name} {description}"):
            continue
        author_counts[owner] = author_counts.get(owner, 0) + 1
        files_count, sample_files = _repo_files_preview(api, repo, full_name)
        preview = disc.preview_payload(
            files=files_count,
            samples=sample_files,
            markers=markers,
            stars=int(repo.get("stargazers_count") or 0),
            size_kb=int(repo.get("size") or 0),
            description=description[:200],
            language=repo.get("language"),
        )
        results.append(
            disc.propose_candidate(
                "github",
                full_name,
                title=full_name[:200],
                url=str(repo.get("html_url") or f"https://github.com/{full_name}"),
                discovered_from=discovered_from or "github-search",
                preview_meta=preview,
                dry_run=dry_run,
            )
        )
    return results


def run_github_discovery(
    settings: Any,
    *,
    dry_run: bool = False,
    max_repos: int | None = None,
    queries: Iterable[str] | None = None,
    expand_authors: bool = True,
    client: Any = None,
    api: Any = None,
) -> dict[str, Any]:
    """GitHub Search API по МАИ/шифрам групп + обход всех репо найденного автора."""
    from .adapters.github_mai import DEFAULT_SEARCH_QUERIES, GithubApi, looks_like_mai
    from .fetching import make_client

    disc = _disc()
    repo_mod = disc.repository
    limit = int(max_repos or getattr(settings, "github_discovery_max_repos", 20) or 20)
    search_queries = [
        str(item)
        for item in (list(queries) if queries is not None else list(DEFAULT_SEARCH_QUERIES))
    ]
    report: dict[str, Any] = {
        "dry_run": bool(dry_run), "queries": 0, "found": 0, "proposed": [],
        "blacklisted": 0, "authors_expanded": 0, "paused": False, "error": "",
    }
    owned_client = False
    if api is None:
        if client is None:
            client = make_client(settings)
            owned_client = True
        api = GithubApi(client, str(getattr(settings, "tg_github_token", "") or ""))
    known = {str(item).strip().lower() for item in repo_mod.known_source_identifiers()}
    blacklisted = {
        str(item).strip().lower()
        for item in repo_mod.discovered_identifiers_by_status("rejected")
    }
    approved = {
        str(item).strip().lower()
        for item in repo_mod.discovered_identifiers_by_status("approved")
    }
    skip = known | blacklisted | approved
    seen_repos: set[str] = set()
    collected: list[dict[str, Any]] = []
    try:
        for query in search_queries:
            if len(collected) >= limit:
                break
            if getattr(api, "remaining", 1) <= 0:
                report["paused"] = True
                break
            items = api.search(query, per_page=20)
            report["queries"] += 1
            for row in items or []:
                if len(collected) >= limit:
                    break
                if not isinstance(row, dict) or row.get("fork"):
                    continue
                full_name = str(row.get("full_name") or "").strip().lower()
                if not full_name or full_name in seen_repos or full_name in skip:
                    continue
                if not looks_like_mai(row):
                    continue
                allowed, _reason = disc.strict_github_filter(row)
                if not allowed:
                    continue
                seen_repos.add(full_name)
                collected.append(row)
        report["found"] = len(collected)
        collected.sort(key=_qualify_repo, reverse=True)
        max_per_author = int(
            getattr(settings, "github_discovery_max_per_author", MAX_REPOS_PER_AUTHOR)
            or MAX_REPOS_PER_AUTHOR
        )
        proposals = disc.propose_github_candidates(
            collected,
            discovered_from="github-search",
            dry_run=dry_run,
            max_candidates=limit,
            known=known | approved,
            blacklisted=blacklisted,
            max_per_author=max_per_author,
            api=api,
        )
        report["proposed"] = proposals
        report["blacklisted"] = sum(1 for item in proposals if item.get("status") == "blacklisted")

        if expand_authors:
            owners: list[str] = []
            for row in collected[:10]:
                owner = str(row.get("full_name") or "").split("/", 1)[0]
                if owner and owner not in owners:
                    owners.append(owner)
            extra_repos: list[dict[str, Any]] = []
            for owner in owners:
                if getattr(api, "remaining", 1) <= 0:
                    report["paused"] = True
                    break
                report["authors_expanded"] += 1
                for repo in disc.author_public_repos(api, owner):
                    full_name = str(repo.get("full_name") or "").strip().lower()
                    if not full_name or full_name in seen_repos or full_name in skip:
                        continue
                    if not _repo_is_educational(repo):
                        continue
                    allowed, _reason = disc.strict_github_filter(repo)
                    if not allowed:
                        continue
                    seen_repos.add(full_name)
                    extra_repos.append(repo)
            if extra_repos:
                extra_repos.sort(key=_qualify_repo, reverse=True)
                report["proposed"].extend(
                    disc.propose_github_candidates(
                        extra_repos,
                        discovered_from="github-author",
                        dry_run=dry_run,
                        max_candidates=limit,
                        known=known | approved,
                        blacklisted=blacklisted,
                        max_per_author=max_per_author,
                        api=api,
                    )
                )
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.warning("GitHub discovery завершился ошибкой: %s", report["error"])
    finally:
        if owned_client and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    report["paused"] = bool(report.get("paused")) or getattr(api, "remaining", 1) <= 0
    report["proposed_count"] = sum(
        1 for p in (report.get("proposed") or []) if isinstance(p, dict) and p.get("status") == "created"
    )
    logger.info(
        "GitHub discovery: запросов=%s, найдено=%s, кандидатов=%s, авторов=%s, paused=%s",
        report["queries"], report["found"], report["proposed_count"],
        report["authors_expanded"], report["paused"],
    )
    return report


__all__ = [
    "MAX_REPOS_PER_AUTHOR",
    "_GROUP_CODE_RE",
    "_qualify_repo",
    "_repo_is_educational",
    "_repo_markers",
    "author_public_repos",
    "propose_github_candidates",
    "run_github_discovery",
    "strict_github_filter",
]
