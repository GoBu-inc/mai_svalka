"""Санитайзер заголовков и имён файлов (`TitleSanitizer`, `sanitize_title`, `sanitize_filename`)."""
from __future__ import annotations

import re

from .names_dict import (
    _mask_two_word_and_camel,
    _replace_person_full,
    _replace_person_initials,
)
from .patterns import (
    REDACTED,
    _ANY_URL_RE,
    _GROUP_SHORT_TITLE_RE,
    _PERSON_FULL_RE,
    _PERSON_INITIALS_RE,
    _STUDENT_CONTEXT_RE,
    _mask_group_codes,
    mask_local_paths,
    mask_secrets,
)
from .public_contacts import _mask_links_and_contacts, _sub_identity, fix_mojibake
from .scientists import _LATIN_TITLE_KEEP_WORDS
from .text_sanitizer import _strip_lone_surnames

_FILENAME_KINDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"лр|лабораторн|лаб(?![оа-я])", re.IGNORECASE), "Лабораторная_работа"),
    (re.compile(r"практик|семинар|пз\b", re.IGNORECASE), "Практическая_работа"),
    (re.compile(r"лекц|лекция", re.IGNORECASE), "Лекция"),
    (re.compile(r"конспект", re.IGNORECASE), "Конспект"),
    (re.compile(r"курсов(ая|ой|ик)", re.IGNORECASE), "Курсовая_работа"),
    (re.compile(r"билет|экзамен", re.IGNORECASE), "Экзаменационные_билеты"),
    (re.compile(r"контрольн|типов(ик|ой)", re.IGNORECASE), "Контрольная_работа"),
    (re.compile(r"домашн|дз\b", re.IGNORECASE), "Домашнее_задание"),
    (re.compile(r"реферат", re.IGNORECASE), "Реферат"),
    (re.compile(r"отч[её]т", re.IGNORECASE), "Отчёт"),
    (re.compile(r"методич|пособи|учебник|учебное", re.IGNORECASE), "Учебное_пособие"),
)
_NUMBER_IN_NAME_RE = re.compile(r"(?:№|no\.?|num)?\s*[-_ ]?(\d{1,2})(?!\d)", re.IGNORECASE)
_LAB_TITLE_RE = re.compile(r"^\s*лр\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_LECTURE_TITLE_RE = re.compile(r"^\s*лекц\w*\s*[№\-–—]?\s*(\d{1,3})(?!\d)", re.IGNORECASE)
_KNOWN_LEAKED_LATIN_RE = re.compile(
    r"(?i)(?<![a-z])(?:esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin)(?![a-z])"
)
_LATIN_NAME_CONTEXT_RE = re.compile(
    r"(?i)(?:^|[\s(\[])(?:lr|lab|kp|kr)\s*[№_\-–—]?\s*\d{0,3}(?!\w)"
)
_LATIN_LAB_TITLE_RE = re.compile(
    r"^\s*(?:lr|lab)\s*[№_\-–—]?\s*(\d{1,3})(?!\d)(.*)$", re.IGNORECASE | re.DOTALL
)
_LATIN_KP_TITLE_RE = re.compile(r"^\s*(?:kp|kr)(?![A-Za-z])(.*)$", re.IGNORECASE | re.DOTALL)
_NUM_LATIN_LAB_RE = re.compile(
    r"^\s*(\d{1,3})\s+[A-Z][a-z'\-]{3,24}(?:\s+[A-Z][a-z'\-]{3,24})?\s*$"
)
_TITLE_GR_GROUP_RE = re.compile(
    r"(?:,\s*)?(?:МАИ\s*,?\s*)?(?<![А-Яа-яЁё])"
    r"(?:гр\.\s*(?:№\s*)?(?:[МMТTНH]?\d{1,2}[ОOо0ВBвЗ3]?[-–—\s]*\d{0,3}[A-ZА-ЯЁa-zа-яё0-9\-–—]*)"
    r"|групп[аы]?\s*(?:№\s*)?(?:[МMТTНH]?\d{1,2}[ОOо0ВBвЗ3]?[-–—]+\d{2,3}[A-ZА-ЯЁa-zа-яё0-9\-–—]*))",
    re.IGNORECASE,
)
_TRUNCATED_CHAT_TAIL_RE = re.compile(
    r"(?:^|(?:[,;:\-–—]|\s)+)(?:препода\s+зовут|зовут\s+препода|как\s+(?:его|её|ее|препода)\s+зовут"
    r"|не\s+помню\s+как\s+зовут|кто\s+вед[её]т|скиньте\s+пожалуйста|подскажите\s+кто)\b.*$",
    re.IGNORECASE,
)


def _strip_latin_surnames(text: str) -> str:
    """Убирает латинские фамилии студентов, сохраняя `_LATIN_TITLE_KEEP_WORDS`."""

    def _keep(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _LATIN_TITLE_KEEP_WORDS else " "

    return re.sub(
        r"(?<![A-Za-zА-Яа-яЁё0-9_])[A-Z][a-z'\-]{3,24}(?![A-Za-zА-Яа-яЁё0-9_])",
        _keep,
        text,
    )


def _drop_leading_latin_word(text: str) -> str:
    raw = str(text or "")
    match = re.match(r"^\s*([A-Za-z][A-Za-z'\-]{2,24})\b(.*)$", raw, re.DOTALL)
    if not match:
        return raw
    if match.group(1).lower() in _LATIN_TITLE_KEEP_WORDS:
        return raw
    return match.group(2)


def _canonical_lab_title(value: str) -> str:
    match = _LAB_TITLE_RE.match(value)
    if match:
        return f"Лабораторная работа {int(match.group(1))}"
    match = _LECTURE_TITLE_RE.match(value)
    if match:
        return f"Лекция {int(match.group(1))}"
    match = _NUM_LATIN_LAB_RE.match(value)
    if match:
        return f"Лабораторная работа {int(match.group(1))}"
    match = _LATIN_LAB_TITLE_RE.match(value)
    if match:
        tail = _drop_leading_latin_word(match.group(2) or "").strip(" .,:;-–—")
        suffix = f" {tail}" if tail else ""
        return f"Лабораторная работа {int(match.group(1))}{suffix}"
    match = _LATIN_KP_TITLE_RE.match(value)
    if match:
        rest = match.group(1) or ""
        number_match = re.match(r"\s*[№_\-–—]?\s*(\d{1,2})(?!\d)", rest)
        if number_match:
            number = f" {int(number_match.group(1))}"
            tail = rest[number_match.end() :]
        else:
            number = ""
            tail = _drop_leading_latin_word(rest)
        tail = tail.strip(" .,:;-–—")
        suffix = f" {tail}" if tail else ""
        return f"Курсовой проект{number}{suffix}"
    return value


def _cleanup_title_punctuation(value: str) -> str:
    """Схлопывает пустые кавычки/скобки (`« »`, `""`, `()`), `//`, `||`, висячие знаки и обрывки."""
    text = str(value or "")
    text = _TRUNCATED_CHAT_TAIL_RE.sub("", text)
    text = re.sub(r"(?:^|\s)[/\\|]{2,}(?:\s|$)|[/\\|]{2,}", " ", text)
    for _ in range(3):
        text = re.sub(r"«\s*[,.;:\-–—]*\s*»|“\s*”|„\s*“|\"\s*\"|'\s*'|\(\s*[,.;:\-–—]*\s*\)|\[\s*[,.;:\-–—]*\s*\]", " ", text)
        text = re.sub(r"«\s+", "«", text)
        text = re.sub(r"\s+»", "»", text)
        text = re.sub(r"\(\s*[,.;:]\s*", "(", text)
        text = re.sub(r"\s*[,;:]\s*\)", ")", text)
        text = re.sub(r"\(\s+", "(", text)
        text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"\s*,\s*(?:,\s*)+", ", ", text)
    text = re.sub(r"([:;])\s*,+", r"\1", text)
    text = re.sub(r"\s+,", ",", text)
    text = re.sub(r"(?:^|\s)[\-–—·•|/\\]+(?:\s|$)", " ", text)
    text = re.sub(r"[_]+", " ", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" .,:;-–—/|\\")


def _strip_title_groups(value: str) -> str:
    out = _TITLE_GR_GROUP_RE.sub(" ", value)
    out = _mask_group_codes(out)
    out = _GROUP_SHORT_TITLE_RE.sub(" ", out)
    out = _TITLE_GR_GROUP_RE.sub(" ", out)
    return re.sub(r"(?:,\s*)?МАИ\s*,?\s*гр\.?(?:\s*\[скрыто\])?\s*$", " ", out, flags=re.IGNORECASE)


def sanitize_title(title: str, *, owner_login: str = "", repo_name: str = "") -> str:
    """Публичный заголовок: без ФИО студента (вкл. 2-словные и CamelCase), шифра группы и ссылок."""
    value = fix_mojibake(str(title or ""))
    value = _ANY_URL_RE.sub(" ", value)
    value = mask_secrets(mask_local_paths(_mask_links_and_contacts(value)))
    value = _strip_title_groups(value)
    value = _KNOWN_LEAKED_LATIN_RE.sub(" ", value)
    value = _sub_identity(value, owner_login, repo_name)
    student_ctx = bool(_STUDENT_CONTEXT_RE.search(value))
    value = _PERSON_FULL_RE.sub(
        lambda m: " " if _replace_person_full(m, has_student_ctx=student_ctx) == REDACTED else m.group(0),
        value,
    )
    value = _PERSON_INITIALS_RE.sub(
        lambda m: _replace_person_initials(
            m, has_student_ctx=student_ctx, replacement=" ", full_line=value
        ),
        value,
    )
    value = _mask_two_word_and_camel(value, has_student_ctx=student_ctx)
    value = value.replace(REDACTED, " ")
    value = _strip_lone_surnames(value, body_mode=False)
    if _LATIN_NAME_CONTEXT_RE.search(value):
        value = _strip_latin_surnames(value)
    value = _cleanup_title_punctuation(value)
    value = _canonical_lab_title(value)
    if re.fullmatch(r"\d{1,3}", value or ""):
        value = "Учебный материал"
    return value[:200] or "Учебный материал"


def sanitize_filename(name: str, *, owner_login: str = "", repo_name: str = "") -> str:
    """Имя файла без ФИО/группы/ника: `ЛР3_Иванов_М8О-211Б-23.pdf` → `Лабораторная_работа_3.pdf`."""
    raw = fix_mojibake(str(name or "")).replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem = raw
    extension = ""
    if "." in raw:
        stem, tail = raw.rsplit(".", 1)
        cleaned_tail = re.sub(r"[^A-Za-z0-9]", "", tail).lower()
        extension = f".{cleaned_tail}" if cleaned_tail else ""

    stem = _ANY_URL_RE.sub(" ", stem)
    stem = mask_secrets(mask_local_paths(_mask_links_and_contacts(stem)))
    stem = _strip_title_groups(stem)
    stem = _sub_identity(stem, owner_login, repo_name)
    student_ctx = bool(_STUDENT_CONTEXT_RE.search(stem))
    stem = _PERSON_FULL_RE.sub(
        lambda m: " " if _replace_person_full(m, has_student_ctx=student_ctx) == REDACTED else m.group(0),
        stem,
    )
    stem = _PERSON_INITIALS_RE.sub(
        lambda m: _replace_person_initials(
            m, has_student_ctx=student_ctx, replacement=" ", full_line=stem
        ),
        stem,
    )
    stem = _mask_two_word_and_camel(stem, has_student_ctx=student_ctx)
    stem = stem.replace(REDACTED, " ")
    stem = _strip_lone_surnames(stem, body_mode=False)
    if _LATIN_NAME_CONTEXT_RE.search(stem):
        stem = _strip_latin_surnames(stem)

    label = "Учебный_материал"
    for pattern, value in _FILENAME_KINDS:
        if pattern.search(stem):
            label = value
            break

    number_match = _NUMBER_IN_NAME_RE.search(stem)
    suffix = f"_{int(number_match.group(1))}" if number_match else ""
    return f"{label}{suffix}{extension}"


def neutral_anonymous_filename(material_id: int, extension: str | None = None) -> str:
    """Нейтральное имя для HTTP-заголовка скачивания анонимного материала."""
    ext = re.sub(r"[^A-Za-z0-9]", "", str(extension or "")).lower()
    return f"material_{int(material_id)}.{ext or 'bin'}"


class TitleSanitizer:
    """Объектный фасад санитизации заголовков и имён файлов (`SPEC.md` §2.1)."""

    @classmethod
    def sanitize_title(
        cls, title: str, *, owner_login: str = "", repo_name: str = ""
    ) -> str:
        return sanitize_title(title, owner_login=owner_login, repo_name=repo_name)

    @classmethod
    def sanitize_filename(
        cls, name: str, *, owner_login: str = "", repo_name: str = ""
    ) -> str:
        return sanitize_filename(name, owner_login=owner_login, repo_name=repo_name)
