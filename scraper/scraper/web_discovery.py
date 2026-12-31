"""Пакет H: активный веб-поиск учебных сайтов, папок Я.Диска, GitLab и `t.me`-каналов."""
from __future__ import annotations

import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from .logging_setup import get_logger
from .web_discovery_parsers import (
    BLOCKED_WEB_DOMAINS, BLOCKED_WEB_PREFIXES, DDG_HTML_ENDPOINT, DDG_LITE_ENDPOINT,
    GITLAB_PROJECTS_API, WEB_HTTP_TIMEOUT, _LOGIN_PATH_MARKERS, _host_of, _meta_content,
    _save_cursor, _state_cursor, _state_path, extract_github_repo, extract_gitlab_repo,
    is_blocked_web_domain, is_known_source_host, known_repo_identifiers, known_source_hosts,
    looks_rate_limited, parse_ddg_html, search_duckduckgo, search_gitlab_projects, strict_web_filter,
)

logger = get_logger("web_discovery")

PAUSE_RANGE = (2.0, 4.0)
DEFAULT_MAX_VERIFY = 10
DEFAULT_MAX_CANDIDATES = 20
CURSOR_KEY = "web_discovery_cursor"
GITLAB_CURSOR_KEY = "web_discovery_gitlab_cursor"

WEB_DISCOVERY_QUERIES: tuple[str, ...] = (
    "конспекты МАИ",
    "лабораторные работы МАИ",
    "методички МАИ",
    "билеты экзамен МАИ",
    "site:mai.ru методические указания OR лабораторные",
    "site:mai.ru конспект лекций",
    'site:disk.yandex.ru "МАИ" конспекты OR лабы OR билеты OR методички',
    'site:yadi.sk "МАИ"',
    'site:t.me "МАИ" конспекты OR лабы OR экзамены OR лекции',
)
GITLAB_QUERIES: tuple[str, ...] = ("МАИ", "mai labs", "МАИ конспекты")

_MAI_MARKER_LABELS = frozenset(
    {"маи", "mai", "м8о", "м3о", "м4о", "м6о", "московский авиационный"}
)
_WEB_EDU_RE = re.compile(
    r"конспект|лекц|лаборатор|методичк|билет|экзамен|семинар|учебн|курсов|"
    r"пособ|шпаргал|задани|практик|контрольн|решебник|учебник",
    re.IGNORECASE,
)


def verify_website(client: Any, settings: Any, url: str) -> tuple[bool, str, dict[str, Any]]:
    """Живая проверка сайта: SSRF + `GET` (TLS Минцифры) + маркеры МАИ/учёбы."""
    from . import discovery
    from .fetching import fetch_page

    ok, reason = strict_web_filter(url)
    if not ok:
        return False, reason, {}
    try:
        page = fetch_page(client, url, settings, retries=1)
    except Exception as exc:  # noqa: BLE001
        return False, f"fetch_error:{type(exc).__name__}", {}
    if page is None:
        return False, "fetch_failed", {}
    if int(page.status or 0) != 200:
        return False, f"http_{page.status}", {}
    final_url = str(page.final_url or url)
    final_ok, final_reason = strict_web_filter(final_url)
    if not final_ok:
        return False, f"redirect_{final_reason}", {}
    final_path = (urlsplit(final_url).path or "").lower()
    title = str(page.title or "")
    if any(marker in final_path for marker in _LOGIN_PATH_MARKERS) or title.strip().lower() in {
        "вход", "вход в систему", "login", "sign in", "404", "страница не найдена",
    }:
        return False, "login_or_404", {}
    body = f"{title} {(page.html or '')[:30000]}"
    markers = discovery.marker_hits(body)
    if not any(item in _MAI_MARKER_LABELS for item in markers):
        return False, "no_mai_markers", {"markers": markers}
    if not _WEB_EDU_RE.search(body):
        return False, "no_edu_markers", {"markers": markers}
    description = _meta_content(page.soup, "og:description") if page.soup is not None else ""
    preview = discovery.preview_payload(
        files=0,
        markers=markers,
        description=(description or title)[:300],
        title=title[:200],
        final_url=final_url[:300],
    )
    return True, "ok", preview


