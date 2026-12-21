"""Детерминированное расширение поискового запроса для RAG v2 (W3-02 / B-4.1).

Чистый stdlib-модуль поверх `subject_normalizer`: **0 импортов `torch`, БД, FastAPI**.
Заменяет лишний платный вызов LLM `extract_search_keywords(q)` на основном пути
`/search/ai`: объединяет синонимы предметов (`subject_aliases`), словарь студенческих
сокращений и белый список коротких академических терминов (`бд`, `ос`, `c++`, `лр`, `маи`…).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .subject_normalizer import (
    SHORT_ACADEMIC_TERMS as _BASE_SHORT_ACADEMIC_TERMS,
    AliasEntry,
    NormalizedSubjectQuery,
    normalize_alias_key,
    normalize_subject_query,
)

#: Белый список коротких академических терминов (`len == 2..3` и спецтокены).
SHORT_ACADEMIC_TERMS: frozenset[str] = _BASE_SHORT_ACADEMIC_TERMS | frozenset(
    {"маи", "ркр", ".net"}
)

#: Точные студенческие сокращения и словоформы (без риска ложных префиксов вроде «лабиринт»).
EXACT_STUDENT_ABBREVIATIONS: dict[str, str] = {
    "дз": "домашн",
    "лр": "лабораторн",
    "кр": "контрольн",
    "ркр": "расчетн",
    "ргр": "расчетн",
    "экз": "экзамен",
    "лаб": "лабораторн",
    "лаба": "лабораторн",
    "лабы": "лабораторн",
    "лабе": "лабораторн",
    "лабу": "лабораторн",
    "лабой": "лабораторн",
    "лабам": "лабораторн",
    "лабах": "лабораторн",
    "лабник": "лабораторн",
}

#: Префиксы студенческих сокращений → основа слова для русского FTS.
PREFIX_STUDENT_ABBREVIATIONS: dict[str, str] = {
    "методичк": "методическ",
    "методич": "методическ",
    "лабораторк": "лабораторн",
    "курсач": "курсов",
    "курсовик": "курсов",
    "курсов": "курсов",
    "домашк": "домашн",
    "лекц": "лекци",
    "шпор": "билет",
    "шпаргалк": "билет",
    "экзамен": "экзамен",
    "семинар": "практик",
    "практикум": "практик",
    "типовик": "типов",
    "коллок": "коллоквиум",
    "препод": "преподавател",
}

_QUERY_STOP_WORDS: frozenset[str] = frozenset(
    {
        "что",
        "такое",
        "как",
        "где",
        "когда",
        "почему",
        "зачем",
        "это",
        "в",
        "на",
        "и",
        "с",
        "по",
        "для",
        "из",
        "от",
        "до",
        "не",
        "ни",
        "но",
        "или",
        "а",
        "же",
        "бы",
        "ли",
        "то",
        "так",
        "вы",
        "мы",
        "они",
        "она",
        "оно",
        "найди",
        "покажи",
        "скинь",
        "дай",
        "нужны",
        "нужен",
        "нужно",
        "ищу",
        "помоги",
        "подскажи",
        "расскажи",
        "объясни",
        "про",
        "при",
        "без",
        "под",
        "над",
        "мне",
        "меня",
        "есть",
        "все",
    }
)

_TOKEN_RE = re.compile(r"c\+\+|c#|\.net|[a-zа-я0-9]+", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ExpandedQuery:
    """Результат детерминированного расширения запроса (< 1 мс, 0 LLM-вызовов)."""

    raw: str
    normalized: str
    subject_id: int | None
    canonical_subject: str | None
    fts_terms: tuple[str, ...]
    fts_query: str
    used_synonyms: bool
    is_pure_subject: bool = False

    @property
    def embedding_text(self) -> str:
        """Компактный текст для `USER-bge-m3` с подстановкой канонического предмета."""
        if self.is_pure_subject and self.canonical_subject and self.fts_terms:
            return " ".join(self.fts_terms)
        if self.canonical_subject:
            canon_norm = normalize_alias_key(self.canonical_subject)
            if canon_norm and canon_norm not in self.normalized:
                raw_clean = self.raw.strip()
                if raw_clean:
                    return f"{self.canonical_subject.lower()}: {raw_clean}"
                return self.canonical_subject.lower()
        return self.raw.strip() or self.normalized


def _append_unique(terms: list[str], seen: set[str], value: str) -> None:
    token = value.strip().casefold()
    if not token or token in seen:
        return
    seen.add(token)
    terms.append(token)


def expand_search_query(
    q: str | None,
    alias_map: Mapping[str, AliasEntry] | None = None,
    *,
    pre_resolved: NormalizedSubjectQuery | None = None,
    max_terms: int = 16,
) -> ExpandedQuery:
    """Расширяет запрос синонимами предметов и студенческими сокращениями."""
    raw = str(q or "")
    norm_res = (
        pre_resolved
        if pre_resolved is not None
        else normalize_subject_query(raw, alias_map or {})
    )
    normalized = norm_res.norm or normalize_alias_key(raw)
    if not normalized:
        return ExpandedQuery(
            raw=raw,
            normalized="",
            subject_id=None,
            canonical_subject=None,
            fts_terms=(),
            fts_query="ничего",
            used_synonyms=False,
            is_pure_subject=False,
        )

    terms: list[str] = []
    seen: set[str] = set()
    used_synonyms = False

    canonical_subject = norm_res.canonical_name
    subject_id = norm_res.subject_id

    if canonical_subject:
        canon_norm = normalize_alias_key(canonical_subject)
        if norm_res.match_kind != "none" and canon_norm != normalized:
            used_synonyms = True
        for tok in _TOKEN_RE.findall(canon_norm):
            low = tok.casefold()
            if low in _QUERY_STOP_WORDS:
                continue
            if len(low) >= 3 or low in SHORT_ACADEMIC_TERMS:
                _append_unique(terms, seen, low)

    raw_tokens = [tok.casefold() for tok in _TOKEN_RE.findall(normalized)]
    for tok in raw_tokens:
        if tok in _QUERY_STOP_WORDS:
            continue
        if len(tok) >= 3 or tok in SHORT_ACADEMIC_TERMS:
            _append_unique(terms, seen, tok)

        exact_exp = EXACT_STUDENT_ABBREVIATIONS.get(tok)
        if exact_exp:
            _append_unique(terms, seen, exact_exp)
            used_synonyms = True
            continue

        for prefix, expanded_stem in PREFIX_STUDENT_ABBREVIATIONS.items():
            if tok.startswith(prefix):
                _append_unique(terms, seen, expanded_stem)
                if expanded_stem != tok:
                    used_synonyms = True
                break

    if not terms:
        for tok in raw_tokens:
            if len(tok) >= 2 or tok in SHORT_ACADEMIC_TERMS:
                _append_unique(terms, seen, tok)

    fts_terms = tuple(terms[: max(1, int(max_terms))])
    fts_query = " OR ".join(fts_terms) if fts_terms else "ничего"
    return ExpandedQuery(
        raw=raw,
        normalized=normalized,
        subject_id=subject_id,
        canonical_subject=canonical_subject,
        fts_terms=fts_terms,
        fts_query=fts_query,
        used_synonyms=used_synonyms,
        is_pure_subject=bool(norm_res.is_pure_subject),
    )


__all__ = [
    "EXACT_STUDENT_ABBREVIATIONS",
    "ExpandedQuery",
    "PREFIX_STUDENT_ABBREVIATIONS",
    "QUERY_STOP_WORDS",
    "SHORT_ACADEMIC_TERMS",
    "expand_search_query",
]

QUERY_STOP_WORDS: frozenset[str] = _QUERY_STOP_WORDS
