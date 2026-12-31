"""Автообнаружение структуры институтов и кафедр МАИ и поиск замен NXDOMAIN.

Инвариант Решения #1: институт №13 в МАИ исторически отсутствует — активны
институты №1..№12 и №14 (ПИШ) (`13` записей). Модуль не хардкодит фиктивный И13,
но автоматически подхватывает любое новое подразделение со страниц `mai.ru` и
`institutes.mai.ru/sitemap.xml`.

CLI:
    python -m scraper.adapters.mai_structure_discovery --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..extract.urls import canonicalize_url
from ..fetching import fetch_page, make_client, parse_sitemap_locations
from ..logging_setup import get_logger
from ..settings import Settings, get_settings
from ..ssrf import normalize_fetch_url

logger = get_logger("adapter.mai_structure_discovery")

INSTITUTES_URL = "https://mai.ru/education/studies/institutes/"
SVEDEN_STRUCT_URL = "https://mai.ru/sveden/struct/"
SITEMAP_URL = "https://institutes.mai.ru/sitemap.xml"

KNOWN_INSTITUTE_SLUGS: dict[str, int] = {
    "avia": 1,
    "engines": 2,
    "control": 3,
    "radioelectronics": 4,
    "economics": 5,
    "space": 6,
    "robotics": 7,
    "computing": 8,
    "engineering": 9,
    "foreign": 10,
    "materials": 11,
    "production": 12,
    "advanced": 14,
}
SLUG_TO_INSTITUTE = KNOWN_INSTITUTE_SLUGS

_NON_INSTITUTE_SLUGS = frozenset(
    {
        "military",
        "common",
        "campus",
        "press",
        "science",
        "contacts",
        "getpass",
        "pd",
        "security",
        "site",
        "about",
        "search",
        "login",
        "privacy",
    }
)
_NOISE_EXTERNAL_HOSTS = frozenset(
    {
        "vk.com",
        "www.vk.com",
        "vkvideo.ru",
        "t.me",
        "telegram.me",
        "www.youtube.com",
        "youtube.com",
        "www.tiktok.com",
        "ok.ru",
        "priem.mai.ru",
        "pre.mai.ru",
        "lms.mai.ru",
        "pay.mai.ru",
        "store.mai.ru",
        "en.mai.ru",
        "cn.mai.ru",
        "mai.ru",
        "institutes.mai.ru",
    }
)
_BOOK_RE = re.compile(
    r"(?:_book\b|_books\b|/files(?:[-_][^/]+)?/|/library/|/staff[-_]?[^/]+/|"
    r"[-_]staff/|/edu/|/study/|/laba/|laboratornye_raboty)",
    re.IGNORECASE,
)
_INST_NUM_RE = re.compile(r"(?:институт\s*№?\s*|№\s*)(\d{1,2})\b", re.IGNORECASE)
_DEPT_CODE_FROM_TEXT_RE = re.compile(
    r"(?:kaf|кафедр[аы]?(?:\s|№\s*)|staff[-_]|files[-_]|/|(?:\s|№\s*))"
    r"(120[1-6]|[1-9]\d{2}|[iи][-_]?1[1-5])(?=\b|_)",
    re.IGNORECASE,
)
_DEPT_URL_CODE_RE = re.compile(r"(\d{3})_book|staff-(\d{3}|i\d{1,2})|files-(\d{3})", re.IGNORECASE)


def _institute_number_from(slug: str, title: str) -> int | None:
    low_slug = str(slug or "").strip().lower()
    if low_slug in KNOWN_INSTITUTE_SLUGS:
        return KNOWN_INSTITUTE_SLUGS[low_slug]
    match = _INST_NUM_RE.search(str(title or ""))
    if match:
        num = int(match.group(1))
        if 1 <= num <= 30:
            return num
    if "передов" in str(title or "").lower() or "пиш" in str(title or "").lower():
        return 14
    return None


def parse_institutes_html(
    html: str,
    *,
    base_url: str = INSTITUTES_URL,
) -> list[dict[str, Any]]:
    """Извлекает список институтов и новых подразделений со страниц `mai.ru`."""
    if not str(html or "").strip():
        return []
    soup = BeautifulSoup(html, "lxml")
    found: dict[str, dict[str, Any]] = {}
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"] or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = normalize_fetch_url(urljoin(base_url, href))
        parts = urlsplit(abs_url)
        host = (parts.hostname or "").lower()
        if host != "institutes.mai.ru":
            continue
        segs = [s for s in (parts.path or "").split("/") if s]
        if len(segs) != 1:
            continue
        slug = segs[0].lower()
        if slug in _NON_INSTITUTE_SLUGS:
            continue
        title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        norm_url = canonicalize_url(abs_url, keep_trailing_slash=True)
        if not norm_url:
            continue
        inst_num = _institute_number_from(slug, title)
        existing = found.get(slug)
        if existing is None:
            found[slug] = {
                "slug": slug,
                "institute_number": inst_num,
                "title": title[:200] or slug,
                "url": norm_url,
                "is_known": slug in KNOWN_INSTITUTE_SLUGS,
            }
        elif title and existing["title"] == slug:
            existing["title"] = title[:200]
            if existing["institute_number"] is None and inst_num is not None:
                existing["institute_number"] = inst_num
        elif existing["institute_number"] is None and inst_num is not None:
            existing["institute_number"] = inst_num
    return sorted(
        found.values(),
        key=lambda item: (item["institute_number"] or 999, item["slug"]),
    )


def classify_sitemap_urls(locations: list[str]) -> dict[str, list[str]]:
    """Группирует URL `institutes.mai.ru/sitemap.xml` по учебным/кафедральным категориям."""
    book_urls: list[str] = []
    files_urls: list[str] = []
    library_urls: list[str] = []
    staff_urls: list[str] = []
    edu_urls: list[str] = []
    seen: set[str] = set()

    for raw in locations or []:
        norm = normalize_fetch_url(str(raw or "").strip())
        if not norm or norm in seen:
            continue
        seen.add(norm)
        low = norm.lower()
        if "_book" in low or "_books" in low:
            book_urls.append(norm)
        elif "/files" in low:
            files_urls.append(norm)
        elif "library" in low:
            library_urls.append(norm)
        elif "staff" in low:
            staff_urls.append(norm)
        elif any(
            marker in low
            for marker in ("/edu/", "/study/", "/laba/", "laboratornye_raboty", "/lab-")
        ):
            edu_urls.append(norm)

    return {
        "book_urls": sorted(book_urls),
        "files_urls": sorted(files_urls),
        "library_urls": sorted(library_urls),
        "staff_urls": sorted(staff_urls),
        "edu_urls": sorted(edu_urls),
    }


def extract_external_department_sites(
    html: str, *, base_url: str = INSTITUTES_URL
) -> list[str]:
    """Ищет ссылки на внешние сайты кафедр (например, `mai904.ru`, `strela.mai.ru`)."""
    if not str(html or "").strip():
        return []
    soup = BeautifulSoup(html, "lxml")
    sites: list[str] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"] or "").strip()
        if not href.lower().startswith(("http://", "https://")):
            continue
        abs_url = normalize_fetch_url(urljoin(base_url, href))
        parts = urlsplit(abs_url)
        host = (parts.hostname or "").lower()
        if not host or host in _NOISE_EXTERNAL_HOSTS:
            continue
        text = anchor.get_text(" ", strip=True).lower()
        if (
            host.endswith(".mai.ru")
            or "mai" in host
            or "кафедр" in text
            or "лаборатор" in text
            or "учеб" in text
        ):
            root = f"{parts.scheme}://{parts.netloc}/"
            if root not in seen:
                seen.add(root)
                sites.append(root)
    return sorted(sites)


def extract_department_code_from_source(source: dict[str, Any]) -> str | None:
    """Извлекает код кафедры (`309`, `904`, `И-11`) из метаданных `web_sources`."""
    cfg = source.get("config_json") or {}
    explicit = str(cfg.get("department_code") or "").strip()
    if explicit:
        return explicit.upper()
    parts = [
        str(source.get("base_url") or ""),
        str(source.get("name") or ""),
        " ".join(str(u) for u in (cfg.get("seed_urls") or [])),
    ]
    joined = " ".join(parts)
    m = _DEPT_CODE_FROM_TEXT_RE.search(joined)
    if m:
        val = m.group(1).upper()
        if val.startswith(("I", "И")):
            digits = re.sub(r"\D", "", val)
            return f"И-{int(digits)}" if digits else None
        return val
    m2 = re.search(r"mai(\d{3})\.ru", joined, re.IGNORECASE)
    if m2:
        return m2.group(1)
    return None


def _matches_dept_code(url: str, code: str) -> bool:
    clean_code = str(code or "").strip().lower()
    if not clean_code:
        return False
    norm_code = clean_code.replace("и-", "i")
    pat = re.compile(
        rf"(?:^|[/\-_])(?:staff[-_]?|files[-_]?|kaf)?{re.escape(norm_code)}"
        rf"(?:$|[/\-_]|_book|_books|-staff|-library)",
        re.IGNORECASE,
    )
    return bool(pat.search(urlsplit(url).path.lower()))


def _replacement_priority(url: str) -> tuple[int, str]:
    low = url.lower()
    if "_book" in low or "_books" in low or "library" in low or "/files" in low:
        return (0, low)
    if "/edu" in low or "/study" in low or "laboratorn" in low:
        return (1, low)
    if re.search(r"/\d{3}/?$", low):
        return (2, low)
    if "staff" in low:
        return (3, low)
    return (4, low)


def find_department_replacement_url(
    dept_code: str,
    settings: Settings,
    *,
    client: httpx.Client | None = None,
) -> str | None:
    """Ищет живой replacement URL кафедры по коду на `mai.ru` и в `sitemap.xml`."""
    code = str(dept_code or "").strip()
    if not code:
        return None

    own_client = client is None
    active_client = client or make_client(settings, verify=True)
    candidates: list[str] = []
    try:
        sitemap_page = fetch_page(
            active_client, SITEMAP_URL, settings, retries=1, allow_http_fallback=False
        )
        if sitemap_page and sitemap_page.html:
            for loc in parse_sitemap_locations(sitemap_page.html):
                norm = normalize_fetch_url(loc)
                if norm and _matches_dept_code(norm, code):
                    candidates.append(norm)

        inst_page = fetch_page(
            active_client, INSTITUTES_URL, settings, retries=1, allow_http_fallback=False
        )
        if inst_page and inst_page.soup:
            for anchor in inst_page.soup.find_all("a", href=True):
                abs_url = normalize_fetch_url(urljoin(INSTITUTES_URL, anchor["href"]))
                if abs_url and _matches_dept_code(abs_url, code) and abs_url not in candidates:
                    candidates.append(abs_url)

        candidates = sorted(dict.fromkeys(candidates), key=_replacement_priority)
        for cand in candidates[:10]:
            check = fetch_page(
                active_client, cand, settings, retries=1, allow_http_fallback=True
            )
            if check is not None and check.status == 200:
                return check.final_url or cand
        return None
    finally:
        if own_client:
            active_client.close()


def discover_mai_structure(
    settings: Settings,
    *,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Сканирует структуру МАИ (`institutes/`, `sveden/struct/`, `sitemap.xml`)."""
    own_client = client is None
    active_client = client or make_client(settings, verify=True)
    institutes_by_slug: dict[str, dict[str, Any]] = {}
    external_sites: set[str] = set()
    sitemap_locs: list[str] = []
    errors: list[str] = []

    try:
        for url in (INSTITUTES_URL, SVEDEN_STRUCT_URL):
            page = fetch_page(active_client, url, settings, retries=1)
            if page is None or not page.html:
                errors.append(f"unavailable:{url}")
                continue
            for item in parse_institutes_html(page.html, base_url=page.final_url or url):
                institutes_by_slug.setdefault(item["slug"], item)
            for ext_site in extract_external_department_sites(
                page.html, base_url=page.final_url or url
            ):
                external_sites.add(ext_site)

        sm_page = fetch_page(active_client, SITEMAP_URL, settings, retries=1)
        if sm_page and sm_page.html:
            sitemap_locs = parse_sitemap_locations(sm_page.html)
        else:
            errors.append(f"unavailable:{SITEMAP_URL}")
    finally:
        if own_client:
            active_client.close()

    grouped = classify_sitemap_urls(sitemap_locs)
    institutes = sorted(
        institutes_by_slug.values(),
        key=lambda item: (item["institute_number"] or 999, item["slug"]),
    )
    new_units = [item for item in institutes if not item["is_known"]]

    return {
        "institutes": institutes,
        "institutes_count": len(institutes),
        "new_units": new_units,
        "external_department_sites": sorted(external_sites),
        **grouped,
        "sitemap_total": len(sitemap_locs),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mai_structure_discovery",
        description="Поиск институтов, *_book/files/library/staff и сайтов кафедр МАИ",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Только разведка и печать JSON-отчёта без записи в БД",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    report = discover_mai_structure(settings)
    report["dry_run"] = bool(args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


__all__ = [
    "INSTITUTES_URL",
    "KNOWN_INSTITUTE_SLUGS",
    "SITEMAP_URL",
    "SLUG_TO_INSTITUTE",
    "SVEDEN_STRUCT_URL",
    "classify_sitemap_urls",
    "discover_mai_structure",
    "extract_department_code_from_source",
    "extract_external_department_sites",
    "find_department_replacement_url",
    "main",
    "parse_institutes_html",
]

if __name__ == "__main__":
    raise SystemExit(main())
