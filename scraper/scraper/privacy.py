"""Обезличивание студенческих материалов в `scraper` (обёртка над `mai_common.privacy_core`, W1-01a).

Все чистые текстовые правила вынесены в `shared/mai_common/privacy_core.py`;
здесь оставлены только файловые операции для PDF/DOCX (`pypdf` / stdlib `zipfile`).
"""
from __future__ import annotations

import importlib.util
import io
import logging
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

logging.getLogger("pypdf._cmap").setLevel(logging.ERROR)

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.privacy_core import (  # noqa: E402, F401
    ANONYMIZE_FLAG,
    ANONYMOUS_TAG,
    INTERNAL_TAGS,
    MIN_USEFUL_TEXT_CHARS,
    NEUTRAL_STUDENT_DESCRIPTION,
    PERSONAL_JOURNAL_RE,
    PLACEHOLDER_VALUES,
    REDACTED,
    SanitizeContext,
    TextSanitizer,
    TitleSanitizer,
    clean_placeholder,
    contains_pii,
    extract_institute_number,
    fix_mojibake,
    has_useful_text,
    institute_from_department,
    is_anonymous_material,
    is_anonymous_source,
    is_personal_journal,
    looks_like_person,
    mask_contacts,
    mask_local_paths,
    mask_secrets,
    neutral_anonymous_filename,
    neutral_description,
    public_tags,
    residual_code_pii,
    residual_pii,
    sanitize_code_text,
    sanitize_filename,
    sanitize_student_pii,
    sanitize_text,
    sanitize_title,
)


# --- PDF ------------------------------------------------------------------------

def pdf_text(data: bytes) -> str:
    """Текстовый слой PDF через `pypdf` (ленивый импорт: модуль лёгкий)."""
    from pypdf import PdfReader  # noqa: PLC0415

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001
            continue
    return "\n\n".join(part for part in parts if part.strip())


def sanitize_pdf_bytes(data: bytes, *, title: str = "") -> bytes | None:
    """LEGACY-утилита метаданных PDF (`Author`, `Creator`, `Producer`, `Title`, `Subject`).

    Боевая необратимая ПДн-редакция выполняется строго в
    `backend/app/services/binary_sanitizer.py`.
    """
    try:
        from pypdf import PdfReader, PdfWriter  # noqa: PLC0415

        reader = PdfReader(io.BytesIO(data))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata(
            {
                "/Title": sanitize_title(title) or "Учебный материал",
                "/Author": "",
                "/Subject": "",
                "/Creator": "",
                "/Producer": "",
                "/Keywords": "",
            }
        )
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return None


# --- DOCX -----------------------------------------------------------------------

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CORE_PART = "docProps/core.xml"
_CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_DC_NS = "http://purl.org/dc/elements/1.1/"


def _docx_paragraph_text(paragraph: Any) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{{{_W_NS}}}t":
            parts.append(node.text or "")
        elif node.tag == f"{{{_W_NS}}}tab":
            parts.append("\t")
        elif node.tag in (f"{{{_W_NS}}}br", f"{{{_W_NS}}}cr"):
            parts.append("\n")
    return "".join(parts)


def docx_text(data: bytes) -> str:
    """Текст DOCX стандартной библиотекой (`zipfile` + XML), без `python-docx`."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            raise ValueError("в архиве нет word/document.xml — это не DOCX")
        root = ET.fromstring(archive.read("word/document.xml"))
        paragraphs = [_docx_paragraph_text(node) for node in root.iter(f"{{{_W_NS}}}p")]
        if "word/header1.xml" in names:
            try:
                header = ET.fromstring(archive.read("word/header1.xml"))
                paragraphs += [
                    _docx_paragraph_text(node) for node in header.iter(f"{{{_W_NS}}}p")
                ]
            except ET.ParseError:
                pass
    return "\n\n".join(item.strip() for item in paragraphs if item.strip())


def _empty_core_properties() -> bytes:
    """Пустой `docProps/core.xml`: `author`, `lastModifiedBy`, `comments` обнулены."""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<cp:coreProperties xmlns:cp="{_CORE_NS}" xmlns:dc="{_DC_NS}" '
        f'xmlns:dcterms="{_DCTERMS_NS}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dc:title>Учебный материал</dc:title>"
        "<dc:creator></dc:creator>"
        "<cp:lastModifiedBy></cp:lastModifiedBy>"
        "<dc:description></dc:description>"
        "</cp:coreProperties>"
    ).encode("utf-8")


def sanitize_docx_bytes(data: bytes) -> bytes | None:
    """LEGACY-утилита метаданных DOCX (только `docProps/core.xml`).

    Боевая необратимая ПДн-редакция OOXML выполняется строго в
    `backend/app/services/binary_sanitizer.py`.
    """
    try:
        source = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None
    try:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                payload = source.read(item.filename)
                if item.filename == _CORE_PART:
                    payload = _empty_core_properties()
                target.writestr(item, payload)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return None
    finally:
        source.close()


__all__ = [
    "ANONYMIZE_FLAG",
    "ANONYMOUS_TAG",
    "INTERNAL_TAGS",
    "MIN_USEFUL_TEXT_CHARS",
    "NEUTRAL_STUDENT_DESCRIPTION",
    "PERSONAL_JOURNAL_RE",
    "PLACEHOLDER_VALUES",
    "REDACTED",
    "SanitizeContext",
    "TextSanitizer",
    "TitleSanitizer",
    "clean_placeholder",
    "contains_pii",
    "docx_text",
    "extract_institute_number",
    "fix_mojibake",
    "has_useful_text",
    "institute_from_department",
    "is_anonymous_material",
    "is_anonymous_source",
    "is_personal_journal",
    "looks_like_person",
    "mask_contacts",
    "mask_local_paths",
    "mask_secrets",
    "neutral_anonymous_filename",
    "neutral_description",
    "pdf_text",
    "public_tags",
    "residual_code_pii",
    "residual_pii",
    "sanitize_code_text",
    "sanitize_docx_bytes",
    "sanitize_filename",
    "sanitize_pdf_bytes",
    "sanitize_student_pii",
    "sanitize_text",
    "sanitize_title",
]
