"""Публичные контакты, mojibake и метаданные источников (`mai_common.privacy_core`)."""
from __future__ import annotations

import re
from typing import Any

from . import patterns as _p
from .patterns import (
    ANONYMIZE_FLAG,
    ANONYMOUS_TAG,
    CODE_AT_TOKENS,
    CONTACT_PLACEHOLDER,
    INTERNAL_TAGS,
    MIN_USEFUL_TEXT_CHARS,
    NEUTRAL_STUDENT_DESCRIPTION,
    OFFICIAL_DOMAINS,
    PHONE_PLACEHOLDER,
    PLACEHOLDER_VALUES,
    REDACTED,
    _DEPARTMENT_RE,
    _EMAIL_RE,
    _GIT_RE,
    _GROUP_INSTITUTE_RE,
    _NICK_RE,
    _PHONE_RE,
    _PUBLIC_NICK_RE,
    _PUBLIC_SOCIAL_RE,
    _SOCIAL_RE,
    _STUDENT_TICKET_PUBLIC_RE,
    _TELEGRAM_RE,
)
from .names_dict import _mask_colon_student_surnames, _mask_two_word_and_camel
from .scientists import _is_non_surname_word

#: Признаки mojibake: UTF-8 байты кириллицы, прочитанные как cp1251/cp866 (`╨┤╨╗╤П`).
_MOJIBAKE_MARKERS = ("╨", "╤", "╬", "╧", "╪", "╫")


def _decode_mojibake_token(token: str) -> str | None:
    for encoding in ("cp866", "cp1251", "cp437"):
        try:
            return token.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return None


def fix_mojibake(text: str | None) -> str:
    """Восстанавливает кириллицу из cp866/cp1251/cp437-mojibake (`╨Т╨╗╨░╨┤` → `Влад`)."""
    value = str(text or "")
    if not value or not any(marker in value for marker in _MOJIBAKE_MARKERS):
        return value
    best = value
    best_cyr = len(re.findall(r"[А-Яа-яЁё]", value))
    for encoding in ("cp866", "cp1251", "cp437"):
        try:
            repaired = value.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        cyr = len(re.findall(r"[А-Яа-яЁё]", repaired))
        if cyr > best_cyr:
            best, best_cyr = repaired, cyr
    if best_cyr > len(re.findall(r"[А-Яа-яЁё]", value)):
        return best
    parts = re.split(r"(\s+)", value)
    for index, part in enumerate(parts):
        if not part or part.isspace() or not any(m in part for m in _MOJIBAKE_MARKERS):
            continue
        repaired = _decode_mojibake_token(part)
        if repaired:
            parts[index] = repaired
    return "".join(parts)


def public_tags(tags: list[str] | None) -> list[str]:
    """Теги для публичного API: без служебных маркеров (`anonymous-source`)."""
    return [str(tag) for tag in (tags or []) if str(tag) not in INTERNAL_TAGS]


def clean_placeholder(value: str | None) -> str:
    """`[пусто]` / `пусто` / `-` / `None` / `null` / `N/A` → пустая строка."""
    text = str(value or "").strip()
    return "" if text.lower() in PLACEHOLDER_VALUES else text


def is_official_domain(domain: str) -> bool:
    """Домен относится к официальным ресурсам МАИ."""
    value = (domain or "").strip().strip(".").lower()
    if not value:
        return False
    return any(value == item or value.endswith("." + item) for item in OFFICIAL_DOMAINS)


def is_code_at_token(token: str) -> bool:
    """Служебный `@`-тег кода/Doxygen (`@plt`, `@GLIBC_2`, `@param`)."""
    value = (token or "").lower()
    if not value:
        return False
    return value in CODE_AT_TOKENS or value.split("_")[0] in CODE_AT_TOKENS


