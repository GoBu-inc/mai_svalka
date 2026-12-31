"""Обогащение преподавателей со страниц `ppc.php?guid=` (Фаза 7D-2).

Страница преподавателя в расписании МАИ (`…/schedule/ppc.php?guid=<UUID>`)
содержит шапку с таблицей `table.data-table`:

```html
<table class="data-table">
  <tr><th rowspan="1">Должность</th><td>доцент</td><td>Кафедра 909</td></tr>
  <tr><th>Ученая степень</th><td colspan="2">Кандидат технических наук</td></tr>
</table>
```

Отсюда берём:

* номер кафедры (`Кафедра NNN`) → `teachers.department_id`
  (кафедра создаётся заглушкой `Кафедра NNN`, как в `repository.ensure_department`);
* учёную степень → пустой `teachers.academic_degree`;
* должности/звание → дополнение `teachers.bio_raw` (существующие строки не затираются).

Особый случай — «Образовательный центр Института № 8» без номера кафедры:
это не ошибка, пишем счётчик `no_dept_center` и идём дальше.

Сетевые запросы выполняются ВНЕ транзакций БД: результаты копятся в памяти и
сбрасываются короткой транзакцией каждые `FLUSH_EVERY` записей.
"""
from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from sqlalchemy.exc import IntegrityError

from .. import tls_ca
from ..db import session
from ..logging_setup import get_logger
from ..settings import Settings
from ..teachers.normalize import normalize_fio

logger = get_logger("mai_ppc")

PPC_URL = "https://mai.ru/education/studies/schedule/ppc.php?guid="

#: Файл-чекпоинт: GUID, уже обработанные прогоном (резюмирование после 403).
DEFAULT_CHECKPOINT = Path("/tmp/mai_ppc_done.txt")

#: Пауза после 403 от nginx МАИ (лимит ~2 запроса/с на IP), с нарастанием.
BLOCK_SLEEP_BASE = 60.0
#: Сколько раз повторяем запрос после 403, прежде чем остановить прогон.
BLOCK_RETRIES = 2
#: Сколько распарсенных записей накапливать до короткой транзакции записи.
FLUSH_EVERY = 100

_DEGREE_MARKERS = ("ученая степень", "учёная степень")
_TITLE_MARKERS = ("ученое звание", "учёное звание")
_POSITION_MARKERS = ("должность",)
_DEPARTMENT_RE = re.compile(r"кафедр[аы]\s*№?\s*(\d{2,4})\b", re.IGNORECASE)
_CENTER_MARKERS = ("образовательный центр",)


class PpcBlocked(RuntimeError):
    """МАИ ответил 403 даже после пауз: прогон нужно остановить (данные сохранены)."""


@dataclass(slots=True)
class PpcInfo:
    """Разобранная шапка страницы преподавателя."""

    full_name: str | None = None
    positions: list[str] = field(default_factory=list)
    department_code: str | None = None
    academic_degree: str | None = None
    academic_title: str | None = None
    center_without_department: bool = False

    @property
    def parsed(self) -> bool:
        return bool(
            self.full_name
            or self.positions
            or self.department_code
            or self.academic_degree
            or self.academic_title
        )


def _squash(value: str | None) -> str:
    return " ".join((value or "").replace("\xa0", " ").split())


def _row_matches(row: str, markers: tuple[str, ...]) -> bool:
    low = row.lower()
    return any(marker in low for marker in markers)


