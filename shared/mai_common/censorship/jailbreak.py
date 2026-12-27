"""Детектор промпт-инъекций / jailbreak для ИИ-поиска."""
from __future__ import annotations

import re
import unicodedata

from .normalizer import _INVISIBLE_RE, _prepare, _views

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
