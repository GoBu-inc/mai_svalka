"""Парсеры DuckDuckGo, GitLab API и строгие URL-фильтры веб-discovery (SCR-008)."""
from __future__ import annotations

import html as html_lib
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from .logging_setup import get_logger

logger = get_logger("web_discovery")

DDG_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"
DDG_LITE_ENDPOINT = "https://lite.duckduckgo.com/lite/"
GITLAB_PROJECTS_API = "https://gitlab.com/api/v4/projects"
WEB_HTTP_TIMEOUT = 15.0

#: Чёрный список доменов: соцсети, агрегаторы, биржи платных работ, новости.
BLOCKED_WEB_DOMAINS: frozenset[str] = frozenset(
    {
        "vk.com", "ok.ru", "dzen.ru", "zen.yandex.ru", "habr.com", "youtube.com",
        "youtu.be", "avito.ru", "hh.ru", "wikipedia.org", "studfile.net", "infourok.ru",
        "multiurok.ru", "nsportal.ru", "cyberleninka.ru", "ria.ru", "tass.ru", "rbc.ru",
        "lenta.ru", "kommersant.ru", "pikabu.ru", "twitter.com", "x.com", "instagram.com",
        "facebook.com", "tiktok.com", "rutube.ru", "play.google.com", "apps.apple.com",
        "rustore.ru",
    }
)

#: Метки доменов-бирж: `author24.*`, `studwork.*`, `zachet.*` и т.п.
BLOCKED_WEB_PREFIXES: tuple[str, ...] = (
    "author24", "studwork", "vse-sdal", "homework", "napishem", "zachet", "studopedia",
)

_LOGIN_PATH_MARKERS = ("/login", "/signin", "/sign-in", "/auth", "/register", "/passport")
_CAPTCHA_MARKERS = ("anomaly", "captcha", "unusual traffic", "if this error persists", "robot")
_STATIC_FILE_RE = re.compile(
    r"\.(?:jpe?g|png|gif|webp|svg|bmp|ico|pdf|docx?|xlsx?|pptx?|zip|rar|7z|djvu)$", re.I
)
_GITLAB_RESERVED_ROOTS = frozenset(
    {"explore", "users", "help", "api", "public", "snippets", "groups", "dashboard", "-", "oauth"}
)


def _clean_url(value: str) -> str:
    return str(value or "").strip().rstrip(".,;:!?)»\"'")


def _host_of(host_or_url: str) -> str:
    raw = str(host_or_url or "").strip().lower()
    if "://" in raw:
        try:
            raw = (urlsplit(raw).hostname or "").lower()
        except ValueError:
            return ""
    return raw.strip(".")


def extract_repo_slug(url: str, *, host_names: frozenset[str]) -> str:
    """Извлекает `owner/repo` из URL GitHub/GitLab (lowercase) или `""`."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if host not in host_names:
        return ""
    segments = [seg for seg in (parts.path or "").split("/") if seg]
    if len(segments) < 2:
        return ""
    if segments[0].lower() in _GITLAB_RESERVED_ROOTS or segments[1].startswith("-"):
        return ""
    owner = segments[0].strip()
    repo = segments[1].strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return ""
    return f"{owner}/{repo}".lower()


def extract_gitlab_repo(url: str) -> str:
    """`https://gitlab.com/owner/repo/...` -> `'owner/repo'` или `''`."""
    return extract_repo_slug(url, host_names=frozenset({"gitlab.com", "www.gitlab.com"}))


def extract_github_repo(url: str) -> str:
    """`https://github.com/owner/repo/...` -> `'owner/repo'` или `''`."""
    return extract_repo_slug(url, host_names=frozenset({"github.com", "www.github.com"}))


def is_blocked_web_domain(host_or_url: str) -> bool:
    """True, если домен в чёрном списке (соцсети/агрегаторы/биржи/новости)."""
    host = _host_of(host_or_url)
    if not host:
        return True
    for blocked in BLOCKED_WEB_DOMAINS:
        if host == blocked or host.endswith("." + blocked):
            return True
    labels = set(host.split("."))
    return any(prefix in labels for prefix in BLOCKED_WEB_PREFIXES)


def strict_web_filter(url: str) -> tuple[bool, str]:
    """Жёсткий фильтр ссылки: схема, домен, SSRF, прямой файл, страницы логина."""
    from .extract.urls import is_file_url
    from .ssrf import url_is_forbidden

    value = _clean_url(url)
    if not value.lower().startswith(("http://", "https://")):
        return False, "invalid_scheme"
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False, "invalid_url"
    if not host:
        return False, "no_host"
    if is_blocked_web_domain(host):
        return False, f"blocked_domain:{host}"
    if url_is_forbidden(value):
        return False, "ssrf_forbidden"
    if is_file_url(value):
        return False, "file_url"
    path = (parts.path or "/").lower()
    if "/upload/iblock/" in path or _STATIC_FILE_RE.search(path):
        return False, "file_url"
    if any(marker in path for marker in _LOGIN_PATH_MARKERS):
        return False, "login_path"
    return True, "ok"


def _decode_ddg_href(href: str) -> str:
    """`//duckduckgo.com/l/?uddg=<url>` -> реальный URL назначения."""
    raw = html_lib.unescape(str(href or "").strip())
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        target = (parse_qs(parts.query).get("uddg") or [""])[0]
        if target:
            decoded = unquote(target)
            return decoded if decoded.lower().startswith(("http://", "https://")) else ""
        return ""
    if raw.lower().startswith(("http://", "https://")):
        return raw
    return ""


def parse_ddg_html(html: str, *, limit: int = 20) -> list[dict[str, str]]:
    """Реальные URL из HTML-выдачи DuckDuckGo (`result__a` / `result-link`)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(str(html or ""), "html.parser")
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    anchors = soup.select("a.result__a, a.result-link, a[href*='uddg=']")
    for anchor in anchors:
        url = _decode_ddg_href(str(anchor.get("href") or ""))
        if not url or "duckduckgo.com" in url.lower():
            continue
        if url in seen:
            continue
        seen.add(url)
        title = " ".join(anchor.get_text(" ", strip=True).split())[:200]
        results.append({"url": url, "title": title})
        if len(results) >= max(1, int(limit)):
            break
    return results


