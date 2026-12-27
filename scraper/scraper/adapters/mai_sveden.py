"""Быстрое обогащение БД из открытых HTML-справочников МАИ (Фаза 7D-1).

Три лёгких синхронизатора (без PDF и без LLM):

1. `sync_mai_staff` — 70 страниц `institutes.mai.ru/staff-*` из `sitemap.xml`:
   сопоставляет `ppc.php?guid=` с `teachers.schedule_guid`, заполняет пустые
   `teachers.department_id` и уточняет названия кафедр-заглушек («Кафедра 915» →
   «Физика») по страницам кафедр.
2. `sync_sveden_employees` — одна страница `mai.ru/sveden/employees/` (1 705 строк):
   строго по полному ФИО обогащает `teachers.subjects_json` (дисциплины) и
   `bio_raw` (должность). `academic_degree` НЕ трогает (там почти пусто).
3. `sync_sveden_programs` — одна страница `mai.ru/sveden/education/obrazovanie_5/`
   (1 960 программ): метаданные и прямые ссылки на PDF (`EP_*`, `Annotations_*`,
   `Description_*`, `EGr_*`) в таблицу `study_programs`. PDF не скачиваются.

Сетевые запросы идут вне транзакций БД: сначала собираем данные в память,
затем одной короткой транзакцией пишем в PostgreSQL.
"""
from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .. import tls_ca
from ..ssrf import install_ssrf_pinning
from ..db import session
from ..logging_setup import get_logger
from ..settings import Settings

logger = get_logger("mai_sveden")

SITEMAP_URL = "https://institutes.mai.ru/sitemap.xml"
EMPLOYEES_URL = "https://mai.ru/sveden/employees/"
PROGRAMS_URL = "https://mai.ru/sveden/education/obrazovanie_5/"

#: Шифр кафедры из URL staff-страницы: `staff-915`, `staff-i11`, `307-staff`, `staff2`.
_STAFF_CODE_RE = re.compile(r"staff[-_]?([0-9]{2,4}|[iI]-?\d{1,2})", re.IGNORECASE)
#: Заголовок страницы кафедры: `Кафедра 915 «Физика»`.
_DEPARTMENT_H1_RE = re.compile(r"^Кафедра\s+(?P<code>[^\s«]+)\s*«(?P<name>.+)»")
_GUID_RE = re.compile(r"guid=([0-9a-fA-F-]{36})")
#: Типы PDF-ссылок sveden-программы → поля `study_programs`.
_PROGRAM_LINK_KINDS = (
    ("Description_", "description_url"),
    ("Annotations_", "annotations_urls"),
    ("EP_", "curriculum_urls"),
    ("EGr_", "schedule_graph_url"),
)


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
    """HTTP-клиент МАИ: свой User-Agent, объединённый CA-бандл (certifi + Минцифры).

    Пакет E: раньше здесь стоял `verify=False` из-за цепочки Минцифры — теперь
    TLS-проверка включена (`tls_ca.verify_value`), `mai.ru` валидируется.
    """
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
    """URL staff-страниц из `sitemap.xml` (70 штук)."""
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sitemap_html)
    return [url.strip() for url in urls if "staff" in url.lower()]


def _department_code(staff_url: str) -> str | None:
    """`.../staff-915/` → `915`, `.../staff-i11/` → `И-11`, `.../307-staff/` → `307`."""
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
    """`.../staff-915/` -> `.../915/` (корректно с `urlsplit`/`urljoin` и без хвостового `/`)."""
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


def parse_department_name(html: str) -> str | None:
    """Название кафедры из `Кафедра 915 «Физика»` (h1/h2/title)."""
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


def parse_staff_rows(html: str) -> list[dict[str, str]]:
    """Строки staff-страницы: `guid`, `full_name`, `row_text` (должность/степень)."""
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



