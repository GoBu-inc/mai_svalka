"""Общие индексы справочников МАИ для автопривязки материалов (Фаза 8 → 9).

Вынесено из `adapters/github_mai.py`, чтобы один и тот же код использовали
GitHub-адаптер и Telegram-движок (`tg/discover.py`, `tg/harvester.py`):

* `SubjectIndex` — точный/алиасный матч предмета по `subjects` (1 627 записей);
* `TeacherIndex` — фамилии преподавателей с защитой от омонимов;
* `GroupIndex` — шифры групп `study_groups` → институт и курс;
* `detect_institute_number` / `detect_course` / `dominant_institute` /
  `dominant_course` — привязка по тексту и путям файлов.

Модуль лёгкий: только `re` и `privacy` (никаких ML/сети/БД), поэтому его
спокойно импортирует сервис `scraper` — см. `tests/test_no_ml_imports.py`.
"""
from __future__ import annotations

import re
from typing import Any

from . import privacy
from .subject_normalizer import (
    MAI_SLANG_SEED,
    SHORT_ACADEMIC_TERMS,
    normalize_alias_key,
)

_NON_WORD_RE = re.compile(r"[^0-9a-zа-яё]+")
_INSTITUTE_FOLDER_RE = re.compile(
    r"(?:(?<![0-9A-Za-zА-Яа-яЁё])(?i:институт)\s*№?\s*"
    r"|(?:^|(?<=[/\\_ \-\u2014]))И\s*[-_]?\s*)(\d{1,2})(?![0-9.])"
)
_COURSE_FOLDER_RE = re.compile(
    r"(?:^|[^0-9])(\d)\s*[-_ ]*\s*(?:курс\b|course\b)", re.IGNORECASE
)
_SEMESTER_FOLDER_RE = re.compile(
    r"(?:(?:^|[^0-9a-zа-яё])(\d{1,2})\s*[-_ ]*\s*(?:семестр\w*|сем\.?|sem(?:ester)?)\b"
    r"|\bsem[_\-]?(\d{1,2})(?![0-9]))",
    re.IGNORECASE,
)
_GROUP_WITH_NO_RE = re.compile(
    r"[МMТT]\s*(\d{1,2})\s*[ОOо0]\s*[-–—_ ]?\s*(\d{1,3})", re.IGNORECASE
)
_GROUP_TOKEN_RE = re.compile(
    r"[МMТT]\s*\d{1,2}\s*[ОOо0](?:\s*[-–—_ ]?\s*\d{1,3})?"
    r"(?:\s*[-–—_ ]?\s*[А-ЯЁA-Zа-яё]{1,4})?(?:\s*[-–—_ ]?\s*\d{2})?",
    re.IGNORECASE,
)
_GENERIC_SUBJECT_KEYS = frozenset(
    {"другое", "прочее", "общее", "новый предмет", "new subject", "физическая культура"}
)
#: Короткие (3 буквы) алиасы, которые не должны матчиться: слишком общие.
_SHORT_ALIAS_BLOCKLIST = frozenset({"кр", "дз", "лр", "пз", "сем", "экз", "кт", "ргр"})
#: Общие слова-алиасы («материалы», «литература» и т.п.) — НИКОГДА не повод
#: привязать предмет. Живой баг Пакета F1: алиас «материалы» у предмета
#: «Материаловедение» (id 21) ловил название форум-топика «Учебные материалы»
#: и всем материалам темы ставил предмет «Материаловедение» + «Институт №9».
_GENERIC_ALIAS_KEYS = frozenset(
    {
        "материалы",
        "материал",
        "учебные материалы",
        "учебный материал",
        "пособия",
        "пособие",
        "литература",
        "документы",
        "файлы",
        "прочее",
        "разное",
        "задачи",
        "ответы",
        "шпаргалки",
        "билеты",
        "экзамен",
        "конспект",
        "конспекты",
        "лекции",
        "лабы",
        "лабораторные",
        "курсовые",
        "тесты",
    }
)


def normalize_key(text: str | None) -> str:
    """Нижний регистр, ё→е, пунктуация → пробелы (единый `normalize_alias_key`)."""
    return normalize_alias_key(text)


#: Латиница → кириллица: `M3O-211B` ≡ `М3О-211Б`, `terver` ≡ `тервер`.
_TRANSLIT = str.maketrans(
    {
        "a": "а", "b": "б", "c": "с", "d": "д", "e": "е", "f": "ф", "g": "г",
        "h": "н", "i": "и", "j": "й", "k": "к", "l": "л", "m": "м", "n": "н",
        "o": "о", "p": "р", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
        "v": "в", "w": "в", "x": "х", "y": "у", "z": "з",
    }
)


