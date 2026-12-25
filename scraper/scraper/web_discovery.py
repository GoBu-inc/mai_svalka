"""Пакет H: активный веб-поиск учебных сайтов, папок Я.Диска и `t.me`-каналов.

Без платных API-ключей:
* HTML-поиск DuckDuckGo (`html.duckduckgo.com` / `lite.duckduckgo.com`) с
  аккуратным разбором ссылок и декодированием редиректов `uddg=`;
* публичный поиск проектов GitLab (`gitlab.com/api/v4/projects?search=...`) как
  дополнительный источник лаб/конспектов;
* `t.me`-каналы проверяются веб-превью `https://t.me/s/<handle>` — нулевая
  нагрузка на Telethon-сессию.

Все сетевые запросы идут через `fetching.make_client` (TLS-бандл
`certifi + Минцифры РФ`, без `verify=False`), с обязательной SSRF-проверкой
(`ssrf.py`) и паузой 2–4 секунды между запросами. `403/429`/капча поисковика —
мягкое завершение шага (`status=rate_limited`) без агрессивных ретраев.

Жёсткие фильтры: чёрный список агрегаторов/соцсетей/бирж платных работ
(`is_blocked_web_domain`), `strict_web_filter`, маркеры МАИ + учебные признаки
в HTML/заголовке/папке канала до `propose_candidate`.
"""
from __future__ import annotations

import html as html_lib
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, unquote, urlsplit

from .logging_setup import get_logger

logger = get_logger("web_discovery")

DDG_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"
DDG_LITE_ENDPOINT = "https://lite.duckduckgo.com/lite/"
GITLAB_PROJECTS_API = "https://gitlab.com/api/v4/projects"
WEB_HTTP_TIMEOUT = 15.0
#: Пауза между сетевыми запросами (сек).
PAUSE_RANGE = (2.0, 4.0)
#: Максимум проверяемых ссылок за тик.
DEFAULT_MAX_VERIFY = 10
DEFAULT_MAX_CANDIDATES = 20
#: Ключи state-файла планировщика.
CURSOR_KEY = "web_discovery_cursor"
GITLAB_CURSOR_KEY = "web_discovery_gitlab_cursor"

#: Ротация целевых запросов: учебные сайты/поддомены, Я.Диск, `t.me` через веб-поиск.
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

