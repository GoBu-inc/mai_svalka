"""Детектор мусорных/битых/оборванных заголовков материалов (Пакет F1).

Зеркальная копия `backend/app/services/title_quality.py`: scraper не может
импортировать backend, поэтому код продублирован (как `censorship.py`).
Только stdlib (`re`), без БД/сети/ML — проходит `test_no_ml_imports.py`.

Живой баг на `/library`: OCR-мусор `EdF 'rii2s*9'sa+egF ii`, обрывки
`Список вопросов к экзамену по математическому анализу за`,
`Московский государственный университет им. М.В`,
`Минимальный список вопросов по (на уровне формулировок)` попадали в
`approved` и показывались студентам.
"""
from __future__ import annotations

import re

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CYR_RE = re.compile(r"[А-Яа-яЁё]")
_DIGIT_RE = re.compile(r"\d")
_SYMBOL_RE = re.compile(r"[^\w\s]", re.UNICODE)
_VOWELS = frozenset("aeiouyаеёиоуыэюя")

#: Служебные слова, на которых заголовок не может «оборваться».
_DANGLING_TAIL_RE = re.compile(
    r"(?:[\s,;:\-–—(]+)"
    r"(?:по|за|для|на|им\.?|имени|и|в|во|с|со|к|о|об|от|до|из|при|про|у|"
    r"между|под|над|без|не|или|как|что|чтобы|где|когда|"
    r"which|and|or|of|for|to|in|on|with|the)"
    r"[\s.,;:(\-–—]*$",
    re.IGNORECASE,
)
#: Обрыв на инициалах: «... университет им. М.В» / «... им. М. В.»
_DANGLING_INITIALS_RE = re.compile(
    r"(?:им\.?\s*)?(?:[А-ЯЁ]\.\s*){1,2}(?:[А-ЯЁ]\.?)?\s*$"
)
#: «по (на уровне ...)» — предлог повис перед скобкой.
_DANGLING_BEFORE_PAREN_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(?:по|за|для|на|о|об|от|до|из|при|про)\s*\(",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(r"[\-–—,;:\s]+$")


def _normalize(title: str | None) -> str:
    return re.sub(r"\s+", " ", str(title or "").replace("\x00", "")).strip()


_FORMULA_CHARS_RE = re.compile(r"^[\w\s(),.+\-*/^\\={}\[\]<>|:;0-9]+$", re.UNICODE)
_FORMULA_SIGN_RE = re.compile(r"[=≈≤≥→←]")


def _looks_like_formula(text: str) -> bool:
    """Математическая формула в заголовке (`U(x, t) = exp(0.5t) \\cdot sin(x)`).

    Такие заголовки не OCR-мусор: символов много, но структура осмысленная.
    """
    return bool(_FORMULA_SIGN_RE.search(text)) and bool(_FORMULA_CHARS_RE.match(text))


_LOWER_TO_UPPER_RE = re.compile(r"[a-zа-яё][A-ZА-ЯЁ]")
#: Символы, которых почти не бывает в честных русских заголовках (OCR-мусор).
_SPECIAL_CHARS_RE = re.compile(r"['*+|~^`]")


def _has_inner_case_switch(word: str) -> bool:
    """`EdF` / `egF` — скачок «строчная → ЗАГЛАВНАЯ» внутри слова (OCR-мусор).

    Обычный `TitleCase` (`Lab`, `Python`) не считается хаосом регистра.
    """
    return bool(_LOWER_TO_UPPER_RE.search(word))


_PHOTO_MARK_RE = re.compile(r"\[(?:Фото|Скан)[^\]]*\]", re.IGNORECASE)


def garbage_score(title: str | None) -> int:
    """Оценка «нечитаемости» заголовка (>=50 — откровенный OCR-мусор)."""
    # Шаблонный маркер фото/скана `[Фото, 3 стр.]` — не OCR-мусор.
    text = _normalize(_PHOTO_MARK_RE.sub(" ", str(title or "")))
    if not text:
        return 100
    words = _WORD_RE.findall(text)
    if not words:
        return 100
    letters = sum(len(word) for word in words)
    letter_ratio = letters / max(1, len(text))
    symbols = len(_SYMBOL_RE.findall(text))
    score = 0
    if letter_ratio < 0.4:
        score += 45
    elif letter_ratio < 0.55:
        score += 20
    if symbols >= 3 and letter_ratio < 0.85:
        score += 20
    elif symbols >= 1 and letter_ratio < 0.7:
        score += 10
    case_chaos = sum(1 for word in words if _has_inner_case_switch(word))
    has_cyr = bool(_CYR_RE.search(text))
    if len(words) >= 2 and case_chaos >= 2:
        score += 25
    elif case_chaos >= 1 and not has_cyr and symbols >= 2:
        score += 30
    mixed_digits = sum(
        1
        for word in words
        if _DIGIT_RE.search(word) and re.search(r"[A-Za-zА-Яа-яЁё]", word)
    )
    if mixed_digits >= 2:
        score += 15
    elif mixed_digits >= 1 and case_chaos >= 1 and not has_cyr:
        score += 15
    vowel_less = [word for word in words if len(word) >= 4 and not (set(word.lower()) & _VOWELS)]
    if len(words) >= 2 and len(vowel_less) / len(words) >= 0.5:
        score += 25
    # Длинный «словесный суп» из коротких латинских обрывков без кириллицы.
    if (
        not _CYR_RE.search(text)
        and len(words) >= 4
        and sum(1 for word in words if len(word) <= 2) >= 3
    ):
        score += 20
    return min(100, score)


def _has_real_cyrillic_words(text: str) -> bool:
    """В заголовке есть минимум 2 «настоящих» русских слова (>=4 букв, с гласной)."""
    count = 0
    for word in _WORD_RE.findall(text):
        if (
            len(word) >= 4
            and _CYR_RE.search(word)
            and set(word.lower()) & _VOWELS
        ):
            count += 1
            if count >= 2:
                return True
    return False


def is_garbage_title(title: str | None) -> bool:
    """True — заголовок нечитаемый OCR-мусор (`EdF 'rii2s*9'sa+egF ii`)."""
    text = _normalize(title)
    if _looks_like_formula(text):
        return False
    # «Чертежи деталей: (04.1.023.001) и Е (04.1.023.002)» — много цифр/скобок,
    # но это осмысленный русский заголовок, а не OCR-мусор.
    if _has_real_cyrillic_words(text) and not _SPECIAL_CHARS_RE.search(text):
        return False
    return garbage_score(text) >= 50


def is_broken_title(title: str | None) -> bool:
    """True — заголовок оборван на полуслове/предлоге/инициалах или слишком короткий."""
    text = _normalize(title)
    if not text:
        return True
    words = _WORD_RE.findall(text)
    if sum(len(word) for word in words) < 4:
        return True
    if _DANGLING_TAIL_RE.search(text):
        return True
    if _DANGLING_INITIALS_RE.search(text):
        return True
    if _DANGLING_BEFORE_PAREN_RE.search(text):
        return True
    if text.count("(") != text.count(")"):
        return True
    if _TRAILING_NOISE_RE.search(text):
        return True
    return False


def is_garbage_or_broken_title(title: str | None) -> bool:
    """True — заголовок нельзя показывать в каталоге без переименования."""
    return is_garbage_title(title) or is_broken_title(title)


def clean_broken_title(title: str | None) -> str:
    """Детерминированно подрезает «висячий хвост» оборванного заголовка.

    `Список вопросов к экзамену по математическому анализу за` →
    `Список вопросов к экзамену по математическому анализу`. Для мусора
    возвращает пустую строку.
    """
    text = _normalize(title)
    if not text or is_garbage_title(text):
        return ""
    previous = None
    while previous != text:
        previous = text
        # «по (на уровне ...)» → «(на уровне ...)»: убираем только предлог.
        text = _DANGLING_BEFORE_PAREN_RE.sub("(", text).strip()
        text = _DANGLING_TAIL_RE.sub("", text).strip()
        text = _DANGLING_INITIALS_RE.sub("", text).strip()
        text = _TRAILING_NOISE_RE.sub("", text).strip()
        if text.count("(") > text.count(")"):
            text = re.sub(r"\s*\([^()]*$", "", text).strip()
        elif text.count(")") > text.count("("):
            text = re.sub(r"\)\s*$", "", text).strip()
    return text


__all__ = [
    "clean_broken_title",
    "garbage_score",
    "is_broken_title",
    "is_garbage_or_broken_title",
    "is_garbage_title",
]
