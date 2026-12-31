"""Единый чистый stdlib-нормализатор запросов и названий предметов МАИ (W2-04).

Используется синхронно в `backend` и `scraper` через побайтово идентичные
тонкие обёртки. Не содержит сторонних/ML/БД/HTTP-зависимостей.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping

from mai_common.subject_slang import (
    AMBIGUOUS_SHORT_ALIASES,
    MAI_SLANG_SEED,
    SHORT_ACADEMIC_TERMS,
    _ACADEMIC_CONTEXT_WORDS,
)

#: Ведущие/хвостовые фразы обрамления, которые вырезаются в `core_norm`,
#: но сохраняют смысл через `fts_terms`.
_LEADING_FRAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:найди|найти|покажи|скинь|дай|нужны|нужен|нужно|ищу|подскажи|помоги\s+с|помощь\s+по|"
        r"помощь\s+с|подготовка\s+к|готовиться\s+к)\s+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:учебные\s+материалы|материалы|конспекты?|лекции|лекция|лабораторные?\s+работы?|"
        r"лабораторки?|лабы?|экзамены?|экзаменационные\s+билеты|билеты|вопросы\s+к\s+экзамену|"
        r"вопросы\s+к\s+зачету|зачеты?|задачи|задачник|решения?|ответы|шпоры|шпаргалки?|"
        r"курсовые?\s+работы?|курсовая|курсач|курсовик|домашние?\s+задания?|домашка|"
        r"методички?|методические\s+указания|контрольные?\s+работы?|пособия?|учебники?|"
        r"дз|кр|лр|ргр)\s+(?:по|к|на|для)\s+",
        re.IGNORECASE,
    ),
)

_TRAILING_FRAME_RE = re.compile(
    r"\s+(?:материалы|конспекты?|лекции|лекция|лабораторные?\s+работы?|лабораторки?|лабы?|"
    r"экзамены?|билеты|зачеты?|задачи|решения?|ответы|шпоры|шпаргалки?|курсовые?|курсач|"
    r"домашка|методички?|пособие|учебник|дз|кр|лр|ргр|маи|1\s+курс|2\s+курс|3\s+курс|4\s+курс)$",
    re.IGNORECASE,
)

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "что",
        "как",
        "где",
        "для",
        "при",
        "без",
        "про",
        "под",
        "над",
        "или",
        "все",
        "это",
        "эта",
        "этот",
        "эти",
        "его",
        "ее",
        "их",
        "наш",
        "ваш",
        "мне",
        "помоги",
        "найди",
        "покажи",
        "скинь",
        "дай",
        "нужны",
        "нужен",
        "нужно",
        "ищу",
        "по",
        "из",
        "от",
        "до",
        "на",
        "за",
        "со",
        "ко",
        "не",
        "ни",
        "же",
        "ли",
        "бы",
        "да",
        "но",
        "то",
        "та",
        "те",
        "мы",
        "вы",
        "он",
        "она",
        "они",
    }
)

_SPECIAL_PROTECT_RE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![a-zа-я0-9])[cс]\s*\+\+", re.IGNORECASE), " __mai_cpp__ "),
    (re.compile(r"(?<![a-zа-я0-9])[cс]\s*#(?!\w)", re.IGNORECASE), " __mai_csharp__ "),
    (re.compile(r"(?<![a-zа-я0-9])\.net(?![a-zа-я0-9])", re.IGNORECASE), " __mai_dotnet__ "),
)

_SPECIAL_RESTORE: tuple[tuple[str, str], ...] = (
    ("__mai_cpp__", "c++"),
    ("__mai_csharp__", "c#"),
    ("__mai_dotnet__", ".net"),
)

_NON_ALNUM_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_UNDERSCORE_RE = re.compile(r"_+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"c\+\+|c#|\.net|[a-zа-я0-9]+", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class AliasEntry:
    """Одна запись канонического реестра синонимов `subject_aliases`."""

    alias_norm: str
    subject_id: int
    canonical_name: str
    alias_type: str = "official_variant"
    priority: int = 100
    alias: str = ""


@dataclass(frozen=True, slots=True)
class NormalizedSubjectQuery:
    """Результат детерминированной нормализации поискового запроса."""

    raw: str
    norm: str
    matched_alias: str | None
    subject_id: int | None
    canonical_name: str | None
    match_kind: str  # 'exact_alias' | 'token_alias' | 'trgm' | 'bge' | 'none'
    confidence: float
    fts_terms: tuple[str, ...]
    skip_llm_keywords: bool
    is_pure_subject: bool = False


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
    }
)
_WORD_ALPHA_RE = re.compile(r"[a-zа-яё]+")
_CYR_LETTER_RE = re.compile(r"[а-яё]")
_LAT_LOOKALIKE_RE = re.compile(r"[aeopcxymkht]")


def _replace_mixed_word(match: re.Match[str]) -> str:
    word = match.group(0)
    if len(_CYR_LETTER_RE.findall(word)) >= 2 and _LAT_LOOKALIKE_RE.search(word):
        return word.translate(_HOMOGLYPH_TRANSLIT)
    return word


def normalize_alias_key(raw: str | None) -> str:
    """Канонический ключ алиаса/предмета: NFKC, `\\u0138`→к, смешанные слова, casefold, ё→е, защита C++/C#/.NET."""
    text = unicodedata.normalize("NFKC", str(raw or "")).replace("\u0138", "к").casefold().replace("ё", "е")
    if not text:
        return ""
    text = _WORD_ALPHA_RE.sub(_replace_mixed_word, text)
    for pattern, token in _SPECIAL_PROTECT_RE:
        text = pattern.sub(token, text)
    text = _NON_ALNUM_RE.sub(" ", text)
    text = _UNDERSCORE_RE.sub(" ", text)
    # Не трогаем подчёркивания внутри защищённых плейсхолдеров: они были заменены выше,
    # поэтому восстанавливаем по варианту без подчёркиваний.
    text = _MULTI_SPACE_RE.sub(" ", text).strip()
    for token, replacement in _SPECIAL_RESTORE:
        clean_tok = token.replace("_", " ").strip()
        text = re.sub(rf"\b{re.escape(clean_tok)}\b", replacement, text)
    return _MULTI_SPACE_RE.sub(" ", text).strip()


