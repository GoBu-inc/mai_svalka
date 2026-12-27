"""Синхронизатор staff-страниц институтов МАИ (кафедры и преподаватели)."""
from __future__ import annotations

import random
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ... import tls_ca
from ...db import session
from ...logging_setup import get_logger
from ...settings import Settings
from ...ssrf import install_ssrf_pinning

logger = get_logger("mai_sveden")

SITEMAP_URL = "https://institutes.mai.ru/sitemap.xml"

_STAFF_CODE_RE = re.compile(r"staff[-_]?([0-9]{2,4}|[iI]-?\d{1,2})", re.IGNORECASE)
_DEPARTMENT_H1_RE = re.compile(r"^Кафедра\s+(?P<code>[^\s«]+)\s*«(?P<name>.+)»")
_GUID_RE = re.compile(r"guid=([0-9a-fA-F-]{36})")


def _facade_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("scraper.adapters.mai_sveden")
    return getattr(facade, name, default) if facade is not None else default


@dataclass(slots=True)
class SvedenStats:
    """Сводка одного синхронизатора (печатается JSON-ом в CLI)."""

    pages: int = 0
    rows: int = 0
    matched: int = 0
    ambiguous: int = 0
    updated: int = 0
    created: int = 0
    skipped: int = 0
    extra: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "pages": self.pages,
            "rows": self.rows,
            "matched": self.matched,
            "ambiguous": self.ambiguous,
            "updated": self.updated,
            "created": self.created,
            "skipped": self.skipped,
            **self.extra,
        }


def _client(settings: Settings) -> httpx.Client:
    """HTTP-клиент МАИ с объединённым CA-бандлом (certifi + Минцифры)."""
    return install_ssrf_pinning(
        httpx.Client(
            timeout=max(settings.http_timeout, 30.0),
            verify=tls_ca.verify_value(True),
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent},
        )
    )


def _pause(delay: tuple[float, float]) -> None:
    low, high = delay
    time.sleep(max(0.0, random.uniform(min(low, high), max(low, high))))


def _get(client: httpx.Client, url: str) -> str:
    response = client.get(url)
    response.raise_for_status()
    return response.text


def _staff_pages(sitemap_html: str) -> list[str]:
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sitemap_html)
    return [url.strip() for url in urls if "staff" in url.lower()]


def _department_code(staff_url: str) -> str | None:
    segments = [part for part in staff_url.split("/") if part]
    if not segments:
        return None
    segment = segments[-1]
    lowered = segment.lower()
    if lowered.endswith("staff") or lowered.endswith("-staff"):
        head = re.split(r"[-_]", segment)[0]
        return head if head.isdigit() else None
    match = re.search(r"staff[-_]?([0-9]{2,4}[a-zA-Zа-яА-Я]?|[iI]-?\d{1,2})", segment)
    if not match:
        return None
    value = match.group(1)
    if value[0] in "iI":
        digits = re.sub(r"\D", "", value)
        return f"И-{int(digits)}" if digits else None
    return value.upper()


def _department_page_url(staff_url: str) -> str | None:
    parts = urlsplit(str(staff_url or "").strip())
    if not parts.scheme or not parts.netloc:
        return None
    segments = [part for part in (parts.path or "").split("/") if part]
    if not segments:
        return None
    segment = segments[-1]
    lowered = segment.lower()
    if lowered.endswith("staff") or lowered.endswith("-staff"):
        slug = re.split(r"[-_]", segment)[0]
    else:
        match = re.search(r"staff[-_]?(.+)$", segment, re.IGNORECASE)
        slug = match.group(1) if match else ""
    if not slug:
        return None
    parent_path = "/" + "/".join(segments[:-1]) + ("/" if len(segments) > 1 else "")
    base = f"{parts.scheme}://{parts.netloc}{parent_path}"
    return urljoin(base, f"{slug}/")


