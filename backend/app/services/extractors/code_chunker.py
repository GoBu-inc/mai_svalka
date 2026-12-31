"""Code-aware нарезка исходного кода (AST для Python, {}-балансировщик и блочный fallback)."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .types import ChunkPiece

_EXT_TO_LANG: dict[str, str] = {
    "py": "python", "pyw": "python", "cpp": "cpp", "cc": "cpp", "cxx": "cpp",
    "hpp": "cpp", "hh": "cpp", "hxx": "cpp", "c": "c", "h": "c",
    "java": "java", "rs": "rust", "ts": "typescript", "tsx": "typescript",
    "js": "javascript", "jsx": "javascript", "mjs": "javascript", "cjs": "javascript",
    "go": "go", "kt": "kotlin", "cs": "csharp", "sql": "sql", "m": "matlab",
    "sh": "bash", "bash": "bash", "zsh": "bash",
}

_LANG_ALIASES: dict[str, str] = {
    "py": "python", "python": "python", "c++": "cpp", "cpp": "cpp", "c": "c",
    "java": "java", "rs": "rust", "rust": "rust", "ts": "typescript",
    "tsx": "typescript", "typescript": "typescript", "js": "javascript",
    "jsx": "javascript", "javascript": "javascript", "go": "go", "golang": "go",
    "kt": "kotlin", "kotlin": "kotlin", "cs": "csharp", "c#": "csharp",
    "csharp": "csharp", "sql": "sql", "m": "matlab", "matlab": "matlab",
    "sh": "bash", "bash": "bash", "shell": "bash",
}

_LANG_DISPLAY: dict[str, str] = {
    "python": "Python", "cpp": "C++", "c": "C", "java": "Java", "rust": "Rust",
    "typescript": "TypeScript", "javascript": "JavaScript", "go": "Go",
    "kotlin": "Kotlin", "csharp": "C#", "sql": "SQL", "matlab": "MATLAB",
    "bash": "Shell",
}

_BRACE_LANGS = frozenset(
    {"cpp", "c", "java", "rust", "typescript", "javascript", "go", "kotlin", "csharp"}
)

_CONTAINER_DECL_RE = re.compile(
    r"\b(?:class|struct|enum|interface|trait|namespace|impl)\s+([A-Za-z_][A-Za-z0-9_:]*)"
)
_FN_KW_DECL_RE = re.compile(
    r"\b(?:fn|func|function|fun)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_CALL_SIG_RE = re.compile(
    r"([A-Za-z_~][A-Za-z0-9_:]*(?:\s*::\s*[A-Za-z_~][A-Za-z0-9_]*)?)\s*\("
)
_CONTROL_WORDS = frozenset(
    {"if", "else", "for", "while", "switch", "catch", "try", "return", "sizeof", "typeof", "decltype", "when"}
)


def normalize_code_language(
    code_language: str | None = None,
    filename: str | None = None,
) -> str:
    """Нормализует код языка программирования по явному значению или расширению файла."""
    raw = str(code_language or "").strip().lower()
    if raw and raw != "other":
        if raw in _LANG_ALIASES:
            return _LANG_ALIASES[raw]
        return raw
    fn = str(filename or "").strip().lower()
    if "." in fn:
        ext = fn.rsplit(".", 1)[-1]
        if ext in _EXT_TO_LANG:
            return _EXT_TO_LANG[ext]
    return "code"


def display_code_language(
    code_language: str | None = None,
    filename: str | None = None,
) -> str:
    """Человекочитаемое название языка для шапки чанка (`C++`, `Python`, `Rust`, ...)."""
    norm = normalize_code_language(code_language, filename)
    if norm in _LANG_DISPLAY:
        return _LANG_DISPLAY[norm]
    if norm == "code":
        return "Код"
    return str(code_language or norm).strip() or "Код"


def build_code_chunk_header(
    *,
    discipline: str | None = None,
    lang: str | None = None,
    variant_label: str | None = None,
    filename: str | None = None,
    symbol_name: str | None = None,
    title: str | None = None,
) -> str:
    """Формирует шапку чанка исходного кода:

    `[Предмет: {discipline} | Язык: {lang} | Файл: {variant_label or filename} | Символ: {symbol_name} | Документ: {title}]\\n`
    """
    parts: list[str] = []
    if discipline and str(discipline).strip():
        parts.append(f"Предмет: {str(discipline).strip()}")
    if lang and str(lang).strip():
        parts.append(f"Язык: {str(lang).strip()}")
    file_label = str(variant_label or "").strip() or str(filename or "").strip()
    if file_label:
        parts.append(f"Файл: {file_label}")
    if symbol_name and str(symbol_name).strip():
        parts.append(f"Символ: {str(symbol_name).strip()}")
    if title and str(title).strip():
        parts.append(f"Документ: {str(title).strip()}")
    if not parts:
        return ""
    return "[" + " | ".join(parts) + "]\n"


def _split_line_blocks(
    lines: list[str],
    *,
    symbol_name: str = "module",
    min_block_lines: int = 40,
    max_block_lines: int = 60,
    overlap_lines: int = 8,
    max_chars: int = 1200,
) -> list[ChunkPiece]:
    """Режет длинный код на логические блоки 40–60 строк (`overlap=8`, `<= ~1200` симв.)."""
    if not lines:
        return []
    total = len(lines)
    sym = (symbol_name or "module")[:140]
    full_text = "\n".join(lines)
    if total <= max_block_lines and len(full_text) <= max_chars:
        return [ChunkPiece(text=full_text, section_heading=sym, symbol_name=sym)] if full_text.strip() else []

    pieces: list[ChunkPiece] = []
    start = 0
    target_lines = max(min_block_lines, min(max_block_lines, 50))

    while start < total:
        end = start
        char_len = 0
        while end < total and (end - start) < max_block_lines:
            next_len = char_len + len(lines[end]) + (1 if end > start else 0)
            if end > start and next_len > max_chars:
                break
            char_len = next_len
            end += 1

        if end == start:
            # Одна сверхдлинная строка (> max_chars)
            long_line = lines[start]
            step_chars = max(200, max_chars - 120)
            for idx in range(0, len(long_line), step_chars):
                seg = long_line[idx : idx + max_chars]
                if seg.strip():
                    pieces.append(ChunkPiece(text=seg, section_heading=sym, symbol_name=sym))
            start += 1
            continue

        # Если блок длиннее min_block_lines, стараемся резать на пустой строке в окне [min_block_lines..end]
        if (end - start) >= min_block_lines and end < total:
            search_from = max(start + min_block_lines, start + target_lines - 10)
            for cand in range(end, search_from - 1, -1):
                if cand < total and not lines[cand - 1].strip():
                    end = cand
                    break

        block_text = "\n".join(lines[start:end])
        if block_text.strip():
            pieces.append(ChunkPiece(text=block_text, section_heading=sym, symbol_name=sym))
        if end >= total:
            break
        eff_overlap = min(overlap_lines, max(0, (end - start) // 3))
        next_start = max(start + 1, end - eff_overlap)
        start = next_start
    return pieces


def _emit_symbol_lines(
    lines: list[str],
    symbol_name: str,
    *,
    max_chars: int,
    max_block_lines: int,
    overlap_lines: int,
) -> list[ChunkPiece]:
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    if not lines:
        return []
    return _split_line_blocks(
        lines,
        symbol_name=symbol_name,
        max_block_lines=max_block_lines,
        overlap_lines=overlap_lines,
        max_chars=max_chars,
    )


def _node_start_line(node: ast.AST) -> int:
    decs = getattr(node, "decorator_list", None) or []
    if decs:
        return min(int(getattr(d, "lineno", node.lineno)) for d in decs)
    return int(getattr(node, "lineno", 1))


def _chunk_python_ast(
    text: str,
    *,
    max_chars: int = 1200,
    max_block_lines: int = 60,
    overlap_lines: int = 8,
) -> list[ChunkPiece] | None:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError):
        return None

    lines = text.split("\n")
    total = len(lines)
    pieces: list[ChunkPiece] = []
    module_buf: list[str] = []
    cursor = 1  # 1-based next unconsumed line

    def _flush_module() -> None:
        nonlocal module_buf
        if module_buf:
            pieces.extend(
                _emit_symbol_lines(
                    module_buf,
                    "module",
                    max_chars=max_chars,
                    max_block_lines=max_block_lines,
                    overlap_lines=overlap_lines,
                )
            )
            module_buf = []

    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = _node_start_line(node)
        end = int(getattr(node, "end_lineno", start) or start)
        if start > cursor:
            module_buf.extend(lines[cursor - 1 : start - 1])
        _flush_module()

        node_lines = lines[start - 1 : end]
        node_text = "\n".join(node_lines)
        if isinstance(node, ast.ClassDef) and (
            len(node_text) > max_chars or len(node_lines) > max_block_lines
        ):
            methods = [
                m
                for m in node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            if methods:
                cls_cursor = start
                for m in methods:
                    m_start = _node_start_line(m)
                    m_end = int(getattr(m, "end_lineno", m_start) or m_start)
                    if m_start > cls_cursor:
                        pieces.extend(
                            _emit_symbol_lines(
                                lines[cls_cursor - 1 : m_start - 1],
                                node.name,
                                max_chars=max_chars,
                                max_block_lines=max_block_lines,
                                overlap_lines=overlap_lines,
                            )
                        )
                    pieces.extend(
                        _emit_symbol_lines(
                            lines[m_start - 1 : m_end],
                            f"{node.name}.{m.name}",
                            max_chars=max_chars,
                            max_block_lines=max_block_lines,
                            overlap_lines=overlap_lines,
                        )
                    )
                    cls_cursor = max(cls_cursor, m_end + 1)
                if cls_cursor <= end:
                    pieces.extend(
                        _emit_symbol_lines(
                            lines[cls_cursor - 1 : end],
                            node.name,
                            max_chars=max_chars,
                            max_block_lines=max_block_lines,
                            overlap_lines=overlap_lines,
                        )
                    )
                cursor = end + 1
                continue

        pieces.extend(
            _emit_symbol_lines(
                node_lines,
                node.name,
                max_chars=max_chars,
                max_block_lines=max_block_lines,
                overlap_lines=overlap_lines,
            )
        )
        cursor = end + 1

    if cursor <= total:
        module_buf.extend(lines[cursor - 1 :])
    _flush_module()
    return pieces


@dataclass(slots=True)
class _BraceSpan:
    open_line: int   # 0-based
    close_line: int  # 0-based inclusive
    depth: int       # 1 for top-level, 2 for nested


def _match_cpp_raw_start(line: str, idx: int) -> tuple[str, int] | None:
    """Распознаёт старт C++11 raw-строки `R\"delim(...` -> `(delim, next_idx)`."""
    if line[idx] != "R" or idx + 1 >= len(line) or line[idx + 1] != '"':
        return None
    if idx > 0 and (line[idx - 1].isalnum() or line[idx - 1] == "_"):
        return None
    paren = line.find("(", idx + 2)
    if paren == -1 or paren - (idx + 2) > 16:
        return None
    delim = line[idx + 2 : paren]
    if any(c in delim for c in (" ", "\t", "\\", ")")):
        return None
    return delim, paren + 1


def _scan_brace_spans(lines: list[str]) -> tuple[list[_BraceSpan], bool]:
    """Сканирует `{}` вне строк и комментариев, возвращая сбалансированные спаны (depth 1 и 2)."""
    spans: list[_BraceSpan] = []
    stack: list[tuple[int, int]] = []  # (depth_entered, open_line)
    depth = 0
    in_block_comment = False
    in_str: str | None = None
    in_raw_delim: str | None = None
    unbalanced = False

    for line_idx, line in enumerate(lines):
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < n else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_raw_delim is not None:
                marker = f'){in_raw_delim}"'
                if line.startswith(marker, i):
                    in_raw_delim = None
                    i += len(marker)
                    continue
                i += 1
                continue
            if in_str is not None:
                if ch == "\\" and in_str != "`":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch == "/" and nxt == "/":
                break
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            raw_hit = _match_cpp_raw_start(line, i)
            if raw_hit is not None:
                in_raw_delim, i = raw_hit
                continue
            if ch in ('"', "'", "`"):
                in_str = ch
                i += 1
                continue
            if ch == "{":
                depth += 1
                stack.append((depth, line_idx))
            elif ch == "}":
                if not stack:
                    unbalanced = True
                    depth = max(0, depth - 1)
                else:
                    d, open_ln = stack.pop()
                    depth = max(0, depth - 1)
                    if d in (1, 2):
                        spans.append(_BraceSpan(open_line=open_ln, close_line=line_idx, depth=d))
            i += 1
        if in_str in ('"', "'"):
            in_str = None

    if stack or depth != 0:
        unbalanced = True
    spans.sort(key=lambda s: (s.open_line, s.depth))
    return spans, unbalanced


def _find_decl_start_line(lines: list[str], open_line: int, min_line: int) -> int:
    start = open_line
    steps = 0
    while start > min_line and steps < 3:
        prev = lines[start - 1].strip()
        if not prev:
            break
        if prev.startswith(("#", "//", "/*", "*")) or prev.endswith((";", "}", "{")):
            break
        start -= 1
        steps += 1
    return start


def _strip_template_prefix(text: str) -> str:
    """Срезает ведущий префикс `template <...>` с учётом вложенных угловых скобок."""
    work = text.lstrip()
    while True:
        m = re.match(r"^template\b\s*<", work)
        if not m:
            return work
        depth = 0
        idx = m.end() - 1
        end_idx = -1
        while idx < len(work):
            ch = work[idx]
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth -= 1
                if depth == 0:
                    end_idx = idx + 1
                    break
            idx += 1
        if end_idx == -1:
            return work
        work = work[end_idx:].lstrip()


def _extract_brace_symbol(header_lines: list[str]) -> str:
    joined = _strip_template_prefix(" ".join(ln.strip() for ln in header_lines if ln.strip()))
    m_cont = _CONTAINER_DECL_RE.search(joined)
    if m_cont:
        return m_cont.group(1)
    m_fn = _FN_KW_DECL_RE.search(joined)
    if m_fn:
        return m_fn.group(1)
    for m_call in _CALL_SIG_RE.finditer(joined):
        cand = m_call.group(1).replace(" ", "")
        base = cand.split("::")[-1].lstrip("~")
        if base.lower() not in _CONTROL_WORDS:
            return cand
    return "block"


def _chunk_brace_language(
    text: str,
    *,
    max_chars: int = 1200,
    max_block_lines: int = 60,
    overlap_lines: int = 8,
) -> list[ChunkPiece] | None:
    lines = text.split("\n")
    spans, unbalanced = _scan_brace_spans(lines)
    top_spans = [s for s in spans if s.depth == 1]
    if not top_spans or unbalanced:
        return None

    pieces: list[ChunkPiece] = []
    module_buf: list[str] = []
    cursor = 0

    def _flush_module() -> None:
        nonlocal module_buf
        if module_buf:
            pieces.extend(
                _emit_symbol_lines(
                    module_buf,
                    "module",
                    max_chars=max_chars,
                    max_block_lines=max_block_lines,
                    overlap_lines=overlap_lines,
                )
            )
            module_buf = []

    for span in top_spans:
        decl_start = _find_decl_start_line(lines, span.open_line, cursor)
        if decl_start > cursor:
            module_buf.extend(lines[cursor:decl_start])
        _flush_module()

        header_text = _strip_template_prefix(" ".join(lines[decl_start : span.open_line + 1]))
        sym_name = _extract_brace_symbol(lines[decl_start : span.open_line + 1])
        block_lines = lines[decl_start : span.close_line + 1]
        block_text = "\n".join(block_lines)

        if (
            _CONTAINER_DECL_RE.search(header_text)
            and (len(block_text) > max_chars or len(block_lines) > max_block_lines)
        ):
            inner_spans = [
                s
                for s in spans
                if s.depth == 2 and s.open_line > span.open_line and s.close_line <= span.close_line
            ]
            if inner_spans:
                inner_cursor = decl_start
                for isp in inner_spans:
                    in_start = _find_decl_start_line(lines, isp.open_line, max(inner_cursor, span.open_line + 1))
                    if in_start > inner_cursor:
                        pieces.extend(
                            _emit_symbol_lines(
                                lines[inner_cursor:in_start],
                                sym_name,
                                max_chars=max_chars,
                                max_block_lines=max_block_lines,
                                overlap_lines=overlap_lines,
                            )
                        )
                    in_sym = _extract_brace_symbol(lines[in_start : isp.open_line + 1])
                    full_in_sym = f"{sym_name}::{in_sym}" if in_sym != "block" else sym_name
                    pieces.extend(
                        _emit_symbol_lines(
                            lines[in_start : isp.close_line + 1],
                            full_in_sym,
                            max_chars=max_chars,
                            max_block_lines=max_block_lines,
                            overlap_lines=overlap_lines,
                        )
                    )
                    inner_cursor = isp.close_line + 1
                if inner_cursor <= span.close_line:
                    pieces.extend(
                        _emit_symbol_lines(
                            lines[inner_cursor : span.close_line + 1],
                            sym_name,
                            max_chars=max_chars,
                            max_block_lines=max_block_lines,
                            overlap_lines=overlap_lines,
                        )
                    )
                cursor = span.close_line + 1
                continue

        pieces.extend(
            _emit_symbol_lines(
                block_lines,
                sym_name,
                max_chars=max_chars,
                max_block_lines=max_block_lines,
                overlap_lines=overlap_lines,
            )
        )
        cursor = span.close_line + 1

    if cursor < len(lines):
        module_buf.extend(lines[cursor:])
    _flush_module()
    return pieces


def split_code_with_meta(
    text: str,
    *,
    code_language: str | None = None,
    filename: str | None = None,
    max_chars: int = 1200,
    min_block_lines: int = 40,
    max_block_lines: int = 60,
    overlap_lines: int = 8,
) -> list[ChunkPiece]:
    """Режет исходный код с учётом синтаксических границ и сохранением отступов."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return []

    lang = normalize_code_language(code_language, filename)
    pieces: list[ChunkPiece] | None = None
    if lang == "python":
        pieces = _chunk_python_ast(
            raw,
            max_chars=max_chars,
            max_block_lines=max_block_lines,
            overlap_lines=overlap_lines,
        )
    elif lang in _BRACE_LANGS:
        pieces = _chunk_brace_language(
            raw,
            max_chars=max_chars,
            max_block_lines=max_block_lines,
            overlap_lines=overlap_lines,
        )

    if not pieces:
        pieces = _split_line_blocks(
            raw.split("\n"),
            symbol_name="module",
            min_block_lines=min_block_lines,
            max_block_lines=max_block_lines,
            overlap_lines=overlap_lines,
            max_chars=max_chars,
        )
    return [p for p in pieces if p.text.strip()]


__all__ = [
    "build_code_chunk_header",
    "display_code_language",
    "normalize_code_language",
    "split_code_with_meta",
]