def translit_key(text: str | None) -> str:
    """Нормализованный ключ с латиницей, приведённой к кириллице."""
    return normalize_key(text).translate(_TRANSLIT)


def compact_group_code(value: str | None) -> str:
    """Шифр группы без разделителей и регистра: `М8О-211Б-25` → `м8о211б25`."""
    return re.sub(r"[^0-9a-zа-яё]", "", translit_key(value))


def iter_group_tokens(text: str | None) -> list[str]:
    """Найденные в тексте токены шифров групп (`М8О-211БВ-25`, `M3O 304B 22`).

    Публичная обёртка над `_GROUP_TOKEN_RE`, чтобы авто-раскладку по дереву
    (`maintenance.py`) и адаптеры использовало одно и то же правило.
    """
    return [match.group(0) for match in _GROUP_TOKEN_RE.finditer(str(text or ""))]



class SubjectIndex:
    """Точный/алиасный матч предмета по справочнику `subjects` (1 627 записей).

    Сначала ищется точная словоформа («дискретная математика»), затем — мягкая
    основа для длинных слов (`дискретная`/`дискретной` → `дискрет`), чтобы
    конспекты в косвенных падежах («по дискретной математике») тоже находились.
    Короткие слова (< 7 символов) сравниваются строго: иначе `физика` цепляла бы
    `физико-математический`.
    """

    #: Слова короче не стеммим (защита от ложных совпадений).
    STEM_MIN_LEN = 7
    #: Сколько символов срезать с конца длинного слова при мягком сравнении.
    STEM_TRIM = 2

    def __init__(self, subjects: list[dict[str, Any]]) -> None:
        seen: set[tuple[str, int]] = set()
        self._keys: list[tuple[str, int, str]] = []
        self._meta: dict[int, tuple[set[int], set[int]]] = {}
        seed_by_target: dict[str, tuple[str, ...]] = {
            translit_key(target): tuple(alias for alias, _atype, _prio in entries)
            for target, entries in MAI_SLANG_SEED
        }
        for subject in subjects or []:
            try:
                subject_id = int(subject.get("id"))
            except (TypeError, ValueError):
                continue
            name = str(subject.get("canonical_name") or "").strip()
            insts = {
                int(x) for x in (subject.get("institute_numbers") or ()) if x is not None
            }
            if subject.get("institute_number") is not None:
                try:
                    insts.add(int(subject["institute_number"]))
                except (TypeError, ValueError):
                    pass
            sems = {int(x) for x in (subject.get("semesters") or ()) if x is not None}
            self._meta[subject_id] = (insts, sems)
            seed_aliases = seed_by_target.get(translit_key(name), ())
            for raw in [name, *(subject.get("aliases") or []), *seed_aliases]:
                key = translit_key(raw)
                if len(key.replace(" ", "")) < 3 or key in _GENERIC_SUBJECT_KEYS:
                    continue
                if key in _SHORT_ALIAS_BLOCKLIST or key in _GENERIC_ALIAS_KEYS:
                    continue
                if (key, subject_id) in seen:
                    continue
                seen.add((key, subject_id))
                self._keys.append((key, subject_id, name))
        # Длинные ключи важнее: «теория вероятностей» точнее «вероятность».
        self._keys.sort(key=lambda item: (-len(item[0]), item[1]))
        stem_seen: set[tuple[str, int]] = set()
        self._stem_keys: list[tuple[str, int, str]] = []
        for key, subject_id, name in self._keys:
            stem = self.stem_key(key)
            if stem == key or (stem, subject_id) in stem_seen:
                continue
            stem_seen.add((stem, subject_id))
            self._stem_keys.append((stem, subject_id, name))
        self._stem_keys.sort(key=lambda item: (-len(item[0]), item[1]))

    @classmethod
    def stem_word(cls, word: str) -> str:
        return word[: -cls.STEM_TRIM] if len(word) >= cls.STEM_MIN_LEN else word

    @classmethod
    def stem_key(cls, key: str) -> str:
        return " ".join(cls.stem_word(word) for word in key.split(" "))

    def __bool__(self) -> bool:
        return bool(self._keys)

    @staticmethod
    def _best_match(
        keys: list[tuple[str, int, str]], haystack: str, min_len: int
    ) -> list[tuple[int, str]]:
        best_len = 0
        best: list[tuple[int, str]] = []
        for key, subject_id, name in keys:
            if len(key) < max(3, int(min_len)):
                continue
            if f" {key} " in haystack:
                found = True
            elif " " not in key:
                found = bool(
                    re.search(rf"(?<![0-9a-zа-я]){re.escape(key)}(?![0-9a-zа-я])", haystack)
                )
            else:
                found = False
            if not found:
                continue
            size = len(key)
            if size > best_len:
                best_len = size
                best = [(subject_id, name)]
            elif size == best_len and (subject_id, name) not in best:
                best.append((subject_id, name))
        return best

    def _disambiguate(
        self,
        candidates: list[tuple[int, str]],
        *,
        institute_number: int | None,
        semester: int | None,
    ) -> tuple[int, str] | None:
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        if institute_number is None and semester is None:
            return None
        scored: list[tuple[int, int, str]] = []
        for sid, name in candidates:
            insts, sems = self._meta.get(sid, (set(), set()))
            score = 0
            if semester is not None and sems:
                if int(semester) in sems:
                    score += 3 if int(semester) == 1 else 2
                else:
                    score -= 1
            if institute_number is not None and insts and int(institute_number) in insts:
                score += 1
            scored.append((score, sid, name))
        top_score = max(item[0] for item in scored)
        if top_score <= 0:
            return None
        winners = [(sid, name) for sc, sid, name in scored if sc == top_score]
        return winners[0] if len(winners) == 1 else None

    def match(
        self,
        *texts: str | None,
        min_len: int = 3,
        institute_number: int | None = None,
        semester: int | None = None,
    ) -> tuple[int | None, str, str]:
        haystack = " " + " ".join(translit_key(text) for text in texts if text) + " "
        if len(haystack.strip()) < 4:
            return None, "", "none"
        best = self._best_match(self._keys, haystack, min_len)
        if not best:
            stemmed = " " + self.stem_key(haystack.strip()) + " "
            best = self._best_match(self._stem_keys, stemmed, min_len)
        if len(best) == 1:
            return best[0][0], best[0][1], "exact"
        if best:
            picked = self._disambiguate(
                best, institute_number=institute_number, semester=semester
            )
            if picked is not None:
                return picked[0], picked[1], "exact"
            return None, "", "ambiguous"
        return None, "", "none"


