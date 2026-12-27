"""HTML-парсер страниц расписания МАИ и разбор спецификаций недель."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .models import (
    GUID_RE,
    Pair,
    _lesson_code,
    is_junk_subject,
    squash,
    tidy_full_name,
)

#: Неделя-«зонд»: одна неделя покрывает 100 % предметов (разведка 13.12.2026),
#: вторая запрашивается только если первая пустая (поздний старт семестра).
PROBE_WEEK = 6
#: Вторая неделя-фолбэк (2/3 семестра).
FALLBACK_WEEK = 12


class ScheduleParser:
    """Парсер HTML расписания группы и диапазонов учебных недель."""

    @staticmethod
    def parse_page(html: str) -> list[Pair]:
        """Разобрать HTML расписания группы в список пар."""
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

    @staticmethod
    def weeks_from_page(html: str) -> list[int]:
        """Номера недель из навигации страницы (`…&week=N`)."""
        return sorted({int(value) for value in re.findall(r"[?&]week=(\d+)", html)})

    @staticmethod
    def pick_probe_weeks(weeks: list[int]) -> tuple[int, int]:
        """Две недели середины семестра (1/3 и 2/3 списка)."""
        if not weeks:
            return PROBE_WEEK, FALLBACK_WEEK
        first_index = max(0, len(weeks) // 3 - 1)
        second_index = max(first_index, min(len(weeks) - 1, (2 * len(weeks)) // 3 - 1))
        return weeks[first_index], weeks[second_index]

    @staticmethod
    def parse_weeks_spec(
        raw: str | None,
        *,
        exclude: str | None = None,
        max_week: int = 18,
    ) -> list[int]:
        """Разобрать список недель с диапазонами: `1-5,8-18` (+ `--exclude-weeks 6,7`)."""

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


def parse_schedule_page(html: str) -> list[Pair]:
    return ScheduleParser.parse_page(html)


def weeks_from_page(html: str) -> list[int]:
    return ScheduleParser.weeks_from_page(html)


def pick_probe_weeks(weeks: list[int]) -> tuple[int, int]:
    return ScheduleParser.pick_probe_weeks(weeks)


def parse_weeks_spec(
    raw: str | None,
    *,
    exclude: str | None = None,
    max_week: int = 18,
) -> list[int]:
    return ScheduleParser.parse_weeks_spec(raw, exclude=exclude, max_week=max_week)
