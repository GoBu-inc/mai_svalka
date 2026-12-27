"""Единый stdlib-пакет цензуры и контент-модерации (Пакет C, Фаза 25; W0-02a; W1-01a; F.2).

Чистый стандартный Python (без БД, сети, ML и платных API): единый источник
истины для `backend` и лёгкого `scraper` (`shared/mai_common/censorship/`).
"""
from __future__ import annotations

from dataclasses import dataclass, field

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


from .jailbreak import detect_jailbreak  # noqa: E402, F401
from .link_analyzer import (  # noqa: E402, F401
    SAFE_LINK_DOMAINS,
    SAFE_MAI_SUBDOMAINS,
    _iter_links,
    _scan_links,
    classify_links,
    is_safe_link_host,
)
from .normalizer import (  # noqa: E402, F401
    _cyr_view,
    _lat_view,
    _link_view,
    _low_view,
    _prepare,
    _strip_for_mask,
    _views,
    normalize_cyrillic,
    normalize_latin,
    normalize_ru,
)
from .rules_hard import (  # noqa: E402, F401
    _RULES,
    _accept,
    _collapse_repeats,
    _compile_rules,
)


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


def check_text(text: object, *, mask_profanity: bool = False) -> CensorshipResult:
    """Проверяет пользовательский текст и возвращает структурированный вердикт."""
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
