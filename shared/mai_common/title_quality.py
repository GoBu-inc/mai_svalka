"""Детектор мусорных/битых/оборванных заголовков и качества текста (F1, W1-01a, F.2).

Единый stdlib-модуль (`re`) для `backend` и `scraper` без БД/сети/ML.
"""
from __future__ import annotations

import re
import unicodedata

from mai_common.naming_core import (
    GENERIC_TITLE_RE,
    _LOWER_START_KEEP_RE,
    extract_legacy_title_tags,
    has_broken_punctuation,
    normalize_title_stem,
)

_HOMOGLYPH_TRANSLIT = str.maketrans(
    {
        "\u0138": "к",
        "a": "а",
        "e": "е",
        "o": "о",
        "p": "р",
        "c": "с",
        "x": "х",
        "y": "у",
        "m": "м",
        "k": "к",
        "h": "н",
        "t": "т",
        "A": "А",
        "E": "Е",
        "O": "О",
        "P": "Р",
        "C": "С",
        "X": "Х",
        "Y": "У",
        "M": "М",
        "K": "К",
        "H": "Н",
        "T": "Т",
    }
)
_WORD_ALPHA_RE = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_CYR_LETTER_RE = re.compile(r"[А-Яа-яЁё]")
_LAT_LOOKALIKE_RE = re.compile(r"[aeopcxymkhtAEOPCXMKHT]")


def _replace_mixed_word(match: re.Match[str]) -> str:
    word = match.group(0)
    if len(_CYR_LETTER_RE.findall(word)) >= 2 and _LAT_LOOKALIKE_RE.search(word):
        return word.translate(_HOMOGLYPH_TRANSLIT)
    return word


def normalize_homoglyphs_and_nfkc(text: str | None) -> str:
    """NFKC (с сохранением `№`) + `\\u0138` (`ĸ`) → `к` + замена латинских двойников в смешанных кириллических словах."""
    raw = str(text or "")
    if not raw:
        return ""
    protected = raw.replace("№", "\ue000")
    value = unicodedata.normalize("NFKC", protected).replace("\ue000", "№").replace("\u0138", "к")
    return _WORD_ALPHA_RE.sub(_replace_mixed_word, value)

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_ALNUM_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")
_CYR_RE = re.compile(r"[А-Яа-яЁё]")
_DIGIT_RE = re.compile(r"\d")
_SYMBOL_RE = re.compile(r"[^\w\s]", re.UNICODE)
_VOWELS = frozenset("aeiouyаеёиоуыэюя")

