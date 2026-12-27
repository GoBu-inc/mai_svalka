"""Парсеры и синхронизаторы `sveden/employees` и `sveden/education/obrazovanie_5`."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ...db import session
from ...logging_setup import get_logger
from ...settings import Settings
from .staff import SvedenStats, _client, _facade_attr, _get

logger = get_logger("mai_sveden")

EMPLOYEES_URL = "https://mai.ru/sveden/employees/"
PROGRAMS_URL = "https://mai.ru/sveden/education/obrazovanie_5/"

_PROGRAM_LINK_KINDS = (
    ("Description_", "description_url"),
    ("Annotations_", "annotations_urls"),
    ("EP_", "curriculum_urls"),
    ("EGr_", "schedule_graph_url"),
)


def normalize_person_name(value: str | None) -> str:
    """ФИО для строгого сравнения: lower, ё→е, без точек, единичные пробелы."""
    text = str(value or "").replace("ё", "е").replace("Ё", "Е").lower()
    text = re.sub(r"[.,]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _subjects_from_cell(value: str) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in re.split(r"[,;]", str(value or "")):
        name = re.sub(r"\s+", " ", item).strip(" .;")
        key = normalize_person_name(name)
        if not 3 <= len(name) <= 120 or key in seen:
            continue
        if key in {"не применимо", "нет", "не указано"}:
            continue
        seen.add(key)
        result.append(name)
    return result


class SvedenEmployeesParser:
    """Парсер и синхронизатор `mai.ru/sveden/employees/`."""

    @staticmethod
    def parse_table(html: str) -> list[dict[str, object]]:
        soup = BeautifulSoup(html, "html.parser")
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not headers or "фио" not in headers[0]:
                continue
            rows: list[dict[str, object]] = []
            for row in table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in row.find_all("td")]
                if len(cells) < 3 or not cells[0]:
                    continue
                rows.append(
                    {
                        "full_name": cells[0],
                        "position": cells[1],
                        "subjects": _subjects_from_cell(cells[2]),
                    }
                )
            if rows:
                return rows
        return []

    @classmethod
    def sync(cls, settings: Settings, *, dry_run: bool = False) -> dict:
        from sqlalchemy import text

        stats = SvedenStats()
        client_fn = _facade_attr("_client", _client)
        get_fn = _facade_attr("_get", _get)
        with client_fn(settings) as client:
            html = get_fn(client, EMPLOYEES_URL)
        rows = cls.parse_table(html)
        stats.rows = len(rows)
        logger.info("sveden/employees: строк-сотрудников %s", len(rows))

        with session() as db:
            teacher_rows = db.execute(
                text("SELECT id, full_name, subjects_json, bio_raw FROM teachers")
            ).all()
            by_name: dict[str, list[dict]] = {}
            for row in teacher_rows:
                key = normalize_person_name(row.full_name)
                if not key:
                    continue
                by_name.setdefault(key, []).append(
                    {
                        "id": int(row.id),
                        "subjects": list(row.subjects_json or []),
                        "bio_raw": str(row.bio_raw or ""),
                    }
                )

            for employee in rows:
                key = normalize_person_name(str(employee["full_name"]))
                matches = by_name.get(key) or []
                if not matches:
                    stats.skipped += 1
                    continue
                if len(matches) > 1:
                    stats.ambiguous += 1
                    continue
                stats.matched += 1
                teacher = matches[0]

                changed = False
                existing_subjects = [str(item) for item in teacher["subjects"]]
                existing_keys = {normalize_person_name(item) for item in existing_subjects}
                merged = list(existing_subjects)
                for subject in employee["subjects"]:  # type: ignore[union-attr]
                    if normalize_person_name(subject) in existing_keys:
                        continue
                    existing_keys.add(normalize_person_name(subject))
                    merged.append(subject)
                if merged != existing_subjects:
                    changed = True
                    stats.extra["subjects_enriched"] = stats.extra.get("subjects_enriched", 0) + 1

                bio = teacher["bio_raw"].strip()
                new_bio = bio
                position = str(employee.get("position") or "").strip()
                if not bio and position:
                    new_bio = f"Должность: {position}"[:1000]
                    stats.extra["bio_enriched"] = stats.extra.get("bio_enriched", 0) + 1
                    changed = True

                if not changed:
                    stats.skipped += 1
                    continue
                if not dry_run:
                    db.execute(
                        text(
                            "UPDATE teachers SET subjects_json = CAST(:subjects AS jsonb), "
                            "bio_raw = :bio, updated_at = now() WHERE id = :id"
                        ),
                        {
                            "subjects": json.dumps(merged[:40], ensure_ascii=False),
                            "bio": new_bio,
                            "id": teacher["id"],
                        },
                    )
                stats.updated += 1

        return stats.as_dict()


def _clean_program_name(value: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip().replace('""', '"')
    if text.startswith('"'):
        text = text[1:]
    if text.endswith('"'):
        text = text[:-1]
    return text.strip()


def _absolute_link(href: str | None) -> str | None:
    value = str(href or "").strip().strip("«»\"'")
    if not value or value.lower().endswith(".sig"):
        return None
    if value.startswith("//"):
        return f"https:{value}"
    if value.startswith("http://") or value.startswith("https://"):
        return value
    if value.startswith("files.mai.ru/"):
        return f"https://{value}"
    if value.startswith("/"):
        return f"https://files.mai.ru{value}"
    return None


class SvedenProgramsParser:
    """Парсер и синхронизатор образовательных программ `sveden/education/obrazovanie_5/`."""

    @staticmethod
    def parse_table(html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not headers or headers[0] != "код":
                continue
            programs: list[dict] = []
            for row in table.find_all("tr"):
                cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
                if len(cells) < 4:
                    continue
                code = cells[0].replace("\ufeff", "").strip()
                name = _clean_program_name(cells[1])
                level = cells[2].strip()
                form = cells[3].strip()
                if not re.match(r"^\d{2}\.\d{2}\.\d{2}$", code) or not name or not level:
                    continue

                description_url: str | None = None
                curriculum_urls: list[str] = []
                annotations_urls: list[str] = []
                schedule_graph_url: str | None = None
                for anchor in row.find_all("a", href=True):
                    url = _absolute_link(anchor.get("href"))
                    if not url:
                        continue
                    for marker, field_name in _PROGRAM_LINK_KINDS:
                        if f"/{marker}" not in url:
                            continue
                        if field_name == "description_url":
                            description_url = description_url or url
                        elif field_name == "curriculum_urls" and url not in curriculum_urls:
                            curriculum_urls.append(url)
                        elif field_name == "annotations_urls" and url not in annotations_urls:
                            annotations_urls.append(url)
                        elif field_name == "schedule_graph_url":
                            schedule_graph_url = schedule_graph_url or url
                        break

                programs.append(
                    {
                        "code": code[:20],
                        "name": name[:400],
                        "level": level[:120],
                        "form": form[:60],
                        "description_url": description_url,
                        "curriculum_urls": curriculum_urls,
                        "annotations_urls": annotations_urls,
                        "schedule_graph_url": schedule_graph_url,
                    }
                )
            return programs
        return []

    @classmethod
    def sync(cls, settings: Settings, *, dry_run: bool = False) -> dict:
        from sqlalchemy import text

        stats = SvedenStats()
        client_fn = _facade_attr("_client", _client)
        get_fn = _facade_attr("_get", _get)
        with client_fn(settings) as client:
            html = get_fn(client, PROGRAMS_URL)
        programs = cls.parse_table(html)
        stats.rows = len(programs)
        logger.info("obrazovanie_5: программ в таблице %s", len(programs))

        if not programs or dry_run:
            stats.updated = 0 if dry_run else stats.updated
            stats.extra["parsed"] = len(programs)
            return stats.as_dict()

        upsert_sql = text(
            """
            INSERT INTO study_programs (
                code, name, level, form, description_url,
                curriculum_urls, annotations_urls, schedule_graph_url, updated_at
            )
            VALUES (
                :code, :name, :level, :form, :description_url,
                CAST(:curriculum AS jsonb), CAST(:annotations AS jsonb), :schedule_graph_url, now()
            )
            ON CONFLICT (code, name, level, form) DO UPDATE SET
                description_url = COALESCE(study_programs.description_url, EXCLUDED.description_url),
                curriculum_urls = (
                    SELECT COALESCE(jsonb_agg(DISTINCT elem), '[]'::jsonb)
                    FROM jsonb_array_elements_text(
                        study_programs.curriculum_urls || EXCLUDED.curriculum_urls
                    ) AS elem
                ),
                annotations_urls = (
                    SELECT COALESCE(jsonb_agg(DISTINCT elem), '[]'::jsonb)
                    FROM jsonb_array_elements_text(
                        study_programs.annotations_urls || EXCLUDED.annotations_urls
                    ) AS elem
                ),
                schedule_graph_url = COALESCE(
                    study_programs.schedule_graph_url, EXCLUDED.schedule_graph_url
                ),
                updated_at = now()
            RETURNING (xmax = 0) AS inserted
            """
        )
        with session() as db:
            for program in programs:
                row = db.execute(
                    upsert_sql,
                    {
                        **program,
                        "curriculum": json.dumps(program["curriculum_urls"], ensure_ascii=False),
                        "annotations": json.dumps(program["annotations_urls"], ensure_ascii=False),
                    },
                ).first()
                if row is not None and row[0]:
                    stats.created += 1
                else:
                    stats.updated += 1
        stats.extra["parsed"] = len(programs)
        return stats.as_dict()


def parse_employees_table(html: str) -> list[dict[str, object]]:
    return SvedenEmployeesParser.parse_table(html)


def sync_sveden_employees(settings: Settings, *, dry_run: bool = False) -> dict:
    return SvedenEmployeesParser.sync(settings, dry_run=dry_run)


def parse_programs_table(html: str) -> list[dict]:
    return SvedenProgramsParser.parse_table(html)


def sync_sveden_programs(settings: Settings, *, dry_run: bool = False) -> dict:
    return SvedenProgramsParser.sync(settings, dry_run=dry_run)
