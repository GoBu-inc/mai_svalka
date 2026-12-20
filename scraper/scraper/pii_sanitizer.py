"""Точечный санитайзер контактов `scraper` (обёртка над `mai_common.privacy_core`, W1-01a).

Сохраняет официальные `@mai.ru`/`mai904.ru`/`strela.mai.ru` и служебные
`@plt`/`@GLIBC_2`/`@param` при `strict=False`. При `strict=True` (или для
`anonymous-source`) маскируются все email и ссылки.
"""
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
    CODE_AT_TOKENS,
    CONTACT_PLACEHOLDER,
    OFFICIAL_DOMAINS,
    PHONE_PLACEHOLDER,
    SQL_CONTACT_PATTERN,
    has_public_contacts,
    is_official_domain,
    mask_public_contacts,
    sanitize_public_fields as _sanitize_public_fields,
)


def mask_contacts(text: str | None, *, strict: bool = False) -> str:
    """Заменяет контакты плейсхолдерами, сохраняя ФИО, маркеры и ресурсы МАИ (`strict=False`)."""
    return mask_public_contacts(text, strict=strict)


def has_contacts(text: str | None, *, strict: bool = False) -> bool:
    """Есть ли в тексте телефон/почта/личная ссылка/ник/студбилет."""
    return has_public_contacts(text, strict=strict)


def sanitize_public_fields(
    *, title: str | None, description: str | None, strict: bool = False
) -> tuple[str, str]:
    """Санитайзер для входа в пайплайн (`pipeline.materials.ingest_file`)."""
    return _sanitize_public_fields(title=title, description=description, strict=strict)


__all__ = [
    "CODE_AT_TOKENS",
    "CONTACT_PLACEHOLDER",
    "OFFICIAL_DOMAINS",
    "PHONE_PLACEHOLDER",
    "SQL_CONTACT_PATTERN",
    "has_contacts",
    "is_official_domain",
    "mask_contacts",
    "sanitize_public_fields",
]