def normalize_query_tokens(raw: str | None) -> list[str]:
    """Токенизация запроса с сохранением `SHORT_ACADEMIC_TERMS` (бд, ос, c++, дз, лр…)."""
    norm = normalize_alias_key(raw)
    if not norm:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for tok in _TOKEN_RE.findall(norm):
        low = tok.casefold()
        if low in seen or low in _STOP_WORDS:
            continue
        if len(low) >= 3 or low in SHORT_ACADEMIC_TERMS:
            seen.add(low)
            out.append(low)
    return out


def strip_query_framing(norm: str) -> str:
    """Удаляет типовые фразы-обрамления («материалы по», «конспект по», «помоги с»)."""
    core = norm.strip()
    for _ in range(3):
        updated = core
        for pat in _LEADING_FRAME_PATTERNS:
            updated = pat.sub("", updated).strip()
        updated = _TRAILING_FRAME_RE.sub("", updated).strip()
        if updated == core:
            break
        core = updated
    return core or norm.strip()


def _has_academic_context(tokens: list[str], matched_span: tuple[int, int]) -> bool:
    for idx, tok in enumerate(tokens):
        if matched_span[0] <= idx < matched_span[1]:
            continue
        if tok in _ACADEMIC_CONTEXT_WORDS:
            return True
    return False


def _build_fts_terms(
    norm: str,
    matched: AliasEntry | None,
    *,
    pure_canonical: bool = False,
    limit: int = 8,
) -> tuple[str, ...]:
    terms: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        t = token.strip().casefold()
        if not t or t in seen or t in _STOP_WORDS:
            return
        if len(t) < 3 and t not in SHORT_ACADEMIC_TERMS:
            return
        seen.add(t)
        terms.append(t)

    if matched is not None:
        for tok in _TOKEN_RE.findall(normalize_alias_key(matched.canonical_name)):
            _add(tok)
            if len(terms) >= limit:
                return tuple(terms)
        if pure_canonical and terms:
            return tuple(terms)

    for tok in _TOKEN_RE.findall(norm):
        _add(tok)
        if len(terms) >= limit:
            return tuple(terms)

    return tuple(terms)


