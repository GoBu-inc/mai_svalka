"""Модели, шифры групп и чекпоинты обхода расписания МАИ."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ...logging_setup import get_logger

logger = get_logger("mai_schedule_structure")

BASE_URL = "https://mai.ru/education/studies/schedule/"
GROUPS_URL = BASE_URL + "groups.php"
DETAIL_URL = BASE_URL + "index.php?group="
SESSION_URL = BASE_URL + "session/index.php?group="

#: Шифр группы: М/Т + [ИУЛ] + [институт] + [О/В] + курс + номер + суффикс + год.
GROUP_RE = re.compile(
    r"^([МMТT])([ИУЛ]?)(\d{0,2})([ОOВB]?)-?(\d)(\d{2})([А-ЯA-Zа-яё]{0,5})-(\d{2})$"
)
GUID_RE = re.compile(r"guid=([0-9a-fA-F-]{36})")

#: Признак филиала: в расписании он есть, но в справочник институтов не входит.
BRANCH_MARKERS = ("КНАГУ",)

#: Заглушки ИОТ и прочий «не-предмет» — в БД не пишем.
JUNK_SUBJECT_MARKERS = (
    "индивидуальных траекторий",
    "смотреть расписание в личном кабинете",
)

#: Ступени по префиксу суффикса (более длинные — раньше).
LEVEL_PREFIXES = (
    ("БВ", "БВ"),
    ("СВ", "СВ"),
    ("А", "А"),
    ("Б", "Б"),
    ("С", "С"),
    ("М", "М"),
)

#: Полное название типа занятия → короткий код для `lesson_types`.
TYPE_CODES = {
    "лекция": "ЛК",
    "практическое занятие": "ПЗ",
    "лабораторная работа": "ЛР",
}

_LATIN_TO_CYR = str.maketrans({"M": "М", "T": "Т", "O": "О", "B": "В", "A": "А", "C": "С"})

DEFAULT_WEEK_CHECKPOINT = Path("/tmp/schedule_weeks_progress.json")
STATE_DIR = Path(__file__).resolve().parents[3] / ".state"
DEFAULT_GROUP_CHECKPOINT = STATE_DIR / "schedule_18w_checkpoint.json"
DEFAULT_GROUP_LOG = STATE_DIR / "schedule_18w.log"


@dataclass(slots=True)
class GroupCode:
    """Разобранный шифр группы."""

    code: str
    institute_number: int
    course: int
    group_no: str
    level: str
    raw_suffix: str | None
    form: str | None
    enrollment_year: int | None
    track_key: str
    anomaly: str | None = None


@dataclass(slots=True)
class Pair:
    """Одна пара из расписания (без даты: она не нужна агрегату)."""

    subject: str
    lesson_type: str
    teacher_name: str | None = None
    teacher_guid: str | None = None
    room: str | None = None
    time: str | None = None
    day: str | None = None


@dataclass(slots=True)
class SyncStats:
    departments: int = 0
    groups_found: int = 0
    groups_synced: int = 0
    groups_skipped: int = 0
    pairs: int = 0
    links: int = 0
    subjects_created: int = 0
    teachers_created: int = 0
    teachers_guid: int = 0
    teachers_matched: int = 0
    teachers_ambiguous: int = 0
    anomalies: list[str] = field(default_factory=list)
    errors: int = 0

    def as_dict(self) -> dict:
        return {
            "departments": self.departments,
            "groups_found": self.groups_found,
            "groups_synced": self.groups_synced,
            "groups_skipped": self.groups_skipped,
            "pairs": self.pairs,
            "links": self.links,
            "subjects_created": self.subjects_created,
            "teachers_created": self.teachers_created,
            "teachers_guid": self.teachers_guid,
            "teachers_matched": self.teachers_matched,
            "teachers_ambiguous": self.teachers_ambiguous,
            "anomalies": self.anomalies[:20],
            "errors": self.errors,
        }


def squash(value: str | None) -> str:
    """Схлопнуть пробелы/переносы (вёрстка МАИ любит табы внутри тегов)."""
    return " ".join((value or "").replace("\xa0", " ").split())


def academic_year_start(now: datetime | None = None) -> int:
    """Год начала текущего учебного года: сентябрь–декабрь → этот год."""
    moment = now or datetime.now()
    return moment.year if moment.month >= 8 else moment.year - 1


def _title_if_caps(part: str) -> str:
    if len(part) > 1 and part.isupper():
        return part[:1] + part[1:].lower()
    return part


def tidy_full_name(raw: str | None) -> str | None:
    """`РОМАНЕНКОВ АЛЕКСАНДР` → `Романенков Александр`; лишние пробелы убираются."""
    name = squash(raw)
    if not name:
        return None
    words = []
    for token in name.split(" "):
        parts = [_title_if_caps(part) for part in token.split("-")]
        words.append("-".join(parts))
    return " ".join(words)


def _derive_level(suffix: str) -> str:
    upper = (suffix or "").upper()
    for prefix, level in LEVEL_PREFIXES:
        if upper.startswith(prefix):
            return level
    return "Иное"


def _derive_form(letter: str | None) -> str | None:
    if not letter:
        return None
    normalized = letter.translate(_LATIN_TO_CYR).upper()
    return normalized if normalized in {"О", "В"} else None


def parse_group_code(
    code: str, fallback_institute: int | None = None
) -> GroupCode | None:
    """Разобрать шифр. `fallback_institute` — номер института из фильтра сайта."""
    raw = squash(code)
    match = GROUP_RE.match(raw)
    if not match:
        return None
    _prefix, _mid, inst_digits, letter, course_digit, group_no, suffix, year = match.groups()

    institute_number = int(inst_digits) if inst_digits else fallback_institute
    if institute_number is None:
        return None

    course = int(course_digit)
    enrollment_year = 2000 + int(year)
    expected = academic_year_start() - enrollment_year + 1
    anomaly = None
    if not 1 <= expected <= 6 or expected != course:
        anomaly = f"{raw}: курс {course} != {expected} (год {enrollment_year})"

    level = _derive_level(suffix)
    form = _derive_form(letter)
    track_key = f"{institute_number}-{group_no}-{level}"
    return GroupCode(
        code=raw,
        institute_number=institute_number,
        course=course,
        group_no=group_no,
        level=level,
        raw_suffix=suffix or None,
        form=form,
        enrollment_year=enrollment_year,
        track_key=track_key,
        anomaly=anomaly,
    )


def _lesson_code(type_full: str | None, short: str | None) -> str:
    if type_full:
        code = TYPE_CODES.get(squash(type_full).lower())
        if code:
            return code
    short_value = squash(short)
    return short_value or "Иное"


def is_junk_subject(subject: str) -> bool:
    low = squash(subject).lower()
    return any(marker in low for marker in JUNK_SUBJECT_MARKERS)


def _group_payload(group: GroupCode) -> dict:
    return {
        "code": group.code,
        "course": group.course,
        "group_no": group.group_no,
        "level": group.level,
        "raw_suffix": group.raw_suffix,
        "form": group.form,
        "enrollment_year": group.enrollment_year,
        "track_key": group.track_key,
    }


def _load_week_checkpoint(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return {str(item) for item in payload} if isinstance(payload, list) else set()


def _save_week_checkpoint(path: Path, done: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(sorted(done), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _load_group_checkpoint(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_group_checkpoint(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def append_group_log(path: Path | None, line: str) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except OSError as exc:
        logger.warning("не удалось записать прогресс в %s: %s", path, exc)


def _format_duration(seconds: float) -> str:
    return f"{seconds / 3600:.1f}h" if seconds >= 3600 else f"{seconds / 60:.0f}m"


def format_group_progress(
    *,
    index: int,
    total: int,
    code: str,
    new_links: int,
    new_subjects: int,
    new_teachers: int,
    block_waits: int,
    elapsed: float,
) -> str:
    """Строка прогресса: `[25/947] М3О-211БВ-25 | new_links=+142 … | eta=7.4h`."""
    average = elapsed / index if index else 0.0
    eta = average * max(0, total - index)
    return (
        f"[{index}/{total}] {code} | new_links=+{new_links} new_subjects=+{new_subjects} "
        f"new_teachers=+{new_teachers} | 403_waits={block_waits} | "
        f"elapsed={_format_duration(elapsed)} | eta={_format_duration(eta)}"
    )