#: Чёрный список доменов: соцсети, агрегаторы, биржи платных работ, новости.
BLOCKED_WEB_DOMAINS: frozenset[str] = frozenset(
    {
        "vk.com",
        "ok.ru",
        "dzen.ru",
        "zen.yandex.ru",
        "habr.com",
        "youtube.com",
        "youtu.be",
        "avito.ru",
        "hh.ru",
        "wikipedia.org",
        "studfile.net",
        "infourok.ru",
        "multiurok.ru",
        "nsportal.ru",
        "cyberleninka.ru",
        "ria.ru",
        "tass.ru",
        "rbc.ru",
        "lenta.ru",
        "kommersant.ru",
        "pikabu.ru",
        "twitter.com",
        "x.com",
        "instagram.com",
        "facebook.com",
        "tiktok.com",
        "rutube.ru",
        "play.google.com",
        "apps.apple.com",
        "rustore.ru",
    }
)
#: Метки доменов-бирж: `author24.*`, `studwork.*`, `zachet.*` и т.п.
BLOCKED_WEB_PREFIXES: tuple[str, ...] = (
    "author24",
    "studwork",
    "vse-sdal",
    "homework",
    "napishem",
    "zachet",
    "studopedia",
)
_MAI_MARKER_LABELS = frozenset(
    {"маи", "mai", "м8о", "м3о", "м4о", "м6о", "московский авиационный"}
)
_WEB_EDU_RE = re.compile(
    r"конспект|лекц|лаборатор|методичк|билет|экзамен|семинар|учебн|курсов|"
    r"пособ|шпаргал|задани|практик|контрольн|решебник|учебник",
    re.IGNORECASE,
)
_LOGIN_PATH_MARKERS = ("/login", "/signin", "/sign-in", "/auth", "/register", "/passport")
_CAPTCHA_MARKERS = ("anomaly", "captcha", "unusual traffic", "if this error persists", "robot")
_STATIC_FILE_RE = re.compile(
    r"\.(?:jpe?g|png|gif|webp|svg|bmp|ico|pdf|docx?|xlsx?|pptx?|zip|rar|7z|djvu)$", re.I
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


def known_source_hosts() -> set[str]:
    """Хосты уже подключённых источников (`web_sources` + approved website)."""
    from . import repository

    hosts: set[str] = set()
    try:
        for source in repository.list_sources():
            values = [source.get("base_url") or "", *(source.get("allowed_domains") or [])]
            for value in values:
                host = _host_of(str(value or ""))
                if host:
                    hosts.add(host)
    except Exception as exc:  # noqa: BLE001 — без БД просто нет skip-хостов
        logger.debug("known_source_hosts: web_sources недоступны: %s", exc)
    try:
        for identifier in repository.discovered_identifiers_by_status("approved"):
            host = _host_of(str(identifier or ""))
            if host and "." in host:
                hosts.add(host)
    except Exception as exc:  # noqa: BLE001
        logger.debug("known_source_hosts: discovered_sources недоступны: %s", exc)
    return {host[4:] if host.startswith("www.") else host for host in hosts if host}


def is_known_source_host(url: str, hosts: set[str]) -> bool:
    host = _host_of(url)
    if host.startswith("www."):
        host = host[4:]
    return bool(host) and host in hosts


def _decode_ddg_href(href: str) -> str:
    """`//duckduckgo.com/l/?uddg=<url>` → реальный URL назначения."""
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
) -> tuple[list[dict[str, str]], str]:
    """Поиск DuckDuckGo → `(результаты, статус)`; статус `ok|rate_limited|error`."""
    try:
        response = client.get(endpoint, params={"q": str(query)}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — сеть/таймаут не должны ронять тик
        logger.info("DuckDuckGo недоступен (%s): %s", query, exc)
        return [], "error"
    status = int(getattr(response, "status_code", 0) or 0)
    text = str(getattr(response, "text", "") or "")
    if looks_rate_limited(status, text):
        logger.warning("DuckDuckGo ограничил запросы (HTTP %s) — мягкая пауза", status)
        return [], "rate_limited"
    if status != 200:
        return [], f"http_{status}"
    return parse_ddg_html(text), "ok"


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


def verify_website(client: Any, settings: Any, url: str) -> tuple[bool, str, dict[str, Any]]:
    """Живая проверка сайта: SSRF + `GET` (TLS Минцифры) + маркеры МАИ/учёбы."""
    from . import discovery
    from .fetching import fetch_page

    ok, reason = strict_web_filter(url)
    if not ok:
        return False, reason, {}
    try:
        page = fetch_page(client, url, settings, retries=1)
    except Exception as exc:  # noqa: BLE001 — недоступный сайт не роняет тик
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
        "вход",
        "вход в систему",
        "login",
        "sign in",
        "404",
        "страница не найдена",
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
    except Exception as exc:  # noqa: BLE001 — API недоступен = папку не берём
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


def _state_path(settings: Any, state_path: str | Path | None = None) -> str:
    if state_path:
        return str(state_path)
    return str(getattr(settings, "scheduler_state", "") or "")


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
    from .maintenance import read_state, write_state

    path = _state_path(settings, state_path)
    if not path:
        return
    state = read_state(path)
    state[key] = int(value)
    write_state(path, state)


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
    from .discovery import classify_discovery_url

    ok, reason = strict_web_filter(url)
    if not ok:
        return f"skipped:{reason.split(':', 1)[0]}", None
    kind, identifier = classify_discovery_url(url)
    if kind not in {"telegram", "github", "website", "cloud_folder"} or not identifier:
        return "skipped:unclassified", None
    source = f"web-search:{query}"
    if kind == "telegram":
        handle = identifier.lstrip("@")
        if verify:
            good, reason, preview = verify_telegram_web(client, settings, handle)
        else:
            good, reason, preview = True, "ok", discovery.preview_payload(
                files=0, markers=discovery.marker_hits(f"@{handle} {title}"), description=title[:200]
            )
        if not good:
            return f"skipped:telegram:{reason.split(':', 1)[0]}", None
        proposed = discovery.propose_candidate(
            "telegram",
            identifier,
            title=str(preview.get("title") or title or f"@{handle}")[:200],
            url=f"https://t.me/{handle}",
            discovered_from=source,
            preview_meta=preview,
            dry_run=dry_run,
        )
        return "proposed", proposed
    if kind == "cloud_folder":
        if verify:
            good, reason, preview = verify_yandex_folder(client, settings, url)
        else:
            good, reason, preview = True, "ok", discovery.preview_payload(
                files=0,
                markers=discovery.marker_hits(f"{url} {title}"),
                description=title[:200],
            )
        if not good:
            return f"skipped:cloud_folder:{reason.split(':', 1)[0]}", None
        proposed = discovery.propose_candidate(
            "cloud_folder",
            url,
            title=str(preview.get("title") or title or "Публичная папка Яндекс.Диска")[:200],
            url=url,
            discovered_from=source,
            preview_meta=preview,
            dry_run=dry_run,
        )
        return "proposed", proposed
    if kind == "github":
        allowed, deny = discovery.strict_github_filter(
            {"full_name": identifier, "description": title or ""}
        )
        if not allowed:
            return f"skipped:github:{deny}", None
        preview = discovery.preview_payload(
            files=0,
            markers=discovery.marker_hits(f"{identifier} {title}"),
            description=(title or "")[:200],
            title=(title or identifier)[:200],
        )
        proposed = discovery.propose_candidate(
            "github",
            identifier,
            title=(title or identifier)[:200],
            url=f"https://github.com/{identifier}",
            discovered_from=source,
            preview_meta=preview,
            dry_run=dry_run,
        )
        return "proposed", proposed
    # kind == "website"
    if verify:
        good, reason, preview = verify_website(client, settings, url)
    else:
        good, reason, preview = True, "ok", discovery.preview_payload(
            files=0,
            markers=discovery.marker_hits(f"{url} {title}"),
            description=title[:200],
            title=title[:200],
        )
    if not good:
        return f"skipped:website:{reason.split(':', 1)[0]}", None
    proposed = discovery.propose_candidate(
        "website",
        url,
        title=str(preview.get("title") or title or url)[:200],
        url=url,
        discovered_from=source,
        preview_meta=preview,
        dry_run=dry_run,
    )
    return "proposed", proposed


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
    """Активный веб-поиск: DuckDuckGo + GitLab + Я.Диск + `t.me` → `discovered_sources`.

    `status`: `ok` | `rate_limited` (поисковик отдал 403/429/капчу — мягкий выход)
    | `error`. `dry_run=True` — проверки те же, но без записи в БД.
    """
    from . import discovery

    report: dict[str, Any] = {
        "status": "ok",
        "dry_run": bool(dry_run),
        "queries": 0,
        "results": 0,
        "verified": 0,
        "gitlab_projects": 0,
        "proposed": [],
        "proposed_count": 0,
        "skipped": {},
        "errors": 0,
        "reason": "",
        "error": "",
        "chosen_queries": [],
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
    limit = int(max_queries or getattr(settings, "web_discovery_max_queries", 5) or 5)
    limit = max(1, min(8, limit, len(pool)))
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
        try:  # таймаут 15 с на все запросы разведки
            client.timeout = httpx.Timeout(WEB_HTTP_TIMEOUT)
        except Exception:  # noqa: BLE001 — старый httpx без сеттера не критичен
            logger.debug("web_discovery: не удалось выставить timeout=15s")
    seen: set[str] = set()
    skipped: dict[str, int] = report["skipped"]

    def bump(key: str) -> None:
        skipped[key] = skipped.get(key, 0) + 1

    known_hosts = known_source_hosts()

    try:
        if not run_ddg:
            report["ddg_skipped"] = True
        for index, query in enumerate(chosen if run_ddg else []):
            if report["proposed_count"] >= max_candidates or report["status"] == "rate_limited":
                break
            if index > 0:
                pause()
            results, status = search_duckduckgo(client, query)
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
                if report["verified"] >= max(1, int(max_verify)):
                    break
                if report["proposed_count"] >= max_candidates:
                    break
                url = str(item.get("url") or "")
                title = str(item.get("title") or "")
                ok, reason = strict_web_filter(url)
                if not ok:
                    bump(reason.split(":", 1)[0])
                    continue
                from .discovery import classify_discovery_url

                kind, identifier = classify_discovery_url(url)
                if not identifier:
                    bump("unclassified")
                    continue
                if kind == "website" and is_known_source_host(url, known_hosts):
                    bump("known_domain")
                    continue
                if identifier in seen:
                    continue
                seen.add(identifier)
                report["verified"] += 1
                if verify:
                    pause()
                outcome, proposed = _verify_and_propose(
                    client,
                    settings,
                    url,
                    title,
                    query=query,
                    dry_run=dry_run,
                    verify=verify,
                    discovery=discovery,
                )
                if proposed is None:
                    bump(outcome)
                    continue
                report["proposed"].append(proposed)
                report["proposed_count"] = sum(
                    1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
                )
                logger.info(
                    "Веб-поиск: %s → %s (%s, %s)",
                    identifier,
                    kind,
                    proposed.get("status"),
                    proposed.get("score"),
                )
        gitlab_enabled = (
            bool(getattr(settings, "web_discovery_gitlab_enabled", True))
            if gitlab is None
            else bool(gitlab)
        )
        # GitLab — независимый от поисковика источник: пробуем даже при `rate_limited`.
        if gitlab_enabled:
            gitlab_pool = [
                str(item).strip()
                for item in (
                    list(gitlab_queries) if gitlab_queries is not None else list(GITLAB_QUERIES)
                )
                if str(item).strip()
            ]
            if gitlab_pool:
                _gstate, gcursor = _state_cursor(settings, state_path, GITLAB_CURSOR_KEY)
                gquery = gitlab_pool[gcursor % len(gitlab_pool)]
                pause()
                projects = search_gitlab_projects(client, gquery, per_page=10)
                report["gitlab_projects"] = len(projects)
                for project in projects[:3]:
                    web_url = str(project.get("web_url") or "").strip()
                    if not web_url:
                        continue
                    ok, reason = strict_web_filter(web_url)
                    if not ok:
                        bump(reason.split(":", 1)[0])
                        continue
                    row = {
                        "full_name": str(
                            project.get("path_with_namespace")
                            or project.get("name_with_namespace")
                            or ""
                        ),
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
                        bump(f"github:{deny}")
                        continue
                    preview = discovery.preview_payload(
                        files=0,
                        markers=discovery.marker_hits(
                            f"{row['full_name']} {row['description']}"
                        ),
                        description=str(project.get("description") or "")[:200],
                        stars=int(project.get("star_count") or 0),
                        source="gitlab",
                    )
                    report["proposed"].append(
                        discovery.propose_candidate(
                            "website",
                            web_url,
                            title=str(row["full_name"] or web_url)[:200],
                            url=web_url,
                            discovered_from="gitlab-search",
                            preview_meta=preview,
                            dry_run=dry_run,
                        )
                    )
                    report["proposed_count"] = sum(
                        1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
                    )
                _save_cursor(
                    settings,
                    state_path,
                    GITLAB_CURSOR_KEY,
                    (gcursor + 1) % len(gitlab_pool),
                )
    except Exception as exc:  # noqa: BLE001 — разведка не должна ронять тик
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
        report["status"],
        report["queries"],
        report["results"],
        report["verified"],
        report["gitlab_projects"],
        report["proposed_count"],
        f", reason={report['reason']}" if report["reason"] else "",
    )
    return report


__all__ = [
    "BLOCKED_WEB_DOMAINS",
    "BLOCKED_WEB_PREFIXES",
    "CURSOR_KEY",
    "DDG_HTML_ENDPOINT",
    "DDG_LITE_ENDPOINT",
    "DEFAULT_MAX_CANDIDATES",
    "DEFAULT_MAX_VERIFY",
    "GITLAB_CURSOR_KEY",
    "GITLAB_PROJECTS_API",
    "GITLAB_QUERIES",
    "PAUSE_RANGE",
    "WEB_DISCOVERY_QUERIES",
    "WEB_HTTP_TIMEOUT",
    "is_blocked_web_domain",
    "looks_rate_limited",
    "parse_ddg_html",
    "run_web_discovery",
    "search_duckduckgo",
    "search_gitlab_projects",
    "strict_web_filter",
    "verify_telegram_web",
    "verify_website",
    "verify_yandex_folder",
]