def mask_public_contacts(
    text: str | None,
    *,
    strict: bool = False,
    phone_placeholder: str = PHONE_PLACEHOLDER,
    contact_placeholder: str = CONTACT_PLACEHOLDER,
) -> str:
    """Точечная маскировка контактов."""
    value = str(text or "")
    if not value:
        return ""
    value = _PHONE_RE.sub(phone_placeholder, value)
    value = _STUDENT_TICKET_PUBLIC_RE.sub(contact_placeholder, value)
    value = _TELEGRAM_RE.sub(contact_placeholder, value)
    value = _PUBLIC_SOCIAL_RE.sub(contact_placeholder, value)

    def _replace_email(match: re.Match[str]) -> str:
        email = match.group(0)
        if strict:
            return contact_placeholder
        domain = email.rsplit("@", 1)[-1]
        return email if is_official_domain(domain) else contact_placeholder

    def _replace_nick(match: re.Match[str]) -> str:
        token = match.group(1) or ""
        if not strict and is_code_at_token(token):
            return match.group(0)
        return contact_placeholder

    value = _EMAIL_RE.sub(_replace_email, value)
    value = _PUBLIC_NICK_RE.sub(_replace_nick, value)
    return value


def has_public_contacts(text: str | None, *, strict: bool = False) -> bool:
    """Есть ли в тексте телефон/почта/личная ссылка/ник/студбилет."""
    value = str(text or "")
    if not value:
        return False
    if _PHONE_RE.search(value) or _STUDENT_TICKET_PUBLIC_RE.search(value):
        return True
    if _TELEGRAM_RE.search(value) or _PUBLIC_SOCIAL_RE.search(value):
        return True
    for match in _EMAIL_RE.finditer(value):
        if strict or not is_official_domain(match.group(0).rsplit("@", 1)[-1]):
            return True
    for match in _PUBLIC_NICK_RE.finditer(value):
        if strict or not is_code_at_token(match.group(1) or ""):
            return True
    return False


def sanitize_public_fields(
    *, title: str | None, description: str | None, strict: bool = False
) -> tuple[str, str]:
    """Санитайзер публичных полей для входа в пайплайн скрапера."""
    return (
        mask_public_contacts(title, strict=strict),
        mask_public_contacts(description, strict=strict),
    )


def _mask_links_and_contacts(text: str) -> str:
    """Строгое маскирование всех ссылок/профилей/контактов, кроме `CODE_AT_TOKENS` (`@tparam`)."""
    text = _GIT_RE.sub(REDACTED, text)
    text = _TELEGRAM_RE.sub(REDACTED, text)
    text = _SOCIAL_RE.sub(REDACTED, text)
    text = _EMAIL_RE.sub(REDACTED, text)
    text = _PHONE_RE.sub(REDACTED, text)
    return _NICK_RE.sub(
        lambda m: m.group(0) if is_code_at_token(m.group(0)[1:]) else REDACTED,
        text,
    )


def mask_contacts(text: str) -> str:
    """Строгая публичная обёртка backend: e-mail, телефоны, ссылки, @ники → `[скрыто]`."""
    if not text:
        return ""
    return _mask_links_and_contacts(str(text))


def is_anonymous_material(tags: list[str] | None) -> bool:
    """Материал пришёл из студенческого архива (`anonymous-source`)."""
    return ANONYMOUS_TAG in {str(tag) for tag in (tags or [])}


def is_anonymous_source(source: dict[str, Any] | None) -> bool:
    """Включён ли для источника строгий режим анонимизации студентов."""
    config = (source or {}).get("config_json") or {}
    return bool(config.get(ANONYMIZE_FLAG))


def extract_institute_number(*values: str | None) -> int | None:
    """Номер института МАИ из шифра группы (`М3О` → 3, `М8О` → 8)."""
    for value in values:
        if not value:
            continue
        for match in _GROUP_INSTITUTE_RE.finditer(str(value)):
            number = int(match.group(1))
            if 1 <= number <= 12:
                return number
    return None


def institute_from_department(text: str | None) -> int | None:
    """Номер института по коду кафедры из текста (`402` → 4, `1101` → 11)."""
    match = _DEPARTMENT_RE.search(str(text or ""))
    if not match:
        return None
    code = match.group(1)
    number = int(code[:1]) if len(code) == 3 else int(code[:2])
    return number if 1 <= number <= 12 else None


def neutral_description() -> str:
    """Публичное описание для любого студенческого архива — без URL и ника."""
    return NEUTRAL_STUDENT_DESCRIPTION


def has_useful_text(text: str, minimum: int = MIN_USEFUL_TEXT_CHARS) -> bool:
    """Достаточно ли содержательного текста (отсекает сканы и пустышки)."""
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    return len(compact) >= max(1, minimum)


