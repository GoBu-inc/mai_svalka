"""Тонкий CLI-фасад ремонта заголовков (W1-01b / P1-24, Трек C)."""
from __future__ import annotations

from .w1_01b import (
    TitleRepairer,
    _ALL_SCIENTIST_FORMS,
    _extract_bfu_topic,
    _extract_vision_title,
    _fill_empty_quotes,
    _fill_science_slots,
    _finalize,
    _is_benign_truncated_end,
    _is_whitelisted_name,
    _norm,
    _run_repair,
    _run_rollback,
    _sync_db_url,
    _trim_eponym_phrase,
    clean_broken_title,
    is_damaged_title,
    main,
    repair_title,
)

__all__ = [
    "TitleRepairer",
    "_ALL_SCIENTIST_FORMS",
    "_extract_bfu_topic",
    "_extract_vision_title",
    "_fill_empty_quotes",
    "_fill_science_slots",
    "_finalize",
    "_is_benign_truncated_end",
    "_is_whitelisted_name",
    "_norm",
    "_run_repair",
    "_run_rollback",
    "_sync_db_url",
    "_trim_eponym_phrase",
    "clean_broken_title",
    "is_damaged_title",
    "main",
    "repair_title",
]

if __name__ == "__main__":
    raise SystemExit(main())
