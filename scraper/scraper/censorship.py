"""Тонкая обёртка над единым stdlib-модулем `mai_common.censorship` (W1-01a)."""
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

from mai_common.censorship import (  # noqa: E402, F401
    ACTION_ALLOW,
    ACTION_MASK,
    ACTION_PENDING,
    ACTION_REJECT,
    CensorshipResult,
    HARD_CATEGORY,
    MASK_TOKEN,
    Match,
    PENDING_MESSAGE,
    PROFANITY_CATEGORY,
    REJECT_MESSAGE,
    SAFE_LINK_DOMAINS,
    SAFE_MAI_SUBDOMAINS,
    SPAM_LINKS_CATEGORY,
    censor_mask,
    check_parts,
    check_text,
    classify_links,
    combine_results,
    detect_jailbreak,
    hard_block_subcategory,
    is_safe_link_host,
    normalize_cyrillic,
    normalize_latin,
    normalize_ru,
)

__all__ = [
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
    "SAFE_LINK_DOMAINS",
    "SAFE_MAI_SUBDOMAINS",
    "SPAM_LINKS_CATEGORY",
    "censor_mask",
    "check_parts",
    "check_text",
    "classify_links",
    "combine_results",
    "detect_jailbreak",
    "hard_block_subcategory",
    "is_safe_link_host",
    "normalize_cyrillic",
    "normalize_latin",
    "normalize_ru",
]