def normalize_subject_query(
    q: str | None,
    alias_map: Mapping[str, AliasEntry],
) -> NormalizedSubjectQuery:
    """Нормализует запрос пользователя по in-memory карте `alias_map` (< 1 мс, 0 LLM)."""
    raw = str(q or "")
    norm = normalize_alias_key(raw)
    if not norm:
        return NormalizedSubjectQuery(
            raw=raw,
            norm="",
            matched_alias=None,
            subject_id=None,
            canonical_name=None,
            match_kind="none",
            confidence=0.0,
            fts_terms=(),
            skip_llm_keywords=False,
            is_pure_subject=False,
        )

    core_norm = strip_query_framing(norm)

    # 1. Exact match по norm или core_norm.
    for candidate_key in (norm, core_norm):
        if not candidate_key:
            continue
        entry = alias_map.get(candidate_key)
        if entry is not None:
            fts_terms = _build_fts_terms(norm, entry, pure_canonical=True)
            return NormalizedSubjectQuery(
                raw=raw,
                norm=norm,
                matched_alias=entry.alias_norm,
                subject_id=entry.subject_id,
                canonical_name=entry.canonical_name,
                match_kind="exact_alias",
                confidence=1.0,
                fts_terms=fts_terms,
                skip_llm_keywords=True,
                is_pure_subject=True,
            )

    # 2. Скользящие n-граммы (3 -> 2 -> 1) по core_norm с приоритетом более длинной фразы.
    tokens = _TOKEN_RE.findall(core_norm)
    best_entry: AliasEntry | None = None
    best_key: tuple[int, int] = (-1, -1)
    best_n = 0

    for n in (3, 2, 1):
        if len(tokens) < n:
            continue
        for i in range(len(tokens) - n + 1):
            phrase = " ".join(tokens[i : i + n])
            entry = alias_map.get(phrase)
            if entry is None:
                continue
            if n == 1 and phrase in AMBIGUOUS_SHORT_ALIASES:
                all_tokens = _TOKEN_RE.findall(norm)
                if not _has_academic_context(all_tokens, (-1, -1)):
                    continue
            rank_key = (n, int(entry.priority))
            if rank_key > best_key:
                best_key = rank_key
                best_entry = entry
                best_n = n
        if best_entry is not None:
            break

    if best_entry is not None:
        confidence = 0.95 if best_n >= 2 else 0.90
        is_pure = best_entry.alias_norm == core_norm
        fts_terms = _build_fts_terms(norm, best_entry, pure_canonical=is_pure)
        return NormalizedSubjectQuery(
            raw=raw,
            norm=norm,
            matched_alias=best_entry.alias_norm,
            subject_id=best_entry.subject_id,
            canonical_name=best_entry.canonical_name,
            match_kind="token_alias",
            confidence=confidence,
            fts_terms=fts_terms,
            skip_llm_keywords=True,
            is_pure_subject=is_pure,
        )

    fts_terms = _build_fts_terms(norm, None)
    return NormalizedSubjectQuery(
        raw=raw,
        norm=norm,
        matched_alias=None,
        subject_id=None,
        canonical_name=None,
        match_kind="none",
        confidence=0.0,
        fts_terms=fts_terms,
        skip_llm_keywords=False,
        is_pure_subject=False,
    )


__all__ = [
    "AMBIGUOUS_SHORT_ALIASES",
    "AliasEntry",
    "MAI_SLANG_SEED",
    "NormalizedSubjectQuery",
    "SHORT_ACADEMIC_TERMS",
    "normalize_alias_key",
    "normalize_query_tokens",
    "normalize_subject_query",
    "strip_query_framing",
]
