"""Тонкая обёртка над единым stdlib-ядром `mai_common.privacy_core` (backend, W1-01a)."""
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

from mai_common.privacy_core import (  # noqa: E402, F401
    ANONYMOUS_TAG,
    INTERNAL_TAGS,
    OFFICIAL_DOMAINS,
    PERSONAL_JOURNAL_RE,
    PLACEHOLDER_VALUES,
    REDACTED,
    SanitizeContext,
    TextSanitizer,
    TitleSanitizer,
    clean_placeholder,
    contains_pii,
    is_anonymous_material,
    is_personal_journal,
    looks_like_person,
    mask_contacts,
    mask_local_paths,
    mask_public_contacts,
    mask_secrets,
    neutral_anonymous_filename,
    public_tags,
    residual_code_pii,
    residual_pii,
    sanitize_code_text,
    sanitize_filename,
    sanitize_student_pii,
    sanitize_text,
    sanitize_title,
)

__all__ = [
    "ANONYMOUS_TAG",
    "INTERNAL_TAGS",
    "OFFICIAL_DOMAINS",
    "PERSONAL_JOURNAL_RE",
    "PLACEHOLDER_VALUES",
    "REDACTED",
    "SanitizeContext",
    "TextSanitizer",
    "TitleSanitizer",
    "clean_placeholder",
    "contains_pii",
    "is_anonymous_material",
    "is_personal_journal",
    "looks_like_person",
    "mask_contacts",
    "mask_local_paths",
    "mask_public_contacts",
    "mask_secrets",
    "neutral_anonymous_filename",
    "public_tags",
    "residual_code_pii",
    "residual_pii",
    "sanitize_code_text",
    "sanitize_filename",
    "sanitize_student_pii",
    "sanitize_text",
    "sanitize_title",
]
