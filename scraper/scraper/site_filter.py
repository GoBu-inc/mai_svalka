"""URL-фильтр универсального краулера (Пакет D): deny-разделы и приоритеты.

Жёсткий отсев мусорных разделов ДО загрузки (новости/приёмная/вакансии/логин)
и повышение приоритета учебных (`/study/`, `/method/`, `/labs/`, `/materials/`,
`/files/`, `/kaf/`, `/edu/`, `/ucheb/`).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

#: Разделы, которые не содержат учебных материалов (отсекаются до загрузки).
DENY_PATTERNS: tuple[str, ...] = (
    "/news/",
    "/priem/",
    "/admission/",
    "/events/",
    "/press/",
    "/vacancies/",
    "/login",
    "/auth",
    "/search",
    "/tag/",
)
#: Учебные разделы: обходятся в первую очередь (BFS по приоритету).
BOOST_PATTERNS: tuple[str, ...] = (
    "/study/",
    "/method/",
    "/labs/",
    "/materials/",
    "/files/",
    "/kaf/",
    "/edu/",
    "/ucheb/",
)

_DENY_RES = tuple(re.compile(re.escape(item), re.IGNORECASE) for item in DENY_PATTERNS)
_BOOST_RES = tuple(re.compile(re.escape(item), re.IGNORECASE) for item in BOOST_PATTERNS)


def url_path(url: str) -> str:
    try:
        return urlsplit(str(url or "")).path or "/"
    except ValueError:
        return "/"


def url_denied(url: str) -> bool:
    """True — раздел-мусор (`/news/`, `/priem/`, `/login`, …): не загружаем."""
    path = url_path(url).lower()
    return any(pattern.search(path) for pattern in _DENY_RES)


def url_priority(url: str) -> int:
    """Приоритет обхода (больше — раньше): учебные разделы +2, нейтральные 0."""
    path = url_path(url).lower()
    if any(pattern.search(path) for pattern in _BOOST_RES):
        return 2
    return 0


__all__ = ["BOOST_PATTERNS", "DENY_PATTERNS", "url_denied", "url_path", "url_priority"]
