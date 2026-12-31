"""Типы, константы форматов, структура ChunkPiece и определение типа файла."""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass

KIND_PDF = "pdf"
KIND_DOCX = "docx"
KIND_PPTX = "pptx"
KIND_XLSX = "xlsx"
KIND_IPYNB = "ipynb"
KIND_TEX = "tex"
KIND_CODE = "code"
KIND_TXT = "txt"
KIND_DOC = "doc"
KIND_IMAGE = "image"
KIND_OTHER = "other"

#: Форматы, которые воркер ставит в очередь индексации.
INDEXABLE_KINDS = frozenset(
    {
        KIND_PDF,
        KIND_DOCX,
        KIND_PPTX,
        KIND_XLSX,
        KIND_IPYNB,
        KIND_TEX,
        KIND_CODE,
        KIND_TXT,
        KIND_DOC,
        KIND_IMAGE,
    }
)

#: Лёгкие форматы скрапера (без PyMuPDF-OCR и LibreOffice), идущие в `bulk-fast`.
LIGHT_FAST_KINDS = frozenset(
    {
        KIND_CODE,
        KIND_TXT,
        KIND_DOCX,
        KIND_XLSX,
        KIND_PPTX,
        KIND_IPYNB,
        KIND_TEX,
    }
)

_OLE_NON_DOC_EXTS = frozenset({".xls", ".ppt"})
_OLE_WORD_MARKERS = (b"W\x00o\x00r\x00d\x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t", b"WordDocument")
_OLE_NON_WORD_MARKERS = (
    b"W\x00o\x00r\x00k\x00b\x00o\x00o\x00k",
    b"P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t\x00 \x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t",
)


def is_ole_word_doc(data: bytes | None, filename: str | None = None) -> bool:
    """Проверяет, что OLE2-файл является .doc (отсекая .xls и .ppt)."""
    name = str(filename or "").strip().lower()
    dot = name.rfind(".")
    ext = name[dot:] if dot != -1 else ""
    if ext in _OLE_NON_DOC_EXTS:
        return False
    if not data or not data.startswith(_OLE_MAGIC):
        return False
    has_word = any(m in data for m in _OLE_WORD_MARKERS)
    has_other = any(m in data for m in _OLE_NON_WORD_MARKERS)
    if has_other and not has_word:
        return False
    return True


def resolve_bulk_queue(kind: str | None) -> str:
    """Возвращает `bulk` для .doc и тяжёлых форматов, `bulk-fast` для лёгких."""
    k = str(kind or "").strip().lower()
    if k == KIND_DOC:
        return "bulk"
    return "bulk-fast" if k in LIGHT_FAST_KINDS else "bulk"

#: Предохранитель от «методички на 40 МБ текста»: 2 млн символов ≈ 3300 чанков.
MAX_EXTRACT_CHARS = 2_000_000
#: Лимит размера входящего plain-text файла (.txt/.md/.rst): 5 МБ (защита от мусора).
MAX_PLAIN_TEXT_BYTES = 5 * 1024 * 1024

DOC_UNSUPPORTED_NOTE = (
    "Формат .doc (Word 97-2003) не индексируется: в образе нет конвертера. "
    "Файл доступен для скачивания."
)
NO_TEXT_NOTE = "Текст не извлечён: документ пуст или содержит только изображения."
UNSUPPORTED_NOTE = (
    "Формат файла не поддерживается для индексации (файл доступен для скачивания)."
)
OCR_LIMIT_NOTE = "Документ распознан OCR только на первых {pages} страницах."
OCR_EMPTY_NOTE = (
    "Текст на изображении не распознан (рукописный/пустой лист). "
    "Файл доступен для скачивания."
)
#: Разделитель страниц в `content_text`: текст читается монолитом и индексируется.
PAGE_SEPARATOR = "\n\n--- Страница {page} ---\n\n"


def page_separator(page: int) -> str:
    """`--- Страница N ---` с пустыми строками вокруг (абзац для `split_text`)."""
    return PAGE_SEPARATOR.format(page=max(1, int(page)))


_DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

