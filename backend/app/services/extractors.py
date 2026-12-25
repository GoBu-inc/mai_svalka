"""Извлечение текста из документов и нарезка на чанки — без torch.

Модуль намеренно не импортирует `app.ai_service`, `torch` и Celery: его можно
проверять отдельным процессом (`backend/tests/test_extractors.py`), и он не
увеличивает RAM воркера. PyMuPDF (`fitz`) импортируется лениво внутри
`extract_pdf_text`, поэтому тесты DOCX/TXT вообще не трогают PDF-стек.

Поддерживаемые форматы:
* PDF  — `fitz` (текстовый слой; OCR остаётся в воркере);
* DOCX — стандартная библиотека (`zipfile` + `xml.etree.ElementTree`):
  `python-docx` в образе нет, а пересобирать тяжёлый образ с PyTorch нельзя;
* TXT/MD — utf-8 → cp1251 → utf-8(errors="replace");
* DOC (Word 97-2003) — не индексируется: в образе нет конвертера
  (`antiword`/`libreoffice`/`pandoc`), файл остаётся доступен для скачивания.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree as ET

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

#: Предохранитель от «методички на 40 МБ текста»: 2 млн символов ≈ 3300 чанков.
MAX_EXTRACT_CHARS = 2_000_000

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
    ".h": KIND_CODE,
    ".hpp": KIND_CODE,
    ".java": KIND_CODE,
    ".js": KIND_CODE,
    ".ts": KIND_CODE,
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
    "text/typescript": KIND_CODE,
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

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_X_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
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

# PostgreSQL не принимает NUL (0x00) в текстовых параметрах, а реальные PDF МАИ
# содержат такие байты после извлечения текста. Остальные управляющие символы C0
# (кроме \t и \n) тоже вырезаем.
_CONTROL_CHARS = {code: None for code in range(0x20) if code not in (0x09, 0x0A)}


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def detect_kind(
    filename: str | None,
    mime_type: str | None = None,
    data: bytes | None = None,
) -> str:
    """Определяет формат файла: расширение → магические байты → MIME.

    Расширение приоритетнее MIME: браузеры регулярно присылают `application/msword`
    для `.docx`, а `application/octet-stream` — почти для всего.
    """
    ext = ""
    if filename:
        name = str(filename).strip().lower()
        dot = name.rfind(".")
        if dot != -1:
            ext = name[dot:]
    if ext in _EXT_KINDS:
        return _EXT_KINDS[ext]

    sniffed = sniff_kind(data)
    if sniffed:
        return sniffed

    if mime_type:
        return _MIME_KINDS.get(str(mime_type).split(";")[0].strip().lower(), KIND_OTHER)
    return KIND_OTHER


def sniff_kind(data: bytes | None) -> str | None:
    """Формат по магическим байтам (когда расширение потеряно или соврало)."""
    if not data:
        return None
    if data.startswith(_PDF_MAGIC):
        return KIND_PDF
    if data.startswith(_OLE_MAGIC):
        return KIND_DOC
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


def clean_extracted_text(text: str) -> str:
    """Убирает NUL/C0, склеенные слова «ОдинДва» и повторные пробелы."""
    if not text:
        return ""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u00ad", "")
    text = text.translate(_CONTROL_CHARS)
    # «ФизикаМеханика» → «Физика Механика» (частый артефакт PDF-извлечения).
    text = re.sub(r"([а-я])([А-Я])", r"\1 \2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


_PAGE_MARKER_LINE_RE = re.compile(r"^---\s*(?:Страница|Слайд)\s+(\d+)\s*---$", re.IGNORECASE)
_PAGE_MARKER_INLINE_RE = re.compile(r"---\s*(?:Страница|Слайд)\s+(\d+)\s*---", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"^#{1,4}\s+(.+?)\s*#*$", re.UNICODE)
_STRUCT_HEADING_RE = re.compile(
    r"^(?:Глава|Раздел|Лекция|Тема|Параграф|Модуль|Лабораторная\s+работа|Практическое\s+занятие)"
    r"\s+[№#]?\s*\d+[\.\d]*\b.*$",
    re.IGNORECASE,
)
_SECTION_SIGN_RE = re.compile(r"^§\s*\d+[\.\d]*\b.*$")
_NUMBERED_HEADING_RE = re.compile(r"^\d+(?:\.\d+){1,3}\.?\s+[А-ЯЁA-Z].*$")
_NEW_CHUNK_HEADER_RE = re.compile(
    r"^\[(?:Предмет|Тип|Документ|Раздел|Стр\.)[^\n\]]*\]\s*\n+",
    re.IGNORECASE,
)
_LEGACY_CHUNK_HEADER_RE = re.compile(
    r"^Предмет:\s*[^\n]*\.\s*Документ:\s*[^\n]*\.\s*\n+",
    re.IGNORECASE,
)
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True, slots=True)
class ChunkPiece:
    """Чанк документа с извлечёнными структурными метаданными (W3-02 / B-4.2)."""

    text: str
    page_number: int | None = None
    section_heading: str | None = None


def build_chunk_header(
    *,
    discipline: str | None = None,
    material_type_label: str | None = None,
    title: str | None = None,
    section_heading: str | None = None,
    page_number: int | None = None,
) -> str:
    """Собирает компактную структурированную шапку чанка (пропуская пустые сегменты)."""
    parts: list[str] = []
    if discipline and str(discipline).strip():
        parts.append(f"Предмет: {str(discipline).strip()}")
    if material_type_label and str(material_type_label).strip():
        parts.append(f"Тип: {str(material_type_label).strip()}")
    if title and str(title).strip():
        parts.append(f"Документ: {str(title).strip()}")
    if section_heading and str(section_heading).strip():
        parts.append(f"Раздел: {str(section_heading).strip()}")
    if page_number is not None and int(page_number) >= 1:
        parts.append(f"Стр. {int(page_number)}")
    if not parts:
        return ""
    return "[" + " | ".join(parts) + "]\n"


def strip_chunk_header(content: str | None) -> str:
    """Снимает старый (`Предмет: ... Документ: ...`) или новый (`[Предмет: ...]`) префикс."""
    text = str(content or "")
    for _ in range(3):
        updated = _NEW_CHUNK_HEADER_RE.sub("", text, count=1)
        updated = _LEGACY_CHUNK_HEADER_RE.sub("", updated, count=1)
        if updated == text:
            break
        text = updated
    return text.strip()


def detect_section_heading(block: str) -> str | None:
    """Определяет структурный заголовок раздела по первой непустой строке блока."""
    for raw_line in str(block or "").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if len(line) < 3 or len(line) > 140:
            return None
        if _PAGE_MARKER_LINE_RE.match(line):
            return None
        if line.startswith("```") or line.startswith("~~~") or line.startswith("$$"):
            return None
        md_match = _MD_HEADING_RE.match(line)
        if md_match:
            cleaned = re.sub(r"\s+", " ", md_match.group(1)).strip(" #.:;—–-")
            return cleaned[:140] if len(cleaned) >= 3 else None
        if _STRUCT_HEADING_RE.match(line) or _SECTION_SIGN_RE.match(line):
            cleaned = re.sub(r"\s+", " ", line).strip(" .:;—–-")
            return cleaned[:140] if len(cleaned) >= 3 else None
        if _NUMBERED_HEADING_RE.match(line) and not line.endswith((",", ";")):
            cleaned = re.sub(r"\s+", " ", line).strip(" .:;—–-")
            return cleaned[:140] if len(cleaned) >= 3 else None
        return None
    return None


def _split_blocks(text: str) -> list[str]:
    """Режет текст на блоки по `\\n\\n`, не разрывая короткие fenced code blocks и `$$...$$`."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[str] = []
    buf: list[str] = []
    in_fence: str | None = None
    in_math = False

    def _flush() -> None:
        nonlocal buf
        joined = "\n".join(buf).strip()
        buf = []
        if joined:
            blocks.append(joined)

    for line in lines:
        stripped = line.strip()
        if in_fence is not None:
            buf.append(line)
            if stripped.startswith(in_fence):
                in_fence = None
                _flush()
            continue
        if in_math:
            buf.append(line)
            if stripped.endswith("$$") and len(stripped) >= 2:
                in_math = False
                _flush()
            continue

        if stripped.startswith("```") or stripped.startswith("~~~"):
            _flush()
            fence = stripped[:3]
            buf.append(line)
            if not (stripped.endswith(fence) and len(stripped) > len(fence)):
                in_fence = fence
            else:
                _flush()
            continue

        if stripped.startswith("$$"):
            _flush()
            buf.append(line)
            if not (len(stripped) > 2 and stripped.endswith("$$")):
                in_math = True
            else:
                _flush()
            continue

        if not stripped:
            _flush()
            continue
        buf.append(line)

    _flush()
    return blocks


