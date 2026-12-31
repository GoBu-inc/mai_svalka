"""Фильтры ссылок, очередь обхода (frontier) и проверка robots.txt для краулера."""
from __future__ import annotations

import inspect
import re
from collections import deque
from typing import Any
from urllib.parse import unquote, urlsplit

from .extract.links import collect_links
from .logging_setup import get_logger
from .site_filter import url_denied, url_priority

logger = get_logger("crawler")

#: «Анти-мусор» для mai.ru / files.mai.ru: административные документы в библиотеку не нужны.
ADMIN_DOCUMENT_MARKERS = (
    "приказ",
    "объявлен",
    "договор",
    "положени",
    "устав",
    "лиценз",
    "анкета",
    "согласие",
    "бланк_заявлен",
    "бланк заявлен",
    "расписание_звонков",
    "расписание звонков",
    "конкурс_ппс",
    "конкурс ппс",
    "вакансии",
    "фгос",
    "образовательн.*стандарт",
    "тарифы",
    "охрана труда",
    "аккредитац",
    "сведения об образовательной организации",
)

_ADMIN_DOCUMENT_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r"образовательн\S*[\s_]+стандарт", re.IGNORECASE),
    re.compile(r"охрана[\s_]+труда", re.IGNORECASE),
    re.compile(r"сведения[\s_]+об[\s_]+образовательной[\s_]+организации", re.IGNORECASE),
)

#: Домены, к которым применяется «анти-мусор» (официальные разделы МАИ).
ADMIN_FILTER_DOMAINS = ("mai.ru", "files.mai.ru")

#: Страницы сайтов, где картинки — реклама/новости/приёмная/логотипы/фото преподавателей, а не материал.
WEB_PHOTO_PAGE_NOISE_RE = re.compile(
    r"(?:priem\.|pre\.|predunivers|mailogo|/news|/novost|anons|abitur|shkol"
    r"|handbook|dictionary|/info/|/logo|/brand|/prepods/|/teachers/"
    r"|mai-sten\.online|studzona\.com)",
    re.IGNORECASE,
)


def is_admin_document(url: str, anchor_text: str = "") -> bool:
    """Административный документ МАИ (приказ, положение, бланк…) — не учебный материал."""
    host = (urlsplit(url).netloc or "").lower()
    if not any(host == domain or host.endswith("." + domain) for domain in ADMIN_FILTER_DOMAINS):
        return False
    decoded_url = unquote(str(url or ""))
    haystack = f"{url} {decoded_url} {anchor_text}".lower().replace("%20", " ")
    if any(marker in haystack for marker in ADMIN_DOCUMENT_MARKERS):
        return True
    return any(pattern.search(haystack) for pattern in _ADMIN_DOCUMENT_REGEXES)


def _file_allowed(ctx: Any, url: str) -> bool:
    """Разрешено ли скачивание файла с учётом `robots.txt` и исключений источника."""
    if not getattr(ctx, "respect_robots", True):
        return True
    if ctx.robots is None:
        return True
    path = urlsplit(url).path or "/"
    if any(pattern and path.startswith(pattern) for pattern in ctx.ignored_robot_paths):
        logger.info("robots.txt проигнорирован по конфигу источника: %s", url)
        return True
    if ctx.robots.allowed(url):
        return True
    logger.info("robots.txt запрещает скачивание файла %s — пропуск", url)
    return False


def enqueue_frontier(frontier: deque[tuple[str, int]], url: str, depth: int) -> None:
    """Пакет D: учебные разделы (`/study/`, `/labs/`, …) обходятся первыми."""
    if url_priority(url) > 0:
        frontier.appendleft((url, depth))
    else:
        frontier.append((url, depth))


def _enqueue_links(
    adapter: Any,
    page: Any,
    frontier: deque[tuple[str, int]],
    seen_urls: set[str],
    depth: int,
    max_depth: int,
) -> int:
    """Кладёт в очередь ссылки страницы (в т.ч. когда контент не изменился)."""
    if depth + 1 > max_depth:
        return 0
    added = 0
    for link, _text in collect_links(page.soup, page.final_url):
        if link in seen_urls or not adapter.should_follow(link) or url_denied(link):
            continue
        seen_urls.add(link)
        enqueue_frontier(frontier, link, depth + 1)
        added += 1
    return added


def _call_yandex_adapter(
    run_yandex_source: Any,
    settings: Any,
    source: dict[str, Any],
    *,
    trigger: str,
    deadline: float | None,
) -> Any:
    """Передаёт `deadline`, если функция-обработчик его принимает (совместимость с моками)."""
    try:
        sig = inspect.signature(run_yandex_source)
        accepts_deadline = "deadline" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_deadline = deadline is not None
    if accepts_deadline:
        return run_yandex_source(settings, source, trigger=trigger, deadline=deadline)
    return run_yandex_source(settings, source, trigger=trigger)


__all__ = [
    "ADMIN_DOCUMENT_MARKERS",
    "ADMIN_FILTER_DOMAINS",
    "WEB_PHOTO_PAGE_NOISE_RE",
    "_call_yandex_adapter",
    "_enqueue_links",
    "_file_allowed",
    "enqueue_frontier",
    "is_admin_document",
]