PERSONAL_JOURNAL_RE = re.compile(
    r"(?i)\b(?:журнал\w*\s+(?:групп[ыа]|посещаемост|успеваемост|уч[её]та)"
    r"|отметк\w*\s+посещаемост"
    r"|(?:итогов\w*\s+|сводн\w*\s+)*ведомост[ьи]\s+"
    r"(?:групп[ыа]|оценок|баллов|посещаемост|успеваемост|кр\b|экзамен\w*|зач[её]т\w*)"
    r"|список\s+(?:с\s+оценками|группы\b|распределения\s+вариантов|вариантов\s+по\s+группе)"
    r"|таблица\s+успеваемости(?:\s+студентов)?"
    r"|карточк[аи]\s+уч[её]т[а]\s+(?:работы|успеваемости)\s+студентов"
    r"|расписание\s+(?:занятий|экзаменов)(?:\s+групп\w*)?)"
)


def is_personal_journal(*texts: str | None) -> bool:
    """В описании Vision/тексте — персональный журнал, ведомость оценок или расписание."""
    return any(PERSONAL_JOURNAL_RE.search(str(value or "")) for value in texts)


_TEACHER_TAIL_SEP_RE = re.compile(r"(?:[ \t]{3,}|\t|[;|])")
_MULTICOL_TEACHER_SEP_RE = re.compile(r"(?P<sep>[ \t]+|[;|][ \t]*)")
_TEACHER_RANK_RE = re.compile(
    r"^(?:проверил(?:а|и)?|пров\.?|т\.?\s*контр\.?|н\.?\s*контр\.?"
    r"|утвердил(?:а|и)?|утв\.?|составител(?:ь|и|я|ю|ем|е)?|сост\.?"
    r"|под\s+ред\.?|лектор\w*|ст\.?\s*преп\.?|зав\.?\s*каф\.?|научн?\.?\s*рук\.?"
    r"|преподавател(?:ь|и|я|ю|ем|е)?|научный\s+руководитель|руководитель"
    r"|рецензент|консульт\.?|конс\.?|консультант|заведующий\s+кафедрой|доцент|доц\.?"
    r"|профессор|проф\.?|ассистент|автор\s+пособия"
    r"|к\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|д\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|[:\-–—]|\s)+",
    re.IGNORECASE,
)
_TEACHER_NEXT_SEP_RE = re.compile(
    r"^(?:[,;]|\s+и\b|\s{2,}|\t|\|)\s*(?:(?:"
    r"проверил(?:а|и)?|пров\.?|т\.?\s*контр\.?|н\.?\s*контр\.?"
    r"|утвердил(?:а|и)?|утв\.?|составител(?:ь|и|я|ю|ем|е)?|сост\.?"
    r"|под\s+ред\.?|лектор\w*|ст\.?\s*преп\.?|зав\.?\s*каф\.?|научн?\.?\s*рук\.?"
    r"|преподавател(?:ь|и|я|ю|ем|е)?|научный\s+руководитель|руководитель"
    r"|рецензент|консульт\.?|конс\.?|консультант|заведующий\s+кафедрой|доцент|доц\.?"
    r"|профессор|проф\.?|ассистент"
    r"|к\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|д\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|[:\-–—]|\s)+)?",
    re.IGNORECASE,
)


def split_multicolumn_student_teacher(line: str) -> tuple[str, str, str] | None:
    """Разделяет многоколоночную строку `Студент ...   Преподаватель ...` на `(left, sep, right)`."""
    if not line or _p._TEACHER_LINE_RE.match(line):
        return None
    for sep_m in _MULTICOL_TEACHER_SEP_RE.finditer(line):
        tail = line[sep_m.end() :]
        if _p._TEACHER_LINE_RE.match(tail):
            return line[: sep_m.start()], sep_m.group("sep"), tail
    return None


