"""Ридеры форматов PDF, DOCX, PPTX, XLSX, IPYNB, TEX, CODE, TXT."""
from __future__ import annotations

import json
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

from .types import (
    DOC_UNSUPPORTED_NOTE,
    KIND_CODE,
    KIND_DOC,
    KIND_DOCX,
    KIND_IPYNB,
    KIND_PDF,
    KIND_PPTX,
    KIND_TEX,
    KIND_TXT,
    KIND_XLSX,
    MAX_EXTRACT_CHARS,
    UNSUPPORTED_NOTE,
    _as_stream,
    page_separator,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_X_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def _truncate(text: str) -> tuple[str, bool]:
    """Обрезает слишком большой текст. Возвращает (текст, был_ли_обрезан)."""
    if len(text) <= MAX_EXTRACT_CHARS:
        return text, False
    return text[:MAX_EXTRACT_CHARS], True


def extract_pdf_text(data: bytes) -> str:
    """Текстовый слой PDF через PyMuPDF (`pymupdf` импортируется лениво)."""
    import pymupdf  # noqa: PLC0415 — тяжёлый импорт только для PDF

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        parts = [page.get_text("text") + "\n\n" for page in doc]
    finally:
        doc.close()
    return "".join(parts)


def extract_pdf_pages(data: bytes) -> list[str]:
    """Текст по страницам (для монолита с разделителями `--- Страница N ---`)."""
    import pymupdf  # noqa: PLC0415

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        return [str(page.get_text("text") or "") for page in doc]
    finally:
        doc.close()


def pdf_page_count(data: bytes) -> int:
    """Количество страниц PDF (0 — битый файл)."""
    import pymupdf  # noqa: PLC0415

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001 — битый PDF
        return 0
    try:
        return int(doc.page_count)
    finally:
        doc.close()


def _docx_paragraph_text(paragraph) -> str:
    """Текст одного `<w:p>`: `<w:t>` + табы/переносы, в порядке документа."""
    parts: list[str] = []
    for node in paragraph.iter():
        tag = node.tag
        if tag == _w("t"):
            parts.append(node.text or "")
        elif tag == _w("tab"):
            parts.append("\t")
        elif tag in (_w("br"), _w("cr")):
            parts.append("\n")
    return "".join(parts)


def _docx_part_paragraphs(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    return [_docx_paragraph_text(p) for p in root.iter(_w("p"))]


def extract_docx_text(data: bytes) -> str:
    """Текст DOCX без `python-docx`: `zipfile` + стандартный XML-парсер."""
    text_parts: list[str] = []
    with zipfile.ZipFile(_as_stream(data)) as archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            raise ValueError("в архиве нет word/document.xml — это не DOCX")
        paragraphs = _docx_part_paragraphs(archive.read("word/document.xml"))
        if "word/header1.xml" in names:
            try:
                paragraphs += _docx_part_paragraphs(archive.read("word/header1.xml"))
            except ET.ParseError:
                pass

    for paragraph in paragraphs:
        cleaned = paragraph.strip()
        if cleaned:
            text_parts.append(cleaned)
    return "\n\n".join(text_parts)


def extract_plain_text(data: bytes, *, kind: str | None = None) -> str:
    """TXT/MD/CODE: utf-8(-sig) → cp1251 → utf-8 с заменой битых байт.

    Для `kind == KIND_CODE` сохраняются все отступы и одиночные переводы строк
    (удаляются только NUL-байты и хвостовые пробелы в строках).
    Для прочих текстовых форматов `MAX_EXTRACT_CHARS` применяется ДО
    `re.sub(r"\\n+", "\\n\\n", text)`, чтобы большие дампы не раздувались по памяти.
    """
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_EXTRACT_CHARS:
        text = text[:MAX_EXTRACT_CHARS]
    if kind == KIND_CODE:
        text = text.replace("\x00", "")
        text = "\n".join(line.rstrip(" ") for line in text.split("\n"))
        return text[:MAX_EXTRACT_CHARS]
    text = re.sub(r"\n+", "\n\n", text)
    if len(text) > MAX_EXTRACT_CHARS:
        text = text[:MAX_EXTRACT_CHARS]
    return text


def extract_pptx_text(data: bytes) -> str:
    """Текст слайдов PPTX (stdlib `zipfile` + `xml.etree`) с маркерами страниц."""
    slide_re = re.compile(r"^ppt/slides/slide(\d+)\.xml$", re.IGNORECASE)
    parts: list[str] = []
    with zipfile.ZipFile(_as_stream(data)) as archive:
        slides: list[tuple[int, str]] = []
        for name in archive.namelist():
            match = slide_re.match(name.replace("\\", "/"))
            if match:
                slides.append((int(match.group(1)), name))
        slides.sort(key=lambda item: item[0])
        if not slides:
            raise ValueError("в архиве нет ppt/slides/slide*.xml — это не PPTX")
        a_p = f"{{{_A_NS}}}p"
        a_t = f"{{{_A_NS}}}t"
        for slide_num, name in slides:
            try:
                root = ET.fromstring(archive.read(name))
            except ET.ParseError:
                continue
            slide_lines: list[str] = []
            for para in root.iter(a_p):
                line = "".join(node.text or "" for node in para.iter(a_t)).strip()
                if line:
                    slide_lines.append(line)
            if slide_lines:
                parts.append(page_separator(slide_num).strip() + "\n\n" + "\n\n".join(slide_lines))
    return "\n\n".join(parts)


def extract_xlsx_text(data: bytes) -> str:
    """Текст XLSX (`sharedStrings.xml` + inline-строки `sheet*.xml`, stdlib)."""
    parts: list[str] = []
    with zipfile.ZipFile(_as_stream(data)) as archive:
        names = set(archive.namelist())
        x_t = f"{{{_X_NS}}}t"
        if "xl/sharedStrings.xml" in names:
            try:
                root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                for si in root.iter(f"{{{_X_NS}}}si"):
                    s = "".join(node.text or "" for node in si.iter(x_t)).strip()
                    if s:
                        parts.append(s)
            except ET.ParseError:
                pass
        sheet_names = sorted(
            n
            for n in names
            if re.match(r"^xl/worksheets/sheet\d+\.xml$", n.replace("\\", "/"), re.IGNORECASE)
        )
        for sheet_name in sheet_names:
            try:
                root = ET.fromstring(archive.read(sheet_name))
                for is_el in root.iter(f"{{{_X_NS}}}is"):
                    s = "".join(node.text or "" for node in is_el.iter(x_t)).strip()
                    if s:
                        parts.append(s)
            except ET.ParseError:
                continue
    return "\n\n".join(parts)


def extract_ipynb_text(data: bytes) -> str:
    """Текст ячеек `markdown` и `code` из Jupyter Notebook (`.ipynb`)."""
    nb = json.loads(data.decode("utf-8-sig"))
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise ValueError("невалидный .ipynb JSON")
    parts: list[str] = []
    for cell in nb["cells"]:
        if not isinstance(cell, dict):
            continue
        cell_type = str(cell.get("cell_type") or "")
        if cell_type not in ("markdown", "code"):
            continue
        src = cell.get("source")
        text = "".join(str(x) for x in src) if isinstance(src, list) else str(src or "")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def extract_tex_text(data: bytes) -> str:
    """Текст LaTeX (`.tex`) с нормализацией переводов строк."""
    return extract_plain_text(data)


def extract_code_text(data: bytes) -> str:
    """Текст исходного кода с сохранением отступов и переводов строк."""
    return extract_plain_text(data, kind=KIND_CODE)


def extract_text(kind: str, data: bytes) -> tuple[str, str | None]:
    """Извлекает текст для поддерживаемого формата."""
    pkg = sys.modules.get(__package__ or "")
    if kind == KIND_PDF:
        raw = getattr(pkg, "extract_pdf_text", extract_pdf_text)(data)
    elif kind == KIND_DOCX:
        raw = getattr(pkg, "extract_docx_text", extract_docx_text)(data)
    elif kind == KIND_PPTX:
        raw = getattr(pkg, "extract_pptx_text", extract_pptx_text)(data)
    elif kind == KIND_XLSX:
        raw = getattr(pkg, "extract_xlsx_text", extract_xlsx_text)(data)
    elif kind == KIND_IPYNB:
        raw = getattr(pkg, "extract_ipynb_text", extract_ipynb_text)(data)
    elif kind == KIND_TEX:
        raw = getattr(pkg, "extract_tex_text", extract_tex_text)(data)
    elif kind == KIND_CODE:
        raw = getattr(pkg, "extract_code_text", extract_code_text)(data)
    elif kind == KIND_TXT:
        raw = getattr(pkg, "extract_plain_text", extract_plain_text)(data)
    elif kind == KIND_DOC:
        raise ValueError(DOC_UNSUPPORTED_NOTE)
    else:
        raise ValueError(UNSUPPORTED_NOTE)

    raw, truncated = _truncate(raw)
    return raw, ("Текст обрезан до 2 000 000 символов." if truncated else None)