def _overlap_tail(text: str, max_chars: int) -> str:
    """Выбирает перекрывающийся хвост чанка по границе предложения или слова."""
    if max_chars <= 0 or not text:
        return ""
    cleaned_lines = [
        ln for ln in text.split("\n") if not _PAGE_MARKER_LINE_RE.match(ln.strip())
    ]
    source = "\n".join(cleaned_lines).strip()
    if not source:
        return ""
    if len(source) <= max_chars:
        return source

    # Не тащим оборванный fenced-блок в overlap следующего чанка.
    window = source[-max_chars:]
    if "```" in window or "~~~" in window:
        return ""

    # Пробуем аккуратно начать по границе предложения.
    sent_parts = list(_SENTENCE_BOUNDARY_RE.finditer(window))
    if sent_parts:
        candidate = window[sent_parts[0].end() :].strip()
        if len(candidate) >= max(20, max_chars // 3):
            return candidate

    # Иначе — по границе первого пробела (не рвём слово посередине).
    space_idx = window.find(" ")
    if space_idx != -1 and space_idx + 1 < len(window):
        candidate = window[space_idx + 1 :].strip()
        if candidate:
            return candidate
    return ""


def split_text_with_meta(
    text: str,
    chunk_size: int = 600,
    overlap: int = 100,
) -> list[ChunkPiece]:
    """Режет текст на чанки с реальным `overlap` между абзацами и метаданными.

    * Отслеживает маркеры страниц/слайдов (`--- Страница N ---`, `--- Слайд N ---`).
    * Отслеживает структурные заголовки (`#`–`####`, `Глава N`, `Раздел N`, `1.2. ...`).
    * Старается не разрывать короткие fenced code blocks и блоки `$$...$$`.
    """
    if not text:
        return []
    blocks = _split_blocks(text)
    if not blocks:
        return []

    pieces: list[ChunkPiece] = []
    step = max(1, chunk_size - overlap)
    current_text = ""
    current_page: int | None = None
    current_section: str | None = None
    chunk_page: int | None = None
    chunk_section: str | None = None

    def _emit(raw_chunk: str, page: int | None, section: str | None) -> str:
        val = raw_chunk.strip()
        if val:
            pieces.append(ChunkPiece(text=val, page_number=page, section_heading=section))
        return val

    for block in blocks:
        # Чистый маркер страницы/слайда переключает номер страницы и сбрасывает текущий чанк.
        page_match = _PAGE_MARKER_LINE_RE.match(block.strip())
        if page_match:
            new_page = int(page_match.group(1))
            if current_text:
                _emit(current_text, chunk_page, chunk_section)
                current_text = ""
            if new_page >= 1:
                current_page = new_page
            chunk_page = current_page
            continue

        # Проверяем inline-маркеры страниц (например, если маркер склеился с текстом).
        inline_pages = _PAGE_MARKER_INLINE_RE.findall(block)
        if inline_pages:
            first_p = int(inline_pages[0])
            if first_p >= 1 and current_page != first_p and current_text:
                _emit(current_text, chunk_page, chunk_section)
                current_text = ""
            if first_p >= 1:
                current_page = first_p
                chunk_page = first_p

        heading = detect_section_heading(block)
        if heading:
            if current_text and heading != current_section:
                _emit(current_text, chunk_page, chunk_section)
                current_text = ""
            current_section = heading
            if not current_text:
                chunk_section = current_section

        if len(block) > chunk_size:
            if current_text:
                _emit(current_text, chunk_page, chunk_section)
                current_text = ""
            for i in range(0, len(block), step):
                part = block[i : i + chunk_size].strip()
                if part:
                    _emit(part, current_page, current_section)
            if inline_pages:
                last_p = int(inline_pages[-1])
                if last_p >= 1:
                    current_page = last_p
            chunk_page = current_page
            chunk_section = current_section
            continue

        if not current_text:
            current_text = block
            chunk_page = current_page
            chunk_section = current_section
        elif len(current_text) + 2 + len(block) <= chunk_size:
            current_text += "\n\n" + block
        else:
            flushed = _emit(current_text, chunk_page, chunk_section)
            max_ov = min(overlap, chunk_size - len(block) - 2)
            tail = _overlap_tail(flushed, max_ov) if max_ov >= 15 else ""
            if tail:
                current_text = f"{tail}\n\n{block}"
            else:
                current_text = block
            chunk_page = current_page
            chunk_section = current_section

        if inline_pages:
            last_p = int(inline_pages[-1])
            if last_p >= 1:
                current_page = last_p

    if current_text:
        _emit(current_text, chunk_page, chunk_section)
    return pieces


def split_text(text: str, chunk_size: int = 600, overlap: int = 100) -> list[str]:
    """Режет текст на чанки по абзацам с перекрытием `overlap` (обратная совместимость)."""
    return [
        piece.text
        for piece in split_text_with_meta(text, chunk_size=chunk_size, overlap=overlap)
    ]


# --- Извлечение по форматам ---------------------------------------------------

def _as_stream(data: bytes) -> io.BytesIO:
    return io.BytesIO(data)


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
    """Текст DOCX без `python-docx`: `zipfile` + стандартный XML-парсер.

    Параграфы разделяются `\\n\\n` — ровно так, как их ожидает `split_text()`.
    Дополнительно подмешиваются верхние колонтитулы первого раздела.
    """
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


def extract_plain_text(data: bytes) -> str:
    """TXT/MD: utf-8(-sig) → cp1251 → utf-8 с заменой битых байт."""
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # В plain-text каждая строка обычно и есть абзац — иначе split_text увидит
    # один гигантский «абзац» и нарежет его окнами без учёта структуры.
    text = re.sub(r"\n+", "\n\n", text)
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
            n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n.replace("\\", "/"), re.IGNORECASE)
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
    """Текст исходного кода с нормализацией переводов строк."""
    return extract_plain_text(data)


def extract_text(kind: str, data: bytes) -> tuple[str, str | None]:
    """Извлекает текст для поддерживаемого формата.

    Возвращает `(текст, пометка)`. Пометка — предупреждение для карточки материала
    (например, «текст обрезан»). Для неподдерживаемых форматов бросает `ValueError`.
    """
    if kind == KIND_PDF:
        raw = extract_pdf_text(data)
    elif kind == KIND_DOCX:
        raw = extract_docx_text(data)
    elif kind == KIND_PPTX:
        raw = extract_pptx_text(data)
    elif kind == KIND_XLSX:
        raw = extract_xlsx_text(data)
    elif kind == KIND_IPYNB:
        raw = extract_ipynb_text(data)
    elif kind == KIND_TEX:
        raw = extract_tex_text(data)
    elif kind == KIND_CODE:
        raw = extract_code_text(data)
    elif kind == KIND_TXT:
        raw = extract_plain_text(data)
    elif kind == KIND_DOC:
        raise ValueError(DOC_UNSUPPORTED_NOTE)
    else:
        raise ValueError(UNSUPPORTED_NOTE)

    raw, truncated = _truncate(raw)
    return raw, ("Текст обрезан до 2 000 000 символов." if truncated else None)
