"""Тонкая обёртка над единым stdlib-модулем `mai_common.title_quality` (W1-01a)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.title_quality import (  # noqa: E402, F401
    clean_broken_title,
    clean_glyph_artifacts,
    garbage_score,
    has_broken_punctuation,
    is_broken_title,
    is_cover_page_only,
    is_garbage_or_broken_title,
    is_garbage_title,
    is_junk_text_content,
    normalize_homoglyphs_and_nfkc,
)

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