def _split_teacher_line(line: str) -> tuple[str, str]:
    """Отделяет префикс преподавателя + перечисленных преподавателей от студенческого хвоста (CORE-103)."""
    if not _p._TEACHER_LINE_RE.match(line):
        return "", line
    rank_match = _TEACHER_RANK_RE.match(line)
    pos = rank_match.end() if rank_match else 0
    matched_any_fio = False
    while pos < len(line):
        sub_after = line[pos:]
        if (
            _p._STUDENT_CONTEXT_RE.match(sub_after)
            or _p._STUDENT_SIGNATURE_RE.match(sub_after)
            or _p._GROUP_ANY_RE.match(sub_after)
            or _p._STUDENT_ID_RE.match(sub_after)
        ):
            break
        fio_m = _p._PERSON_FULL_RE.match(sub_after) or _p._PERSON_INITIALS_RE.match(sub_after)
        if not fio_m:
            break
        matched_any_fio = True
        pos += fio_m.end()
        next_m = _TEACHER_NEXT_SEP_RE.match(line[pos:])
        if not next_m or next_m.end() == 0:
            break
        candidate_pos = pos + next_m.end()
        candidate_tail = line[candidate_pos:]
        if (
            _p._STUDENT_CONTEXT_RE.match(candidate_tail)
            or _p._STUDENT_SIGNATURE_RE.match(candidate_tail)
            or _p._GROUP_ANY_RE.match(candidate_tail)
            or _p._STUDENT_ID_RE.match(candidate_tail)
        ):
            break
        if _p._PERSON_FULL_RE.match(candidate_tail) or _p._PERSON_INITIALS_RE.match(candidate_tail):
            pos = candidate_pos
            continue
        break
    if matched_any_fio:
        return line[:pos], line[pos:]

    after_rank = line[pos:]
    candidates: list[int] = []
    sep_m = _TEACHER_TAIL_SEP_RE.search(after_rank)
    if sep_m:
        after_sep = after_rank[sep_m.end() :]
        if not _p._TEACHER_LINE_RE.match(after_sep):
            candidates.append(pos + sep_m.start())
    for pat in (_p._STUDENT_CONTEXT_RE, _p._GROUP_ANY_RE, _p._OCR_GROUP_FUZZY_RE, _p._STUDENT_ID_RE):
        m = pat.search(after_rank)
        if m:
            candidates.append(pos + m.start())
    if candidates:
        split_at = min(candidates)
        return line[:split_at], line[split_at:]
    return line, ""


def _line_is_student_identity(line: str) -> bool:
    without_label = _p._STUDENT_LABEL_RE.sub("", line, count=1)
    if not without_label.strip():
        return False
    if _p._GROUP_ANY_RE.search(line) or _p._GROUP_SHORT_DETECT_RE.search(line) or _p._STUDENT_ID_RE.search(line):
        return True
    if any(_p._looks_like_group_code(m.group(0)) for m in _p._OCR_GROUP_FUZZY_RE.finditer(line)):
        return True
    if _p._PERSON_INITIALS_RE.search(without_label) or _p._PERSON_FULL_RE.search(without_label):
        return True
    return bool(re.match(r"\s*[:：\-–—]", without_label))


def _student_signature_line(line: str) -> bool:
    match = _p._STUDENT_SIGNATURE_RE.match(line)
    if not match:
        return False
    tail = line[match.end() :]
    if not tail.strip():
        return False
    if (
        _p._GROUP_ANY_RE.search(line)
        or _p._GROUP_SHORT_DETECT_RE.search(line)
        or _p._GROUP_SHORT_TITLE_RE.search(tail)
    ):
        return True
    if _p._PERSON_INITIALS_RE.search(tail) or _p._PERSON_FULL_RE.search(tail):
        return True
    if re.match(r"\s*[:：\-–—_№]", tail):
        return True
    return bool(_p._SIGNATURE_TAIL_SURNAME_RE.match(tail))


def _mask_name_group(match: re.Match[str]) -> str:
    return match.group("lead") + REDACTED


def _mask_group_tail_name(match: re.Match[str]) -> str:
    first = match.group("first")
    if _is_non_surname_word(first) and not match.group("init"):
        return match.group(0)
    return match.group("lead") + REDACTED


