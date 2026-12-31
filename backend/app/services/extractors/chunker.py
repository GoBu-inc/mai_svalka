"""Нарезка текста на структурные чанки и формирование заголовков чанков."""
from __future__ import annotations

import re

from .code_chunker import (
    build_code_chunk_header,
    display_code_language,
    normalize_code_language,
    split_code_with_meta,
)
from .types import ChunkPiece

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
    r"^\[(?:(?:Предмет|Тема|Тип|Язык|Файл|Символ|Вариант|Документ|Раздел|Источник):|Стр\.)[^\n]+\](?:(?:\r?\n)+|$)",
    re.IGNORECASE,
)
_LEGACY_CHUNK_HEADER_RE = re.compile(
    r"^Предмет:\s*[^\n]*\.\s*Документ:\s*[^\n]*\.\s*\n+",
    re.IGNORECASE,
)
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+")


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
    return text.strip("\r\n")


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

    sent_parts = list(_SENTENCE_BOUNDARY_RE.finditer(window))
    if sent_parts:
        candidate = window[sent_parts[0].end() :].strip()
        if len(candidate) >= max(20, max_chars // 3):
            return candidate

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
    *,
    kind: str | None = None,
    code_language: str | None = None,
    filename: str | None = None,
) -> list[ChunkPiece]:
    """Режет текст на чанки (для `kind == 'code'` — через code-aware чанкер)."""
    if not text:
        return []
    if kind == "code":
        return split_code_with_meta(
            text,
            code_language=code_language,
            filename=filename,
        )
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
