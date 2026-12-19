"""Парсер структуры расписания МАИ (Фаза 7A).

Источник — публичный сайт `https://mai.ru/education/studies/schedule/`
(Bitrix, HTML, без JSON API). Модуль НЕ хранит сырой HTML: только
`study_groups` и агрегированные связи `group_subject_teachers`.

Механика, выясненная разведкой 13.12.2026:
* список групп: `groups.php?department=Институт №N&course=all` (серверный HTML);
* расписание группы: `index.php?group=<шифр>&week=K` (18 недель в семестре);
* **composite-кэш**: первый GET по URL отдаёт «заготовку» без пар, данные
  появляются со второго запроса. Поэтому на группу: 1 прогрев + 2 недели;
* **одна неделя НЕ покрывает 100 % предметов** (проверено 13.12.2026 на
  М3О-211БВ-25: «Алгоритмы и обработка данных» идут только неделями 9–16,
  «Дифференциальные уравнения» заканчиваются на 14-й, «Теория графов» и
  «Программирование» чередуются). Поэтому в быстром режиме берутся 2 недели
  (6 и 12) с объединением, а полный обход — `--group-first --weeks 1-5,8-18`;
* сертификат МАИ подписан CA Минцифры → Пакет E: объединённый CA-бандл
  (`certifi` + Russian Trusted CA, `tls_ca.verify_value(True)`), `verify=False`
  больше не используется.
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from .. import repository, tls_ca
from ..ssrf import install_ssrf_pinning
from ..logging_setup import get_logger
from ..settings import Settings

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
    """`ВОДКИНА` → `Водкина`; `Петрова` не трогаем."""
    if len(part) > 1 and part.isupper():
        return part[:1] + part[1:].lower()
    return part


def tidy_full_name(raw: str | None) -> str | None:
    """`РОМАНЕНКОВ АЛЕКСАНДР` → `Романенков Александр`; лишние пробелы убираются.

    Приводим к Title Case только слова, целиком набранные капсом (в т.ч. части
    через дефис): `Петрова-ВОДКИНА` → `Петрова-Водкина`. Смешанный регистр
    не трогаем, чтобы не ломать «Анна-Мария» и подобные.
    """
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
    """Разобрать шифр. `fallback_institute` — номер института из фильтра сайта.

    Возвращает None для филиала (`КНАГУ …`) и неразбираемых шифров. Курс берётся
    из первой цифры трёхзначного номера; если он расходится с годом набора,
    это фиксируется в `anomaly` (но не роняет прогон).
    """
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
    """Короткий код занятия: ЛК/ПЗ/ЛР, иначе `Иное`."""
    if type_full:
        code = TYPE_CODES.get(squash(type_full).lower())
        if code:
            return code
    short_value = squash(short)
    return short_value or "Иное"


def is_junk_subject(subject: str) -> bool:
    """Заглушка ИОТ («Занятие в группах индивидуальных траекторий…»)."""
    low = squash(subject).lower()
    return any(marker in low for marker in JUNK_SUBJECT_MARKERS)


def parse_schedule_page(html: str) -> list[Pair]:
    """Разобрать HTML расписания группы в список пар.

    Особенности вёрстки МАИ:
    * предмет разбит на два DOM-узла (`Физическая` + `культура`), поэтому текст
      склеивается через `get_text(" ", …)`, а не конкатенацией;
    * тип занятия — в `span.badge` (`title="Лекция"`, текст `ЛК`), бейдж нужно
      удалить из дерева до извлечения названия предмета;
    * **в одном слоте может быть несколько преподавателей** (поток делится на
      подгруппы: ЛР «Алгоритмы и обработка данных» — Дмитриева + Лебедев в одной
      паре, 13.12.2026). Раньше брался только первый `ppc.php`-линк, из-за чего
      преподаватель подгруппы терялся; теперь на каждого преподавателя создаётся
      отдельная пара (связь «предмет ↔ преподаватель» — агрегат, дубли не страшны);
    * ФИО в CAPS и «слипшиеся» имена (`НаумовАндрей`) лечатся разделителем
      пробела между узлами + `tidy_full_name`.
    """
    soup = BeautifulSoup(html, "lxml")
    pairs: list[Pair] = []

    for item in soup.select("li.step-item"):
        day_node = item.select_one("span.step-title")
        day = squash(day_node.get_text(" ", strip=True)) if day_node else None
        for block in item.select("div.mb-4"):
            title = block.select_one("p.mb-2.fw-semi-bold.text-dark")
            if title is None:
                continue
            badge = title.select_one("span.badge")
            type_full = badge.get("title") if badge is not None else None
            short = badge.get_text(" ", strip=True) if badge is not None else None
            if badge is not None:
                badge.decompose()
            subject = squash(title.get_text(" ", strip=True))
            if not subject or is_junk_subject(subject):
                continue

            time_text = None
            for li in block.select("li.list-inline-item"):
                value = squash(li.get_text(" ", strip=True))
                if re.match(r"^\d{1,2}:\d{2}", value):
                    time_text = value.replace("\u2013", "-").replace("\u2014", "-")
                    break

            # Подгруппы в одном слоте: каждый ppc.php-линк — отдельный преподаватель.
            teachers: list[tuple[str | None, str | None]] = []
            for link in block.select('a[href*="ppc.php?guid="]'):
                found = GUID_RE.search(link.get("href") or "")
                teachers.append(
                    (
                        tidy_full_name(link.get_text(" ", strip=True)),
                        found.group(1) if found else None,
                    )
                )
            if not teachers:
                teachers = [(None, None)]

            room = None
            icon = block.select_one("i.fa-map-marker-alt")
            if icon is not None and icon.parent is not None:
                room = squash(icon.parent.get_text(" ", strip=True)) or None

            for teacher_name, teacher_guid in dict.fromkeys(teachers):
                pairs.append(
                    Pair(
                        subject=subject,
                        lesson_type=_lesson_code(type_full, short),
                        teacher_name=teacher_name,
                        teacher_guid=teacher_guid,
                        room=room,
                        time=time_text,
                        day=day,
                    )
                )
    return pairs


def weeks_from_page(html: str) -> list[int]:
    """Номера недель из навигации страницы (`…&week=N`)."""
    return sorted({int(value) for value in re.findall(r"[?&]week=(\d+)", html)})


def pick_probe_weeks(weeks: list[int]) -> tuple[int, int]:
    """Две недели середины семестра (1/3 и 2/3 списка).

    Разведка 13.12.2026: любые две недели дают 100 % уникальных предметов;
    для семестра из 18 недель это 6 и 12. Берём позиции от реального списка,
    чтобы не зависеть от длины семестра.
    """
    if not weeks:
        return 6, 12
    first_index = max(0, len(weeks) // 3 - 1)
    second_index = max(first_index, min(len(weeks) - 1, (2 * len(weeks)) // 3 - 1))
    return weeks[first_index], weeks[second_index]


#: Неделя-«зонд»: одна неделя покрывает 100 % предметов (разведка 13.12.2026),
#: вторая запрашивается только если первая пустая (поздний старт семестра).
PROBE_WEEK = 6
#: Вторая неделя-фолбэк (2/3 семестра).
FALLBACK_WEEK = 12


def parse_weeks_spec(
    raw: str | None,
    *,
    exclude: str | None = None,
    max_week: int = 18,
) -> list[int]:
    """Разобрать список недель с диапазонами: `1-5,8-18` (+ `--exclude-weeks 6,7`).

    Поддерживаются одиночные номера (`6`), диапазоны (`1-5`, `8-18`) и их смесь
    через запятую/пробел. Пустая строка → пустой список. Некорректная запись
    (`0`, `19`, `5-1`, мусор) — `ValueError`: лучше упасть при старте, чем
    молча обойти не те недели.
    """
    def _parse(source: str | None) -> set[int]:
        values: set[int] = set()
        for token in re.split(r"[,\s]+", (source or "").strip()):
            if not token:
                continue
            match = re.fullmatch(r"(\d{1,2})(?:\s*[-\u2013]\s*(\d{1,2}))?", token)
            if match is None:
                raise ValueError(f"некорректная запись недели: {token!r}")
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else start
            if start > end:
                raise ValueError(f"диапазон недель задом наперёд: {token!r}")
            for week in range(start, end + 1):
                if not 1 <= week <= max_week:
                    raise ValueError(f"неделя вне 1..{max_week}: {week}")
                values.add(week)
        return values

    weeks = _parse(raw)
    weeks -= _parse(exclude)
    return sorted(weeks)

#: Сколько ждать после 403 от nginx МАИ (лимит ~2 запроса/с на IP).
BLOCK_SLEEP_BASE = 60.0
#: Максимум повторов на 403 (потом прогон останавливается, данные уже сохранены).
BLOCK_RETRIES = 2
#: Последовательность пауз для многочасового обхода (`--group-first`): 60/120/180/300 с.
GROUP_FIRST_BACKOFF = (60.0, 120.0, 180.0, 300.0)
#: Сколько раз пройти последовательность целиком, прежде чем сдаться (фон не падает зря).
GROUP_FIRST_BLOCK_ROUNDS = 3


class ScheduleBlocked(RuntimeError):
    """МАИ ответил 403 даже после пауз: прогон нужно остановить, не портя данные."""


class ScheduleClient:
    """HTTP-клиент расписания МАИ с вежливой паузой и объединённым CA-бандлом.

    `block_backoff` — последовательность пауз после `403` (по умолчанию 60/120 c,
    как в Фазе 7A); `block_rounds` — сколько раз пройти её целиком. Для
    многочасового фонового обхода передаётся `GROUP_FIRST_BACKOFF` (60/120/180/300)
    и несколько раундов, чтобы nginx-лимит не останавливал прогон.
    """

    def __init__(
        self,
        settings: Settings,
        delay: tuple[float, float] = (0.6, 1.0),
        *,
        block_backoff: tuple[float, ...] | None = None,
        block_rounds: int = 1,
    ):
        self._delay = delay
        self._block_backoff = tuple(
            block_backoff
            or tuple(BLOCK_SLEEP_BASE * (index + 1) for index in range(BLOCK_RETRIES + 1))
        )
        self._block_rounds = max(1, int(block_rounds))
        #: Сколько раз пришлось ждать на 403 (для строки прогресса).
        self.block_waits = 0
        #: Сколько HTTP-запросов сделано клиентом.
        self.requests = 0
        self._client = install_ssrf_pinning(
            httpx.Client(
                verify=tls_ca.verify_value(True),
                timeout=max(60.0, float(settings.http_timeout)),
                follow_redirects=True,
                headers={
                    "User-Agent": settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                    "Accept-Language": "ru,en;q=0.8",
                },
            )
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ScheduleClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        """GET с паузой; 403 (nginx-лимит МАИ) → пауза и повтор, потом ScheduleBlocked.

        Повторяется ровно тот же URL — прогресс не теряется, чекпоинт пишет
        вызывающий код.
        """
        max_attempts = len(self._block_backoff) * self._block_rounds + 1
        for attempt in range(max_attempts):
            time.sleep(random.uniform(*self._delay))
            response = self._client.get(url, params=params)
            self.requests += 1
            if response.status_code != 403:
                return response
            self.block_waits += 1
            wait = self._block_backoff[min(attempt, len(self._block_backoff) - 1)]
            logger.warning(
                "403 от МАИ (ожидание %d/%d, пауза %.0f c) — повтор запроса",
                self.block_waits,
                max_attempts - 1,
                wait,
            )
            if attempt == max_attempts - 1:
                break
            time.sleep(wait)
        raise ScheduleBlocked(url)


    def departments(self) -> list[tuple[str, int | None]]:
        """Опции фильтра «Институт»: (value для запроса, номер института)."""
        soup = BeautifulSoup(self._get(GROUPS_URL + "?").text, "lxml")
        result: list[tuple[str, int | None]] = []
        for option in soup.select("#department option"):
            value = squash(option.get("value"))
            if not value or "№" not in value:
                continue
            if any(marker in value for marker in BRANCH_MARKERS):
                result.append((value, None))  # филиал — пропускаем на уровне sync
                continue
            found = re.search(r"№\s*(\d+)", value)
            result.append((value, int(found.group(1)) if found else None))
        return result

    def group_codes(self, department: str) -> list[str]:
        """Шифры групп департамента (`a[href*="index.php?group="]`)."""
        response = self._get(GROUPS_URL, params={"department": department, "course": "all"})
        soup = BeautifulSoup(response.text, "lxml")
        codes: list[str] = []
        for anchor in soup.select('a[href*="index.php?group="]'):
            href = anchor.get("href") or ""
            if "group=" not in href:
                continue
            tail = href.split("group=", 1)[1]
            code = squash(urllib.parse.unquote(tail.split("&", 1)[0]))
            if code:
                codes.append(code)
        return list(dict.fromkeys(codes))

    def warm(self, code: str) -> None:
        """Прогрев composite-кэша Bitrix: без него недельные URL отдают пусто."""
        self._get(DETAIL_URL + urllib.parse.quote(code) + "&semester=all")

    def week(self, code: str, week: int) -> str:
        return self._get(DETAIL_URL + urllib.parse.quote(code) + f"&week={week}").text

    def session_page(self, code: str) -> str:
        """HTML страницы сессии группы (`session/index.php?group=…`)."""
        return self._get(SESSION_URL + urllib.parse.quote(code)).text


def _resolve_subject(
    name: str, cache: dict[str, tuple[int, bool]], stats: SyncStats
) -> int:
    key = squash(name).lower()
    cached = cache.get(key)
    if cached is None:
        cached = repository.upsert_schedule_subject(name)
        cache[key] = cached
        if cached[1]:
            stats.subjects_created += 1
    return cached[0]


def _resolve_teacher(
    name: str | None,
    guid: str | None,
    cache: dict[tuple[str | None, str | None], tuple[int | None, str]],
    stats: SyncStats,
) -> int | None:
    if not name and not guid:
        return None
    key = (guid, squash(name) or None)
    cached = cache.get(key)
    if cached is None:
        official_url = f"{BASE_URL}ppc.php?guid={guid}" if guid else None
        cached = repository.resolve_schedule_teacher(
            full_name=name or "", guid=guid, official_url=official_url
        )
        cache[key] = cached
        status = cached[1]
        if status == "created":
            stats.teachers_created += 1
        elif status == "guid":
            stats.teachers_guid += 1
        elif status == "matched":
            stats.teachers_matched += 1
        elif status == "ambiguous":
            stats.teachers_ambiguous += 1
    return cached[0]


def _group_links(
    pairs: list[Pair],
    subject_cache: dict[str, tuple[int, bool]],
    teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]],
    stats: SyncStats,
) -> list[dict]:
    """Агрегировать пары в связи «предмет ↔ преподаватель ↔ типы занятий»."""
    aggregated: dict[tuple[str, str | None, str | None], set[str]] = {}
    for pair in pairs:
        key = (pair.subject, pair.teacher_guid, pair.teacher_name)
        aggregated.setdefault(key, set()).add(pair.lesson_type)

    links: list[dict] = []
    for (subject_name, guid, name), types in aggregated.items():
        subject_id = _resolve_subject(subject_name, subject_cache, stats)
        teacher_id = _resolve_teacher(name, guid, teacher_cache, stats)
        links.append(
            {
                "subject_id": subject_id,
                "teacher_id": teacher_id,
                "lesson_types": sorted(types),
            }
        )
    return links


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


def sync_schedule_structure(
    settings: Settings,
    *,
    limit_groups: int = 0,
    institutes: set[int] | None = None,
    delay: tuple[float, float] = (0.6, 1.0),
    dry_run: bool = False,
    skip_synced: bool = False,
) -> dict:
    """Синхронизировать структуру расписания МАИ в БД.

    `limit_groups` — тестовый прогон (первые N групп), `institutes` — точечный
    запуск по номерам институтов, `dry_run` — только собрать пары без записи,
    `skip_synced` — не перезапрашивать группы, у которых уже есть связи
    (докачка после 403/таймаута). Идемпотентно: повторный прогон обновляет
    группы и мёржит `lesson_types`.
    """
    stats = SyncStats()
    institute_ids = repository.institute_ids_by_number()
    subject_cache: dict[str, tuple[int, bool]] = {}
    teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]] = {}

    with ScheduleClient(settings, delay=delay) as client:
        departments = client.departments()
        stats.departments = len(departments)

        collected: dict[str, GroupCode] = {}
        for value, number in departments:
            if number is None:
                logger.info("skipped_branch: %s", value)
                stats.groups_skipped += 1
                continue
            if institutes and number not in institutes:
                continue
            codes = client.group_codes(value)
            parsed = 0
            for code in codes:
                group = parse_group_code(code, number)
                if group is None:
                    stats.anomalies.append(f"skip_code:{code}")
                    stats.groups_skipped += 1
                    continue
                if group.institute_number not in institute_ids:
                    stats.anomalies.append(f"skip_institute:{group.code}")
                    stats.groups_skipped += 1
                    continue
                collected.setdefault(group.code, group)
                parsed += 1
            logger.info("Институт №%s: групп %d", number, parsed)

        groups = list(collected.values())
        if skip_synced:
            done = repository.scheduled_group_codes()
            groups = [group for group in groups if group.code not in done]
            logger.info("skip-synced: уже залито %d групп, осталось %d", len(done), len(groups))
        if limit_groups and limit_groups > 0:
            groups = groups[:limit_groups]
        stats.groups_found = len(groups)

        for index, group in enumerate(groups, start=1):
            if group.anomaly:
                stats.anomalies.append(group.anomaly)
            try:
                client.warm(group.code)
                probe_html = client.week(group.code, PROBE_WEEK)
                pairs = parse_schedule_page(probe_html)
                # Одна неделя НЕ покрывает 100 % предметов: модульные дисциплины
                # стартуют с середины семестра. Пример (13.12.2026): у
                # М3О-211БВ-25 «Алгоритмы и обработка данных» идут неделями 9–16,
                # а недели 6/7 их не содержат — предмет терялся. Поэтому вторая
                # неделя запрашивается всегда, а пары объединяются (агрегация
                # ниже схлопывает дубли по «предмет + преподаватель»).
                page_weeks = weeks_from_page(probe_html)
                second = pick_probe_weeks(page_weeks)[1] or FALLBACK_WEEK
                if second != PROBE_WEEK:
                    pairs.extend(parse_schedule_page(client.week(group.code, second)))
                del probe_html
                if not pairs:
                    stats.anomalies.append(f"empty_schedule:{group.code}")
                stats.pairs += len(pairs)

                if dry_run:
                    stats.groups_synced += 1
                    continue

                links = _group_links(pairs, subject_cache, teacher_cache, stats)
                stats.links += len(links)
                institute_id = institute_ids[group.institute_number]
                if links:
                    repository.save_schedule_group(
                        group=_group_payload(group),
                        institute_id=institute_id,
                        links=links,
                    )
                else:
                    repository.upsert_study_group(
                        institute_id=institute_id, **_group_payload(group)
                    )
                stats.groups_synced += 1

                if index % 25 == 0:
                    logger.info(
                        "sync-schedule: %d/%d групп, связей %d",
                        index,
                        len(groups),
                        stats.links,
                    )
            except ScheduleBlocked:
                stats.errors += 1
                stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                logger.error(
                    "МАИ вернул 403 после пауз: прогон остановлен на группе %s "
                    "(сохранено групп: %d). Повторите запуск позже — данные идемпотентны.",
                    group.code,
                    stats.groups_synced,
                )
                break
            except Exception as exc:  # noqa: BLE001 — одна группа не должна ронять прогон
                stats.errors += 1
                logger.exception("Ошибка группы %s: %s", group.code, exc)

    logger.info("sync-schedule готов: %s", stats.as_dict())
    return stats.as_dict()


#: Чекпоинт докачки недель: «code:week», чтобы продолжать после 403 без повторов.
DEFAULT_WEEK_CHECKPOINT = Path("/tmp/schedule_weeks_progress.json")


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


def sync_schedule_weeks(
    settings: Settings,
    *,
    weeks: list[int],
    limit_groups: int = 0,
    institutes: set[int] | None = None,
    delay: tuple[float, float] = (1.2, 1.8),
    dry_run: bool = False,
    checkpoint: Path = DEFAULT_WEEK_CHECKPOINT,
    fresh: bool = False,
) -> dict:
    """Докачать указанные недели по ВСЕМ активным группам и **смёржить** связи.

    В отличие от `sync_schedule_structure`, группы берутся из `study_groups`
    (не из `groups.php`), а связи только добавляются через `ON CONFLICT`
    (`repository.merge_group_schedule_links`) — данные `week=6` не затираются.

    Прогресс хранится в JSON-чекпоинте `«code:week»`; после nginx `403`
    прогон останавливается, а повторный запуск продолжает с того же места.
    """
    stats = SyncStats()
    subject_cache: dict[str, tuple[int, bool]] = {}
    teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]] = {}

    groups = repository.schedule_groups(institutes)
    if limit_groups and limit_groups > 0:
        groups = groups[:limit_groups]
    stats.groups_found = len(groups)
    logger.info("week-sync: групп %d, недели %s", len(groups), weeks)

    done = set() if fresh else _load_week_checkpoint(checkpoint)
    if done:
        logger.info("week-sync: чекпоинт уже содержит %d отметок", len(done))

    with ScheduleClient(settings, delay=delay) as client:
        for index, group in enumerate(groups, start=1):
            code = str(group["code"])
            pending = [week for week in weeks if f"{code}:{week}" not in done]
            if not pending:
                stats.groups_skipped += 1
                continue
            try:
                client.warm(code)
                for week in pending:
                    pairs = parse_schedule_page(client.week(code, week))
                    stats.pairs += len(pairs)
                    if not pairs:
                        stats.anomalies.append(f"empty_week:{code}:{week}")
                    else:
                        links = _group_links(pairs, subject_cache, teacher_cache, stats)
                        stats.links += len(links)
                        if not dry_run and links:
                            repository.merge_group_schedule_links(code, links)
                    done.add(f"{code}:{week}")
                    _save_week_checkpoint(checkpoint, done)
                stats.groups_synced += 1
                if index % 25 == 0:
                    logger.info(
                        "week-sync: %d/%d групп, связей %d", index, len(groups), stats.links
                    )
            except ScheduleBlocked:
                stats.errors += 1
                stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                _save_week_checkpoint(checkpoint, done)
                logger.error(
                    "week-sync: 403 после пауз — остановлено на %s (групп сохранено %d). "
                    "Повторный запуск продолжит с чекпоинта %s",
                    code,
                    stats.groups_synced,
                    checkpoint,
                )
                break
            except Exception as exc:  # noqa: BLE001 — одна группа не рвёт прогон
                stats.errors += 1
                logger.exception("week-sync: ошибка группы %s: %s", code, exc)

    result = stats.as_dict()
    result["weeks"] = list(weeks)
    result["checkpoint"] = str(checkpoint)
    logger.info("week-sync готов: %s", result)
    return result


# --- Фаза 9: полный обход всех 18 недель по группам (`--group-first`) --------

#: Папка состояния: `./scraper/.state` на хосте (в контейнере `/app/.state`).
#: Лежит в примонтированной папке `scraper`, поэтому переживает `restart` контейнера.
STATE_DIR = Path(__file__).resolve().parents[2] / ".state"
#: Чекпоинт обхода: список завершённых `group_code` + счётчики.
DEFAULT_GROUP_CHECKPOINT = STATE_DIR / "schedule_18w_checkpoint.json"
#: Компактный прогресс: одна строка на каждые N групп.
DEFAULT_GROUP_LOG = STATE_DIR / "schedule_18w.log"


def _load_group_checkpoint(path: Path) -> dict:
    """Прочитать чекпоинт обхода групп; битый/отсутствующий файл → пустой словарь."""
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_group_checkpoint(path: Path, payload: dict) -> None:
    """Атомарно (tmp + replace) записать чекпоинт: `restart` не рвёт прогресс."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def append_group_log(path: Path | None, line: str) -> None:
    """Дописать строку прогресса в лог (файл создаётся по требованию)."""
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except OSError as exc:  # лог не должен ронять многочасовой прогон
        logger.warning("не удалось записать прогресс в %s: %s", path, exc)