_DANGLING_TAIL_RE = re.compile(
    r"(?:[\s,;:\-–—(]+)"
    r"(?:по|за|для|на|им\.?|имени|и|в|во|с|со|к|о|об|от|до|из|при|про|у|"
    r"между|под|над|без|не|или|как|что|чтобы|где|когда|"
    r"which|and|or|of|for|to|in|on|with|the)"
    r"[\s.,;:(\-–—]*$",
    re.IGNORECASE,
)
_DANGLING_INITIALS_RE = re.compile(r"(?:им\.?\s*)?(?:[А-ЯЁ]\.\s*){1,2}(?:[А-ЯЁ]\.?)?\s*$")
_DANGLING_BEFORE_PAREN_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(?:по|за|для|на|о|об|от|до|из|при|про)\s*\(",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(r"[\-–—,;:\s]+$")
_TOC_DOT_LEADER_RE = re.compile(r"(?:\.{3,}|…{2,})\s*\d*\s*$")
_TRAILING_DOT_FRAGMENT_RE = re.compile(
    r"(?<![0-9])\.\s+(?:и|а|но|или|в|во|на|по|с|со|к|о|об|от|до|при|из|которы[еймя])\b",
    re.IGNORECASE,
)
_METHODIC_SNIPPET_RE = re.compile(
    r"(?i)(?:отч[её]т\s+должен\s+содержать\s+(?:следующие\s+)?раздел\w*"
    r"|следующие\s+разделы\s*[:.]?"
    r"|содержание\s+отч[её]та\s*[:.]?"
    r"|оформление\s+отч[её]та\s*[:.]?"
    r"|перечень\s+(?:необходимых\s+)?материалов\s+и\s+оборудования)"
)
_GOST_STAMP_SCRAP_RE = re.compile(
    r"(?i)(?:размер\s+для\s+справок|инв\.?\s*№\s*(?:подл|дубл)?|подп\.?\s*и\s*дата"
    r"|взам\.?\s*инв\.?\s*№?|дубл\.?\s*№|перв\.?\s*примен|справ\.?\s*№)"
)
_LEADING_PREP_OR_VERB_RE = re.compile(
    r"^(?:по|для|на|к|ко|из|от|до|при|про|без|через|между|под|над|"
    r"скачать|открыть|смотреть|изучить|найти|решить|выполнить|проверить|"
    r"написать|перейти|читать|загрузить|добавить|удалить|сохранить|"
    r"скопировать|смотрите|читайте|решите|сделайте|скачайте|откройте|"
    r"держите|ловите|делюсь|скидываю)\s+",
    re.IGNORECASE,
)

_FORMULA_CHARS_RE = re.compile(r"^[\w\s(),.+\-*/^\\={}\[\]<>|:;0-9]+$", re.UNICODE)
_FORMULA_SIGN_RE = re.compile(r"[=≈≤≥→←]")
_LOWER_TO_UPPER_RE = re.compile(r"[a-zа-яё][A-ZА-ЯЁ]")
_SPECIAL_CHARS_RE = re.compile(r"['*+|~^`]")

_PS_LATEX_ARTIFACT_RE = re.compile(
    r"(?:/guillemot(?:left|right)\.cyr|\\linebreak\b|\\fancyhead\b|\\textit\b|\}\})",
    re.IGNORECASE,
)
_FANCYHEAD_RE = re.compile(r"\\fancyhead(?:\[[^\]]*\])?\{([^{}]*)\}", re.IGNORECASE)
_TEX_WRAPPER_RE = re.compile(r"\\(?:textit|textbf|emph|underline)\{([^{}]*)\}", re.IGNORECASE)

_SAMPLE_CHUNK = 65_536
_CJK_LANG_COURSE_RE = re.compile(
    r"(?i)(?:китайск|корейск|японск|иероглиф|chinese|japanese|korean|hsk|jlpt)"
)
_DATA_URI_B64_RE = re.compile(r"(?:data:[^;\s]+;base64,|^[A-Za-z0-9+/=]{10000,}$)")
_GITLAB_STUB_RE = re.compile(r"(?is)add\s+your\s+files.*gitlab|gitlab.*add\s+your\s+files")
_OSS_LICENSE_RE = re.compile(
    r"(?i)(?:permission\s+is\s+hereby\s+granted,\s+free\s+of\s+charge"
    r"|apache\s+license,\s*version\s+2\.0"
    r"|redistribution\s+and\s+use\s+in\s+source\s+and\s+binary\s+forms"
    r"|end\s+user\s+license\s+agreement|\bmit\s+license\b)"
)
_EDU_MARKER_RE = re.compile(
    r"(?i)(?:лабораторн\w*|лекци\w*|конспект\w*|теорем\w*|задач\w*|уравнени\w*)"
)

_COVER_MARKER_RE = re.compile(
    r"(?i)(?:московск\w*\s+авиационн|институт\s*№?\s*\d|кафедр\w*|факультет\w*"
    r"|титульн\w*|выполнил\w*|проверил\w*|на\s+тему\b)"
)
_COVER_STRIP_LINE_RE = re.compile(
    r"(?i)(?:---\s*страница\s*\d+\s*---"
    r"|московск\w*\s+авиационн\w*\s+институт[^.\n]*"
    r"|национальн\w*\s+исследовательск\w*\s+университет[^.\n]*"
    r"|министерство\s+(?:науки|образования)[^.\n]*"
    r"|институт\s*№?\s*\d+[^.\n]*"
    r"|кафедр\w*[^.\n]*|факультет\w*[^.\n]*"
    r"|титульн\w*\s+(?:лист|страниц\w*)[^.\n]*"
    r"|выполнил\w*[^.\n]*|проверил\w*[^.\n]*"
    r"|студент\w*[^.\n]*|преподавател\w*[^.\n]*"
    r"|групп\w*[^.\n]*|вариант\s*№?\s*\d*[^.\n]*"
    r"|на\s+тему\s*:?|москва\s*,?\s*\d{4}|20\d{2}\s*г?\.?"
    r"|(?:отч[её]т\s+по\s+)?(?:лабораторн\w+|курсов\w+|контрольн\w+|практическ\w+)\s+работ\w*"
    r"|реферат|\[скрыто\])"
)
_CODE_OR_FORMULA_RE = re.compile(
    r"(?:(?:^|\s)(?:def\s+\w+\s*\(|class\s+\w+|#include\s*[<\"])|[A-Za-zА-Яа-я0-9)]\s*[=≈]\s*[A-Za-zА-Яа-я0-9(\\-])"
)


def _normalize(title: str | None) -> str:
    cleaned = normalize_homoglyphs_and_nfkc(str(title or "").replace("\x00", ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def clean_glyph_artifacts(text: str | None) -> str:
    """Заменяет `/guillemot*.cyr`, `\\linebreak` и чистит `\\fancyhead`/`\\textit` без потери текста."""
    value = str(text or "")
    if not value:
        return ""
    value = value.replace("/guillemotleft.cyr", "«").replace("/guillemotright.cyr", "»")
    value = re.sub(r"\\linebreak\b\s*", " ", value)
    value = _FANCYHEAD_RE.sub(r"\1", value)
    value = _TEX_WRAPPER_RE.sub(r"\1", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()


def _looks_like_formula(text: str) -> bool:
    return bool(_FORMULA_SIGN_RE.search(text)) and bool(_FORMULA_CHARS_RE.match(text))


def _has_inner_case_switch(word: str) -> bool:
    return bool(_LOWER_TO_UPPER_RE.search(word))


def garbage_score(title: str | None) -> int:
    """Оценка «нечитаемости» заголовка (>=50 — откровенный OCR-мусор/артефакты)."""
    text = _normalize(extract_legacy_title_tags(title).clean_title)
    if not text:
        return 100
    words = _WORD_RE.findall(text)
    if not words:
        return 100
    letters = sum(len(word) for word in words)
    letter_ratio = letters / max(1, len(text))
    symbols = len(_SYMBOL_RE.findall(text))
    score = 0
    if _PS_LATEX_ARTIFACT_RE.search(text):
        score += 55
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
        for word in _ALNUM_WORD_RE.findall(text)
        if _DIGIT_RE.search(word) and re.search(r"[A-Za-zА-Яа-яЁё]", word)
    )
    if mixed_digits >= 2:
        score += 15
    elif mixed_digits >= 1 and case_chaos >= 1 and not has_cyr:
        score += 15
    vowel_less = [word for word in words if len(word) >= 4 and not (set(word.lower()) & _VOWELS)]
    if len(words) >= 2 and len(vowel_less) / len(words) >= 0.5:
        score += 25
    if (
        not _CYR_RE.search(text)
        and len(words) >= 4
        and sum(1 for word in words if len(word) <= 2) >= 3
    ):
        score += 20
    return min(100, score)


def _has_real_cyrillic_words(text: str) -> bool:
    if _PS_LATEX_ARTIFACT_RE.search(text):
        return False
    count = 0
    for word in _WORD_RE.findall(text):
        if len(word) >= 4 and _CYR_RE.search(word) and set(word.lower()) & _VOWELS:
            count += 1
            if count >= 2:
                return True
    return False


def is_garbage_title(title: str | None) -> bool:
    """True — заголовок нечитаемый OCR-мусор или PS/LaTeX-артефакт."""
    text = _normalize(extract_legacy_title_tags(title).clean_title)
    if _PS_LATEX_ARTIFACT_RE.search(text):
        return True
    if _looks_like_formula(text):
        return False
    if _has_real_cyrillic_words(text) and not _SPECIAL_CHARS_RE.search(text):
        return False
    return garbage_score(text) >= 50


def is_broken_title(title: str | None) -> bool:
    text = _normalize(extract_legacy_title_tags(title).clean_title)
    if not text:
        return True
    words = _WORD_RE.findall(text)
    if sum(len(word) for word in words) < 4:
        return True
    if text[0].islower() and not _LOWER_START_KEEP_RE.match(text):
        return True
    if GENERIC_TITLE_RE.match(normalize_title_stem(text).lower()):
        return True
    if _LEADING_PREP_OR_VERB_RE.match(text):
        return True
    if (
        _DANGLING_TAIL_RE.search(text)
        or _DANGLING_INITIALS_RE.search(text)
        or _DANGLING_BEFORE_PAREN_RE.search(text)
        or has_broken_punctuation(text)
        or _TRAILING_NOISE_RE.search(text)
        or _TOC_DOT_LEADER_RE.search(text)
        or _TRAILING_DOT_FRAGMENT_RE.search(text)
        or _METHODIC_SNIPPET_RE.search(text)
        or _GOST_STAMP_SCRAP_RE.search(text)
    ):
        return True
    return False


def is_garbage_or_broken_title(title: str | None) -> bool:
    return is_garbage_title(title) or is_broken_title(title)


def clean_broken_title(title: str | None) -> str:
    text = _normalize(extract_legacy_title_tags(title).clean_title)
    if not text or is_garbage_title(text):
        return ""
    text = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", text)
    text = re.sub(r"\bим\.\s*\.", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r",\s*,+", ",", text)
    text = re.sub(r"^\s*[,;:·•\-–—]+", "", text)
    if text.count('"') % 2 == 1:
        text = text.replace('"', "")
    if text.count("«") != text.count("»"):
        text = text.replace("«", "").replace("»", "")
    text = _normalize(text)
    previous = None
    while previous != text:
        previous = text
        text = _DANGLING_BEFORE_PAREN_RE.sub("(", text).strip()
        text = _DANGLING_TAIL_RE.sub("", text).strip()
        text = _DANGLING_INITIALS_RE.sub("", text).strip()
        text = _TRAILING_NOISE_RE.sub("", text).strip()
        text = re.sub(r"^\s*[,;:·•\-–—]+", "", text).strip()
        if text.count("(") > text.count(")"):
            text = re.sub(r"\s*\([^()]*$", "", text).strip()
        elif text.count(")") > text.count("("):
            text = re.sub(r"\)\s*$", "", text).strip()
    return _normalize(text)


def is_junk_text_content(
    text: str | None,
    *,
    discipline: str = "",
    title: str = "",
    filename: str = "",
) -> tuple[bool, str]:
    """Проверяет выборку текста (до 64КБ старт + 64КБ середина + 64КБ хвост)."""
    raw = str(text or "")
    if not raw:
        return False, ""
    if len(raw) <= 3 * _SAMPLE_CHUNK:
        sample = raw
    else:
        mid = len(raw) // 2
        half = _SAMPLE_CHUNK // 2
        sample = raw[:_SAMPLE_CHUNK] + raw[mid - half : mid + half] + raw[-_SAMPLE_CHUNK:]

    meta = f"{discipline} {title} {filename}"
    if len(sample) >= 500 and not _CJK_LANG_COURSE_RE.search(meta):
        corrupt = sum(
            1
            for ch in sample
            if ("\u4e00" <= ch <= "\u9fff")
            or ("\uac00" <= ch <= "\ud7af")
            or ("\ue000" <= ch <= "\uf8ff")
            or ("\ud800" <= ch <= "\udfff")
            or ch == "\ufffd"
        )
        if corrupt / len(sample) > 0.15:
            return True, "cjk_corrupt_binary"

    is_nb = filename.lower().endswith(".ipynb")
    for line in sample.splitlines():
        for chunk in line.split():
            if len(chunk) > 10_000 and not (is_nb and _DATA_URI_B64_RE.search(chunk)):
                return True, "giant_unbroken_line"

    if _GITLAB_STUB_RE.search(sample):
        return True, "junk_boilerplate"
    if _OSS_LICENSE_RE.search(sample) and not _EDU_MARKER_RE.search(sample):
        return True, "junk_boilerplate"
    return False, ""


def is_cover_page_only(text: str | None, *, page_count: int | None = None) -> bool:
    """True только для одиночного титульника МАИ без содержания работы."""
    raw = str(text or "").strip()
    if not raw or (page_count is not None and int(page_count) > 2):
        return False
    if not _COVER_MARKER_RE.search(raw):
        return False
    if _CODE_OR_FORMULA_RE.search(raw):
        return False
    stripped = _COVER_STRIP_LINE_RE.sub(" ", raw)
    meaningful = re.findall(r"[0-9A-Za-zА-Яа-яЁё]", stripped)
    return len(meaningful) < 180


__all__ = [
    "clean_broken_title",
    "clean_glyph_artifacts",
    "garbage_score",
    "has_broken_punctuation",
    "is_broken_title",
    "is_cover_page_only",
    "is_garbage_or_broken_title",
    "is_garbage_title",
    "is_junk_text_content",
    "normalize_homoglyphs_and_nfkc",
]