def verify_telegram_web(
    client: Any, settings: Any, handle: str, *, timeout: float = WEB_HTTP_TIMEOUT
) -> tuple[bool, str, dict[str, Any]]:
    """Превью публичного канала через `https://t.me/s/<handle>` (без Telethon)."""
    from bs4 import BeautifulSoup

    from . import discovery
    from .tg.discover import channel_evidence
    from .tg_discovery import blacklist_hit, strict_tg_channel_filter

    clean = str(handle or "").strip().lstrip("@").lower()
    if not clean:
        return False, "no_handle", {}
    ok, reason = strict_web_filter(f"https://t.me/{clean}")
    if not ok:
        return False, reason, {}
    try:
        response = client.get(f"https://t.me/s/{clean}", timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return False, f"fetch_error:{type(exc).__name__}", {}
    if int(getattr(response, "status_code", 0) or 0) != 200:
        return False, f"http_{getattr(response, 'status_code', 0)}", {}
    html = str(getattr(response, "text", "") or "")
    if "tgme_widget_message" not in html and "tgme_channel_info" not in html:
        return False, "not_a_channel", {}
    soup = BeautifulSoup(html, "html.parser")
    title = _meta_content(soup, "og:title") or ""
    if not title:
        node = soup.select_one(".tgme_channel_info_header_title, .tgme_page_title")
        title = node.get_text(" ", strip=True) if node is not None else clean
    description = _meta_content(soup, "og:description") or ""
    if not description:
        node = soup.select_one(".tgme_channel_info_description, .tgme_page_description")
        description = node.get_text(" ", strip=True) if node is not None else ""
    docs = [
        node.get_text(" ", strip=True)[:200]
        for node in soup.select(".tgme_widget_message_document_title")
        if node.get_text(strip=True)
    ]
    page_text = " ".join(soup.get_text(" ", strip=True).split())[:8000]
    noise = blacklist_hit(f"{title} {description} {page_text[:1500]}")
    if noise:
        return False, f"blacklist:{noise}", {}
    allowed, filter_reason = strict_tg_channel_filter(
        title=title,
        username=clean,
        about=description,
        post_texts=[page_text[:1500]],
        document_names=docs,
    )
    if not allowed:
        return False, filter_reason, {}
    evidence = channel_evidence(title, clean, description, page_text[:500])
    haystack = " ".join([title, description, page_text[:4000], *docs])
    markers = discovery.marker_hits(haystack)
    preview = discovery.preview_payload(
        files=len(docs),
        samples=docs,
        markers=markers,
        description=description[:300],
        evidence=evidence,
        sample_has_files=bool(docs),
        title=title[:200],
        handle=f"@{clean}",
    )
    return True, "ok", preview


def verify_yandex_folder(
    client: Any, settings: Any, url: str
) -> tuple[bool, str, dict[str, Any]]:
    """Живая проверка публичной папки Я.Диска: SSRF + GET + листинг cloud-api."""
    from . import discovery
    from .fetching import fetch_page
    from .tg.cloud.yandex import resolve_folder

    ok, reason = strict_web_filter(url)
    if not ok:
        return False, reason, {}
    try:
        page = fetch_page(client, url, settings, retries=1)
    except Exception as exc:  # noqa: BLE001
        return False, f"fetch_error:{type(exc).__name__}", {}
    if page is None:
        return False, "fetch_failed", {}
    if int(page.status or 0) != 200:
        return False, f"http_{page.status}", {}
    if any(marker in str(page.final_url or url).lower() for marker in _LOGIN_PATH_MARKERS):
        return False, "login_redirect", {}
    try:
        _files, meta = resolve_folder(
            client, public_key=url, limit=12, max_depth=3, max_files=40
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"yandex_api_error:{type(exc).__name__}", {}
    total = int((meta or {}).get("total_files") or 0)
    if total <= 0:
        return False, "empty_folder", {}
    title = str(page.title or "").strip() or "Публичная папка Яндекс.Диска"
    haystack = " ".join(
        [
            title,
            str(url),
            *[str(item) for item in (meta.get("sample_names") or [])],
            *[str(item) for item in (meta.get("folder_paths") or [])],
        ]
    )
    markers = discovery.marker_hits(haystack)
    if not any(item in _MAI_MARKER_LABELS for item in markers):
        return False, "no_mai_markers", {"markers": markers}
    preview = discovery.preview_payload(
        files=total,
        samples=meta.get("sample_names"),
        markers=markers,
        description=f"Публичная папка Я.Диска: {title}"[:300],
        folder_paths=meta.get("folder_paths"),
        folders=int(meta.get("folders") or 0),
        title=title[:200],
    )
    return True, "ok", preview


def _classify_web_result(url: str, discovery: Any) -> tuple[str, str]:
    gitlab_slug = extract_gitlab_repo(url)
    if gitlab_slug:
        return "gitlab", gitlab_slug
    return discovery.classify_discovery_url(url)


def _verify_and_propose(
    client: Any,
    settings: Any,
    url: str,
    title: str,
    *,
    query: str,
    dry_run: bool,
    verify: bool,
    discovery: Any,
) -> tuple[str, dict[str, Any] | None]:
    """Проверка ссылки по типу и регистрация кандидата (`propose_candidate`)."""
    ok, reason = strict_web_filter(url)
    if not ok:
        return f"skipped:{reason.split(':', 1)[0]}", None
    kind, identifier = _classify_web_result(url, discovery)
    if kind not in {"telegram", "github", "gitlab", "website", "cloud_folder"} or not identifier:
        return "skipped:unclassified", None
    source = f"web-search:{query}"
    if kind == "telegram":
        handle = identifier.lstrip("@")
        good, reason, preview = (
            verify_telegram_web(client, settings, handle)
            if verify
            else (True, "ok", discovery.preview_payload(
                files=0, markers=discovery.marker_hits(f"@{handle} {title}"), description=title[:200]
            ))
        )
        if not good:
            return f"skipped:telegram:{reason.split(':', 1)[0]}", None
        return "proposed", discovery.propose_candidate(
            "telegram", identifier,
            title=str(preview.get("title") or title or f"@{handle}")[:200],
            url=f"https://t.me/{handle}", discovered_from=source,
            preview_meta=preview, dry_run=dry_run,
        )
    if kind == "cloud_folder":
        good, reason, preview = (
            verify_yandex_folder(client, settings, url)
            if verify
            else (True, "ok", discovery.preview_payload(
                files=0, markers=discovery.marker_hits(f"{url} {title}"), description=title[:200]
            ))
        )
        if not good:
            return f"skipped:cloud_folder:{reason.split(':', 1)[0]}", None
        return "proposed", discovery.propose_candidate(
            "cloud_folder", url,
            title=str(preview.get("title") or title or "Публичная папка Яндекс.Диска")[:200],
            url=url, discovered_from=source, preview_meta=preview, dry_run=dry_run,
        )
    if kind in {"github", "gitlab"}:
        allowed, deny = discovery.strict_github_filter(
            {"full_name": identifier, "description": title or ""}
        )
        if not allowed:
            return f"skipped:{kind}:{deny}", None
        preview = discovery.preview_payload(
            files=0,
            markers=discovery.marker_hits(f"{identifier} {title}"),
            description=(title or "")[:200],
            title=(title or identifier)[:200],
            **({"source": "gitlab"} if kind == "gitlab" else {}),
        )
        host = "gitlab.com" if kind == "gitlab" else "github.com"
        return "proposed", discovery.propose_candidate(
            kind, identifier,
            title=(title or identifier)[:200],
            url=f"https://{host}/{identifier}",
            discovered_from=source, preview_meta=preview, dry_run=dry_run,
        )
    good, reason, preview = (
        verify_website(client, settings, url)
        if verify
        else (True, "ok", discovery.preview_payload(
            files=0, markers=discovery.marker_hits(f"{url} {title}"),
            description=title[:200], title=title[:200],
        ))
    )
    if not good:
        return f"skipped:website:{reason.split(':', 1)[0]}", None
    return "proposed", discovery.propose_candidate(
        "website", url,
        title=str(preview.get("title") or title or url)[:200],
        url=url, discovered_from=source, preview_meta=preview, dry_run=dry_run,
    )


def run_web_discovery(
    settings: Any,
    *,
    dry_run: bool = False,
    max_queries: int | None = None,
    queries: Iterable[str] | None = None,
    gitlab_queries: Iterable[str] | None = None,
    client: Any = None,
    sleep: Callable[[float], None] | None = None,
    pause_range: tuple[float, float] = PAUSE_RANGE,
    state_path: str | Path | None = None,
    max_verify: int = DEFAULT_MAX_VERIFY,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    verify: bool = True,
    gitlab: bool | None = None,
    run_ddg: bool = True,
) -> dict[str, Any]:
    """Активный веб-поиск: DuckDuckGo + GitLab + Я.Диск + `t.me` -> `discovered_sources`."""
    from . import discovery

    report: dict[str, Any] = {
        "status": "ok", "dry_run": bool(dry_run), "queries": 0, "results": 0,
        "verified": 0, "gitlab_projects": 0, "proposed": [], "proposed_count": 0,
        "skipped": {}, "errors": 0, "reason": "", "error": "", "chosen_queries": [],
    }
    pool = [
        str(item).strip()
        for item in (list(queries) if queries is not None else list(WEB_DISCOVERY_QUERIES))
        if str(item).strip()
    ]
    if not pool:
        report["status"] = "skipped"
        report["reason"] = "no_queries"
        return report
    _state, cursor = _state_cursor(settings, state_path, CURSOR_KEY)
    limit = max(1, min(8, int(max_queries or getattr(settings, "web_discovery_max_queries", 5) or 5), len(pool)))
    start = cursor % len(pool)
    chosen = [pool[(start + index) % len(pool)] for index in range(limit)]
    report["chosen_queries"] = chosen
    sleep_fn = sleep or time.sleep

    def pause() -> None:
        if float(pause_range[1]) > 0:
            sleep_fn(random.uniform(float(pause_range[0]), float(pause_range[1])))

    own_client = False
    if client is None:
        import httpx
        from .fetching import make_client

        client = make_client(settings)
        own_client = True
        try:
            client.timeout = httpx.Timeout(WEB_HTTP_TIMEOUT)
        except Exception:  # noqa: BLE001
            logger.debug("web_discovery: не удалось выставить timeout=15s")
    seen: set[str] = set()
    skipped: dict[str, int] = report["skipped"]

    def bump(key: str) -> None:
        skipped[key] = skipped.get(key, 0) + 1

    known_hosts = known_source_hosts()
    known_repos = known_repo_identifiers()

    try:
        if not run_ddg:
            report["ddg_skipped"] = True
        for index, query in enumerate(chosen if run_ddg else []):
            if report["proposed_count"] >= max_candidates or report["status"] == "rate_limited":
                break
            if index > 0:
                pause()
            try:
                results, status = search_duckduckgo(
                    client,
                    query,
                    sleep=sleep_fn,
                    retry_pause=1.5 if float(pause_range[1]) > 0 else 0.0,
                )
            except TypeError:
                results, status = search_duckduckgo(client, query)
            if status == "rate_limited_202":
                report["status"] = "rate_limited"
                report["reason"] = "duckduckgo_http_202"
                break
            if status == "rate_limited":
                report["status"] = "rate_limited"
                report["reason"] = "duckduckgo_rate_limited"
                break
            if status != "ok":
                report["errors"] += 1
                logger.info("Веб-поиск: запрос %r завершился %s", query, status)
                continue
            report["queries"] += 1
            report["results"] += len(results)
            for item in results:
                if report["verified"] >= max(1, int(max_verify)) or report["proposed_count"] >= max_candidates:
                    break
                url = str(item.get("url") or "")
                title = str(item.get("title") or "")
                ok, reason = strict_web_filter(url)
                if not ok:
                    bump(reason.split(":", 1)[0])
                    continue
                kind, identifier = _classify_web_result(url, discovery)
                if not identifier:
                    bump("unclassified")
                    continue
                if kind == "website" and is_known_source_host(url, known_hosts):
                    bump("known_domain")
                    continue
                if kind in {"github", "gitlab"} and identifier.lower() in known_repos.get(kind, set()):
                    bump(f"known_{kind}_repo")
                    continue
                if identifier in seen:
                    continue
                seen.add(identifier)
                report["verified"] += 1
                if verify:
                    pause()
                outcome, proposed = _verify_and_propose(
                    client, settings, url, title, query=query,
                    dry_run=dry_run, verify=verify, discovery=discovery,
                )
                if proposed is None:
                    bump(outcome)
                    continue
                report["proposed"].append(proposed)
                report["proposed_count"] = sum(
                    1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
                )
        gitlab_enabled = (
            bool(getattr(settings, "web_discovery_gitlab_enabled", True))
            if gitlab is None
            else bool(gitlab)
        )
        if gitlab_enabled:
            gitlab_pool = [
                str(item).strip()
                for item in (list(gitlab_queries) if gitlab_queries is not None else list(GITLAB_QUERIES))
                if str(item).strip()
            ]
            if gitlab_pool:
                _gstate, gcursor = _state_cursor(settings, state_path, GITLAB_CURSOR_KEY)
                gquery = gitlab_pool[gcursor % len(gitlab_pool)]
                pause()
                projects = search_gitlab_projects(client, gquery, per_page=10)
                report["gitlab_projects"] = len(projects)
                for project in projects[:5]:
                    if project.get("empty_repo") is True:
                        bump("gitlab:empty_repo")
                        continue
                    web_url = str(project.get("web_url") or "").strip()
                    if not web_url:
                        continue
                    ok, reason = strict_web_filter(web_url)
                    if not ok:
                        bump(reason.split(":", 1)[0])
                        continue
                    full_name = str(
                        project.get("path_with_namespace") or extract_gitlab_repo(web_url) or ""
                    ).strip()
                    if full_name and full_name.lower() in known_repos["gitlab"]:
                        bump("known_gitlab_repo")
                        continue
                    row = {
                        "full_name": full_name,
                        "description": " ".join(
                            str(part)
                            for part in (
                                project.get("name"),
                                project.get("description"),
                                " ".join(str(t) for t in (project.get("topics") or [])),
                            )
                            if part
                        ),
                        "topics": list(project.get("topics") or []),
                    }
                    allowed, deny = discovery.strict_github_filter(row)
                    if not allowed:
                        bump(f"gitlab:{deny}")
                        continue
                    preview = discovery.preview_payload(
                        files=0,
                        markers=discovery.marker_hits(f"{row['full_name']} {row['description']}"),
                        description=str(project.get("description") or "")[:200],
                        stars=int(project.get("star_count") or 0),
                        source="gitlab",
                    )
                    report["proposed"].append(
                        discovery.propose_candidate(
                            "gitlab",
                            full_name or web_url,
                            title=str(row["full_name"] or web_url)[:200],
                            url=web_url,
                            discovered_from="gitlab-search",
                            preview_meta=preview,
                            dry_run=dry_run,
                        )
                    )
                _save_cursor(settings, state_path, GITLAB_CURSOR_KEY, (gcursor + 1) % len(gitlab_pool))
    except Exception as exc:  # noqa: BLE001
        report["status"] = "error"
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.exception("Веб-discovery упал")
    finally:
        if own_client:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    if report["queries"] > 0:
        _save_cursor(settings, state_path, CURSOR_KEY, (start + len(chosen)) % len(pool))
    report["proposed_count"] = sum(
        1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
    )
    logger.info(
        "Веб-discovery: status=%s, запросов=%s, результатов=%s, проверено=%s, "
        "gitlab=%s, кандидатов=%s%s",
        report["status"], report["queries"], report["results"], report["verified"],
        report["gitlab_projects"], report["proposed_count"],
        f", reason={report['reason']}" if report["reason"] else "",
    )
    return report


__all__ = [
    "BLOCKED_WEB_DOMAINS", "BLOCKED_WEB_PREFIXES", "CURSOR_KEY", "DDG_HTML_ENDPOINT",
    "DDG_LITE_ENDPOINT", "DEFAULT_MAX_CANDIDATES", "DEFAULT_MAX_VERIFY",
    "GITLAB_CURSOR_KEY", "GITLAB_PROJECTS_API", "GITLAB_QUERIES", "PAUSE_RANGE",
    "WEB_DISCOVERY_QUERIES", "WEB_HTTP_TIMEOUT",
    "extract_github_repo", "extract_gitlab_repo", "is_blocked_web_domain",
    "is_known_source_host", "known_repo_identifiers", "known_source_hosts",
    "looks_rate_limited", "parse_ddg_html", "run_web_discovery",
    "search_duckduckgo", "search_gitlab_projects", "strict_web_filter",
    "verify_telegram_web", "verify_website", "verify_yandex_folder",
]
