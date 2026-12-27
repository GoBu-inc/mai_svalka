"""Нормализация текста, невидимые символы, NFKC, гомоглифы и leet."""
from __future__ import annotations

import re
import unicodedata

#: Невидимые/форматирующие символы, которыми разрывают слова (`х\u200bу\u200bй`).
_INVISIBLE_RE = re.compile(
    r"[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064"
    r"\u2066-\u2069\ufeff\ufe00-\ufe0f]+"
)
#: В `censor_mask` удаляются всегда (не участвуют в эмодзи).
_MASK_ALWAYS_RE = re.compile(
    r"[\u00ad\u034f\u061c\u180e\u200b\u200c\u200e\u200f\u202a-\u202e"
    r"\u2060-\u2064\u2066-\u2069\ufeff]+"
)
#: ZWJ и variation selectors: часть эмодзи (`👨‍🏫`, `✈️`) — удаляем только у букв/цифр.
_MASK_JOINER_RE = re.compile(r"[\u200d\ufe00-\ufe0f]+")
_ALNUM_RU_EN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]")


def _is_invisible(ch: str) -> bool:
    return _INVISIBLE_RE.fullmatch(ch) is not None


def _prepare(raw: str) -> tuple[str, list[int]]:
    """NFKC по символам + вырезание невидимых и «залго»-диакритик.

    Возвращает нормализованную строку (регистр сохранён) и карту индексов
    «позиция в нормализованной строке → позиция в исходной», чтобы
    координаты совпадений годились для маскирования исходного текста.
    """
    out: list[str] = []
    idx: list[int] = []
    for pos, ch in enumerate(raw):
        if ch.isascii():
            out.append(ch)
            idx.append(pos)
            continue
        for sub in unicodedata.normalize("NFKC", ch):
            if _is_invisible(sub):
                continue
            if unicodedata.combining(sub):
                # `и` + U+0306 → `й`; ударения/«залго» над буквами выбрасываем.
                if out:
                    composed = unicodedata.normalize("NFC", out[-1] + sub)
                    if len(composed) == 1:
                        out[-1] = composed
                continue
            out.append(sub)
            idx.append(pos)
    return "".join(out), idx


def _strip_for_mask(raw: str) -> str:
    """Вырезает невидимые символы, не ломая эмодзи (`👨‍🏫`, `✈️`, `1️⃣`)."""
    value = _MASK_ALWAYS_RE.sub("", raw)

    def _joiner(found: re.Match[str]) -> str:
        start, end = found.start(), found.end()
        before = value[start - 1] if start > 0 else ""
        after = value[end] if end < len(value) else ""
        if after == "\u20e3":  # keycap-эмодзи `1️⃣`
            return found.group(0)
        before_alnum = bool(before) and _ALNUM_RU_EN_RE.match(before) is not None
        after_alnum = bool(after) and _ALNUM_RU_EN_RE.match(after) is not None
        if before_alnum:
            return ""
        if after_alnum and (not before or before.isspace()):
            return ""
        return found.group(0)

    return _MASK_JOINER_RE.sub(_joiner, value)


#: Заглавная латиница, которая в кириллическом тексте читается однозначно.
_CYR_UPPER = {
    "A": "а", "B": "в", "C": "с", "E": "е", "H": "н", "K": "к", "M": "м",
    "O": "о", "P": "р", "T": "т", "X": "х", "Y": "у",
}
_CYR_UPPER_ALT = dict(_CYR_UPPER, B="б")
_CYR_LOWER = {
    "a": "а", "b": "б", "c": "с", "e": "е", "h": "н", "i": "и", "k": "к",
    "m": "м", "n": "п", "o": "о", "p": "р", "r": "г", "t": "т", "u": "и",
    "x": "х", "y": "у",
}
#: Альтернативное чтение двусмысленных букв: `казиnо`, `Bойна`, `rубль`, `uжас`.
_CYR_LOWER_ALT = dict(_CYR_LOWER, n="н", r="р", u="у")
_GREEK_UPPER_CYR = {
    "\u039f": "о", "\u0391": "а", "\u0395": "е", "\u03a1": "р", "\u039a": "к",
    "\u03a7": "х", "\u039c": "м", "\u03a4": "т", "\u0392": "в", "\u0397": "н",
    "\u0399": "и",
}
_GREEK_LOWER_CYR = {
    "\u03bf": "о", "\u03b1": "а", "\u03b5": "е", "\u03c1": "р", "\u03ba": "к",
    "\u03c7": "х", "\u03bc": "м", "\u03bd": "п", "\u03c4": "т", "\u03b2": "в",
    "\u03b9": "и",
}
#: Укр./бел. буквы в русском тексте.
_CYR_EXTRA = {"\u0456": "и", "\u0457": "и", "ё": "е"}
_LEET_RU = {
    "0": "о", "1": "и", "3": "з", "4": "ч", "5": "с", "6": "б", "7": "т",
    "8": "в", "@": "а",
}
_LEET_RU_ALT = dict(_LEET_RU, **{"1": "л"})
#: Латиница, которая визуально совпадает с кириллицей и в чисто латинском
#: токене (`cyka`, `x.y.й`): прочие буквы маппим только в смешанных токенах,
#: чтобы английские слова (`ebook`, `ebay`) не превращались в мат.
_STRONG_LATIN = frozenset("aceopxyku")
_LAT_FROM_CYR = {
    "а": "a", "в": "b", "с": "c", "е": "e", "н": "h", "\u0456": "i",
    "\u0457": "i", "\u0458": "j", "к": "k", "м": "m", "о": "o", "р": "p",
    "\u0455": "s", "т": "t", "у": "y", "х": "x",
}
_LAT_FROM_GREEK = {
    "\u03b1": "a", "\u03b2": "b", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k",
    "\u03bc": "m", "\u03bd": "n", "\u03bf": "o", "\u03c1": "p", "\u03c4": "t",
    "\u03c5": "y", "\u03c7": "x",
}
_LEET_EN = {
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a",
    "$": "s",
}
#: Токен: буквы/цифры любого алфавита и `@`/`$` (подчёркивание — разделитель).
_TOKEN_RE = re.compile(r"(?:[^\W_]|[@$])+")


