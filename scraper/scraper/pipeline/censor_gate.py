"""Лёгкий общий шлюз цензуры и извлечения превью текста для конвейеров скрапера.

Использует только стандартную библиотеку, `scraper.censorship` и
`scraper.privacy` (`pdf_text` через `pypdf`, `docx_text` через `zipfile`).
Никаких ML-библиотек и `fitz`/`pymupdf` (проверяется `test_no_ml_imports.py`).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, BinaryIO

from .. import censorship, privacy

PREVIEW_MAX_CHARS = 50_000
MAX_TEXT_READ_BYTES = 256 * 1024
MAX_BINARY_PREVIEW_BYTES = 50 * 1024 * 1024

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".tex",
        ".ipynb",
        ".py",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".js",
        ".ts",
        ".html",
        ".htm",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".rst",
    }
)


def _read_stream_bytes(stream: BinaryIO, max_bytes: int) -> bytes:
    """Читает не более `max_bytes` байт из файлового объекта с восстановлением позиции."""
    pos: int | None = None
    try:
        pos = stream.tell()
    except Exception:  # noqa: BLE001 — непозиционируемый поток
        pos = None
    try:
        stream.seek(0)
        return stream.read(max_bytes)
    except Exception:  # noqa: BLE001 — ошибка чтения не должна ломать обход
        return b""
    finally:
        if pos is not None:
            try:
                stream.seek(pos)
            except Exception:  # noqa: BLE001
                pass


def _read_path_bytes(path: Path, max_bytes: int, *, exact_limit: bool = False) -> bytes:
    """Читает до `max_bytes` байт с диска (для бинарников при превышении возвращает b'')."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return b""
    if exact_limit and size > max_bytes:
        return b""
    try:
        with open(path, "rb") as handle:
            return handle.read(max_bytes)
    except OSError:
        return b""


def extract_text_preview(
    source: bytes | bytearray | Path | str | BinaryIO,
    *,
    filename: str = "",
    mime: str = "",
    max_chars: int = PREVIEW_MAX_CHARS,
) -> str:
    """Безопасно извлекает текстовое превью до `max_chars` символов.

    Поддерживаются `.pdf` (`privacy.pdf_text`), `.docx` (`privacy.docx_text`)
    и текстовые форматы (`TEXT_EXTENSIONS` / `text/*`). Прочие бинарники и
    повреждённые файлы возвращают пустую строку без исключений.
    """
    if max_chars <= 0:
        return ""
    name = str(filename or "")
    if not name and isinstance(source, (Path, str)):
        name = str(source)
    ext = Path(name).suffix.lower() if name else ""
    mime_low = str(mime or "").split(";", 1)[0].strip().lower()

    is_text = ext in TEXT_EXTENSIONS or mime_low.startswith("text/")
    is_pdf = ext == ".pdf" or mime_low == "application/pdf"
    is_docx = (
        ext == ".docx"
        or mime_low
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    if not (is_text or is_pdf or is_docx):
        return ""

    if is_text:
        limit = min(MAX_TEXT_READ_BYTES, max(4096, max_chars * 4))
        if isinstance(source, (bytes, bytearray)):
            raw = bytes(source[:limit])
        elif isinstance(source, (Path, str)):
            raw = _read_path_bytes(Path(source), limit, exact_limit=False)
        else:
            raw = _read_stream_bytes(source, limit)
        if not raw:
            return ""
        return raw.decode("utf-8", errors="ignore")[:max_chars]

    if isinstance(source, (bytes, bytearray)):
        if len(source) > MAX_BINARY_PREVIEW_BYTES:
            return ""
        raw = bytes(source)
    elif isinstance(source, (Path, str)):
        raw = _read_path_bytes(Path(source), MAX_BINARY_PREVIEW_BYTES, exact_limit=True)
    else:
        raw = _read_stream_bytes(source, MAX_BINARY_PREVIEW_BYTES + 1)
        if len(raw) > MAX_BINARY_PREVIEW_BYTES:
            return ""
    if not raw:
        return ""

    try:
        if is_pdf:
            return (privacy.pdf_text(raw) or "")[:max_chars]
        if is_docx:
            return (privacy.docx_text(raw) or "")[:max_chars]
    except Exception:  # noqa: BLE001 — битый PDF/DOCX не должен ронять сбор
        return ""
    return ""


def verdict_detail(verdict: censorship.CensorshipResult) -> tuple[str, str]:
    """Возвращает `(категория, фрагмент)` по вердикту цензуры."""
    category = censorship.hard_block_subcategory(verdict)
    fragment = verdict.matches[0].fragment if verdict.matches else ""
    return category, fragment


def is_hard_or_profanity(verdict: censorship.CensorshipResult) -> bool:
    """Жёсткий блок или нецензурная лексика независимо от `mask_profanity`."""
    return (
        verdict.action == censorship.ACTION_REJECT
        or verdict.hard_blocked
        or censorship.PROFANITY_CATEGORY in verdict.categories
    )


def has_spam_links(verdict: censorship.CensorshipResult) -> bool:
    """Есть ли подозрительные ссылки (включая режим `mask_profanity=True`)."""
    return (
        verdict.action == censorship.ACTION_PENDING
        or censorship.SPAM_LINKS_CATEGORY in verdict.categories
    )


def is_takedown_result(result: dict[str, Any] | None) -> bool:
    """`ingest_file` вернул постоянную блокировку `takedown_hashes` (HTTP 451)."""
    return bool(isinstance(result, dict) and result.get("takedown_blocked"))


def is_permanent_skip_result(result: dict[str, Any] | None) -> bool:
    """Постоянный пропуск ingest (цензура 422 или takedown 451): без ретраев."""
    return bool(
        isinstance(result, dict)
        and (
            result.get("censored")
            or result.get("takedown_blocked")
            or result.get("permanent_skip")
        )
    )


def is_censored_result(result: dict[str, Any] | None) -> bool:
    """`ingest_file` вернул штатный постоянный отсев (цензура 422 или takedown 451), а не сетевой сбой."""
    return is_permanent_skip_result(result)


__all__ = [
    "MAX_BINARY_PREVIEW_BYTES",
    "MAX_TEXT_READ_BYTES",
    "PREVIEW_MAX_CHARS",
    "TEXT_EXTENSIONS",
    "extract_text_preview",
    "has_spam_links",
    "is_censored_result",
    "is_hard_or_profanity",
    "is_permanent_skip_result",
    "is_takedown_result",
    "verdict_detail",
]