class MaiStaffSyncer:
    """Парсер и синхронизатор 70 страниц `institutes.mai.ru/staff-*`."""

    @staticmethod
    def parse_department_name(html: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        candidates: list[str] = [tag.get_text(" ", strip=True) for tag in soup.find_all(["h1", "h2"])]
        if soup.title:
            candidates.append(soup.title.get_text(" ", strip=True))
        for text in candidates:
            match = _DEPARTMENT_H1_RE.match(re.sub(r"\s+", " ", text).strip())
            if not match:
                continue
            name = match.group("name").strip(" «»\"'")
            if name:
                return name
        return None

    @staticmethod
    def parse_staff_rows(html: str) -> list[dict[str, str]]:
        soup = BeautifulSoup(html, "html.parser")
        result: list[dict[str, str]] = []
        seen: set[str] = set()
        for anchor in soup.select("a[href*='ppc.php?guid=']"):
            match = _GUID_RE.search(anchor.get("href") or "")
            if not match:
                continue
            guid = match.group(1).lower()
            full_name = anchor.get_text(" ", strip=True)
            if not full_name or guid in seen:
                continue
            seen.add(guid)
            parent = anchor.find_parent("tr") or anchor.find_parent(["li", "div", "p"])
            row_text = parent.get_text(" ", strip=True) if parent else full_name
            result.append({"guid": guid, "full_name": full_name, "row_text": row_text[:400]})
        return result

    @classmethod
    def sync(
        cls,
        settings: Settings,
        *,
        delay: tuple[float, float] = (0.3, 0.5),
        dry_run: bool = False,
        limit_pages: int = 0,
    ) -> dict:
        from sqlalchemy import text

        stats = SvedenStats()
        staff_rows: dict[str, dict[str, str]] = {}
        department_pages: dict[str, str] = {}
        errors: list[str] = []

        with session() as db:
            stub_codes = {
                str(code)
                for code in db.execute(
                    text("SELECT code FROM departments WHERE name = 'Кафедра ' || code")
                ).scalars()
            }

        client_fn = _facade_attr("_client", _client)
        get_fn = _facade_attr("_get", _get)
        with client_fn(settings) as client:
            sitemap = get_fn(client, SITEMAP_URL)
            pages = _staff_pages(sitemap)
            if limit_pages:
                pages = pages[:limit_pages]
            stats.pages = len(pages)
            logger.info("staff-страниц в sitemap: %s", len(pages))

            for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sitemap):
                segments = [part for part in loc.split("/") if part]
                if len(segments) >= 2 and segments[-1] in stub_codes:
                    department_pages.setdefault(segments[-1], loc)

            for url in pages:
                code = _department_code(url)
                if code and code in stub_codes:
                    page_url = _department_page_url(url)
                    if page_url:
                        department_pages.setdefault(code, page_url)
                try:
                    html = get_fn(client, url)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{url}: {type(exc).__name__}")
                    _pause(delay)
                    continue
                rows = cls.parse_staff_rows(html)
                stats.rows += len(rows)
                for row in rows:
                    row["department_code"] = code or ""
                    staff_rows.setdefault(row["guid"], row)
                _pause(delay)

            department_names: dict[str, str] = {}
            for code, page_url in department_pages.items():
                try:
                    html = get_fn(client, page_url)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{page_url}: {type(exc).__name__}")
                    _pause(delay)
                    continue
                name = cls.parse_department_name(html)
                if name:
                    department_names[code] = name
                _pause(delay)

        with session() as db:
            department_rows = db.execute(text("SELECT id, code, name FROM departments")).all()
            dept_by_code = {str(row.code): (int(row.id), str(row.name)) for row in department_rows}
            teacher_rows = db.execute(
                text(
                    "SELECT id, schedule_guid, department_id FROM teachers "
                    "WHERE schedule_guid IS NOT NULL"
                )
            ).all()
            teacher_by_guid = {
                str(row.schedule_guid).lower(): (int(row.id), row.department_id)
                for row in teacher_rows
            }

            for guid, info in staff_rows.items():
                teacher = teacher_by_guid.get(guid)
                if teacher is None:
                    stats.skipped += 1
                    continue
                stats.matched += 1
                teacher_id, current_department = teacher
                department = dept_by_code.get(info.get("department_code") or "")
                if department is None or current_department is not None:
                    continue
                if not dry_run:
                    db.execute(
                        text(
                            "UPDATE teachers SET department_id = :dep, updated_at = now() "
                            "WHERE id = :id AND department_id IS NULL"
                        ),
                        {"dep": department[0], "id": teacher_id},
                    )
                stats.updated += 1

            for code, name in department_names.items():
                department = dept_by_code.get(code)
                if department is None:
                    continue
                department_id, current_name = department
                stub = f"Кафедра {code}"
                if current_name.strip() != stub or current_name.strip() == name:
                    continue
                if not dry_run:
                    db.execute(
                        text("UPDATE departments SET name = :name WHERE id = :id AND name = :stub"),
                        {"name": name, "id": department_id, "stub": stub},
                    )
                stats.extra["departments_renamed"] = stats.extra.get("departments_renamed", 0) + 1

        stats.extra["staff_rows"] = len(staff_rows)
        stats.extra["departments_resolved"] = len(department_names)
        stats.extra["errors"] = len(errors)
        if errors:
            stats.extra["error_samples"] = errors[:5]  # type: ignore[assignment]
        return stats.as_dict()


def parse_department_name(html: str) -> str | None:
    return MaiStaffSyncer.parse_department_name(html)


def parse_staff_rows(html: str) -> list[dict[str, str]]:
    return MaiStaffSyncer.parse_staff_rows(html)


def sync_mai_staff(
    settings: Settings,
    *,
    delay: tuple[float, float] = (0.3, 0.5),
    dry_run: bool = False,
    limit_pages: int = 0,
) -> dict:
    return MaiStaffSyncer.sync(settings, delay=delay, dry_run=dry_run, limit_pages=limit_pages)
