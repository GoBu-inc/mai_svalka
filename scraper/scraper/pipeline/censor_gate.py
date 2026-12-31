"""Лёгкий общий шлюз цензуры и извлечения превью текста для конвейеров скрапера.

Использует только стандартную библиотеку, `scraper.censorship` и
`scraper.privacy` (`pdf_text` через `pypdf`, `docx_text` через `zipfile`).
Никаких ML-библиотек и `fitz`/`pymupdf` (проверяется `test_no_ml_imports.py`).
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, BinaryIO

from .. import censorship, privacy

logging.getLogger("pypdf._cmap").setLevel(logging.ERROR)

try:
    from mai_common import title_quality as _core_title_quality
except ImportError:  # pragma: no cover
    _core_title_quality = None  # type: ignore[assignment]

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


_CHINESE_COURSE_RE = re.compile(r"(?:китайск|chinese|\bhsk\b)", re.IGNORECASE)
_JUNK_GITLAB_RE = re.compile(
    r"add\s+your\s+files[\s\S]{0,400}get\s+started\s+with\s+gitlab",
    re.IGNORECASE,
)
_OSS_LICENSE_RE = re.compile(
    r"(?:permission\s+is\s+hereby\s+granted,\s*free\s+of\s+charge"
    r"|apache\s+license,\s*version\s+2\.0|bsd\s+3-clause"
    r"|end\s+user\s+license\s+agreement|\bmit\s+license\b)",
    re.IGNORECASE,
)
_EDU_MARKER_RE = re.compile(r"(?:лабораторн|лекци|конспект|теорем|задач|уравнен)", re.IGNORECASE)
_UNBROKEN_RE = re.compile(r"\S{10001,}")


def _decode_text_preview(raw: bytes) -> str:
    """Декодирует превью `utf-8-sig` (с обрезкой неполного хвоста) → `cp1251` → `utf-8(ignore)`."""
    for trim in range(4):
        candidate = raw[:-trim] if trim and len(raw) > trim else raw
        if not candidate:
            break
        try:
            return candidate.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            if exc.start < len(candidate) - 3:
                break
    try:
        return raw.decode("cp1251")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="ignore")


def _fallback_is_junk_text_content(
    text: str | None,
    *,
    discipline: str = "",
    title: str = "",
    filename: str = "",
) -> tuple[bool, str]:
    raw = str(text or "")
    if not raw:
        return False, ""
    sample = raw[:65_536]
    if len(sample) >= 500 and not _CHINESE_COURSE_RE.search(f"{discipline} {title} {filename}"):
        bad = sum(
            1
            for ch in sample
            if (
                0x4E00 <= ord(ch) <= 0x9FFF
                or 0xAC00 <= ord(ch) <= 0xD7AF
                or 0xE000 <= ord(ch) <= 0xF8FF
                or 0xD800 <= ord(ch) <= 0xDFFF
                or ord(ch) == 0xFFFD
            )
        )
        if bad / len(sample) > 0.15:
            return True, "cjk_corrupt_binary"
    if not filename.lower().endswith(".ipynb"):
        for match in _UNBROKEN_RE.finditer(sample):
            frag = match.group(0)
            if "data:image/" not in frag and ";base64," not in frag:
                return True, "giant_unbroken_line"
    if _JUNK_GITLAB_RE.search(sample):
        return True, "junk_boilerplate"
    if _OSS_LICENSE_RE.search(sample) and not _EDU_MARKER_RE.search(sample):
        return True, "junk_boilerplate"
    return False, ""


def is_junk_text_content(
    text: str | None,
    *,
    discipline: str = "",
    title: str = "",
    filename: str = "",
) -> tuple[bool, str]:
    """Отсевает битую CJK/PUA-кодировку, гигантские строки и шаблоны/лицензии."""
    checker = (
        getattr(_core_title_quality, "is_junk_text_content", None)
        if _core_title_quality is not None
        else None
    )
    fn = checker or _fallback_is_junk_text_content
    return fn(text, discipline=discipline, title=title, filename=filename)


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
        return _decode_text_preview(raw)[:max_chars]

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
    "is_junk_text_content",
    "is_permanent_skip_result",
    "is_takedown_result",
    "verdict_detail",
]
