"""Безопасная обрезка текста для `to_tsvector` (лимит PostgreSQL ~1 МБ).

`tsvector` в PostgreSQL не может быть длиннее 1 048 575 байт (ProgramLimitExceeded):
крупные книги (> 1.5 МБ текста) валили индексацию материала в `status='failed'`.
Здесь текст обрезается до ~500 КБ UTF-8 (с запасом к лимиту) по границе символа;
полная разбивка на `document_chunks` при этом сохраняется целиком.
"""
from __future__ import annotations

#: Лимит текста для `to_tsvector`: 500 КБ UTF-8 (из 1 048 575 байт лимита PG).
TSVECTOR_MAX_BYTES = 500 * 1024


def trim_for_tsvector(value: object, limit_bytes: int = TSVECTOR_MAX_BYTES) -> str:
    """Обрезает текст до `limit_bytes` UTF-8 без разрыва символа и без NUL-байт."""
    if value is None:
        return ""
    text_value = str(value).replace("\x00", "")
    if not text_value:
        return ""
    raw = text_value.encode("utf-8", "ignore")
    limit = max(1024, int(limit_bytes))
    if len(raw) <= limit:
        return text_value
    # `ignore` отбросит недописанный многобайтовый символ на границе среза.
    return raw[:limit].decode("utf-8", "ignore")


def search_tsv_source(*parts: object, limit_bytes: int = TSVECTOR_MAX_BYTES) -> str:
    """Склеивает поля материала и обрезает результат для `to_tsvector`."""
    joined = " ".join(str(part or "") for part in parts)
    return trim_for_tsvector(joined, limit_bytes=limit_bytes)


__all__ = ["TSVECTOR_MAX_BYTES", "search_tsv_source", "trim_for_tsvector"]