_EXT_KINDS: dict[str, str] = {
    ".pdf": KIND_PDF,
    ".docx": KIND_DOCX,
    ".docm": KIND_DOCX,
    ".pptx": KIND_PPTX,
    ".pptm": KIND_PPTX,
    ".xlsx": KIND_XLSX,
    ".xlsm": KIND_XLSX,
    ".ipynb": KIND_IPYNB,
    ".tex": KIND_TEX,
    ".py": KIND_CODE,
    ".c": KIND_CODE,
    ".cpp": KIND_CODE,
    ".cc": KIND_CODE,
    ".h": KIND_CODE,
    ".hpp": KIND_CODE,
    ".hh": KIND_CODE,
    ".java": KIND_CODE,
    ".js": KIND_CODE,
    ".jsx": KIND_CODE,
    ".ts": KIND_CODE,
    ".tsx": KIND_CODE,
    ".kt": KIND_CODE,
    ".cs": KIND_CODE,
    ".sh": KIND_CODE,
    ".go": KIND_CODE,
    ".rs": KIND_CODE,
    ".sql": KIND_CODE,
    ".m": KIND_CODE,
    ".doc": KIND_DOC,
    ".txt": KIND_TXT,
    ".md": KIND_TXT,
    ".markdown": KIND_TXT,
    ".rst": KIND_TXT,
    ".jpg": KIND_IMAGE,
    ".jpeg": KIND_IMAGE,
    ".png": KIND_IMAGE,
    ".webp": KIND_IMAGE,
    ".bmp": KIND_IMAGE,
    ".tif": KIND_IMAGE,
    ".tiff": KIND_IMAGE,
}

_MIME_KINDS: dict[str, str] = {
    "application/pdf": KIND_PDF,
    _DOCX_MIME: KIND_DOCX,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": KIND_PPTX,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": KIND_XLSX,
    "application/x-ipynb+json": KIND_IPYNB,
    "application/x-tex": KIND_TEX,
    "text/x-tex": KIND_TEX,
    "text/x-python": KIND_CODE,
    "text/x-c": KIND_CODE,
    "text/x-c++": KIND_CODE,
    "text/x-java-source": KIND_CODE,
    "text/javascript": KIND_CODE,
    "application/javascript": KIND_CODE,
    "text/typescript": KIND_CODE,
    "application/typescript": KIND_CODE,
    "text/x-kotlin": KIND_CODE,
    "text/x-csharp": KIND_CODE,
    "application/x-sh": KIND_CODE,
    "text/x-shellscript": KIND_CODE,
    "text/x-go": KIND_CODE,
    "text/x-rust": KIND_CODE,
    "text/x-sql": KIND_CODE,
    "application/msword": KIND_DOC,
    "text/plain": KIND_TXT,
    "text/markdown": KIND_TXT,
    "image/jpeg": KIND_IMAGE,
    "image/png": KIND_IMAGE,
    "image/webp": KIND_IMAGE,
    "image/bmp": KIND_IMAGE,
    "image/tiff": KIND_IMAGE,
}

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PDF_MAGIC = b"%PDF"
_IMAGE_MAGICS: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", KIND_IMAGE),      # JPEG
    (b"\x89PNG\r\n\x1a\n", KIND_IMAGE),  # PNG
    (b"GIF87a", KIND_IMAGE),
    (b"GIF89a", KIND_IMAGE),
    (b"II*\x00", KIND_IMAGE),           # TIFF little-endian
    (b"MM\x00*", KIND_IMAGE),           # TIFF big-endian
)


@dataclass(frozen=True, slots=True)
class ChunkPiece:
    """Чанк документа с извлечёнными структурными метаданными (W3-02 / B-4.2)."""

    text: str
    page_number: int | None = None
    section_heading: str | None = None
    symbol_name: str | None = None


def _as_stream(data: bytes) -> io.BytesIO:
    return io.BytesIO(data)


def sniff_kind(data: bytes | None) -> str | None:
    """Формат по магическим байтам (когда расширение потеряно или соврало)."""
    if not data:
        return None
    if data.startswith(_PDF_MAGIC):
        return KIND_PDF
    if data.startswith(_OLE_MAGIC):
        return KIND_DOC if is_ole_word_doc(data) else KIND_OTHER
    for magic, kind in _IMAGE_MAGICS:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return KIND_IMAGE
    if data[:2] == b"BM":
        return KIND_IMAGE
    if data.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(_as_stream(data)) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, OSError):
            return None
        if "word/document.xml" in names:
            return KIND_DOCX
        if "ppt/presentation.xml" in names:
            return KIND_PPTX
        if "xl/workbook.xml" in names:
            return KIND_XLSX
        return KIND_OTHER
    return None


def detect_kind(
    filename: str | None,
    mime_type: str | None = None,
    data: bytes | None = None,
) -> str:
    """Определяет формат файла: расширение → магические байты → MIME."""
    ext = ""
    if filename:
        name = str(filename).strip().lower()
        dot = name.rfind(".")
        if dot != -1:
            ext = name[dot:]
    if ext in _EXT_KINDS:
        return _EXT_KINDS[ext]
    if ext in _OLE_NON_DOC_EXTS:
        return KIND_OTHER

    sniffed = sniff_kind(data)
    if sniffed:
        return sniffed

    if mime_type:
        return _MIME_KINDS.get(str(mime_type).split(";")[0].strip().lower(), KIND_OTHER)
    return KIND_OTHER
