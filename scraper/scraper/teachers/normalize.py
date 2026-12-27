"""Нормализация ФИО: фамилия, инициалы, ключ сопоставления (SCR-006)."""
from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

try:
    from mai_common.privacy_core.names_dict import _FIRST_NAMES  # type: ignore[import-not-found]
except ImportError:
    _FIRST_NAMES = frozenset()

_FIRST_NAMES_NORM: frozenset[str] = frozenset(
    str(name).strip().lower().replace("ё", "е") for name in _FIRST_NAMES if name
)

TITLES = (
    "к.т.н.", "к.ф.-м.н.", "к.ф.н.", "к.э.н.", "д.т.н.", "д.ф.-м.н.", "д.ф.н.",
    "кандидат наук", "доктор наук", "доцент", "профессор", "ст. преподаватель",
    "старший преподаватель", "ассистент", "ph.d.", "phd",
)

_NON_LETTERS = re.compile(r"[^а-яa-z\-]")
_SPACES = re.compile(r"\s+")

_NON_PERSON_TOKENS: frozenset[str] = frozenset(
    {
        "республика",
        "область",
        "край",
        "округ",
        "город",
        "университет",
        "институт",
        "академия",
        "кафедра",
        "факультет",
        "лаборатория",
        "отдел",
        "доска",
        "нет",
        "аудитория",
        "корпус",
        "кабинет",
        "сайт",
        "портал",
        "расписание",
        "москва",
        "россия",
        "федерация",
        "министерство",
        "бурятия",
        "татарстан",
        "башкортостан",
        "маи",
        "мгу",
        "мгту",
        "мфти",
    }
)

_STRICT_OBLIQUE_ADJ_RE = re.compile(
    r"(?:ого|его|ому|ему|ыми|ими|ое|ее|ую|юю)$"
)
_SOFT_ADJ_RE = re.compile(r"(?:ой|ей|ых|их|ая|яя)$")
_PATRONYMIC_RE = re.compile(
    r"(?:ович|евич|ич|овна|евна|ична|овича|евича|ича|овны|евны|ичны)$"
)


def _is_known_first_name(token: str) -> bool:
    if not token or not _FIRST_NAMES_NORM:
        return False
    if token in _FIRST_NAMES_NORM:
        return True
    if len(token) >= 4 and token.endswith(("а", "я")):
        stem = token[:-1]
        if (
            stem in _FIRST_NAMES_NORM
            or f"{stem}й" in _FIRST_NAMES_NORM
            or f"{stem}ь" in _FIRST_NAMES_NORM
        ):
            return True
    return False


def _is_non_person_tokens(tokens: list[str]) -> bool:
    if any(tok in _NON_PERSON_TOKENS for tok in tokens):
        return True
    if _STRICT_OBLIQUE_ADJ_RE.search(tokens[0]):
        return True
    has_initials = any(len(tok) == 1 for tok in tokens[1:])
    if len(tokens) >= 2 and not has_initials:
        if any(_STRICT_OBLIQUE_ADJ_RE.search(tok) for tok in tokens):
            return True
        if (
            _SOFT_ADJ_RE.search(tokens[0])
            and not _is_known_first_name(tokens[0])
            and not _is_known_first_name(tokens[1])
        ):
            return True
    if len(tokens) == 2 and not has_initials:
        if _is_known_first_name(tokens[0]) and _PATRONYMIC_RE.search(tokens[1]):
            return True
    return False


@dataclass(slots=True)
class NameParts:
    full_name: str
    surname: str
    initials: str
    normalized_name: str


def normalize_fio(raw: str) -> NameParts | None:
    """«Чечиков А.Б.» / «Чечиков Александр Борисович» → ('чечиков', 'аб')."""
    original = (raw or "").strip()
    if not original:
        return None

    text = original.lower().replace("ё", "е")
    for title in TITLES:
        text = text.replace(title, " ")
    text = text.replace(".", " ")
    text = _SPACES.sub(" ", text).strip()

    tokens = [_NON_LETTERS.sub("", token) for token in text.split(" ")]
    tokens = [token for token in tokens if len(token) >= 1]
    if not tokens:
        return None

    surname = tokens[0]
    if len(surname) < 2:
        return None
    if _is_non_person_tokens(tokens):
        return None

    rest = tokens[1:]
    if len(rest) >= 2:
        initials = f"{rest[0][0]}{rest[1][0]}"
    elif len(rest) == 1:
        initials = rest[0][0]
    else:
        initials = ""

    normalized = f"{surname} {initials}".strip()
    full_name = _clean_full_name(original)
    return NameParts(
        full_name=full_name,
        surname=surname,
        initials=initials,
        normalized_name=normalized,
    )


def _clean_full_name(raw: str) -> str:
    text = raw.replace("ё", "е")
    lowered = text.lower()
    for title in TITLES:
        index = lowered.find(title)
        if index >= 0:
            text = text[:index] + text[index + len(title) :]
            lowered = text.lower()
    text = _SPACES.sub(" ", text).strip(" ,;-")
    return text[:200] or "Без имени"


def guess_department_code(raw: str | None) -> str | None:
    """Извлекает код кафедры из произвольной строки («кафедра 304» → '304')."""
    if not raw:
        return None
    match = re.search(r"(?:кафедра\s*№?\s*)?([0-9]{2,4}[А-Яа-я]?|И-\d{1,2})", raw, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    return None
