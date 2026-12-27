"""Правила обнаружения обсценной лексики (RU и EN)."""
from __future__ import annotations

import re

#: Разделители между буквами слова: до 4 пробелов подряд ИЛИ 1–2 символа-
#: разделителя без пробелов вокруг (`х.у.й`, `х/у/й`, `п+и+з+д+а`, `х,у,й`).
#: Математика с пробелами вокруг операторов (`x + y + i`) не совпадает.
_SEP = r"(?:\s{1,4}|[\u00ad\u200b-\u200d\ufeff._*\-–—/+|:]{1,2}|,(?!\s))?"


def _fuzzy(word: str) -> str:
    """Толерантный к растягиванию/разделителям шаблон слова (`бллляяя`)."""
    return _SEP.join(re.escape(ch) + "+" for ch in word)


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