def parse_ppc_page(html: str) -> PpcInfo:
    """Разобрать шапку `ppc.php`: ФИО, кафедра, степень, звание, должности."""
    info = PpcInfo()
    soup = BeautifulSoup(html, "lxml")

    heading = soup.select_one("h1")
    if heading is not None:
        info.full_name = _squash(heading.get_text(" ", strip=True)) or None

    header_table = None
    for table in soup.select("table.data-table"):
        if any(row.find("th") is not None for row in table.select("tr")):
            header_table = table
            break

    if header_table is not None:
        current_header = ""
        for row in header_table.select("tr"):
            header = row.find("th")
            if header is not None:
                current_header = _squash(header.get_text(" ", strip=True))
            header_text = current_header
            cells = [_squash(cell.get_text(" ", strip=True)) for cell in row.find_all("td")]
            if not cells:
                continue
            if _row_matches(header_text, _DEGREE_MARKERS):
                info.academic_degree = info.academic_degree or " ".join(cells)
                continue
            if _row_matches(header_text, _TITLE_MARKERS):
                info.academic_title = info.academic_title or " ".join(cells)
                continue
            if _row_matches(header_text, _POSITION_MARKERS):
                position = cells[0]
                unit = cells[1] if len(cells) > 1 else ""
                if position and position.lower() != "должность":
                    unit_is_department = bool(unit) and bool(_DEPARTMENT_RE.fullmatch(unit))
                    if unit and not unit_is_department and unit.lower() not in position.lower():
                        info.positions.append(f"{position} ({unit})")
                    else:
                        info.positions.append(position)
                if not info.department_code:
                    for cell in cells:
                        found = _DEPARTMENT_RE.search(cell)
                        if found:
                            info.department_code = found.group(1).upper()
                            break
                continue
            # Строка с неизвестным заголовком: кафедра может прятаться в любом td.
            if not info.department_code:
                for cell in cells:
                    found = _DEPARTMENT_RE.search(cell)
                    if found:
                        info.department_code = found.group(1).upper()
                        break

    if not info.department_code:
        article = soup.select_one("article") or soup.body
        plain = article.get_text(" ", strip=True) if article is not None else ""
        found = _DEPARTMENT_RE.search(plain or "")
        if found:
            info.department_code = found.group(1).upper()
        elif any(marker in (plain or "").lower() for marker in _CENTER_MARKERS):
            info.center_without_department = True
    return info


def _pause(delay: tuple[float, float]) -> None:
    low, high = delay
    time.sleep(max(0.0, random.uniform(min(low, high), max(low, high))))


def _fetch(client: httpx.Client, url: str) -> str:
    """GET с обработкой 403 (пауза 60/120 с), затем `PpcBlocked`."""
    for attempt in range(BLOCK_RETRIES + 1):
        response = client.get(url)
        if response.status_code != 403:
            response.raise_for_status()
            return response.text
        wait = BLOCK_SLEEP_BASE * (attempt + 1)
        logger.warning(
            "ppc.php: 403 от МАИ (попытка %d/%d) — пауза %.0f c",
            attempt + 1,
            BLOCK_RETRIES + 1,
            wait,
        )
        time.sleep(wait)
    raise PpcBlocked(url)


