"""Базовые модели, константы лимитов и ленивые импорты `BinarySanitizer` (Фаза F.2)."""
from __future__ import annotations

import importlib.util
import re
import sys
import zipfile
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

TEMPFILE_THRESHOLD_BYTES = 10 * 1024 * 1024
HARD_SAFETY_PDF_PAGES = 1500
BOOK_EDGE_THRESHOLD_PAGES = 12
BOOK_HEAD_PAGES = 5
BOOK_TAIL_PAGES = 3
MAX_REDACT_PDF_PAGES = 200
MAX_OCR_REDACT_PAGES = 25
OCR_DPI = 200
OCR_MAX_SIDE = 2200
OCR_REDACT_PADDING_PX = 6
SUBPROCESS_TIMEOUT = 60

ZIP_MAX_ENTRIES = 5000
ZIP_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
ZIP_MAX_RATIO = 100

PREVIEW_MAX_PAGES = 3
PREVIEW_DPI = 120
PREVIEW_MAX_WIDTH = 1200
PREVIEW_WEBP_QUALITY = 78

Image.MAX_IMAGE_PIXELS = 50_000_000

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF"

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"})
_CODE_EXTS = frozenset(
    {
        ".py", ".c", ".cpp", ".cc", ".h", ".hpp", ".hh",
        ".java", ".js", ".jsx", ".ts", ".tsx", ".kt", ".cs", ".sh",
        ".go", ".rs", ".sql", ".m",
    }
)
_LEGACY_OLE_EXTS = frozenset({".doc", ".ppt", ".xls"})
_MACRO_EXTS = frozenset({".docm", ".xlsm", ".pptm"})
_UNSUPPORTED_BINARY_EXTS = frozenset({".rar", ".7z", ".djvu", ".tar", ".gz", ".tgz", ".bz2", ".xz"})
_TEXT_EXTS = frozenset({".md", ".markdown", ".txt", ".rst"})

_EXT_TO_MIME: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ipynb": "application/x-ipynb+json",
    "tex": "application/x-tex",
    "md": "text/markdown",
    "txt": "text/plain",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "py": "text/x-python",
    "c": "text/x-c",
    "cpp": "text/x-c++",
    "cc": "text/x-c++",
    "h": "text/x-c",
    "hpp": "text/x-c++",
    "hh": "text/x-c++",
    "java": "text/x-java-source",
    "js": "text/javascript",
    "jsx": "text/javascript",
    "ts": "text/typescript",
    "tsx": "text/typescript",
    "kt": "text/x-kotlin",
    "cs": "text/x-csharp",
    "sh": "application/x-sh",
    "go": "text/x-go",
    "rs": "text/x-rust",
    "sql": "text/x-sql",
    "m": "text/plain",
}


@dataclass(slots=True)
class SanitizeResult:
    """Единый контракт результата `BinarySanitizer`."""

    ok: bool
    status: str  # clean | failed | manual_review | skipped_official
    clean_bytes: bytes | None
    ext: str
    mime_type: str
    note: str = ""
    residual_pii: list[str] = field(default_factory=list)
    redactions_count: int = 0
    pages_count: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def build_sanitize_meta(
    *,
    mode: str,
    redactions_count: int = 0,
    categories: list[str] | tuple[str, ...] = (),
    residual_pii: list[str] | tuple[str, ...] = (),
    drawing_rotation: int | None = None,
    converted_from_doc: bool = False,
) -> dict[str, Any]:
    """Формирует структурированный словарь телеметрии `SanitizeResult.meta`."""
    return {
        "mode": str(mode or "unknown"),
        "redactions_count": max(0, int(redactions_count or 0)),
        "categories": list(dict.fromkeys(str(c) for c in categories if c)),
        "residual_pii": list(dict.fromkeys(str(r) for r in residual_pii if r)),
        "drawing_rotation": (int(drawing_rotation) if drawing_rotation is not None else None),
        "converted_from_doc": bool(converted_from_doc),
    }


def pkg_attr(name: str, default: Any) -> Any:
    """Возвращает атрибут фасада `binary_sanitizer` для поддержки monkeypatch в тестах."""
    pkg = sys.modules.get(__package__ or "")
    if pkg is not None and hasattr(pkg, name):
        return getattr(pkg, name)
    return default


def _import_pymupdf():
    """Ленивый импорт PyMuPDF (`pymupdf` → fallback `fitz`)."""
    try:
        import pymupdf  # noqa: PLC0415

        return pymupdf
    except ImportError:
        import fitz  # noqa: PLC0415

        return fitz


def _import_pytesseract():
    """Ленивый импорт `pytesseract`."""
    import pytesseract  # noqa: PLC0415

    return pytesseract


def _ext_of(filename: str | None, original_ext: str | None = None) -> str:
    raw = str(original_ext or "").strip().lower()
    if raw:
        return raw if raw.startswith(".") else f".{raw}"
    name = str(filename or "").strip().lower()
    dot = name.rfind(".")
    return name[dot:] if dot != -1 else ""


def _clean_ext(ext: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "", str(ext or "").lower())
    return cleaned[:16] or "bin"


def select_pages_to_check(total_pages: int) -> set[int]:
    """Индексы страниц PDF (0-based): все при <= 12 стр., иначе первые 5 и последние 3."""
    n = max(0, int(total_pages))
    if n <= BOOK_EDGE_THRESHOLD_PAGES:
        return set(range(n))
    head = set(range(BOOK_HEAD_PAGES))
    tail = set(range(max(0, n - BOOK_TAIL_PAGES), n))
    return head | tail


def _mime_for(ext: str, fallback: str = "application/octet-stream") -> str:
    return _EXT_TO_MIME.get(_clean_ext(ext), fallback or "application/octet-stream")


def _sniff_format(data: bytes, ext: str) -> str:
    if data.startswith(_PDF_MAGIC):
        return ".pdf"
    if data.startswith(_OLE_MAGIC):
        return ext if ext in _LEGACY_OLE_EXTS else ".doc"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:2] == b"BM":
        return ".bmp"
    if data.startswith(b"II*\x00") or data.startswith(b"MM\x00*"):
        return ".tiff"
    if data.startswith(b"Rar!"):
        return ".rar"
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if data.startswith(b"AT&TFORM"):
        return ".djvu"
    if data.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, OSError):
            return ext or ".zip"
        if "word/document.xml" in names:
            return ext if ext in (".docx", ".docm") else ".docx"
        if "xl/workbook.xml" in names:
            return ext if ext in (".xlsx", ".xlsm") else ".xlsx"
        if "ppt/presentation.xml" in names:
            return ext if ext in (".pptx", ".pptm") else ".pptx"
        return ".zip"
    return ext