def looks_rate_limited(status: int, html: str = "") -> bool:
    """403/429/202 или страница-капча/«аномалия» поисковика."""
    if int(status or 0) in (202, 403, 429):
        return True
    lowered = str(html or "").lower()
    return any(marker in lowered for marker in _CAPTCHA_MARKERS)


def search_duckduckgo(
    client: Any,
    query: str,
    *,
    endpoint: str = DDG_HTML_ENDPOINT,
    timeout: float = WEB_HTTP_TIMEOUT,
    sleep: Callable[[float], None] | None = None,
    retry_pause: float = 1.5,
    max_202_retries: int = 3,
) -> tuple[list[dict[str, str]], str]:
    """Поиск DuckDuckGo -> `(результаты, статус)`; на HTTP 202 делает 2–3 ретрая."""
    sleep_fn = sleep or time.sleep
    attempts: list[tuple[str, dict[str, str]]] = [
        (endpoint, {"q": str(query)}),
        (endpoint, {"q": str(query), "kl": "ru-ru"}),
        (DDG_LITE_ENDPOINT if endpoint == DDG_HTML_ENDPOINT else endpoint, {"q": str(query), "kl": "ru-ru"}),
    ]
    total_attempts = max(1, min(int(max_202_retries or 3), len(attempts)))
    last_status = 0
    for idx in range(total_attempts):
        ep, params = attempts[idx]
        if idx > 0 and float(retry_pause or 0.0) > 0:
            sleep_fn(float(retry_pause))
        try:
            response = client.get(ep, params=params, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 — сеть/таймаут не должны ронять тик
            logger.info("DuckDuckGo недоступен (%s): %s", query, exc)
            return [], "error"
        status = int(getattr(response, "status_code", 0) or 0)
        text = str(getattr(response, "text", "") or "")
        last_status = status
        if status == 202:
            logger.info("DuckDuckGo HTTP 202 (попытка %s/%s) для %r", idx + 1, total_attempts, query)
            continue
        if looks_rate_limited(status, text):
            logger.warning("DuckDuckGo ограничил запросы (HTTP %s) — мягкая пауза", status)
            return [], "rate_limited"
        if status != 200:
            return [], f"http_{status}"
        return parse_ddg_html(text), "ok"
    if last_status == 202:
        logger.warning("DuckDuckGo стойкий HTTP 202 после %s попыток — короткий cooldown", total_attempts)
        return [], "rate_limited_202"
    return [], "rate_limited"


def search_gitlab_projects(
    client: Any,
    query: str,
    *,
    per_page: int = 10,
    timeout: float = WEB_HTTP_TIMEOUT,
) -> list[dict[str, Any]]:
    """Публичные проекты GitLab по запросу (без токена, только чтение)."""
    try:
        response = client.get(
            GITLAB_PROJECTS_API,
            params={
                "search": str(query),
                "per_page": max(1, min(20, int(per_page))),
                "order_by": "star_count",
                "sort": "desc",
            },
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("GitLab API недоступен (%s): %s", query, exc)
        return []
    if int(getattr(response, "status_code", 0) or 0) != 200:
        return []
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(payload, list):
        return []
    return [dict(item) for item in payload if isinstance(item, dict)]


def _meta_content(soup: Any, key: str) -> str:
    """`<meta property|name=key content=...>` из разобранного HTML."""
    tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
    if tag is None:
        return ""
    return str(tag.get("content") or "").strip()


_CODE_HOSTS = frozenset({"github.com", "gitlab.com"})


def known_source_hosts() -> set[str]:
    """Хосты уже подключённых сайтов (`web_sources` + approved), без github.com/gitlab.com."""
    from . import repository

    hosts: set[str] = set()
    try:
        for source in repository.list_sources():
            for value in [source.get("base_url") or "", *(source.get("allowed_domains") or [])]:
                host = _host_of(str(value or ""))
                if host:
                    hosts.add(host)
    except Exception as exc:  # noqa: BLE001
        logger.debug("known_source_hosts: web_sources недоступны: %s", exc)
    try:
        for identifier in repository.discovered_identifiers_by_status("approved"):
            host = _host_of(str(identifier or ""))
            if host and "." in host:
                hosts.add(host)
    except Exception as exc:  # noqa: BLE001
        logger.debug("known_source_hosts: discovered_sources недоступны: %s", exc)
    normalized = {host[4:] if host.startswith("www.") else host for host in hosts if host}
    return normalized - _CODE_HOSTS


def known_repo_identifiers() -> dict[str, set[str]]:
    """Известные `owner/repo` из `tracked_repositories` и `discovered_sources` (SCR-008)."""
    from . import repository

    repos: dict[str, set[str]] = {"github": set(), "gitlab": set()}
    list_tracked = getattr(repository, "list_tracked_repos", None)
    if callable(list_tracked):
        try:
            for item in list_tracked(only_active=False) or []:
                prov = str(item.get("provider") or "").strip().lower()
                full = str(item.get("full_name") or "").strip().lower()
                if prov in repos and "/" in full:
                    repos[prov].add(full)
        except Exception as exc:  # noqa: BLE001
            logger.debug("known_repo_identifiers: tracked_repositories недоступны: %s", exc)
    for status in ("approved", "rejected", "candidate"):
        try:
            for ident in repository.discovered_identifiers_by_status(status) or []:
                raw = str(ident or "").strip()
                lowered = raw.lower()
                if "gitlab.com/" in lowered:
                    slug = extract_gitlab_repo(raw)
                    if slug:
                        repos["gitlab"].add(slug)
                elif "github.com/" in lowered:
                    slug = extract_github_repo(raw)
                    if slug:
                        repos["github"].add(slug)
                elif "/" in lowered and "://" not in lowered and not lowered.startswith("@"):
                    repos["github"].add(lowered)
                    repos["gitlab"].add(lowered)
        except Exception as exc:  # noqa: BLE001
            logger.debug("known_repo_identifiers: discovered(%s) недоступны: %s", status, exc)
    return repos


def is_known_source_host(url: str, hosts: set[str]) -> bool:
    host = _host_of(url)
    if host.startswith("www."):
        host = host[4:]
    if not host or host in _CODE_HOSTS:
        return False
    return host in hosts


def _state_path(settings: Any, state_path: str | Path | None = None) -> str:
    return str(state_path) if state_path else str(getattr(settings, "scheduler_state", "") or "")


def _state_cursor(
    settings: Any, state_path: str | Path | None, key: str
) -> tuple[dict[str, Any], int]:
    from .maintenance import read_state

    state = read_state(_state_path(settings, state_path))
    try:
        cursor = int(state.get(key) or 0)
    except (TypeError, ValueError):
        cursor = 0
    return state, max(0, cursor)


def _save_cursor(
    settings: Any, state_path: str | Path | None, key: str, value: int
) -> None:
    from .maintenance import update_state

    path = _state_path(settings, state_path)
    if not path:
        return
    update_state(path, lambda st: {**st, key: int(value)})


__all__ = [
    "BLOCKED_WEB_DOMAINS",
    "BLOCKED_WEB_PREFIXES",
    "DDG_HTML_ENDPOINT",
    "DDG_LITE_ENDPOINT",
    "GITLAB_PROJECTS_API",
    "WEB_HTTP_TIMEOUT",
    "_LOGIN_PATH_MARKERS",
    "_clean_url",
    "_decode_ddg_href",
    "_host_of",
    "_meta_content",
    "_save_cursor",
    "_state_cursor",
    "_state_path",
    "extract_github_repo",
    "extract_gitlab_repo",
    "is_blocked_web_domain",
    "is_known_source_host",
    "known_repo_identifiers",
    "known_source_hosts",
    "looks_rate_limited",
    "parse_ddg_html",
    "search_duckduckgo",
    "search_gitlab_projects",
    "strict_web_filter",
]