def _load_checkpoint(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        return {
            line.strip().lower()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    except OSError:
        return set()


def _append_checkpoint(handle, guid: str) -> None:
    handle.write(guid.lower() + "\n")
    handle.flush()


def _institute_by_department_code(code: str) -> int | None:
    """Институт по коду кафедры (нумерация МАИ: `909` → 9, `1101` → 11, `1401` → 14)."""
    if not re.fullmatch(r"\d{3,4}", code or ""):
        return None
    number = int(code[:1]) if len(code) == 3 else int(code[:2])
    return number if (1 <= number <= 12 or number == 14) else None


_INVALID_PPC_HEADINGS = frozenset({"преподаватель", "расписание", "ошибка", "страница не найдена"})


def _canonical_ppc_name(raw_name: str | None) -> tuple[str, str, str] | None:
    """Валидирует и нормализует ФИО из `<h1>` страницы `ppc.php`."""
    cleaned = _squash(raw_name)
    if not cleaned or len(cleaned.split()) < 2 or re.search(r"\d", cleaned):
        return None
    if cleaned.lower() in _INVALID_PPC_HEADINGS:
        return None
    tokens: list[str] = []
    for token in cleaned.split(" "):
        parts = [p[:1] + p[1:].lower() if len(p) > 1 and p.isupper() else p for p in token.split("-")]
        tokens.append("-".join(parts))
    titled = " ".join(tokens)
    parts = normalize_fio(titled)
    if parts is None or len(parts.full_name.split()) < 2:
        return None
    return parts.full_name, parts.surname, parts.normalized_name


def _compose_bio(existing: str, info: PpcInfo) -> str:
    """Дополнить `bio_raw` должностями/званием, не затирая существующий текст."""
    bio = (existing or "").strip()
    additions: list[str] = []
    low = bio.lower()
    if info.positions and "должност" not in low:
        additions.append("Должности: " + "; ".join(dict.fromkeys(info.positions)))
    if info.academic_title and "звание" not in low:
        additions.append("Звание: " + info.academic_title)
    if not additions:
        return bio
    return "\n".join([bio, *additions]).strip()[:20000]


def _flush(records: list[dict], *, dry_run: bool) -> dict[str, int]:
    """Короткая транзакция записи: кафедры + степень + `bio_raw` + официальное ФИО."""
    from sqlalchemy import text

    counters = {
        "dept_filled": 0,
        "degree_filled": 0,
        "bio_filled": 0,
        "name_updated": 0,
        "name_conflicts": 0,
        "dept_missing": 0,
    }
    if dry_run:
        for record in records:
            if record["department_code"] is None:
                counters["dept_missing"] += 1
            if record["academic_degree"] and not record["degree_before"]:
                counters["degree_filled"] += 1
            if record["bio"] != record["bio_before"]:
                counters["bio_filled"] += 1
            if _has_name_discrepancy(record):
                counters["name_updated"] += 1
        return counters

    with session() as db:
        department_rows = db.execute(text("SELECT id, code FROM departments")).all()
        dept_by_code = {str(row.code).upper(): int(row.id) for row in department_rows}
        institute_rows = db.execute(text("SELECT id, number FROM institutes")).all()
        institute_by_number = {int(row.number): int(row.id) for row in institute_rows}

        # Кафедры, которых ещё нет в справочнике, создаём заглушкой «Кафедра NNN».
        missing_codes = {
            record["department_code"]
            for record in records
            if record["department_code"] and record["department_code"] not in dept_by_code
        }
        for code in sorted(missing_codes):
            number = _institute_by_department_code(code)
            institute_id = institute_by_number.get(number) if number else None
            if institute_id is None:
                continue
            inserted = db.execute(
                text(
                    "INSERT INTO departments (code, name, institute_id, created_at) "
                    "VALUES (:code, :name, :inst, now()) "
                    "ON CONFLICT (code) DO NOTHING RETURNING id"
                ),
                {"code": code, "name": f"Кафедра {code}", "inst": institute_id},
            ).first()
            if inserted:
                dept_by_code[code] = int(inserted[0])

        for record in records:
            department_id = dept_by_code.get(record["department_code"] or "")
            if department_id is None:
                counters["dept_missing"] += 1
            final_dept_id = (
                record["department_before"]
                if record["department_before"] is not None
                else department_id
            )
            apply_name = False
            if _has_name_discrepancy(record):
                conflict = db.execute(
                    text(
                        "SELECT 1 FROM teachers "
                        "WHERE id <> :id AND normalized_name = :norm "
                        "  AND department_id IS NOT DISTINCT FROM :dep "
                        "LIMIT 1"
                    ),
                    {
                        "id": record["teacher_id"],
                        "norm": record["official_normalized_name"],
                        "dep": final_dept_id,
                    },
                ).first()
                if conflict is not None:
                    counters["name_conflicts"] += 1
                    logger.warning(
                        "ppc.php: конфликт normalized_name=%r (dept=%s) для id=%s — имя оставлено",
                        record["official_normalized_name"],
                        final_dept_id,
                        record["teacher_id"],
                    )
                else:
                    apply_name = True

            try:
                with db.begin_nested():
                    db.execute(
                        text(
                            "UPDATE teachers "
                            "SET department_id = COALESCE(department_id, :dep), "
                            "    academic_degree = COALESCE(NULLIF(academic_degree, ''), :degree), "
                            "    bio_raw = :bio, "
                            "    full_name = COALESCE(:fn, full_name), "
                            "    surname = COALESCE(:sn, surname), "
                            "    normalized_name = COALESCE(:norm, normalized_name), "
                            "    updated_at = now() "
                            "WHERE id = :id"
                        ),
                        {
                            "dep": department_id,
                            "degree": record["academic_degree"],
                            "bio": record["bio"],
                            "fn": record["official_full_name"] if apply_name else None,
                            "sn": record["official_surname"] if apply_name else None,
                            "norm": record["official_normalized_name"] if apply_name else None,
                            "id": record["teacher_id"],
                        },
                    )
            except IntegrityError:
                if apply_name:
                    counters["name_conflicts"] += 1
                    apply_name = False
                with db.begin_nested():
                    db.execute(
                        text(
                            "UPDATE teachers "
                            "SET academic_degree = COALESCE(NULLIF(academic_degree, ''), :degree), "
                            "    bio_raw = :bio, updated_at = now() "
                            "WHERE id = :id"
                        ),
                        {
                            "degree": record["academic_degree"],
                            "bio": record["bio"],
                            "id": record["teacher_id"],
                        },
                    )

            if department_id is not None and record["department_before"] is None:
                counters["dept_filled"] += 1
            if record["academic_degree"] and not record["degree_before"]:
                counters["degree_filled"] += 1
            if record["bio"] != record["bio_before"]:
                counters["bio_filled"] += 1
            if apply_name:
                counters["name_updated"] += 1
    return counters


def _has_name_discrepancy(record: dict) -> bool:
    off_fn = record.get("official_full_name")
    off_sn = record.get("official_surname")
    off_norm = record.get("official_normalized_name")
    if not off_fn or not off_sn or not off_norm:
        return False
    return (
        off_fn != record.get("full_name_before")
        or off_sn != record.get("surname_before")
        or off_norm != record.get("normalized_name_before")
    )


def sync_mai_ppc(
    settings: Settings,
    *,
    limit: int = 0,
    delay: tuple[float, float] = (1.2, 1.8),
    dry_run: bool = False,
    checkpoint: Path = DEFAULT_CHECKPOINT,
    fresh: bool = False,
    check_names: bool = False,
) -> dict:
    """Обогатить преподавателей с `schedule_guid` кафедрой, степенью, должностью и ФИО.

    Цель — все, у кого `schedule_guid IS NOT NULL` и пуста кафедра/степень,
    есть латинские гомоглифы в ФИО (или `check_names=True`).
    `dry_run` считает без записи, `limit` ограничивает число страниц,
    `fresh` игнорирует файл-чекпоинт и начинает заново.
    """
    from sqlalchemy import text

    where_extra = (
        ""
        if check_names
        else "  AND (department_id IS NULL OR academic_degree IS NULL OR academic_degree = '' "
        "       OR full_name ~ '[A-Za-z]' OR normalized_name ~ '[a-z]') "
    )
    with session() as db:
        rows = db.execute(
            text(
                "SELECT id, schedule_guid, full_name, surname, normalized_name, "
                "       department_id, academic_degree, bio_raw "
                "FROM teachers "
                "WHERE schedule_guid IS NOT NULL "
                f"{where_extra}"
                "ORDER BY id"
            )
        ).all()
    targets = [
        {
            "id": int(row.id),
            "guid": str(row.schedule_guid).lower(),
            "full_name_before": str(row.full_name or ""),
            "surname_before": str(row.surname or ""),
            "normalized_name_before": str(row.normalized_name or ""),
            "department_before": row.department_id,
            "degree_before": row.academic_degree,
            "bio_before": str(row.bio_raw or ""),
        }
        for row in rows
    ]

    done = set() if fresh else _load_checkpoint(checkpoint)
    if done:
        targets = [target for target in targets if target["guid"] not in done]
        logger.info("ppc.php: чекпоинт пропускает %d уже обработанных", len(done))
    if limit and limit > 0:
        targets = targets[:limit]

    stats: dict[str, int] = {
        "targets": len(targets),
        "pages": 0,
        "parsed": 0,
        "dept_filled": 0,
        "degree_filled": 0,
        "bio_filled": 0,
        "name_updated": 0,
        "name_conflicts": 0,
        "no_dept_center": 0,
        "dept_missing": 0,
        "empty_page": 0,
        "errors": 0,
        "blocked": 0,
    }
    if not targets:
        return stats

    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    buffer: list[dict] = []
    blocked = False

    client_headers = {
        "User-Agent": settings.user_agent,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "ru,en;q=0.8",
    }
    from ..ssrf import install_ssrf_pinning

    with checkpoint.open("a", encoding="utf-8") as checkpoint_handle, install_ssrf_pinning(
        httpx.Client(
            verify=tls_ca.verify_value(True),
            timeout=max(60.0, float(settings.http_timeout)),
            follow_redirects=True,
            headers=client_headers,
        )
    ) as client:
        for index, target in enumerate(targets, start=1):
            url = PPC_URL + target["guid"]
            try:
                _pause(delay)
                info = parse_ppc_page(_fetch(client, url))
                if not info.parsed:
                    # Bitrix composite-кэш иногда отдаёт «заготовку» — один повтор.
                    _pause(delay)
                    info = parse_ppc_page(_fetch(client, url))
                stats["pages"] += 1
                if not info.parsed:
                    stats["empty_page"] += 1
                    _append_checkpoint(checkpoint_handle, target["guid"])
                    continue
                stats["parsed"] += 1
                if info.center_without_department:
                    stats["no_dept_center"] += 1
                canon_name = _canonical_ppc_name(info.full_name)
                buffer.append(
                    {
                        "teacher_id": target["id"],
                        "department_code": info.department_code,
                        "department_before": target["department_before"],
                        "academic_degree": info.academic_degree,
                        "degree_before": target["degree_before"],
                        "bio": _compose_bio(target["bio_before"], info),
                        "bio_before": target["bio_before"],
                        "official_full_name": canon_name[0] if canon_name else None,
                        "official_surname": canon_name[1] if canon_name else None,
                        "official_normalized_name": canon_name[2] if canon_name else None,
                        "full_name_before": target["full_name_before"],
                        "surname_before": target["surname_before"],
                        "normalized_name_before": target["normalized_name_before"],
                    }
                )
                _append_checkpoint(checkpoint_handle, target["guid"])
            except PpcBlocked:
                stats["errors"] += 1
                blocked = True
                logger.error(
                    "ppc.php: 403 после пауз — прогон остановлен на %d/%d; "
                    "повторите запуск, чекпоинт %s продолжит без повторов",
                    index,
                    len(targets),
                    checkpoint,
                )
                break
            except Exception as exc:  # noqa: BLE001 — одна страница не рвёт прогон
                stats["errors"] += 1
                logger.warning("ppc.php: ошибка %s: %s: %s", target["guid"], type(exc).__name__, exc)

            if len(buffer) >= FLUSH_EVERY:
                for key, value in _flush(buffer, dry_run=dry_run).items():
                    stats[key] += value
                buffer.clear()
                logger.info(
                    "ppc.php: %d/%d страниц, кафедр %d, степеней %d",
                    index,
                    len(targets),
                    stats["dept_filled"],
                    stats["degree_filled"],
                )

    if buffer:
        for key, value in _flush(buffer, dry_run=dry_run).items():
            stats[key] += value
    stats["blocked"] = int(blocked)
    logger.info("ppc.php готов: %s", stats)
    return stats
