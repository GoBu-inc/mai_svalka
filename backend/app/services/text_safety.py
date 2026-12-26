"""Санитайз и валидация NUL-байтов и непарных UTF-16 суррогатов на входе API.

PostgreSQL/asyncpg не принимает `\\x00` и суррогаты `0xD800..0xDFFF` в text-параметрах
(`DataError: неверная последовательность байт для кодировки "UTF8"`).
`NulSafeModel` отклоняет такие строки на уровне Pydantic (HTTP 422), а единый
`escape_like` экранирует `%`, `_`, `\\` перед SQL `LIKE`/`ILIKE`.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, model_validator

NUL = "\x00"
MAX_MODEL_DEPTH = 16


def has_surrogates(value: str) -> bool:
    """Содержит ли строка одиночные UTF-16 суррогаты (`0xD800..0xDFFF`)."""
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def has_unsafe_chars(value: Any) -> bool:
    """Проверяет строку на наличие `\\x00` или непарных суррогатов."""
    if not isinstance(value, str):
        return False
    for ch in value:
        code = ord(ch)
        if code == 0 or 0xD800 <= code <= 0xDFFF:
            return True
    return False


def reject_unsafe_text(value: str | None, field_name: str = "input") -> str | None:
    """Возвращает строку или поднимает `ValueError` при NUL/суррогатах."""
    if value is None:
        return None
    if has_unsafe_chars(value):
        raise ValueError(f"Недопустимые символы в поле {field_name}")
    return value


def _validate_safe_tree(value: Any, *, depth: int = 0) -> None:
    if depth > MAX_MODEL_DEPTH:
        raise ValueError("Превышена допустимая глубина вложенности")
    if isinstance(value, str):
        if has_unsafe_chars(value):
            raise ValueError("Недопустимые символы (NUL или суррогаты) в строке")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and has_unsafe_chars(k):
                raise ValueError("Недопустимые символы в ключе объекта")
            _validate_safe_tree(v, depth=depth + 1)
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            _validate_safe_tree(item, depth=depth + 1)


class NulSafeModel(BaseModel):
    """Базовая Pydantic-модель: отклоняет NUL-байты и UTF-16 суррогаты (`422`)."""

    @model_validator(mode="before")
    @classmethod
    def _reject_nul_and_surrogates(cls, data: Any) -> Any:
        _validate_safe_tree(data, depth=0)
        return data


def strip_nul(value: Any) -> str:
    """Строка без NUL-символов и суррогатов (`None` → пустая строка)."""
    text = str(value or "").replace(NUL, "")
    if has_surrogates(text):
        text = "".join(ch for ch in text if not (0xD800 <= ord(ch) <= 0xDFFF))
    return text


def escape_like(value: str | None) -> str:
    """Единое экранирование `\\`, `%` и `_` для `LIKE ... ESCAPE '\\'`."""
    text = str(value or "")
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def sanitize_query_string(raw: bytes) -> bytes:
    """Query string без `%00`/сырых NUL-байтов."""
    if not raw or (b"%00" not in raw and b"\x00" not in raw):
        return raw
    return raw.replace(b"%00", b"").replace(b"\x00", b"")


def sanitize_body(content_type: str, raw: bytes) -> bytes:
    """JSON (`\\u0000`) и urlencoded (`%00`) тела без NUL; multipart — как есть."""
    ctype = (content_type or "").lower()
    if not raw:
        return raw
    if "application/json" in ctype:
        return raw.replace(b"\\u0000", b"")
    if "application/x-www-form-urlencoded" in ctype:
        return raw.replace(b"%00", b"").replace(b"\x00", b"")
    return raw


__all__ = [
    "MAX_MODEL_DEPTH",
    "NUL",
    "NulSafeModel",
    "escape_like",
    "has_surrogates",
    "has_unsafe_chars",
    "reject_unsafe_text",
    "sanitize_body",
    "sanitize_query_string",
    "strip_nul",
]