def _mask_inline_student_signatures(text: str) -> str:
    out_lines: list[str] = []
    for line in text.split("\n"):
        if _p._TEACHER_LINE_RE.match(line):
            head, tail = _split_teacher_line(line)
            if not tail:
                out_lines.append(head)
                continue
            t = _p._STUDENT_GROUP_SURNAME_RE.sub(_mask_group_tail_name, tail)
            t = _p._STUDENT_INLINE_SURNAME_RE.sub(_mask_group_tail_name, t)
            t = _p._DONE_BY_SURNAME_RE.sub(_mask_name_group, t)
            t = _p._LEARNER_SURNAME_RE.sub(_mask_name_group, t)
            out_lines.append(head + t)
            continue
        line = _p._STUDENT_GROUP_SURNAME_RE.sub(_mask_group_tail_name, line)
        line = _p._STUDENT_INLINE_SURNAME_RE.sub(_mask_group_tail_name, line)
        line = _p._DONE_BY_SURNAME_RE.sub(_mask_name_group, line)
        line = _p._LEARNER_SURNAME_RE.sub(_mask_name_group, line)
        if _p._SIGNATURE_CONTEXT_RE.search(line):
            line = _p._SIGNATURE_TABLE_NAMES_RE.sub(lambda m: m.group("lead") + REDACTED, line)
        out_lines.append(line)
    return "\n".join(out_lines)


def _sub_identity(text: str, owner_login: str, repo_name: str) -> str:
    result = text
    for token in (owner_login, repo_name):
        value = (token or "").strip()
        if len(value) >= 3:
            result = re.sub(rf"(?<![\w\-]){re.escape(value)}(?![\w\-])", REDACTED, result, flags=re.IGNORECASE)
    return result


def sanitize_student_pii(text: str, *, protected_teachers: Any = None) -> str:
    """Мягкая очистка ПДн студентов для НЕ-`anonymous-source` материалов."""
    if not text:
        return ""
    value = _p.mask_secrets(
        _p.mask_local_paths(_mask_links_and_contacts(str(text).replace("\r\n", "\n").replace("\r", "\n")))
    )
    value = _p._STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, value)

    cleaned: list[str] = []
    for line in value.split("\n"):
        multicol = split_multicolumn_student_teacher(line)
        if multicol is not None:
            left_s, sep, right_t = multicol
            cleaned_left = sanitize_student_pii(left_s, protected_teachers=protected_teachers)
            cleaned_right = sanitize_student_pii(right_t, protected_teachers=protected_teachers)
            cleaned.append(cleaned_left + sep + cleaned_right)
            continue
        if _p._TEACHER_LINE_RE.match(line):
            head, tail = _split_teacher_line(line)
            cleaned.append(
                _p._mask_group_codes(head)
                + (sanitize_student_pii(tail, protected_teachers=protected_teachers) if tail else "")
            )
            continue
        if _student_signature_line(line):
            cleaned.append(REDACTED)
            continue
        has_st_ctx = bool(_p._STUDENT_CONTEXT_RE.search(line))
        cleaned.append(
            _mask_colon_student_surnames(
                _mask_two_word_and_camel(
                    line, protected_teachers=protected_teachers, has_student_ctx=has_st_ctx
                )
            )
        )
    cleaned = _redact_names_after_labels(cleaned)

    result = _p._mask_group_codes("\n".join(cleaned))
    result = _mask_inline_student_signatures(result)
    return _p._KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)


def looks_like_person(line: str) -> bool:
    text = (line or "").strip().strip(";:,")
    if not text or len(text) > 60:
        return False
    tokens = [token for token in re.split(r"\s+", text) if token]
    if not 2 <= len(tokens) <= 4 or any(len(token) > 20 for token in tokens):
        return False
    initials = sum(1 for token in tokens if re.fullmatch(rf"(?:{_p._OCR_INIT_CHAR}\.){{1,3}}", token))
    words = sum(1 for token in tokens if re.fullmatch(r"[А-ЯЁA-Z][а-яёa-z\-]+", token))
    return (initials >= 1 and words >= 1) or words >= 3


def _redact_names_after_labels(lines: list[str]) -> list[str]:
    result = list(lines)
    budget = 0
    for index, line in enumerate(result):
        if _p._TEACHER_LINE_RE.match(line):
            budget = 0
            continue
        if line.strip() == REDACTED:
            budget = 2
            continue
        if budget > 0 and line.strip():
            if looks_like_person(line):
                result[index] = REDACTED
                budget -= 1
                continue
            budget = 0
    return result
