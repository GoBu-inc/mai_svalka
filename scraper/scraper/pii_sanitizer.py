"""Точечный санитайзер контактов и ПДн для публичных полей материалов.

Задача (Фаза 14): убрать из уже собранных материалов и из новых поступлений
телефоны, e-mail, личные ссылки `t.me`/`vk.com`, `@ники` и номера студбилетов,
**не повредив**:

* ФИО преподавателей (`Иванов И.И.` — это автор пособия, а не ПДн);
* маркеры фото/сканов `[Фото, 3 стр.]` / `[Скан, 22 стр.]`;
* официальные ресурсы МАИ (`support@mai.ru`, `https://mai.ru/...`).

Модуль намеренно лёгкий: только `re` + стандартная библиотека. Никаких ML —
см. `tests/test_no_ml_imports.py`. В отличие от `privacy.sanitize_text` этот
санитайзер не пытается распознавать ФИО и не гасит строки целиком: он заменяет
только сами контакты, поэтому безопасен для ретроспективного прохода по
`document_chunks` (там встречаются листинги кода и Doxygen-теги).
"""
from __future__ import annotations

import re

#: Плейсхолдеры (совпадают по смыслу с правилами `harvest_report.py`).
PHONE_PLACEHOLDER = "[телефон скрыт]"
CONTACT_PLACEHOLDER = "[контакт скрыт]"

#: Официальные домены МАИ: их почта и ссылки остаются как есть.
OFFICIAL_DOMAINS: tuple[str, ...] = (
    "mai.ru",
    "institutes.mai.ru",
    "files.mai.ru",
    "mai904.ru",
    "strela.mai.ru",
)

_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_TG_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/[A-Za-z0-9_+\-]+", re.IGNORECASE
)
_SOCIAL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?"
    r"(?:vk\.com|vk\.ru|ok\.ru|instagram\.com|tiktok\.com|facebook\.com)"
    r"/[^\s)\]\"'<>]*",
    re.IGNORECASE,
)
#: `@ник` — только «человеческий» ник (буква в начале, 4–32 знака).
_NICK_RE = re.compile(r"(?<![\w@.])@([A-Za-z][A-Za-z0-9_]{3,31})(?![\w])")
#: Номер студенческого билета: «Студенческий билет: 1234567», «№ студ. билета 1234567».
_STUDENT_TICKET_RE = re.compile(
    r"(?:студ(?:енческ\w*)?\.?\s*билет\w*|билет\s*студент\w*|№\s*студ\w*)"
    r"\s*[:№#]?\s*\d{5,8}",
    re.IGNORECASE,
)

#: Служебные `@`-токены кода/Doxygen/линкера — это НЕ Telegram-ники.
#: Правило из `docs/05_CURRENT_STATE.md` (Фаза 9B): без него ретро-проход
#: испортил бы листинги (`@plt`, `@GLIBC_2`, `@param`, `@vitos`).
CODE_AT_TOKENS: frozenset[str] = frozenset(
    {
        "plt", "got", "gotplt", "glibc", "param", "return", "brief", "note", "see",
        "author", "date", "version", "file", "class", "struct", "enum", "typedef",
        "define", "include", "warning", "deprecated", "throws", "exception", "code",
        "endcode", "mainpage", "page", "section", "subsection", "ref", "anchor",
        "link", "endlink", "copydoc", "overload", "pure", "virtual", "property",
        "interface", "protocol", "namespace", "package", "private", "public",
        "protected", "static", "final", "abstract", "synthesize", "selector",
        "encode", "import", "implementation", "end", "autoreleasepool", "try",
        "catch", "finally", "throw", "synchronized", "available", "dynamic",
        "optional", "required", "compatibility_alias", "defs", "objc", "superclass",
        # Артефакты листингов/Doxygen из Фазы 8 (аудит 13.12.2026).
        "vitos", "karma", "mbp", "entry", "macbook", "mail",
    }
)

#: Регэксп для SQL-отбора кандидатов (`~*`): ровно тот же набор, что в
#: `scraper/.state/harvest_report.py`, чтобы метрики отчёта и санитайзера совпадали.
SQL_CONTACT_PATTERN = (
    r"(@[A-Za-z0-9_]{3,}|t\.me/|vk\.com/"
    r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}|\+7[ (]?\d{3})"
)


def is_official_domain(domain: str) -> bool:
    """Домен относится к официальным ресурсам МАИ."""
    value = (domain or "").strip().strip(".").lower()
    if not value:
        return False
    return any(value == item or value.endswith("." + item) for item in OFFICIAL_DOMAINS)


def _is_code_token(token: str) -> bool:
    """Служебный `@`-тег кода/Doxygen (`@plt`, `@GLIBC_2`, `@param`)."""
    value = (token or "").lower()
    if not value:
        return False
    return value in CODE_AT_TOKENS or value.split("_")[0] in CODE_AT_TOKENS


def _mask_email(match: re.Match[str]) -> str:
    email = match.group(0)
    domain = email.rsplit("@", 1)[-1]
    return email if is_official_domain(domain) else CONTACT_PLACEHOLDER


def _mask_nick(match: re.Match[str]) -> str:
    """Гасит `@ник`, но не служебные `@`-теги кода и не официальную почту."""
    token = match.group(1) or ""
    return match.group(0) if _is_code_token(token) else CONTACT_PLACEHOLDER


def mask_contacts(text: str | None) -> str:
    """Заменяет контакты плейсхолдерами, сохраняя ФИО, маркеры и ресурсы МАИ."""
    value = str(text or "")
    if not value:
        return ""
    value = _PHONE_RE.sub(PHONE_PLACEHOLDER, value)
    value = _STUDENT_TICKET_RE.sub(CONTACT_PLACEHOLDER, value)
    value = _TG_RE.sub(CONTACT_PLACEHOLDER, value)
    value = _SOCIAL_RE.sub(CONTACT_PLACEHOLDER, value)
    value = _EMAIL_RE.sub(_mask_email, value)
    value = _NICK_RE.sub(_mask_nick, value)
    return value


def has_contacts(text: str | None) -> bool:
    """Есть ли в тексте телефон/почта/личная ссылка/ник/студбилет."""
    value = str(text or "")
    if not value:
        return False
    if _PHONE_RE.search(value) or _STUDENT_TICKET_RE.search(value):
        return True
    if _TG_RE.search(value) or _SOCIAL_RE.search(value):
        return True
    if any(not is_official_domain(m.group(0).rsplit("@", 1)[-1]) for m in _EMAIL_RE.finditer(value)):
        return True
    return any(
        not _is_code_token(m.group(1) or "") for m in _NICK_RE.finditer(value)
    )


def sanitize_public_fields(
    *, title: str | None, description: str | None
) -> tuple[str, str]:
    """Санитайзер для входа в пайплайн (`pipeline.materials.ingest_file`)."""
    return mask_contacts(title), mask_contacts(description)


__all__ = [
    "CODE_AT_TOKENS",
    "CONTACT_PLACEHOLDER",
    "OFFICIAL_DOMAINS",
    "PHONE_PLACEHOLDER",
    "SQL_CONTACT_PATTERN",
    "has_contacts",
    "is_official_domain",
    "mask_contacts",
    "sanitize_public_fields",
]