def _format_duration(seconds: float) -> str:
    """`12m` / `7.4h` — компактно, как в строке прогресса."""
    if seconds >= 3600:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 60:.0f}m"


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


def sync_schedule_group_first(
    settings: Settings,
    *,
    weeks: list[int],
    groups: set[str] | None = None,
    institutes: set[int] | None = None,
    limit_groups: int = 0,
    delay: tuple[float, float] = (1.2, 1.8),
    dry_run: bool = False,
    checkpoint: Path = DEFAULT_GROUP_CHECKPOINT,
    log_path: Path | None = DEFAULT_GROUP_LOG,
    fresh: bool = False,
    progress_every: int = 5,
    block_rounds: int = GROUP_FIRST_BLOCK_ROUNDS,
) -> dict:
    """Обойти все нужные недели **по группам** (`--group-first`) и смёржить связи.

    Отличия от `sync_schedule_weeks`:

    * внешний цикл — группы из `study_groups` (стабильный порядок: институт, шифр),
      на группу **1 прогрев** Bitrix-кэша, затем все недели подряд;
    * связи мержатся в `group_subject_teachers` через `ON CONFLICT`
      (`repository.merge_group_schedule_links`) — связи недель 6/7 не удаляются;
    * `403` от nginx МАИ: паузы 60/120/180/300 с × `block_rounds`, повтор того же
      запроса; прогресс групп пишется в чекпоинт **после каждой группы**;
    * сырой HTML разбирается и сразу выбрасывается, `gc.collect()` каждые
      `progress_every` групп (лимит памяти контейнера — 512 MiB).

    Возвращает сводку; `completed_groups` — сколько групп в чекпоинте.
    """
    if not weeks:
        raise ValueError("режиму --group-first нужен список недель (--weeks 1-5,8-18)")

    import gc  # локально: нужен только многочасовому обходу

    started = time.monotonic()
    stats = SyncStats()
    subject_cache: dict[str, tuple[int, bool]] = {}
    teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]] = {}

    selected = repository.schedule_groups(institutes)
    if groups:
        wanted = {squash(code).upper() for code in groups if squash(code)}
        selected = [item for item in selected if str(item["code"]).upper() in wanted]
        for code in sorted(wanted - {str(item["code"]).upper() for item in selected}):
            stats.anomalies.append(f"unknown_group:{code}")
            stats.groups_skipped += 1
    selected.sort(key=lambda item: (int(item.get("number") or 0), str(item["code"])))
    if limit_groups and limit_groups > 0:
        selected = selected[:limit_groups]
    stats.groups_found = len(selected)

    state = {} if fresh else _load_group_checkpoint(checkpoint)
    completed = {str(code) for code in (state.get("completed") or [])}
    counters = {
        "new_links": int(state.get("new_links") or 0),
        "new_subjects": int(state.get("new_subjects") or 0),
        "new_teachers": int(state.get("new_teachers") or 0),
        "empty_weeks": int(state.get("empty_weeks") or 0),
    }
    logger.info(
        "group-first: групп %d, недель %d (в чекпоинте уже %d), задержка %.1f–%.1f c",
        len(selected),
        len(weeks),
        len(completed),
        delay[0],
        delay[1],
    )

    with ScheduleClient(
        settings,
        delay=delay,
        block_backoff=GROUP_FIRST_BACKOFF,
        block_rounds=block_rounds,
    ) as client:

        def _save() -> None:
            _save_group_checkpoint(
                checkpoint,
                {
                    "version": 1,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                    "weeks": list(weeks),
                    "groups_total": len(selected),
                    "completed": sorted(completed),
                    "new_links": counters["new_links"],
                    "new_subjects": counters["new_subjects"],
                    "new_teachers": counters["new_teachers"],
                    "empty_weeks": counters["empty_weeks"],
                    "block_waits": client.block_waits,
                    "requests": client.requests,
                },
            )

        for index, group in enumerate(selected, start=1):
            code = str(group["code"])
            if code in completed:
                stats.groups_skipped += 1
                continue
            try:
                client.warm(code)
                merged: dict[tuple[int, int], dict] = {}
                for week in weeks:
                    pairs = parse_schedule_page(client.week(code, week))
                    stats.pairs += len(pairs)
                    if not pairs:
                        counters["empty_weeks"] += 1
                        if len(stats.anomalies) < 50:
                            stats.anomalies.append(f"empty_week:{code}:{week}")
                        continue
                    before_subjects = stats.subjects_created
                    before_teachers = stats.teachers_created
                    links = _group_links(pairs, subject_cache, teacher_cache, stats)
                    counters["new_subjects"] += stats.subjects_created - before_subjects
                    counters["new_teachers"] += stats.teachers_created - before_teachers
                    for link in links:
                        key = (int(link["subject_id"]), int(link.get("teacher_id") or 0))
                        bucket = merged.setdefault(
                            key,
                            {
                                "subject_id": link["subject_id"],
                                "teacher_id": link.get("teacher_id"),
                                "lesson_types": set(),
                            },
                        )
                        bucket["lesson_types"].update(link.get("lesson_types") or [])

                merged_links = [
                    {
                        "subject_id": item["subject_id"],
                        "teacher_id": item["teacher_id"],
                        "lesson_types": sorted(item["lesson_types"]),
                    }
                    for item in merged.values()
                ]
                stats.links += len(merged_links)
                if merged_links and not dry_run:
                    counters["new_links"] += repository.merge_group_schedule_links(
                        code, merged_links, count_new=True
                    )
                stats.groups_synced += 1
                # H-7: `--dry-run` не трогает чекпоинт — иначе «сухой» прогон
                # помечает группы завершёнными и реальный обход их пропускает.
                if not dry_run:
                    completed.add(code)
                    _save()
            except ScheduleBlocked:
                stats.errors += 1
                stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                if not dry_run:
                    _save()
                append_group_log(
                    log_path,
                    f"BLOCKED_403 на {code} (ожиданий: {client.block_waits}) — "
                    f"прогресс сохранён в {checkpoint}",
                )
                logger.error(
                    "group-first: 403 после всех пауз — остановлено на %s "
                    "(в чекпоинте %d групп). Повторный запуск продолжит с чекпоинта.",
                    code,
                    len(completed),
                )
                break
            except Exception as exc:  # noqa: BLE001 — одна группа не рвёт прогон
                stats.errors += 1
                logger.exception("group-first: ошибка группы %s: %s", code, exc)

            if index % progress_every == 0 or index == len(selected):
                line = format_group_progress(
                    index=index,
                    total=len(selected),
                    code=code,
                    new_links=counters["new_links"],
                    new_subjects=counters["new_subjects"],
                    new_teachers=counters["new_teachers"],
                    block_waits=client.block_waits,
                    elapsed=time.monotonic() - started,
                )
                logger.info(line)
                append_group_log(log_path, line)
                gc.collect()
    result = stats.as_dict()
    result.update(
        {
            "weeks": list(weeks),
            "checkpoint": str(checkpoint),
            "log": str(log_path) if log_path else None,
            "new_links": counters["new_links"],
            "new_subjects": counters["new_subjects"],
            "new_teachers": counters["new_teachers"],
            "empty_weeks": counters["empty_weeks"],
            "completed_groups": len(completed),
            "elapsed_sec": round(time.monotonic() - started, 1),
        }
    )
    logger.info("group-first готов: %s", result)
    return result





