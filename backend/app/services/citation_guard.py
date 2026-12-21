"""Валидация inline-цитат `[N]` в ответах RAG v2 (W3-02 / B-4.5).

Чистый stdlib-модуль: не трогает `[***]`, `[скрыто]`, markdown-ссылки
`[текст](url)` и математические скобки с нечисловым содержимым (`[a, b]`).
Удаляет выдуманные или выходящие за границы `[1..max_source_index]` номера,
аккуратно подчищая двойные пробелы и пустые скобки.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_PAGE_SPEC = r"(?:стр\.?|с\.|pp?\.|page)\s*\d+(?:\s*[-–—]\s*\d+)?"
_SINGLE_CITE_PART = rf"\d+(?:\s*,\s*{_PAGE_SPEC})?"
_SINGLE_CITE_ITEM_RE = re.compile(rf"(\d+)(\s*,\s*{_PAGE_SPEC})?", re.IGNORECASE)
_CITATION_GROUP_RE = re.compile(
    rf"(?<!\\)\[\s*({_SINGLE_CITE_PART}(?:\s*[,;]\s*{_SINGLE_CITE_PART})*)\s*\](?!\s*\()",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class CitationValidationResult:
    """Результат проверки и чистки inline-цитат в ответе модели."""

    cleaned_answer: str
    valid_indices: tuple[int, ...]
    invalid_indices: tuple[int, ...]


def validate_citations(answer: str, max_source_index: int) -> CitationValidationResult:
    """Оставляет только цитаты в диапазоне `1..max_source_index`, остальные вырезает."""
    text = str(answer or "")
    if not text:
        return CitationValidationResult(
            cleaned_answer=text,
            valid_indices=(),
            invalid_indices=(),
        )

    limit = max(0, int(max_source_index))
    valid_list: list[int] = []
    invalid_list: list[int] = []

    def _replace_group(match: re.Match[str]) -> str:
        inner = match.group(1)
        kept: list[str] = []
        for item in _SINGLE_CITE_ITEM_RE.finditer(inner):
            num_str = item.group(1)
            page_part = item.group(2) or ""
            idx = int(num_str)
            if 1 <= idx <= limit:
                valid_list.append(idx)
                clean_page = re.sub(r"\s*,\s*", ", ", page_part).strip() if page_part else ""
                if clean_page and not clean_page.startswith(","):
                    clean_page = ", " + clean_page
                kept.append(f"{idx}{clean_page}")
            else:
                invalid_list.append(idx)
        if not kept:
            return ""
        return "[" + ", ".join(kept) + "]"

    cleaned = _CITATION_GROUP_RE.sub(_replace_group, text)

    if invalid_list:
        fixed_lines: list[str] = []
        for line in cleaned.split("\n"):
            line = re.sub(r"[ \t]+\(\s*\)", "", line)
            line = re.sub(r"\(\s*\)", "", line)
            line = re.sub(r"[ \t]+([.,;:!?])", r"\1", line)
            line = re.sub(r"[ \t]{2,}", " ", line)
            fixed_lines.append(line.rstrip(" \t"))
        cleaned = "\n".join(fixed_lines).strip()

    return CitationValidationResult(
        cleaned_answer=cleaned,
        valid_indices=tuple(dict.fromkeys(valid_list)),
        invalid_indices=tuple(dict.fromkeys(invalid_list)),
    )


__all__ = [
    "CitationValidationResult",
    "validate_citations",
]