class TeacherIndex:
    """Фамилии преподавателей с защитой от омонимов (привязка автора)."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._by_surname: dict[str, list[dict[str, Any]]] = {}
        for row in rows or []:
            surname = normalize_key(row.get("surname"))
            if len(surname) < 3:
                continue
            try:
                teacher_id = int(row.get("id"))
            except (TypeError, ValueError):
                continue
            number = row.get("institute_number")
            self._by_surname.setdefault(surname, []).append(
                {
                    "id": teacher_id,
                    "normalized_name": str(row.get("normalized_name") or ""),
                    "institute_number": int(number) if number else None,
                }
            )

    def __bool__(self) -> bool:
        return bool(self._by_surname)

    def rare_surnames(self) -> set[str]:
        """Фамилии, встречающиеся в БД 1–2 раза: надёжное подтверждение «это МАИ»."""
        return {surname for surname, items in self._by_surname.items() if len(items) <= 2}

    def resolve(self, person: str, institute_number: int | None) -> tuple[int | None, str]:
        key = normalize_key(person)
        surname = key.split(" ")[0] if key else ""
        items = self._by_surname.get(surname) or []
        if len(items) == 1:
            return int(items[0]["id"]), str(items[0]["normalized_name"])
        if institute_number:
            filtered = [i for i in items if i["institute_number"] == int(institute_number)]
            if len(filtered) == 1:
                return int(filtered[0]["id"]), str(filtered[0]["normalized_name"])
        return None, ""


_COMPACT_GROUP_RE = re.compile(
    r"^[мт](\d{1,2})[о0](\d{1,3})([а-яё]*?)(?:\d{2})?$"
)


def _group_struct_key(compact_code: str) -> tuple[int, str, str] | None:
    """Структурный ключ группы `(institute_num, group_digits, level_letter)`."""
    m = _COMPACT_GROUP_RE.match(compact_code)
    if not m:
        return None
    inst_num = int(m.group(1))
    group_digits = m.group(2)
    letters = m.group(3) or ""
    level_letter = letters[:1]
    return (inst_num, group_digits, level_letter)


class GroupIndex:
    """Шифры групп МАИ из `study_groups`: `М8О-211Б-25` → институт 8, курс 2."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._exact: dict[str, tuple[Any, Any, Any, str]] = {}
        self._struct: dict[tuple[int, str, str], tuple[Any, Any, Any, str]] = {}
        self._prefix7: dict[str, tuple[Any, Any, Any, str]] = {}
        for row in rows or []:
            code = str(row.get("code") or "")
            key = compact_group_code(code)
            if not key:
                continue
            try:
                course = int(row.get("course") or 0) or None
            except (TypeError, ValueError):
                course = None
            institute_id = int(row["institute_id"]) if row.get("institute_id") else None
            number = int(row["number"]) if row.get("number") else None
            value = (number, course, institute_id, code)
            self._exact.setdefault(key, value)
            s_key = _group_struct_key(key)
            if s_key is not None:
                self._struct.setdefault(s_key, value)
            if len(key) >= 7:
                self._prefix7.setdefault(key[:7], value)

    def __bool__(self) -> bool:
        return bool(self._exact)

    def match(self, text: str | None) -> tuple[int | None, int | None, str] | None:
        if not text:
            return None
        for match in _GROUP_TOKEN_RE.finditer(str(text)):
            token = match.group(0)
            key = compact_group_code(token)
            found = self._exact.get(key)
            if found is None:
                s_key = _group_struct_key(key)
                if s_key is not None and s_key[2]:
                    found = self._struct.get(s_key)
                elif len(key) >= 7:
                    found = self._prefix7.get(key[:7])
            if found:
                number, course, _institute_id, code = found
                return number, course, code
            parsed = _GROUP_WITH_NO_RE.match(token)
            if parsed:
                number = int(parsed.group(1))
                digits = parsed.group(2) or ""
                course = int(digits[0]) if digits else None
                return (
                    number if 1 <= number <= 14 else None,
                    course if course and 1 <= course <= 6 else None,
                    token,
                )
        return None


