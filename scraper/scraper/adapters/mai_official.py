"""Адаптер официальных страниц МАИ и кафедр.

Извлекает структуру вуза: кафедры, преподавателей (ФИО, степень, профиль,
дисциплины) и ссылки на методички. Всё, что не удалось распознать, остаётся
пустым — данные не выдумываются.
"""
from __future__ import annotations

import re

from .selectors import safe_attr, safe_text
from .universal import UniversalWebAdapter

FIO_RE = re.compile(r"^[А-ЯЁ][а-яё\-]+(?:\s+[А-ЯЁ][а-яё\-]+){1,2}$")
FIO_SHORT_RE = re.compile(r"^[А-ЯЁ][а-яё\-]+\s+[А-ЯЁ]\.\s?[А-ЯЁ]?\.?$")
DEGREE_RE = re.compile(
    r"(д\.\s?[тфк]\.\s?н\.|к\.\s?[тфк]\.\s?н\.|доктор\s+\w+\s+наук|кандидат\s+\w+\s+наук|доцент|профессор)",
    re.IGNORECASE,
)
# Учёная степень важнее звания: «кандидат технических наук» приоритетнее «доцент».
SCIENCE_DEGREE_RE = re.compile(
    r"(д\.\s?[тфк]\.\s?н\.|к\.\s?[тфк]\.\s?н\.|доктор\s+\w+\s+наук|кандидат\s+\w+\s+наук)",
    re.IGNORECASE,
)
ACADEMIC_TITLE_RE = re.compile(r"(доцент|профессор)", re.IGNORECASE)
DEPARTMENT_RE = re.compile(r"кафедра\s*№?\s*([0-9]{2,4}[А-Яа-я]?|И-\d{1,2})", re.IGNORECASE)
SUBJECT_HINT_RE = re.compile(r"(дисциплин|преподаёт|преподает|читает|курс[ыа]?)", re.IGNORECASE)

MAX_TEACHERS_PER_PAGE = 60
# Карточная вёрстка (например /control/307-staff/): ФИО вынесено в заголовок.
HEADING_TAGS = frozenset({"h2", "h3", "h4", "h5"})


def _split_camelcase_fio(text: str) -> str:
    """Разделяет склеенные CamelCase ФИО (`ИвановИван` -> `Иванов Иван`)."""
    return re.sub(r"([а-яё])([А-ЯЁ])", r"\1 \2", str(text or ""))


class MaiOfficialAdapter(UniversalWebAdapter):
    """Специализированный адаптер для mai.ru и страниц кафедр."""

    name = "mai_official"

    def _department_code_from_text(self, text: str) -> str | None:
        """Код кафедры: явный `department_code` → «кафедра N» в тексте → regex из конфига.

        Для страниц вида `/control/staff-304/` кода в тексте нет, поэтому источник
        задаёт `department_code_regex: "staff-(\\d{3})|(\\d{3})-staff"` либо
        фиксированный `department_code`.
        """
        static = str(self.config.get("department_code") or "").strip()
        if static:
            return static.upper()

        match = DEPARTMENT_RE.search(text or "")
        if match:
            return match.group(1).upper()

        pattern = self.config.get("department_code_regex")
        if pattern:
            try:
                found = re.search(pattern, text or "")
            except re.error:
                return None
            if found:
                for value in found.groups() or (found.group(0),):
                    if value:
                        return str(value).upper()
        return None

    def extract_teachers(self, soup, url: str) -> list:
        from .base import TeacherCandidate

        if soup is None:
            return []

        container_selector = self.config.get("teachers_container", "main, .content, #content, body")
        containers = []
        for selector in str(container_selector).split(","):
            containers.extend(soup.select(selector.strip()))
        root = containers[0] if containers else soup

        department_code = self._department_code_from_text(
            f"{url} {safe_text(soup, 'h1')} {safe_text(soup, 'title')}"
        )
        teacher_link_pattern = self.config.get("teacher_link_pattern", "/employees/")

        found: list[TeacherCandidate] = []
        seen: set[str] = set()

        rows = list(root.select("tr"))
        rows += list(root.select(self.config.get("teacher_card_selector", ".employee, .person, li")))
        if self.config.get("scan_headings", True):
            rows += list(root.select(", ".join(sorted(HEADING_TAGS))))

        for row in rows:
            text = _split_camelcase_fio(row.get_text(" ", strip=True))
            if not text or len(text) > 400:
                continue

            name = ""
            for link in row.select("a"):
                candidate = _split_camelcase_fio(link.get_text(" ", strip=True))
                if FIO_RE.match(candidate) or FIO_SHORT_RE.match(candidate):
                    name = candidate
                    break
            if not name:
                for word in re.split(r"[,;|]", text):
                    word = _split_camelcase_fio(word.strip())
                    if FIO_RE.match(word) or FIO_SHORT_RE.match(word):
                        name = word
                        break
            if not name or name in seen:
                continue
            seen.add(name)

            # У заголовка-карточки учёная степень указана в соседнем тексте.
            context = text
            if row.name in HEADING_TAGS and row.parent is not None:
                context = row.parent.get_text(" ", strip=True)[:400]
            degree_match = SCIENCE_DEGREE_RE.search(context) or ACADEMIC_TITLE_RE.search(context)
            profile_link = ""
            if teacher_link_pattern:
                for link in row.select("a"):
                    href = str(link.get("href") or "")
                    if teacher_link_pattern in href:
                        profile_link = href
                        break

            subjects: list[str] = []
            if SUBJECT_HINT_RE.search(text):
                tail = text.split(":", 1)[-1]
                subjects = [part.strip() for part in tail.split(",") if 2 < len(part.strip()) < 80][:5]

            found.append(
                TeacherCandidate(
                    full_name=name,
                    department_code=department_code,
                    academic_degree=degree_match.group(1).strip() if degree_match else None,
                    official_url=profile_link or None,
                    subjects=subjects,
                    bio=None,
                )
            )
            if len(found) >= MAX_TEACHERS_PER_PAGE:
                break

        return found