def sync_mai_staff(
    settings: Settings,
    *,
    delay: tuple[float, float] = (0.3, 0.5),
    dry_run: bool = False,
    limit_pages: int = 0,
) -> dict:
    """Синхронизация 70 staff-страниц: кафедры преподавателей + названия кафедр."""
    from sqlalchemy import text

    stats = SvedenStats()
    staff_rows: dict[str, dict[str, str]] = {}
    department_pages: dict[str, str] = {}  # код кафедры → URL её страницы
    errors: list[str] = []

    # Коды кафедр-заглушек читаем ОДНОЙ короткой транзакцией до сети (правило
    # проекта: не держать сессию БД во время HTTP). Названия нужны только им.
    with session() as db:
        stub_codes = {
            str(code)
            for code in db.execute(
                text("SELECT code FROM departments WHERE name = 'Кафедра ' || code")
            ).scalars()
        }

    with _client(settings) as client:
        sitemap = _get(client, SITEMAP_URL)
        pages = _staff_pages(sitemap)
        if limit_pages:
            pages = pages[:limit_pages]
        stats.pages = len(pages)
        logger.info("staff-страниц в sitemap: %s", len(pages))

        # Прямые страницы кафедр из sitemap: `/engineering/915/`, `/control/313/`.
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
                html = _get(client, url)
            except Exception as exc:  # noqa: BLE001 — одна страница не рвёт прогон
                errors.append(f"{url}: {type(exc).__name__}")
                _pause(delay)
                continue
            rows = parse_staff_rows(html)
            stats.rows += len(rows)
            for row in rows:
                row["department_code"] = code or ""
                staff_rows.setdefault(row["guid"], row)
            _pause(delay)

        department_names: dict[str, str] = {}
        for code, page_url in department_pages.items():
            try:
                html = _get(client, page_url)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{page_url}: {type(exc).__name__}")
                _pause(delay)
                continue
            name = parse_department_name(html)
            if name:
                department_names[code] = name
            _pause(delay)

    # --- Короткая транзакция: только запись, без сети ---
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



def normalize_person_name(value: str | None) -> str:
    """ФИО для строгого сравнения: lower, ё→е, без точек, единичные пробелы."""
    text = str(value or "").replace("ё", "е").replace("Ё", "Е").lower()
    text = re.sub(r"[.,]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _subjects_from_cell(value: str) -> list[str]:
    """«Динамика и прочность, Двигательные установки…» → список дисциплин."""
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


def parse_employees_table(html: str) -> list[dict[str, object]]:
    """Строки таблицы `sveden/employees`: ФИО, должность, дисциплины."""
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


def sync_sveden_employees(settings: Settings, *, dry_run: bool = False) -> dict:
    """`sveden/employees`: дисциплины в `subjects_json` и должность в `bio_raw`.

    Сопоставление — строго по полному ФИО. Если в `teachers` несколько человек
    с одинаковым ФИО (`ambiguous`), запись пропускается: однофамильцев не склеиваем.
    `academic_degree` не перезаписывается.
    """
    from sqlalchemy import text

    stats = SvedenStats()
    with _client(settings) as client:
        html = _get(client, EMPLOYEES_URL)
    rows = parse_employees_table(html)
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
    """Название программы без лишних кавычек из HTML-ячейки."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace('""', '"')
    if text.startswith('"'):
        text = text[1:]
    if text.endswith('"'):
        text = text[:-1]
    return text.strip()


def _absolute_link(href: str | None) -> str | None:
    """PDF-ссылка `files.mai.ru/...` → абсолютный URL; мусор (`”ссылка”`) → None."""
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


def parse_programs_table(html: str) -> list[dict]:
    """Строки таблицы программ `obrazovanie_5`: код, название, уровень, форма, PDF-ссылки."""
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
                    elif field_name == "curriculum_urls":
                        if url not in curriculum_urls:
                            curriculum_urls.append(url)
                    elif field_name == "annotations_urls":
                        if url not in annotations_urls:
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


def sync_sveden_programs(settings: Settings, *, dry_run: bool = False) -> dict:
    """`sveden/education/obrazovanie_5`: 1 960 программ → `study_programs` (без PDF)."""
    from sqlalchemy import text

    stats = SvedenStats()
    with _client(settings) as client:
        html = _get(client, PROGRAMS_URL)
    programs = parse_programs_table(html)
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

