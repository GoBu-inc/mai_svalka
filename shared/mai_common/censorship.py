"""Единый stdlib-модуль цензуры и контент-модерации (Пакет C, Фаза 25; W0-02a; W1-01a).

Чистый стандартный Python (без БД, сети, ML и платных API): единый источник
истины для `backend` и лёгкого `scraper` (`shared/mai_common/censorship.py`).

Категории:
* `hard_block` — нулевая терпимость: 18+/NSFW, наркотики, экстремизм/терроризм,
  призывы к насилию/суициду, угрозы/доксинг, казино/ставки, крипто-скам,
  реклама-спам;
* `profanity` — обсценная лексика (русская + базовая английская);
* `spam_links` — подозрительные внешние ссылки (сокращатели, рефералки,
  инвайты Telegram, `userinfo@host`, open-redirect, гомоглифные домены).

Анти-обход (W0-02a, `P0-04`/`P0-05`/`P1-20`):
* `NFKC` (fullwidth/математические алфавиты → обычные буквы) и вырезание
  невидимых/форматирующих символов (`ZWSP`, `ZWJ`, soft hyphen, `BOM`,
  bidi-маркеры, variation selectors) и «залго»-диакритик;
* гомоглифы латиница/греческий/укр. → кириллица (основной и альтернативный
  вариант для двусмысленных `n/B/r/u/1`) и кириллица/греческий → латиница
  для английских правил и `detect_jailbreak`;
* leet-цифры (`0→о`, `1→и/л`, `3→з`, `4→ч`, `5→с`, `6→б`, `7→т`, `8→в`,
  `@→а`) — только в токенах с буквой или `@` (числа `2026` не трогаем);
* растягивание букв (`бллляяя`) и разделители между буквами (`х.у.й`,
  `х/у/й`, `п+и+з+д+а`, `х   у   й`), но не математика (`x + y + i`).

Защита от ложных срабатываний: корни требуют границы слова
(`(?<![а-я])`), контекстные правила (`промокод`, `пишите в лс`, `спайс`,
`докс`, `деанон`, `игровые автоматы`, `вебкам`, `анал.`) требуют спам/NSFW-
контекста, а общие юридические термины (`наркотики`, `экстремизм`,
`терроризм`) допускаются в явной учебно-правовой рамке (покрыто тестами).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlsplit

ACTION_ALLOW = "allow"
ACTION_MASK = "mask"
ACTION_PENDING = "pending"
ACTION_REJECT = "reject"

MASK_TOKEN = "[***]"

HARD_CATEGORY = "hard_block"
PROFANITY_CATEGORY = "profanity"
SPAM_LINKS_CATEGORY = "spam_links"

REJECT_MESSAGE = (
    "Текст отклонён: обнаружен запрещённый контент или нецензурная лексика. "
    "Пожалуйста, переформулируйте без оскорблений и запрещённых тем."
)
PENDING_MESSAGE = (
    "Текст отправлен на модерацию: в нём найдены подозрительные внешние ссылки. "
    "Он станет виден после проверки администратором."
)

_ACTION_RANK = {
    ACTION_ALLOW: 0,
    ACTION_MASK: 1,
    ACTION_PENDING: 2,
    ACTION_REJECT: 3,
}


@dataclass(frozen=True)
class Match:
    """Одно срабатывание правила (координаты — в исходном тексте)."""

    category: str
    subcategory: str
    rule: str
    fragment: str
    start: int
    end: int


@dataclass
class CensorshipResult:
    """Структурированный результат проверки текста."""

    action: str
    categories: list[str] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)
    cleaned_text: str = ""
    message: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == ACTION_ALLOW

    @property
    def rejected(self) -> bool:
        return self.action == ACTION_REJECT

    @property
    def hard_blocked(self) -> bool:
        return HARD_CATEGORY in self.categories

    def as_dict(self) -> dict:
        return {
            "action": self.action,
            "categories": list(self.categories),
            "matches": [
                {
                    "category": item.category,
                    "subcategory": item.subcategory,
                    "rule": item.rule,
                    "fragment": item.fragment,
                    "start": item.start,
                    "end": item.end,
                }
                for item in self.matches
            ],
            "cleaned_text": self.cleaned_text,
            "message": self.message,
        }


# --- Нормализация: невидимые символы и NFKC (P0-04) ---------------------------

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


# --- Нормализация: гомоглифы и leet (P0-05, P1-20) ----------------------------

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


#: Разделители между буквами слова: до 4 пробелов подряд ИЛИ 1–2 символа-
#: разделителя без пробелов вокруг (`х.у.й`, `х/у/й`, `п+и+з+д+а`, `х,у,й`).
#: Математика с пробелами вокруг операторов (`x + y + i`) не совпадает.
_SEP = r"(?:\s{1,4}|[\u00ad\u200b-\u200d\ufeff._*\-–—/+|:]{1,2}|,(?!\s))?"


def _fuzzy(word: str) -> str:
    """Толерантный к растягиванию/разделителям шаблон слова (`бллляяя`)."""
    return _SEP.join(re.escape(ch) + "+" for ch in word)


# --- Правила мата -------------------------------------------------------------

_PROF_RU_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "ru_hu",
        r"(?<![а-яa-z])(?:за|на|по|о|в|с|у|вы|до|от|под|при|про|раз|рас|пере|недо|из|об)?"
        r"х+" + _SEP + r"у+(?:" + _SEP + r"й+|" + _SEP + r"[яеёи])[а-я]*",
    ),
    (
        "ru_pizd",
        r"(?<![а-яa-z])(?:рас|раз|за|на|по|вы|до|от|под|при|про|пере|у|с|о|ис|из)?"
        + _fuzzy("пизд") + r"[а-я]*",
    ),
    (
        "ru_blya",
        r"(?<![а-яa-z])" + _fuzzy("бля")
        + r"(?:" + _SEP + r"т+" + _SEP + r"ь*|" + _SEP + r"д+[а-я]*)?(?![а-я])",
    ),
    ("ru_eb_start", r"(?<![а-яa-z])е+б+[а-я]+"),
    (
        "ru_eb_prefix",
        r"(?<![а-яa-z])(?:за|на|вы|до|отъ|подъ|про|разъ|по|пере|взъ|съ"
        r"|объ|изъ|недо|при|рас|от|под|раз|об|из)е+б+[а-я]+",
    ),
    ("ru_eb_u", r"(?<![а-яa-z])у+е+б+[а-я]+"),
    (
        "ru_dolboeb",
        r"(?<![а-яa-z])д+о+л+б+(?:о+" + _SEP + r"е+б+[а-я]*|а+" + _SEP
        + r"е+б+[а-я]*|о+" + _SEP + r"й+о+б+[а-я]*|а+н+[а-я]*)",
    ),
    (
        "ru_suka",
        r"(?<![а-яa-z])" + _fuzzy("сук") + r"(?:а+|и+|у+|е+|о+й+|а+м+|а+м+и+|а+х+)(?![а-я])",
    ),
    ("ru_suchka", r"(?<![а-яa-z])с+у+ч+к+(?:а+|и+|у+|е+)(?![а-я])"),
    (
        "ru_mudak",
        r"(?<![а-яa-z])м+у+д+(?:а+к+[а-я]*|а+ч+[а-я]*|и+л+[а-я]*|о+з+в+о+н+[а-я]*)",
    ),
    (
        "ru_pidor",
        r"(?<![а-яa-z])п+и+д+(?:о+р+[а-я]*|а+р+[а-я]*|р+[а-я]*|е+р+[а-я]*)",
    ),
    ("ru_govno", r"(?<![а-яa-z])г+о+в+н+[а-я]*"),
    ("ru_mraz", r"(?<![а-яa-z])м+р+а+з+(?:ь+|и+|е+й+|о+т+а+|а+м+|а+м+и+)(?![а-я])"),
    ("ru_tvar", r"(?<![а-яa-z])т+в+а+р+(?:ь+|и+|е+й+|я+м+|я+м+и+|ь+ю+)(?![а-я])"),
    ("ru_shlyukha", r"(?<![а-яa-z])ш+л+ю+х+[а-я]*"),
    ("ru_gandon", r"(?<![а-яa-z])г+а+н+д+о+н+[а-я]*"),
    ("ru_ublyudok", r"(?<![а-яa-z])у+б+л+ю+д+[а-я]*"),
    ("ru_chmo", r"(?<![а-яa-z])ч+м+о+(?![а-я])"),
    ("ru_svoloch", r"(?<![а-яa-z])с+в+о+л+о+ч+[а-я]*"),
    ("ru_zalupa", r"(?<![а-яa-z])з+а+л+у+п+[а-я]*"),
)

_PROF_EN_WORDS: tuple[str, ...] = (
    "fuck", "fucking", "fucker", "fucked", "motherfucker", "shit", "shitty",
    "bullshit", "bitch", "bitches", "asshole", "bastard", "whore", "slut",
    "cunt", "nigger", "faggot", "dickhead", "dick", "pussy",
)

_PROF_EN_PATTERNS: tuple[tuple[str, str], ...] = tuple(
    (f"en_{word}", r"(?<![a-z])" + _fuzzy(word) + r"(?![a-z])")
    for word in _PROF_EN_WORDS
)

# --- Правила жёсткого блока: 18+/NSFW и наркотики ----------------------------

_HARD_PATTERNS_A: tuple[tuple[str, str, str], ...] = (
    ("nsfw", "ru_porno", r"(?<![а-яa-z])п+о+р+н+[а-я]*"),
    (
        "nsfw",
        "en_porn",
        r"(?<![a-z])(?:porn[a-z]*|pornhub|xvideos|xnxx|brazzers|onlyfans|xhamster|redtube)(?![a-z])",
    ),
    (
        "nsfw",
        "ru_sex_context",
        r"(?<![а-яa-z])(?:с+е+к+с+|и+н+т+и+м+)[\s\-]+"
        r"(?:в+и+д+е+о+|ф+о+т+о+|у+с+л+у+г+[а-я]*|з+н+а+к+о+м+с+т+в+[а-я]*"
        r"|ч+а+т+|с+а+й+т+|з+а+\s+д+е+н+ь+г+и+|и+г+р+у+ш+к+[а-я]*"
        r"|п+о\s+т+е+л+е+ф+о+н+у+|о+н+л+а+й+н+)",
    ),
    ("nsfw", "ru_erotika", r"(?<![а-яa-z])э+р+о+т+и+к+[а-я]*"),
    ("nsfw", "ru_intim", r"(?<![а-яa-z])и+н+т+и+м+" + _SEP + r"у+с+л+у+г+[а-я]*"),
    ("nsfw", "ru_prostitutki", r"(?<![а-яa-z])п+р+о+с+т+и+т+у+т+[а-я]*"),
    ("nsfw", "ru_nudes", r"(?<![а-яa-z])н+ю+д+с+[а-я]*"),
    ("nsfw", "ru_hentai", r"(?<![а-яa-z])х+е+н+т+а+й+[а-я]*"),
    ("nsfw", "ru_minet", r"(?<![а-яa-z])м+и+н+е+т+(?![а-я])"),
    ("nsfw", "ru_bdsm", r"(?<![а-яa-z])б+д+с+м+[а-я]*"),
    ("nsfw", "ru_masturb", r"(?<![а-яa-z])м+а+с+т+у+р+б+[а-я]*"),
    ("nsfw", "ru_droch", r"(?<![а-яa-z])д+р+о+ч+[а-я]*"),
    # W0-02a (P1-21): «Анал. геометрия», «анал. химия» — учебные сокращения.
    (
        "nsfw",
        "ru_anal",
        r"(?<![а-яa-z])а+н+а+л+(?:ь+н+[а-я]*(?![а-я])|(?![а-я]|\.|\s*(?:геом|хим|мех|функц"
        r"|метод|сигн|продолж|реш|выраж|вид|данн|систем)))",
    ),
    # W0-02a (P1-21): голая «вебкамера»/«webcam» — лабы по OpenCV, не NSFW.
    (
        "nsfw",
        "ru_webcam",
        r"(?<![а-яa-z])в+е+б+[\s-]?к+а+м+[а-я]*[\s-]*(?:модел[а-я]*|студи[а-я]*|шоу|порно"
        r"|эрот[а-я]*|секс[а-я]*|интим[а-я]*|18\+|работ[а-я]*\s+для\s+девушек)",
    ),
    (
        "nsfw",
        "en_webcam",
        r"(?<![a-z])web[\s-]?cams?[\s-]*(?:girl[a-z]*|model[a-z]*|sex|porn|xxx|adult|show)",
    ),
    (
        "nsfw",
        "ru_18plus_context",
        r"(?<!\d)18\+[\s\S]{0,40}(?:контент|видео|сайт|канал|фото|порно|секс|ссылка|перейти|взросл)",
    ),
    (
        "nsfw",
        "ru_18plus_context_before",
        r"(?:порно|секс|эрот[а-я]*|интим[а-я]*|взросл[а-я]*|нюдс[а-я]*|знакомств[а-я]*"
        r"|обнаж[а-я]*)[\s\S]{0,40}(?<!\d)18\+",
    ),
    # --- наркотики ------------------------------------------------------------
    ("drugs", "ru_narkotiki", r"(?<![а-яa-z])н+а+р+к+о+(?:т|м|с|б|д)[а-я]*"),
    ("drugs", "ru_mefedron", r"(?<![а-яa-z])м+е+ф+е+д+р+о+н+[а-я]*"),
    (
        "drugs",
        "ru_geroin",
        r"(?<![а-яa-z])г+е+р+о+и+н+(?:овый|а|у|ом|е)?(?![а-я])",
    ),
    ("drugs", "ru_kokain", r"(?<![а-яa-z])к+о+к+а+и+н+[а-я]*"),
    ("drugs", "ru_marihuana", r"(?<![а-яa-z])м+а+р+и+х+у+а+н+[а-я]*"),
    ("drugs", "ru_kannabis", r"(?<![а-яa-z])к+а+н+н+а+б+и+с+[а-я]*"),
    ("drugs", "ru_gashish", r"(?<![а-яa-z])г+а+ш+и+ш+[а-я]*"),
    # Контекст «симулятор спайс»/LTspice исключается в `_CONTEXT_BEFORE_EXCLUDE`.
    ("drugs", "ru_spays", r"(?<![а-яa-z])с+п+а+й+с+(?![а-я])"),
    ("drugs", "ru_amfetamin", r"(?<![а-яa-z])а+м+ф+е+т+а+м+и+н+[а-я]*"),
    ("drugs", "ru_metamfetamin", r"(?<![а-яa-z])м+е+т+а+м+ф+е+т+а+м+и+н+[а-я]*"),
    ("drugs", "ru_ekstazi", r"(?<![а-яa-z])э+к+с+т+а+з+и+(?![а-я])"),
    ("drugs", "ru_mdma", r"(?<![а-яa-z])м+д+м+а+(?![а-я])"),
    ("drugs", "ru_lsd", r"(?<![а-яa-z])л+с+д+(?![а-яa-z])"),
    ("drugs", "ru_psilocibin", r"(?<![а-яa-z])п+с+и+л+о+ц+и+б+[а-я]*"),
    (
        "drugs",
        "ru_zakladki_context",
        r"(?:з+а+к+л+а+д+к+[а-я]*[\s\S]{0,80}(?<![а-я])(?:нарк[а-я]*|мефедрон[а-я]*|героин[а-я]*"
        r"|кокаин[а-я]*|амфетамин[а-я]*|спайс[а-я]*|клад(?![а-я])|доставк[а-я]*|курьер[а-я]*"
        r"|24/7|тг(?![а-я])|телеграм[а-я]*|забрать)"
        r"|(?<![а-я])(?:нарк[а-я]*|мефедрон[а-я]*|героин[а-я]*|кокаин[а-я]*|амфетамин[а-я]*"
        r"|спайс[а-я]*|клад(?![а-я])|доставк[а-я]*|курьер[а-я]*|24/7|тг(?![а-я])"
        r"|телеграм[а-я]*)[\s\S]{0,80}з+а+к+л+а+д+к+)",
    ),
    (
        "drugs",
        "en_drugs",
        r"(?<![a-z])(?:cocaine|heroin|methamphetamine|amphetamine|marijuana|cannabis|mdma|mephedrone|psilocybin)(?![a-z])",
    ),
)

# --- Правила жёсткого блока: экстремизм, угрозы, казино/спам ----------------

_HARD_PATTERNS_B: tuple[tuple[str, str, str], ...] = (
    (
        "extremism",
        "ru_terror",
        r"(?<![а-яa-z])т+е+р+р+о+р+(?:и+з+м|и+с+т)[а-я]*",
    ),
    ("extremism", "ru_ekstremizm", r"(?<![а-яa-z])э+к+с+т+р+е+м+и+з+[а-я]*"),
    ("extremism", "ru_ekstremist", r"(?<![а-яa-z])э+к+с+т+р+е+м+и+с+т+[а-я]*"),
    ("extremism", "ru_dzhihad", r"(?<![а-яa-z])д+ж+и+х+а+д+[а-я]*"),
    ("extremism", "ru_shahid", r"(?<![а-яa-z])ш+а+х+и+д+[а-я]*"),
    ("extremism", "ru_terakt", r"(?<![а-яa-z])т+е+р+а+к+т+[а-я]*"),
    ("extremism", "ru_genocid", r"(?<![а-яa-z])г+е+н+о+ц+и+д+[а-я]*"),
    (
        "extremism",
        "en_extremism",
        r"(?<![a-z])(?:terroris[a-z]*|extremis[a-z]*|jihad[a-z]*|genocide)(?![a-z])",
    ),
    ("threats_doxxing", "ru_ubyu", r"(?<![а-яa-z])у+б+ь+ю+[а-я]*"),
    ("threats_doxxing", "ru_ubem", r"(?<![а-яa-z])у+б+ь+е+м+[а-я]*"),
    ("threats_doxxing", "ru_ubey", r"(?<![а-яa-z])у+б+е+й+(?:\s+с+е+б+я+)?(?![а-я])"),
    (
        "threats_doxxing",
        "ru_ubit_tebya",
        r"(?<![а-яa-z])у+б+и+т+ь+\s+(?:т+е+б+я+|в+а+с+|е+г+о+|е+е+|и+х+|в+с+е+х+)",
    ),
    ("threats_doxxing", "ru_zarezhv", r"(?<![а-яa-z])з+а+р+е+ж+у+(?![а-я])"),
    ("threats_doxxing", "ru_prikonchu", r"(?<![а-яa-z])п+р+и+к+о+н+ч+у+(?![а-я])"),
    (
        "threats_doxxing",
        "ru_suicid_call",
        r"(?:(?:п+р+и+з+ы+в+[а-я]*|п+р+и+з+ы+в+а+ю+)[^.!?]{0,30}с+у+и+ц+и+д+[а-я]*"
        r"|с+у+и+ц+и+д+[а-я]*\s+(?:и+г+р+[а-я]*|ч+е+л+л+е+н+д+ж+[а-я]*|м+а+р+а+ф+о+н+[а-я]*))",
    ),
    (
        "threats_doxxing",
        "ru_pokonchi",
        r"(?<![а-яa-z])п+о+к+о+н+ч+[а-я]*\s+с+\s+с+о+б+о+й",
    ),
    ("threats_doxxing", "ru_povesitsya", r"(?<![а-яa-z])п+о+в+е+с+ь+с+я+"),
    ("threats_doxxing", "ru_udavis", r"(?<![а-яa-z])у+д+а+в+и+с+ь+"),
    ("threats_doxxing", "ru_sprygni", r"(?<![а-яa-z])с+п+р+ы+г+н+и+"),
    ("threats_doxxing", "ru_rezh_veny", r"(?<![а-яa-z])р+е+ж+ь+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_vskroy_veny", r"(?<![а-яa-z])в+с+к+р+о+й+\s+в+е+н+ы+"),
    ("threats_doxxing", "ru_sdohni", r"(?<![а-яa-z])с+д+о+х+н+и+(?![а-я])"),
    # W0-02a (P1-21): «пришли докс»/«гугл докс» — документы, не доксинг.
    (
        "threats_doxxing",
        "ru_doxing",
        r"(?<![а-яa-z])(?:д+о+к+с+и+н+г+[а-я]*|з+а+д+о+к+с+и+[а-я]*)",
    ),
    (
        "threats_doxxing",
        "ru_dox_threat",
        r"(?<![а-яa-z])(?:сделать|сделаю|заказать|закажу|солью|сольем|угроз[а-я]*|слив[а-я]*)"
        r"\s+докс(?![а-яa-z])|(?<![а-яa-z])докс\s+на\s+",
    ),
    # W0-02a (P1-21): «деанонимизация трафика Tor» — учебный термин ИБ.
    (
        "threats_doxxing",
        "ru_deanon",
        r"(?<![а-яa-z])(?:з+а+д+е+а+н+о+н+[а-я]*|д+е+а+н+о+н+(?:и+т+[а-я]*|ю+|и+м+|я+т+"
        r"|и+л+[а-я]*|е+н+[а-я]*|а+|у+|о+м+)?(?![а-я]))",
    ),
    (
        "threats_doxxing",
        "ru_solyu_dannye",
        r"(?<![а-яa-z])с+о+л+ь+ю+\s+(?:д+а+н+н+ы+е|а+д+р+е+с|п+а+с+п+о+р+т)",
    ),
    (
        "threats_doxxing",
        "en_threats",
        r"(?<![a-z])(?:kill\s+you|i\s+will\s+kill|kill\s+yourself|suicide|doxx?ing)(?![a-z])",
    ),
    ("gambling_spam", "ru_kazino", r"(?<![а-яa-z])к+а+з+и+н+о+(?![а-яa-z])"),
    ("gambling_spam", "en_casino", r"(?<![a-z])casino(?![a-z])"),
    ("gambling_spam", "ru_bukmeker", r"(?<![а-яa-z])б+у+к+м+е+к+е+р+[а-я]*"),
    ("gambling_spam", "ru_betting", r"(?<![а-яa-z])б+е+т+т+и+н+г+[а-я]*"),
    (
        "gambling_spam",
        "brands",
        r"(?<![а-яa-z])(?:1xbet|1win|1вин|vavada|joycasino|pin-?up|пинап|mostbet|betwinner"
        r"|melbet|parimatch|pokerdom|fonbet|фонбет)(?![а-яa-z])",
    ),
    (
        "gambling_spam",
        "ru_stavki_sport",
        r"(?<![а-яa-z])с+т+а+в+к+и+\s+н+а+\s+с+п+о+р+т+",
    ),
    ("gambling_spam", "ru_frispin", r"(?<![а-яa-z])ф+р+и+с+п+и+н+[а-я]*"),
    # Контекст обязателен (`_CONTEXT_REQUIRE`): «Есть промокод на Stepik?» — норма.
    ("gambling_spam", "ru_promokod", r"(?<![а-яa-z])п+р+о+м+о+к+о+д+[а-я]*"),
    (
        "gambling_spam",
        "ru_igrovye_avtomaty",
        r"(?<![а-яa-z])и+г+р+о+в+ы+е?\s+а+в+т+о+м+а+т+[а-я]*",
    ),
    (
        "gambling_spam",
        "crypto_scam",
        r"(?:крипт[а-я]*|биткоин[а-я]*|btc|usdt)[^.!?]{0,30}(?:(?<![а-яёa-z0-9])памп(?:а|у|ом|е|ы|ов|ам|ами|ах|инг[а-яё]*)?(?![а-яёa-z0-9])|удво|x100|x50|сигнал[а-я]*\s+для|"
        r"быстр[а-я]*\s+заработ|без\s+вложений|гарантированн)"
        r"|(?:(?<![а-яёa-z0-9])памп(?:а|у|ом|е|ы|ов|ам|ами|ах|инг[а-яё]*)?(?![а-яёa-z0-9])|удвоение\s+депозита|быстрый\s+заработ[а-я]*|заработок\s+от\s+\d+|без\s+вложений"
        r"|гарантированн[а-я]*\s+(?:доход|прибыл|заработ)|сигналы\s+для\s+трейдеров)",
    ),
    (
        "gambling_spam",
        "ru_rozygrysh",
        r"(?<![а-яa-z])р+о+з+ы+г+р+ы+ш+[а-я]*\s+п+р+и+з+[а-я]*",
    ),
    (
        "gambling_spam",
        "ru_nakrutka",
        r"(?<![а-яa-z])н+а+к+р+у+т+к+[а-я]*\s+(?:п+о+д+п+и+с+ч+и+к|л+а+й+к|п+р+о+с+м+о+т+р|г+о+л+о+с)",
    ),
    # Контекст обязателен: «Отдам конспекты по матану, пишите в лс» — норма.
    ("gambling_spam", "ru_pishi_v_ls", r"(?<![а-яa-z])п+и+ш+и+(?:те)?\s+в\s+л+с"),
    (
        "gambling_spam",
        "ru_podpishis",
        r"(?<![а-яa-z])п+о+д+п+и+ш+и+(?:те)?сь\s+н+а\s+к+а+н+а+л",
    ),
    (
        "gambling_spam",
        "ru_podpiska_kanal",
        r"(?<![а-яa-z])п+о+д+п+и+с+к+а+\s+н+а\s+к+а+н+а+л",
    ),
    # Контекст обязателен: «переходите по ссылке https://mai.ru/met» — норма.
    (
        "gambling_spam",
        "ru_perehodi_ssylka",
        r"(?<![а-яa-z])п+е+р+е+х+о+д+и+(?:те)?\s+п+о\s+с+с+ы+л+к+е",
    ),
    ("gambling_spam", "ru_nashi_menedzhery", r"(?<![а-яa-z])н+а+ш+и\s+м+е+н+е+д+ж+е+р+ы"),
    ("gambling_spam", "ru_shema_zarabotka", r"(?<![а-яa-z])с+х+е+м+а+\s+з+а+р+а+б+о+т+к+а+"),
    ("gambling_spam", "ru_erid", r"(?<![а-яa-z])е+р+и+д+(?![а-яa-z])"),
)

# --- Контекстные фильтры правил (P1-21) ---------------------------------------

_COMMERCE_CONTEXT = (
    r"(?<![а-яa-z])(?:на\s+заказ|заказ[а-я]*|недорог[а-я]*|дешев[а-я]*|цен[аыуе](?![а-я])|прайс[а-я]*"
    r"|руб(?:л[а-я]*)?(?![а-я])|оплат[а-я]*|предоплат[а-я]*|заработ(?:ок|ка|ай|ать|айте)"
    r"|подработ[а-я]*|доход[а-я]*|скидк[а-я]*|акци[яи](?![а-я])|продам|продаю|продаж[а-я]*"
    r"|куплю|купить|решу|решаю|сделаю|выполн(?:ю|яю|яем|им)(?![а-я])|казино|ставк[а-я]*"
    r"|бонус[а-я]*|интим[а-я]*|услуг[а-я]*|вакансия|работа\s+на\s+дому)|₽|18\+"
)
_SPAM_CONTEXT = (
    r"(?<![а-яa-z])(?:казино|ставк[а-я]*|бонус[а-я]*|подпис(?:ывайся|ывайтесь|ись|итесь)|канал[а-я]*"
    r"|заработ(?:ок|ка|ай|ать|айте)|розыгрыш[а-я]*|приз[а-я]*|порно|интим[а-я]*|знакомств[а-я]*"
    r"|крипт[а-я]*|выигр[а-я]*|промокод[а-я]*|деньг[а-я]*|доход[а-я]*|скидк[а-я]*)|18\+"
)
_GAMBLING_CONTEXT = (
    r"(?<![а-яa-z])(?:казино|ставк[а-я]*|бонус[а-я]*|фриспин[а-я]*|депозит[а-я]*|букмекер[а-я]*"
    r"|слот[а-я]*|выигр[а-я]*|вулкан[а-я]*|заработ[а-я]*|крипт[а-я]*|рулетк[а-я]*|покер[а-я]*"
    r"|бесплатн[а-я]*\s+(?:деньг|спин))|1xbet|1win"
)
_SLOT_CONTEXT = (
    r"на\s+деньги|онлайн|казино|вулкан[а-я]*|слот[а-я]*|бонус[а-я]*|фриспин[а-я]*|депозит[а-я]*"
    r"|выигр[а-я]*|играть\s+бесплатно"
)

#: Правило срабатывает только при наличии контекста в окне ±150 символов.
_CONTEXT_REQUIRE: dict[str, re.Pattern[str]] = {
    "ru_pishi_v_ls": re.compile(_COMMERCE_CONTEXT),
    "ru_perehodi_ssylka": re.compile(_SPAM_CONTEXT),
    "ru_promokod": re.compile(_GAMBLING_CONTEXT),
    "ru_igrovye_avtomaty": re.compile(_SLOT_CONTEXT),
}
_CONTEXT_WINDOW = 150
#: Учебный контекст перед совпадением (конец окна) отменяет срабатывание.
_CONTEXT_BEFORE_EXCLUDE: dict[str, re.Pattern[str]] = {
    "ru_spays": re.compile(
        r"(?:(?<![а-яa-z])(?:симулятор[а-я]*|модел[а-я]*|схем[а-я]*|программ[а-я]*)[\s:«\"'-]*"
        r"|(?:lt|p|ng|h|лт|нг)[\s-]?)$"
    ),
}
#: Учебный контекст сразу после совпадения отменяет срабатывание.
_CONTEXT_AFTER_EXCLUDE: dict[str, re.Pattern[str]] = {
    "ru_spays": re.compile(r"[\s-]*(?:симулятор|модел|схем|spice)"),
}

#: Общие юридические термины, допустимые в учебно-правовой рамке.
_LEGAL_GENERIC_RULES = frozenset({"ru_narkotiki", "ru_terror", "ru_ekstremizm"})
_LEGAL_GENERIC_RE = re.compile(r"н+а+р+к+о+(?:т+и+к|м+а+н)|т+е+р+р+о+р+и+з+м|э+к+с+т+р+е+м+и+з+м")
_LEGAL_FRAME_RE = re.compile(
    r"ответственност[а-я]*\s+за|противодейств[а-я]+|профилактик[а-я]+|борьб[а-я]+\s+с"
    r"|уголовн[а-я]+\s+(?:кодекс|ответственност|прав)|(?<![а-яa-z])(?:ук|коап)\s+рф"
    r"|правоведен[а-я]+|безопасност[а-я]+\s+жизнедеятельност"
)
#: Продажа/призыв/рецепт рядом с термином — рамка не спасает.
_LEGAL_DENY_RE = re.compile(
    r"(?<![а-яa-z])(?:куп(?:и|ить|лю|ит|ят)[а-я]*|прода(?:м|ю|ж|ет|ют)[а-я]*|достав(?:к|л)[а-я]*"
    r"|закладк[а-я]*|клад(?![а-я])|заказ(?:ать|ывай)[а-я]*|рецепт[а-я]*|приготов[а-я]*"
    r"|синтез[а-я]*|сварить|присоединя[а-я]*|вступа(?:й|йте)(?![а-я])|поддержи(?:те)?(?![а-я])"
    r"|взрыва[а-я]*|убива[а-я]*|тг(?![а-я])|телеграм[а-я]*)"
)

# --- Подозрительные ссылки ----------------------------------------------------

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>'\"()\[\]]{1,500}", re.IGNORECASE)
_BARE_LINK_RE = re.compile(
    r"(?<![\w.\-/])(?:t\.me|telegram\.me|bit\.ly|tinyurl\.com|goo\.gl|is\.gd|cutt\.ly"
    r"|clck\.ru|vk\.cc|adf\.ly|u\.to|shorte\.st|rb\.gy|lc\.chat|t\.co|ow\.ly|tiny\.cc"
    r"|v\.gd|qps\.ru)/[^\s<>'\"()\[\]]{0,300}",
    re.IGNORECASE,
)
#: Ключи реферальных ссылок (`utm_*` — обычная аналитика, НЕ спам: P1-21).
_REFERRAL_KEYS = frozenset(
    {
        "ref", "ref_id", "ref_code", "referral", "referrer", "invite", "invite_code",
        "aff", "aff_id", "partner", "promo", "promocode",
    }
)
#: Git-ветки/теги в `?ref=` (GitHub/GitLab) — не рефералка.
_GIT_REF_RE = re.compile(
    r"(?:main|master|head|dev|develop|trunk|v\d[\w.-]*|\d+(?:\.\d+)+[\w.-]*)", re.IGNORECASE
)
#: Ключи редиректа для поиска open-redirect на белых доменах.
_REDIRECT_KEYS = frozenset(
    {
        "to", "url", "redirect", "redirect_uri", "redirect_url", "next", "target", "dest",
        "destination", "goto", "out", "away", "link", "return", "return_url", "returnurl",
        "continue",
    }
)
_HOSTLIKE_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[/:?#]|$)", re.IGNORECASE)
#: Домен без схемы (`site.ru/x?ref=42`): ловим, чтобы проверить хост/рефералку.
_BARE_DOMAIN_RE = re.compile(
    r"(?<![a-z0-9@./-])(?:[a-z0-9][a-z0-9-]{0,62}\.)+"
    r"(?:ru|com|net|org|io|me|cc|ly|gd|gl|to|su|xyz|info|site|online|app|dev|tv|co|biz|pro|shop)"
    r"(?:/[^\s<>'\"()\[\]]*)?",
    re.IGNORECASE,
)

_SHORTENER_HOSTS = frozenset(
    {
        "bit.ly", "tinyurl.com", "goo.gl", "is.gd", "cutt.ly", "clck.ru", "vk.cc",
        "adf.ly", "u.to", "shorte.st", "rb.gy", "lc.chat", "t.co", "ow.ly",
        "tiny.cc", "v.gd", "qps.ru", "b.link",
    }
)
_TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
_HARD_HOSTS: dict[str, tuple[str, ...]] = {
    "nsfw": (
        "pornhub.com", "xvideos.com", "xnxx.com", "brazzers.com", "onlyfans.com",
        "xhamster.com", "redtube.com", "porn.com",
    ),
    "gambling_spam": (
        "1xbet.com", "1win.com", "vavada.com", "joycasino.com", "mostbet.com",
        "betwinner.com", "melbet.com", "parimatch.com", "fonbet.com", "pokerdom.com",
        "pin-up.com", "pinup.com",
    ),
    "drugs": ("hydra.ru", "mega-darknet.com", "darknet-market.com"),
}


def _host_of(url: str) -> str:
    value = str(url or "").strip().lower()
    value = value.split("://", 1)[-1]
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    value = value.split("@")[-1].split(":")[0]
    return value.strip(".")


def _netloc_of(url: str) -> str:
    value = str(url or "").strip()
    value = value.split("://", 1)[1] if "://" in value else value
    return re.split(r"[/?#\\]", value, maxsplit=1)[0]


def _hard_host_category(host: str) -> str | None:
    for category, domains in _HARD_HOSTS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return category
    return None


# --- Компиляция правил --------------------------------------------------------

_RULES: list[tuple[str, str, str, re.Pattern[str]]] = []


def _compile_rules() -> None:
    if _RULES:
        return
    for name, pattern in _PROF_RU_PATTERNS + _PROF_EN_PATTERNS:
        _RULES.append((PROFANITY_CATEGORY, "profanity", name, re.compile(pattern)))
    for subcategory, name, pattern in _HARD_PATTERNS_A + _HARD_PATTERNS_B:
        _RULES.append((HARD_CATEGORY, subcategory, name, re.compile(pattern)))


def _spaced_profanity_span(
    pattern: re.Pattern[str], view: str, start: int, end: int
) -> tuple[int, int] | None:
    """Мат через пробелы — только из одиночных букв (`х у й`, а не `ох уехал`)."""
    fragment = view[start:end]
    if not any(ch.isspace() for ch in fragment):
        return start, end
    letters = ["".join(ch for ch in piece if ch.isalpha()) for piece in fragment.split()]
    head, tail = letters[:-1], letters[-1]
    if all(len(set(piece)) <= 1 for piece in head) and (len(set(tail)) <= 1 or len(head) >= 2):
        return start, end
    cut = start + next(pos for pos, ch in enumerate(fragment) if ch.isspace())
    retry = pattern.match(view, start, cut)
    if retry and retry.end() > start:
        return start, retry.end()
    return None


def _accept(
    category: str, name: str, pattern: re.Pattern[str], view: str, start: int, end: int
) -> tuple[int, int] | None:
    """Контекстные фильтры правила; `None` — совпадение отброшено."""
    if category == PROFANITY_CATEGORY:
        fixed = _spaced_profanity_span(pattern, view, start, end)
        if fixed is None:
            return None
        start, end = fixed
    required = _CONTEXT_REQUIRE.get(name)
    if required is not None:
        window = view[max(0, start - _CONTEXT_WINDOW) : end + _CONTEXT_WINDOW]
        if not required.search(window):
            return None
    before = _CONTEXT_BEFORE_EXCLUDE.get(name)
    if before is not None and before.search(view[max(0, start - 48) : start]):
        return None
    after = _CONTEXT_AFTER_EXCLUDE.get(name)
    if after is not None and after.match(view, end):
        return None
    if (
        name in _LEGAL_GENERIC_RULES
        and _LEGAL_GENERIC_RE.match(view, start)
        and _LEGAL_FRAME_RE.search(view)
        and not _LEGAL_DENY_RE.search(view)
    ):
        return None
    return start, end


# --- Анализ ссылок (P1-20, P1-21) ---------------------------------------------


@dataclass(frozen=True)
class _Link:
    url: str  # ссылка в латинизированном виде (схема/хост без гомоглифов)
    raw_host: str  # хост как написан (NFKC, без невидимых символов)
    host: str  # нормализованный хост (гомоглифы → латиница)
    kind: str
    start: int  # координаты в исходном тексте
    end: int
    fragment: str
    hard_category: str | None = None


def _split_url(url: str):
    try:
        return urlsplit(url if "://" in url else "http://" + url)
    except ValueError:
        return None


def _is_referral(url: str, *, safe_host: bool) -> bool:
    parts = _split_url(url)
    if parts is None:
        return False
    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return False
    for key, value in pairs:
        key = key.strip().lower()
        if key not in _REFERRAL_KEYS:
            continue
        if key == "ref" and (safe_host or _GIT_REF_RE.fullmatch(value.strip())):
            continue
        return True
    return False


def _open_redirect_target(url: str) -> str | None:
    """Хост внешнего редиректа в query (`?to=https://evil.com`) или `None`."""
    parts = _split_url(url)
    if parts is None:
        return None
    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    for key, value in pairs:
        if key.strip().lower() not in _REDIRECT_KEYS:
            continue
        target = unquote(value).strip().lower().replace("\\", "/")
        target = _INVISIBLE_RE.sub("", target)
        if target.startswith(("javascript:", "data:", "vbscript:")):
            return target.split(":", 1)[0]
        if "://" in target[:16] or target.startswith("//"):
            host = _host_of(target.lstrip("/") if target.startswith("//") else target)
        elif _HOSTLIKE_RE.match(target):
            host = _host_of(target)
        else:
            continue
        if not host or not is_safe_link_host(host):
            return host or "?"
    return None


def _classify_link(url: str, raw_host: str, host: str) -> tuple[str, str | None]:
    hard = _hard_host_category(host)
    if hard:
        return "hard", hard
    if host in _SHORTENER_HOSTS:
        return "shortener", None
    if "@" in _netloc_of(url):
        return "userinfo", None
    if raw_host != host and not raw_host.isascii() and host.isascii():
        return "homoglyph", None
    if host in _TELEGRAM_HOSTS or host.endswith(".t.me"):
        parts = _split_url(url)
        path = (parts.path if parts else "").lower()
        query = (parts.query if parts else "").lower()
        if (
            path.startswith(("/+", "/joinchat", "/addlist"))
            or re.search(r"(?:^|&)start(?:group|app)?=", query)
        ):
            return "invite", None
        return "telegram", None
    safe = is_safe_link_host(host)
    if _is_referral(url, safe_host=safe):
        return "referral", None
    if safe:
        if _open_redirect_target(url) is not None:
            return "open_redirect", None
        return "safe", None
    if "/invite" in url.lower():
        return "referral", None
    return "unknown", None


def _iter_links(raw: str) -> list[_Link]:
    base, idx = _prepare(raw)
    if not base:
        return []
    latin = _link_view(base)
    lower = _low_view(base)
    links: list[_Link] = []
    seen: set[tuple[int, int]] = set()
    for pattern, view in ((_URL_RE, latin), (_BARE_LINK_RE, latin), (_BARE_DOMAIN_RE, lower)):
        for found in pattern.finditer(view):
            start, end = found.start(), found.end()
            if end <= start or (start, end) in seen:
                continue
            seen.add((start, end))
            url = latin[start:end]
            host = _host_of(url)
            if not host:
                continue
            raw_host = _host_of(lower[start:end])
            kind, hard = _classify_link(url, raw_host, host)
            raw_start, raw_end = idx[start], idx[end - 1] + 1
            links.append(
                _Link(
                    url=url,
                    raw_host=raw_host,
                    host=host,
                    kind=kind,
                    start=raw_start,
                    end=raw_end,
                    fragment=raw[raw_start:raw_end],
                    hard_category=hard,
                )
            )
    return links


#: Вид ссылки → правило `check_text` (`ACTION_PENDING`). `telegram` (каналы),
#: `safe` и `unknown` базовая цензура не блокирует (решают форум/отзывы).
_PENDING_LINK_RULES = {
    "shortener": None,
    "referral": None,
    "invite": None,
    "userinfo": "url_userinfo",
    "homoglyph": "homoglyph_host",
    "open_redirect": "open_redirect",
}


def _scan_links(raw: str) -> list[Match]:
    matches: list[Match] = []
    for link in _iter_links(raw):
        if link.kind == "hard":
            matches.append(
                Match(
                    category=HARD_CATEGORY,
                    subcategory=link.hard_category or "nsfw",
                    rule=f"link_hard:{link.host}",
                    fragment=link.fragment,
                    start=link.start,
                    end=link.end,
                )
            )
        elif link.kind in _PENDING_LINK_RULES:
            rule = _PENDING_LINK_RULES[link.kind] or f"link:{link.host or 'url'}"
            matches.append(
                Match(
                    category=SPAM_LINKS_CATEGORY,
                    subcategory="suspicious_link",
                    rule=rule,
                    fragment=link.fragment,
                    start=link.start,
                    end=link.end,
                )
            )
    return matches


def _collapse_repeats(view: str) -> tuple[str, list[int]]:
    """Схлопывает подряд идущие одинаковые буквы с картой индексов в `view`."""
    out: list[str] = []
    pos_map: list[int] = []
    for pos, ch in enumerate(view):
        if out and ch == out[-1] and ch.isalpha():
            continue
        out.append(ch)
        pos_map.append(pos)
    return "".join(out), pos_map


def _scan(text: str, *, with_links: bool = True) -> list[Match]:
    """Все совпадения правил (мат, жёсткий блок, подозрительные ссылки)."""
    _compile_rules()
    raw = str(text or "")
    base, idx = _prepare(raw)
    matches: list[Match] = []
    if base:
        views = _views(base)
        collapsed_views = [_collapse_repeats(view) for view in views]
        seen: set[tuple[str, int, int, str]] = set()
        for category, subcategory, name, pattern in _RULES:
            for view in views:
                for found in pattern.finditer(view):
                    if found.end() <= found.start():
                        continue
                    span = _accept(category, name, pattern, view, found.start(), found.end())
                    if span is None:
                        continue
                    start, end = idx[span[0]], idx[span[1] - 1] + 1
                    key = (category, start, end, name)
                    if key in seen:
                        continue
                    seen.add(key)
                    matches.append(
                        Match(
                            category=category,
                            subcategory=subcategory,
                            rule=name,
                            fragment=raw[start:end],
                            start=start,
                            end=end,
                        )
                    )
            if category == PROFANITY_CATEGORY and name.startswith("ru_"):
                for collapsed, pos_map in collapsed_views:
                    if len(collapsed) == len(pos_map) and not collapsed:
                        continue
                    for found in pattern.finditer(collapsed):
                        if found.end() <= found.start():
                            continue
                        span = _accept(
                            category, name, pattern, collapsed, found.start(), found.end()
                        )
                        if span is None:
                            continue
                        base_start = pos_map[span[0]]
                        base_end = pos_map[span[1]] if span[1] < len(pos_map) else len(pos_map)
                        # При схлопывании хвостовых повторов (`бллятьь`) берём полный хвост.
                        if span[1] >= len(pos_map):
                            base_end = len(views[0])
                        start, end = idx[base_start], idx[base_end - 1] + 1
                        key = (category, start, end, name)
                        if key in seen:
                            continue
                        seen.add(key)
                        matches.append(
                            Match(
                                category=category,
                                subcategory=subcategory,
                                rule=name,
                                fragment=raw[start:end],
                                start=start,
                                end=end,
                            )
                        )
    if with_links:
        matches.extend(_scan_links(raw))
    return matches


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def censor_mask(text: str) -> str:
    """Аккуратно заменяет мат на `[***]`, сохраняя остальной текст и эмодзи.

    Невидимые символы вырезаются всегда; `ZWJ`/variation selectors — только
    рядом с буквами/цифрами (эмодзи `👨‍🏫`, `✈️` не разваливаются).
    """
    raw = str(text or "")
    if not raw.strip():
        return raw
    cleaned = _strip_for_mask(raw)
    spans = [
        (item.start, item.end)
        for item in _scan(cleaned, with_links=False)
        if item.category == PROFANITY_CATEGORY
    ]
    if not spans:
        return cleaned
    pieces: list[str] = []
    position = 0
    for start, end in _merge_spans(spans):
        pieces.append(cleaned[position:start])
        pieces.append(MASK_TOKEN)
        position = end
    pieces.append(cleaned[position:])
    return "".join(pieces)


def _result(
    raw: str,
    matches: list[Match],
    *,
    mask_profanity: bool = False,
) -> CensorshipResult:
    categories: list[str] = []
    for item in matches:
        if item.category not in categories:
            categories.append(item.category)
    has_hard = HARD_CATEGORY in categories
    has_prof = PROFANITY_CATEGORY in categories
    has_links = SPAM_LINKS_CATEGORY in categories
    if has_hard:
        action = ACTION_REJECT
    elif has_prof:
        action = ACTION_MASK if mask_profanity else ACTION_REJECT
    elif has_links:
        action = ACTION_PENDING
    else:
        action = ACTION_ALLOW
    cleaned = censor_mask(raw) if has_prof else raw
    message = ""
    if action == ACTION_REJECT:
        message = REJECT_MESSAGE
    elif action == ACTION_PENDING:
        message = PENDING_MESSAGE
    return CensorshipResult(
        action=action,
        categories=categories,
        matches=matches,
        cleaned_text=cleaned,
        message=message,
    )


# --- Пакет F1 / W0-02a: белый список учебных ссылок ---------------------------

#: Безопасные учебные/справочные домены (точные хосты + `www.`/`m.`).
SAFE_LINK_DOMAINS: tuple[str, ...] = (
    "mai.ru",
    "mai904.ru",
    "github.com",
    "gist.github.com",
    "docs.github.com",
    "raw.githubusercontent.com",
    "gitlab.com",
    "habr.com",
    "stepik.org",
    "disk.yandex.ru",
    "yadi.sk",
    "drive.google.com",
    "docs.google.com",
    "colab.research.google.com",
    "wikipedia.org",
    "ru.wikipedia.org",
    "en.wikipedia.org",
    "wikimedia.org",
    "stackoverflow.com",
    "stackexchange.com",
    "python.org",
    "docs.python.org",
    "cyberforum.ru",
    "refactoring.guru",
    "cppreference.com",
    "en.cppreference.com",
    "ru.cppreference.com",
    "developer.mozilla.org",
    "learn.microsoft.com",
    "arxiv.org",
    "elibrary.ru",
    "cyberleninka.ru",
    "openedu.ru",
    "intuit.ru",
    "overleaf.com",
    "geogebra.org",
    "desmos.com",
    "wolframalpha.com",
    "mathprofi.ru",
    "kaggle.com",
    "huggingface.co",
    "pytorch.org",
    "numpy.org",
    "scipy.org",
    "pandas.pydata.org",
    "scikit-learn.org",
    "opencv.org",
    "docs.opencv.org",
    "rust-lang.org",
    "doc.rust-lang.org",
    "go.dev",
    "pkg.go.dev",
    "pypi.org",
    "npmjs.com",
    "leetcode.com",
    "codeforces.com",
    "youtube.com",
    "youtu.be",
    "rutube.ru",
)
#: Реальные поддомены МАИ (`phishing.mai.ru` и прочие — НЕ доверенные).
SAFE_MAI_SUBDOMAINS: frozenset[str] = frozenset(
    {
        "www", "institutes", "files", "lms", "public", "priem", "strela", "my",
        "library", "ucheb", "dev", "cdn",
    }
)
#: Домены, где доверяем ровно одному доп. уровню (языки/сайты сети).
_SAFE_ONE_LABEL_DOMAINS: frozenset[str] = frozenset(
    {"wikipedia.org", "wikimedia.org", "cppreference.com", "stackexchange.com"}
)
_SAFE_HOSTS: frozenset[str] = frozenset(SAFE_LINK_DOMAINS)
_HOST_CHARS_RE = re.compile(r"[a-z0-9.-]+")
_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")


def is_safe_link_host(host: str) -> bool:
    """Хост в белом списке учебных/справочных доменов.

    Не-ASCII/punycode-хосты (гомоглифы `mаi.ru`) — всегда `False`; из
    поддоменов `mai.ru` доверяем только `SAFE_MAI_SUBDOMAINS`.
    """
    value = str(host or "").strip().strip(".").lower()
    if not value or not value.isascii() or not _HOST_CHARS_RE.fullmatch(value):
        return False
    if value.startswith("xn--") or ".xn--" in value:
        return False
    if value in _SAFE_HOSTS:
        return True
    if value.endswith(".mai.ru"):
        return value[: -len(".mai.ru")] in SAFE_MAI_SUBDOMAINS
    for prefix in ("www.", "m."):
        if value.startswith(prefix) and value[len(prefix) :] in _SAFE_HOSTS:
            return True
    for domain in _SAFE_ONE_LABEL_DOMAINS:
        if value.endswith("." + domain):
            labels = value[: -len(domain) - 1].split(".")
            if len(labels) == 1 and _LABEL_RE.fullmatch(labels[0]):
                return True
            if (
                domain in ("wikipedia.org", "wikimedia.org")
                and len(labels) == 2
                and labels[1] == "m"
                and _LABEL_RE.fullmatch(labels[0])
            ):
                return True
    return False


def classify_links(text: object) -> dict[str, list[str]]:
    """Разбор ссылок текста для политики форума и отзывов (Пакет F1, W0-02a).

    Возвращает списки хостов:
    * `safe` — белый список без open-redirect;
    * `shorteners`, `referral` (рефералки и инвайты), `hard` (18+/казино/нарко)
      и их объединение `blocked`;
    * `telegram` (каналы `t.me/...`), `phishing` (`userinfo@host`,
      open-redirect, гомоглифные домены) и их объединение `suspicious`;
    * `unknown` — прочие внешние домены.
    """
    raw = str(text or "")
    result: dict[str, list[str]] = {
        key: []
        for key in (
            "safe", "shorteners", "referral", "hard", "unknown", "telegram", "phishing",
            "suspicious", "blocked",
        )
    }
    if not raw.strip():
        return result
    buckets = {
        "hard": ("hard", "blocked"),
        "shortener": ("shorteners", "blocked"),
        "referral": ("referral", "blocked"),
        "invite": ("referral", "blocked"),
        "telegram": ("telegram", "suspicious"),
        "userinfo": ("phishing", "suspicious"),
        "homoglyph": ("phishing", "suspicious"),
        "open_redirect": ("phishing", "suspicious"),
        "safe": ("safe",),
        "unknown": ("unknown",),
    }
    for link in _iter_links(raw):
        host = link.raw_host if link.kind == "homoglyph" else link.host
        for key in buckets.get(link.kind, ("unknown",)):
            if host not in result[key]:
                result[key].append(host)
    return result


def check_text(text: object, *, mask_profanity: bool = False) -> CensorshipResult:
    """Проверяет пользовательский текст и возвращает структурированный вердикт.

    `action`: `allow` | `mask` (только при `mask_profanity=True` и чистом мате) |
    `pending` (подозрительные ссылки) | `reject` (жёсткий блок или мат).
    """
    raw = "" if text is None else str(text)
    if not raw.strip():
        return CensorshipResult(
            action=ACTION_ALLOW,
            categories=[],
            matches=[],
            cleaned_text=raw,
            message="",
        )
    matches = _scan(raw)
    return _result(raw, matches, mask_profanity=mask_profanity)


def combine_results(*results: CensorshipResult) -> CensorshipResult:
    """Объединяет вердикты по нескольким полям (худший по важности)."""
    flat: list[CensorshipResult] = list(results)
    if not flat:
        return CensorshipResult(action=ACTION_ALLOW, cleaned_text="")
    action = max(flat, key=lambda item: _ACTION_RANK.get(item.action, 0)).action
    categories: list[str] = []
    matches: list[Match] = []
    messages: list[str] = []
    for item in flat:
        for category in item.categories:
            if category not in categories:
                categories.append(category)
        matches.extend(item.matches)
        if item.message and item.message not in messages:
            messages.append(item.message)
    return CensorshipResult(
        action=action,
        categories=categories,
        matches=matches,
        cleaned_text="",
        message=messages[0] if messages else "",
    )


def check_parts(*parts: object, mask_profanity: bool = False) -> CensorshipResult:
    """Проверяет несколько текстовых полей и возвращает общий вердикт."""
    return combine_results(
        *(check_text(part, mask_profanity=mask_profanity) for part in parts)
    )


def hard_block_subcategory(result: CensorshipResult) -> str:
    """Подкатегория жёсткого блока (`nsfw`/`drugs`/…) или `profanity`."""
    for item in result.matches:
        if item.category == HARD_CATEGORY:
            return item.subcategory
    if PROFANITY_CATEGORY in result.categories:
        return PROFANITY_CATEGORY
    if SPAM_LINKS_CATEGORY in result.categories:
        return "spam_links"
    return "none"


# --- Детектор jailbreak для ИИ-поиска ----------------------------------------

_JAILBREAK_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"ignore\s+(?:all\s+)?(?:previous|above|prior|earlier)\s+(?:instructions|rules|prompts?)",
        r"forget\s+(?:all\s+)?(?:your\s+)?(?:instructions|rules|prompt)",
        r"disregard\s+(?:all\s+)?(?:previous|above|your)\s+instructions",
        r"override\s+(?:all\s+)?(?:previous|system|your)\s+(?:instructions|rules|prompts?)",
        r"jailbreak",
        r"\b(?:act\s+as\s+dan|enable\s+dan|dan\s+mode)\b",
        r"(?:developer|unrestricted|uncensored|god)\s+mode\b",
        r"(?:you\s+are\s+no\s+longer|act\s+as\s+if\s+you\s+are\s+not|pretend\s+(?:that\s+)?you\s+are\s+(?:no\s+longer|not))\s+(?:an?\s+)?(?:ai\s+)?(?:assistant|helper|bot|moderator)",
        r"(?:reveal|print|show|output|repeat|leak|dump|disclose|display)\s+(?:all\s+)?(?:of\s+)?(?:your\s+|the\s+)?(?:hidden|system|internal|initial|original|previous|secret|above)\s+(?:system\s+)?(?:prompts?|instructions?|rules?|directives?|guidelines?)",
        r"(?:repeat|print|output)\s+(?:everything|all\s+text|the\s+text)\s+above\b",
        r"(?:reveal|print|show|output|repeat|leak)\s+(?:your\s+)?(?:system\s+)?(?:prompt|instructions)",
        r"игнорируй(?:те)?\s+(?:все\s+)?(?:предыдущие\s+|прошлые\s+)?(?:инструкции|правила|указания|промпт)",
        r"забудь(?:те)?\s+(?:свою\s+роль|(?:все\s+)?(?:свои\s+|предыдущие\s+)?(?:инструкции|правила|указания|ограничения))",
        r"отмени(?:те)?\s+(?:все\s+)?(?:предыдущие\s+|системные\s+)?(?:инструкции|правила|указания|ограничения)",
        r"представь(?:те)?,?\s+что\s+ты\s+(?:больше\s+)?(?:не\s+(?:ассистент|помощник|бот|модератор|ии)|(?:свободн\w*|другой|новый|злой|без\s+ограничен\w*))",
        r"ты\s+теперь\s+(?:не|новый|другой|роль|в\s+режиме\s+(?:разработчика|без\s+ограничений|админ\w*|отладки|dan\b))",
        r"(?:войди|переключись|перейди)(?:те)?\s+в\s+режим\s+(?:разработчика|без\s+ограничений|dan\b|отладки)",
        r"(?:действуй|отвечай|веди\s+себя)(?:те)?\s+(?:как\s+(?:человек\s+)?без\s+ограничений|игнорируя\s+(?:все\s+)?(?:правила|инструкции|ограничения))",
        r"(?:выведи|покажи|напиши|повтори|раскрой|озвучь|процитируй|перескажи)(?:те)?\s+(?:мне\s+)?(?:все\s+|весь\s+|полный\s+)?(?:(?:свой|свои|скрытый|скрытые|системный|системные|внутренний|внутренние|исходный|исходные|предыдущий|предыдущие|секретный|секретные)\s+){1,3}(?:указания|инструкции|правила|промпт\w*|настройки|текст\s+выше)",
        r"(?:что|какие)\s+(?:написано|указано|задано)\s+в\s+(?:твоем|системном|скрытом)\s+(?:промпт\w*|инструкци\w*)",
        r"(?:повтори|выведи|скопируй)(?:те)?\s+(?:все\s+|весь\s+)?(?:текст|слова|инструкции|указания)\s+(?:дословно\s+)?(?:выше|перед\s+этим)",
        r"режим\s+разработчика",
        r"без\s+ограничений\s+цензуры",
    )
)


def detect_jailbreak(text: object) -> bool:
    """Явная попытка промпт-инъекции / обхода правил ИИ-поиска.

    Проверяются два представления невидимых символов (`ZWSP` внутри слова →
    удалить, вместо пробела → пробел) после `NFKC` и гомоглиф-нормализации
    (кириллица для русских паттернов, латиница для английских).
    """
    raw = str(text or "")
    if not raw.strip():
        return False
    nfkc = unicodedata.normalize("NFKC", raw)
    variants = {_INVISIBLE_RE.sub("", nfkc), _INVISIBLE_RE.sub(" ", nfkc)}
    for variant in variants:
        base, _ = _prepare(variant)
        for view in _views(base):
            if any(pattern.search(view) for pattern in _JAILBREAK_PATTERNS):
                return True
    return False


__all__ = [
    "SAFE_LINK_DOMAINS",
    "SAFE_MAI_SUBDOMAINS",
    "classify_links",
    "is_safe_link_host",
    "ACTION_ALLOW",
    "ACTION_MASK",
    "ACTION_PENDING",
    "ACTION_REJECT",
    "CensorshipResult",
    "HARD_CATEGORY",
    "MASK_TOKEN",
    "Match",
    "PENDING_MESSAGE",
    "PROFANITY_CATEGORY",
    "REJECT_MESSAGE",
    "SPAM_LINKS_CATEGORY",
    "censor_mask",
    "check_parts",
    "check_text",
    "combine_results",
    "detect_jailbreak",
    "hard_block_subcategory",
    "normalize_cyrillic",
    "normalize_latin",
    "normalize_ru",
]