def detect_institute_number(*values: str | None, group_index: Any = None) -> int | None:
    """Номер института: шифр группы → папка `И4` → «Кафедра 402»."""
    text = " ".join(str(value) for value in values if value)
    if group_index:
        found = group_index.match(text)
        if found and found[0]:
            return int(found[0])
    number = privacy.extract_institute_number(text)
    if number:
        return number
    match = _INSTITUTE_FOLDER_RE.search(text)
    if match:
        candidate = int(match.group(1))
        if 1 <= candidate <= 14:
            return candidate
    return privacy.institute_from_department(text[:5000])


def detect_course(*values: str | None, group_index: Any = None) -> int | None:
    """Курс: шифр группы (`М8О-2xx` → 2) или папки `2_курс` / `3_sem` → 2."""
    text = " ".join(str(value) for value in values if value)
    if group_index:
        found = group_index.match(text)
        if found and found[1]:
            return int(found[1])
    match = _GROUP_WITH_NO_RE.search(text)
    if match and match.group(2):
        candidate = int(match.group(2)[0])
        if 1 <= candidate <= 6:
            return candidate
    match = _COURSE_FOLDER_RE.search(text)
    if match:
        candidate = int(match.group(1))
        return candidate if 1 <= candidate <= 6 else None
    match = _SEMESTER_FOLDER_RE.search(text)
    if match:
        raw_sem = match.group(1) or match.group(2)
        if raw_sem:
            sem_num = int(raw_sem)
            if 1 <= sem_num <= 12:
                return min(6, (sem_num + 1) // 2)
    return None


def detect_semester(*values: str | None, group_index: Any = None) -> int | None:
    """Извлекает номер семестра (1..12): `1 сем`, `sem_2`, `3 семестр`, курс+полугодие."""
    text = " ".join(str(value) for value in values if value)
    if not text.strip():
        return None
    match = _SEMESTER_FOLDER_RE.search(text)
    if match:
        raw_sem = match.group(1) or match.group(2)
        if raw_sem:
            sem_num = int(raw_sem)
            if 1 <= sem_num <= 12:
                return sem_num
    course = detect_course(text, group_index=group_index)
    if course is not None:
        low = text.lower()
        if any(tok in low for tok in ("осенн", "1 полугод", "нечетн", "нечётн")):
            return course * 2 - 1
        if any(tok in low for tok in ("весенн", "2 полугод", "четн", "чётн")):
            return course * 2
    return None


def _mode(values: list[int]) -> int | None:
    if not values:
        return None
    counts: dict[int, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return max(counts.items(), key=lambda item: (item[1], -item[0]))[0]


def dominant_institute(paths: list[str], group_index: Any = None) -> int | None:
    """Институт репозитория = самый частый институт среди отобранных файлов."""
    numbers = [
        number
        for number in (detect_institute_number(str(path), group_index=group_index) for path in paths)
        if number
    ]
    return _mode(numbers)


def dominant_course(paths: list[str], group_index: Any = None) -> int | None:
    """Курс репозитория = самый частый курс среди отобранных файлов."""
    courses = [
        course
        for course in (detect_course(str(path), group_index=group_index) for path in paths)
        if course
    ]
    return _mode(courses)


__all__ = [
    "GroupIndex",
    "SubjectIndex",
    "TeacherIndex",
    "compact_group_code",
    "detect_course",
    "detect_institute_number",
    "detect_semester",
    "dominant_course",
    "dominant_institute",
    "iter_group_tokens",
    "normalize_key",
    "translit_key",
]
