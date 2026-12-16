"""Санитайз NUL-байтов на входе API (Пакет E).

PostgreSQL/asyncpg не принимает `\\x00` в text-параметрах
(`DataError: неверная последовательность байт для кодировки "UTF8": 0x00`),
из-за чего `GET /autocomplete?q=<b>&\\x00` отвечал 500. Модуль даёт точечный
`strip_nul` для сервисов и функции для HTTP-middleware (query/JSON/form).
Бинарные multipart-файлы не трогаются: их содержимое может легально содержать 0x00.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, model_validator

NUL = "\x00"


class NulSafeModel(BaseModel):
    """Базовая Pydantic-модель: вырезает NUL-байты из строковых полей входа."""

    @model_validator(mode="before")
    @classmethod
    def _strip_nul_strings(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {
                key: (value.replace(NUL, "") if isinstance(value, str) else value)
                for key, value in data.items()
            }
        return data


def strip_nul(value: Any) -> str:
    """Строка без NUL-символов (`None` → пустая строка)."""
    return str(value or "").replace(NUL, "")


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


__all__ = ["NUL", "NulSafeModel", "sanitize_body", "sanitize_query_string", "strip_nul"]
