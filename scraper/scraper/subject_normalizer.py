"""Тонкая обёртка над единым stdlib-модулем `mai_common.subject_normalizer` (W2-04)."""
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

from mai_common.subject_normalizer import (  # noqa: E402, F401
    AMBIGUOUS_SHORT_ALIASES,
    AliasEntry,
    MAI_SLANG_SEED,
    NormalizedSubjectQuery,
    SHORT_ACADEMIC_TERMS,
    normalize_alias_key,
    normalize_query_tokens,
    normalize_subject_query,
    strip_query_framing,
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
