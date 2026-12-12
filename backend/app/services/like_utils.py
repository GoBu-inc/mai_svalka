"""Экранирование спецсимволов `LIKE`/`ILIKE` (аудит 12.12.2026, P2-5).

Проблема: `GET /materials?q=%` подставлял `%` прямо в шаблон, поэтому запрос
превращался в `ILIKE '%%%'` и возвращал **всю** базу. То же с `_` (один любой
символ) и `\\` (escape-символ Postgres по умолчанию).

Правило проекта: любой пользовательский текст, попадающий в `ilike()`/`like()`,
сначала проходит через `escape_like()`, а в самом вызове указывается
`escape=LIKE_ESCAPE`.
"""
from __future__ import annotations

#: Символ экранирования Postgres для `LIKE ... ESCAPE '\'`.
LIKE_ESCAPE = "\\"


def escape_like(value: str | None) -> str:
    """Экранирует `\\`, `%` и `_`, чтобы они воспринимались буквально."""
    text = str(value or "")
    # Порядок важен: сначала сам escape-символ, иначе получим двойное экранирование.
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains_pattern(value: str | None) -> str:
    """`%значение%` с экранированными спецсимволами (поиск «содержит»)."""
    return f"%{escape_like(value)}%"


def starts_with_pattern(value: str | None) -> str:
    """`значение%` с экранированными спецсимволами (поиск «начинается с»)."""
    return f"{escape_like(value)}%"


__all__ = [
    "LIKE_ESCAPE",
    "contains_pattern",
    "escape_like",
    "starts_with_pattern",
]
