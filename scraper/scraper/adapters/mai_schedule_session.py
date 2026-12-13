"""Заготовка парсера расписания сессии МАИ (Фаза 7D-2).

Источник — `…/schedule/session/index.php?group=<шифр>`. В декабре страница
честно отвечает «Для этой группы расписание сессии ещё не готово», поэтому
CLI-команда `sync-schedule-session` только парсит и считает (записи в БД нет:
схемы сессии пока не существует). Проверять вживую по 1360 URL в декабре
бессмысленно — данные появляются к январской сессии.

Вёрстка сессии повторяет вёрстку недельного расписания: список `li.step-item`
по дням, внутри — блок `div.mb-4` с названием, бейджем типа контроля
(`Экзамен` / `Зачёт` / `Консультация`), временем, преподавателем
(`a[href*="ppc.php?guid="]`) и аудиторией. Резервный путь — таблица: строка,
в тексте которой встречается тип контроля, а преподаватель оформлен ссылкой.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from ..logging_setup import get_logger
from ..settings import Settings
from .mai_schedule_structure import (
    GUID_RE,
    ScheduleClient,
    is_junk_subject,
    squash,
    tidy_full_name,
)

logger = get_logger("mai_schedule_session")

#: Признак «сессия ещё не опубликована» — штатный ответ вне сессии.
NOT_READY_MARKERS = (
    "расписание сессии ещё не готово",
    "расписание сессии еще не готово",
)

#: Тип контроля по тексту бейджа/строки (порядок важен: «зачёт» раньше «экзамен»).
CONTROL_TYPES = (
    ("дифференцированный зачёт", "Зачёт"),
    ("консультац", "Консультация"),
    ("экзамен", "Экзамен"),
    ("зачёт", "Зачёт"),
    ("зачет", "Зачёт"),
)


@dataclass(slots=True)
class SessionExam:
    """Одна позиция сессии: предмет, тип контроля, преподаватель, дата/время."""

    subject: str
    control_type: str
    teacher_name: str | None = None
    teacher_guid: str | None = None
    date: str | None = None
    time: str | None = None
    room: str | None = None


def session_not_ready(html: str) -> bool:
    """`True`, если МАИ сообщает «расписание сессии ещё не готово»."""
    low = re.sub(r"\s+", " ", (html or "").lower())
    low = low.replace("&nbsp;", " ").replace("\xa0", " ")
    return any(marker in low for marker in NOT_READY_MARKERS)


def _control_type(value: str | None) -> str | None:
    low = squash(value).lower()
    if not low:
        return None
    for marker, label in CONTROL_TYPES:
        if marker in low:
            return label
    return None


def _time_from_block(block) -> str | None:
    for item in block.select("li.list-inline-item"):
        value = squash(item.get_text(" ", strip=True))
        if re.match(r"^\d{1,2}:\d{2}", value):
            return value.replace("\u2013", "-").replace("\u2014", "-")
    return None


def _room_from_block(block) -> str | None:
    icon = block.select_one("i.fa-map-marker-alt")
    if icon is not None and icon.parent is not None:
        return squash(icon.parent.get_text(" ", strip=True)) or None
    return None


def _teacher_from(node) -> tuple[str | None, str | None]:
    link = node.select_one('a[href*="ppc.php?guid="]')
    if link is None:
        return None, None
    found = GUID_RE.search(link.get("href") or "")
    return tidy_full_name(link.get_text(" ", strip=True)), (found.group(1) if found else None)


def parse_session_page(html: str) -> list[SessionExam]:
    """Разобрать страницу сессии. Пустой список — «ещё не готово» или нет пар."""
    if session_not_ready(html):
        return []
    soup = BeautifulSoup(html, "lxml")
    exams: list[SessionExam] = []

    # 1) Блочная вёрстка (как у недельного расписания).
    for item in soup.select("li.step-item"):
        day_node = item.select_one("span.step-title")
        day = squash(day_node.get_text(" ", strip=True)) if day_node else None
        for block in item.select("div.mb-4"):
            title = block.select_one("p.mb-2.fw-semi-bold.text-dark")
            if title is None:
                continue
            badge = title.select_one("span.badge")
            badge_text = ""
            if badge is not None:
                badge_text = f"{badge.get('title') or ''} {badge.get_text(' ', strip=True)}"
                badge.decompose()
            subject = squash(title.get_text(" ", strip=True))
            if not subject or is_junk_subject(subject):
                continue
            control = _control_type(badge_text) or _control_type(block.get_text(" ", strip=True))
            if control is None:
                continue
            teacher_name, teacher_guid = _teacher_from(block)
            exams.append(
                SessionExam(
                    subject=subject,
                    control_type=control,
                    teacher_name=teacher_name,
                    teacher_guid=teacher_guid,
                    date=day,
                    time=_time_from_block(block),
                    room=_room_from_block(block),
                )
            )

    if exams:
        return exams

    # 2) Резервный путь — таблица сессии.
    for table in soup.select("table"):
        for row in table.select("tr"):
            cells = [squash(cell.get_text(" ", strip=True)) for cell in row.find_all("td")]
            if len(cells) < 2:
                continue
            control = _control_type(" ".join(cells))
            if control is None:
                continue
            subject = next(
                (
                    cell
                    for cell in cells
                    if len(cell) > 3
                    and _control_type(cell) is None
                    and not re.fullmatch(r"[\d.:\s-]+", cell)
                ),
                "",
            )
            if not subject or is_junk_subject(subject):
                continue
            teacher_name, teacher_guid = _teacher_from(row)
            date = next((cell for cell in cells if re.match(r"^\d{1,2}\.\d{1,2}", cell)), None)
            exams.append(
                SessionExam(
                    subject=subject,
                    control_type=control,
                    teacher_name=teacher_name,
                    teacher_guid=teacher_guid,
                    date=date,
                    time=_time_from_block(row),
                    room=_room_from_block(row),
                )
            )
    return exams


def sync_schedule_session(
    settings: Settings,
    *,
    groups: list[str] | None = None,
    limit: int = 0,
    delay: tuple[float, float] = (1.2, 1.8),
) -> dict:
    """Разовый парсинг сессии без записи в БД (схемы под сессию пока нет).

    `groups=None` — все активные группы из `study_groups`. Команда безопасна:
    «ещё не готово» считается штатным ответом (`not_ready`), 403 — штатной
    паузой с остановкой прогона.
    """
    from .. import repository

    codes = groups or [group["code"] for group in repository.schedule_groups()]
    if limit and limit > 0:
        codes = codes[:limit]

    stats: dict = {
        "groups": len(codes),
        "pages": 0,
        "not_ready": 0,
        "exams": 0,
        "errors": 0,
        "samples": [],
    }
    if not codes:
        return stats

    with ScheduleClient(settings, delay=delay) as client:
        for code in codes:
            try:
                html = client.session_page(code)
                stats["pages"] += 1
                if session_not_ready(html):
                    stats["not_ready"] += 1
                    continue
                exams = parse_session_page(html)
                stats["exams"] += len(exams)
                if exams and len(stats["samples"]) < 5:
                    first = exams[0]
                    stats["samples"].append(
                        f"{code}: {first.subject} / {first.control_type} / {first.teacher_name}"
                    )
            except Exception as exc:  # noqa: BLE001 — одна группа не рвёт прогон
                stats["errors"] += 1
                logger.warning("session: ошибка %s: %s: %s", code, type(exc).__name__, exc)
    logger.info("session готов: %s", stats)
    return stats