def _lower_char(ch: str) -> str:
    low = ch.lower()
    if len(low) != 1:
        return ch
    return "е" if low == "ё" else low


def _is_cyr(ch: str) -> bool:
    return "\u0400" <= ch <= "\u04ff"


def _is_greek(ch: str) -> bool:
    return "\u0370" <= ch <= "\u03ff"


def _is_latin(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_russian(ch: str) -> bool:
    low = ch.lower()
    return ("а" <= low <= "я") or low == "ё"


def _cyr_view(base: str, *, alt: bool = False) -> str:
    """Представление для русских правил (длина = длине `base`)."""
    upper = _CYR_UPPER_ALT if alt else _CYR_UPPER
    lower = _CYR_LOWER_ALT if alt else _CYR_LOWER
    leet = _LEET_RU_ALT if alt else _LEET_RU
    out = [_lower_char(ch) for ch in base]
    for found in _TOKEN_RE.finditer(base):
        token = found.group(0)
        has_cyr = any(_is_cyr(ch) for ch in token)
        has_greek = any(_is_greek(ch) for ch in token)
        latin = [ch.lower() for ch in token if _is_latin(ch)]
        map_latin = bool(latin) and (
            has_cyr or has_greek or all(ch in _STRONG_LATIN for ch in latin)
        )
        use_leet = "@" in token or any(ch.isalpha() for ch in token)
        offset = found.start()
        for pos, ch in enumerate(token):
            if _is_latin(ch):
                low = ch.lower()
                mapped = (upper.get(ch) or lower.get(low, low)) if map_latin else low
            elif _is_greek(ch):
                low = _lower_char(ch)
                mapped = _GREEK_UPPER_CYR.get(ch) or _GREEK_LOWER_CYR.get(low, low)
            elif ch in leet:
                mapped = leet[ch] if use_leet else ch
            else:
                low = _lower_char(ch)
                mapped = _CYR_EXTRA.get(low, low)
            out[offset + pos] = mapped
    return "".join(out)


def _lat_view(base: str) -> str:
    """Представление для английских правил: кириллица/греческий → латиница + leet."""
    out = [_lower_char(ch) for ch in base]
    for found in _TOKEN_RE.finditer(base):
        token = found.group(0)
        russian_only = all(_is_russian(ch) for ch in token if ch.isalpha()) and not any(
            ch.isdigit() or ch in "@$" for ch in token
        )
        if russian_only:
            continue
        use_leet = "@" in token or any(ch.isalpha() for ch in token)
        offset = found.start()
        for pos, ch in enumerate(token):
            low = _lower_char(ch)
            mapped = _LAT_FROM_CYR.get(low) or _LAT_FROM_GREEK.get(low)
            if mapped is None:
                mapped = _LEET_EN[ch] if (ch in _LEET_EN and use_leet) else low
            out[offset + pos] = mapped
    return "".join(out)


def _low_view(base: str) -> str:
    return "".join(_lower_char(ch) for ch in base)


def _link_view(base: str) -> str:
    """Для поиска ссылок: все кириллические/греческие гомоглифы → латиница."""
    out: list[str] = []
    for ch in base:
        low = _lower_char(ch)
        out.append(_LAT_FROM_CYR.get(low) or _LAT_FROM_GREEK.get(low) or low)
    return "".join(out)


def _views(base: str) -> list[str]:
    result: list[str] = []
    for view in (_cyr_view(base), _cyr_view(base, alt=True), _lat_view(base), _low_view(base)):
        if view not in result:
            result.append(view)
    return result


def normalize_cyrillic(text: object, *, alt: bool = False) -> str:
    """NFKC + без невидимых + гомоглифы → кириллица + leet (для RU-правил)."""
    base, _ = _prepare(str(text or ""))
    return _cyr_view(base, alt=alt)


#: Синоним из спецификации W0-02a.
normalize_ru = normalize_cyrillic


def normalize_latin(text: object) -> str:
    """NFKC + без невидимых + кириллица/греческий → латиница + EN-leet."""
    base, _ = _prepare(str(text or ""))
    return _lat_view(base)
