"""Разбор README, фильтрация шаблонов/оглавлений, LaTeX-очистка и связка с дочерними файлами."""
from __future__ import annotations

import posixpath
import re
from urllib.parse import unquote

from ..pipeline import censor_gate
from .github_consts import README_MIN_CHARS, _ADD_YOUR_FILES_RE, _GITLAB_TEMPLATE_RE

_MD_LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HTML_LINK_RE = re.compile(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
_LATEX_DROP_CMD_RE = re.compile(
    r"\\(?:documentclass|usepackage|begin|end|vspace|hspace|setlength|addtolength"
    r"|newcommand|renewcommand|label|ref|eqref|cite|pagestyle|thispagestyle"
    r"|geometry|input|include|bibliography|bibliographystyle|tableofcontents"
    r"|maketitle|newpage|clearpage|noindent|centering|raggedright|raggedleft)"
    r"(?:\s*\[[^\]]*\])?(?:\s*\{[^}]*\})*",
    re.IGNORECASE,
)
_LATEX_TEXT_CMD_RE = re.compile(
    r"\\(?:section|subsection|subsubsection|paragraph|chapter|part|title|author|date"
    r"|textbf|textit|texttt|emph|underline|text|textrm|mathbf|mathrm)\*?\s*"
    r"(?:\[[^\]]*\])?\s*\{([^{}]*)\}",
    re.IGNORECASE,
)
_LATEX_BARE_CMD_RE = re.compile(r"\\[a-zA-Z]+\*?(?:\s*\[[^\]]*\])?")
_IMAGE_LINK_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico")


def clean_latex_markup(text: str | None) -> str:
    """Вырезает служебные команды LaTeX до подсчёта осмысленных символов."""
    raw = str(text or "")
    if "\\" not in raw:
        return raw
    cleaned = re.sub(r"(?m)(?<!\\)%.*$", " ", raw)
    cleaned = _LATEX_DROP_CMD_RE.sub(" ", cleaned)
    for _ in range(3):
        updated = _LATEX_TEXT_CMD_RE.sub(r" \1 ", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = _LATEX_BARE_CMD_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("{", " ").replace("}", " ").replace("$", " ")
    return cleaned


def meaningful_length(text: str | None) -> int:
    """Символы осмысленного текста: без ссылок, LaTeX-разметки и повторяющихся строк."""
    raw = clean_latex_markup(text)
    raw = re.sub(r"(?:https?://|www\.)\S+", " ", raw)
    raw = re.sub(r"^\s*(?:[-*+>#]+|\d+[.)])\s*", "", raw, flags=re.MULTILINE)
    seen: set[str] = set()
    lines: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        compact = re.sub(r"\s+", " ", line).strip()
        if len(compact) < 12:
            continue
        key = compact.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(compact)
    return len(" ".join(lines))


def looks_like_toc(text: str | None) -> bool:
    """README-оглавление со ссылками (а не конспект): больше половины строк — ссылки."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if len(lines) < 8:
        return False
    linkish = sum(
        1
        for line in lines
        if "](" in line or re.match(r"^[-*]\s*\[", line) or line.lower().endswith(".pdf")
    )
    return linkish / len(lines) > 0.5


def strip_readme_links(text: str | None) -> str:
    """Удаляет markdown/HTML ссылки из README, оставляя только самостоятельную теорию."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = _MD_LINK_RE.sub(" ", raw)
    cleaned = _HTML_LINK_RE.sub(" ", cleaned)
    cleaned = re.sub(r"(?:https?://|www\.)\S+", " ", cleaned)
    return cleaned


def is_template_readme(text: str | None) -> bool:
    """Шаблонный README GitLab/GitHub (`Add your files`, `Get started with GitLab`, мусор)."""
    raw = str(text or "")
    if not raw.strip():
        return False
    if _GITLAB_TEMPLATE_RE.search(raw):
        return True
    if _ADD_YOUR_FILES_RE.search(raw) and meaningful_length(raw) < README_MIN_CHARS:
        return True
    junk, _reason = censor_gate.is_junk_text_content(raw)
    return bool(junk)


def is_index_only_readme(text: str | None) -> bool:
    """README-индекс без самостоятельной теории (< 1500 симв. после вычета ссылок)."""
    raw = str(text or "")
    if looks_like_toc(raw):
        return True
    return meaningful_length(strip_readme_links(raw)) < README_MIN_CHARS


def _normalize_rel_target(target: str, base_dir: str) -> str:
    """Преобразует относительную ссылку из README в путь относительно корня репо."""
    raw = unquote(str(target or "").strip().strip("<>\"'"))
    if not raw or raw.startswith(("#", "mailto:", "javascript:", "data:")):
        return ""
    if "://" in raw or raw.startswith("//"):
        return ""
    raw = raw.split("#", 1)[0].split("?", 1)[0].strip()
    if not raw:
        return ""
    raw = raw.replace("\\", "/")
    if raw.startswith("/"):
        joined = raw.lstrip("/")
    elif base_dir and base_dir != ".":
        joined = f"{base_dir}/{raw}"
    else:
        joined = raw
    norm = posixpath.normpath(joined).lstrip("./")
    if norm in ("", ".") or norm.startswith(".."):
        return ""
    return norm


def _clean_section_text(text: str) -> str:
    stripped = _MD_LINK_RE.sub(lambda m: "" if m.group(1) else f" {m.group(2)} ", text)
    stripped = _HTML_LINK_RE.sub(r" \2 ", stripped)
    stripped = re.sub(r"(?:https?://|www\.)\S+", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return stripped[:600]


def extract_readme_links(readme_text: str, readme_path: str = "README.md") -> list[dict[str, str]]:
    """Извлекает относительные ссылки README и текстовый контекст секции вокруг них."""
    text = str(readme_text or "")
    if not text.strip():
        return []
    base_dir = posixpath.dirname(str(readme_path or "README.md").replace("\\", "/").lstrip("/"))
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    current_heading = ""
    paragraphs: list[tuple[str, str]] = []
    buf: list[str] = []
    for line in lines:
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            if buf:
                paragraphs.append((current_heading, "\n".join(buf)))
                buf = []
            current_heading = heading_match.group(2).strip()
            continue
        if not line.strip():
            if buf:
                paragraphs.append((current_heading, "\n".join(buf)))
                buf = []
            continue
        buf.append(line)
    if buf:
        paragraphs.append((current_heading, "\n".join(buf)))

    found: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for heading, block in paragraphs:
        section_ctx = _clean_section_text(f"{heading}. {block}" if heading else block)
        for match in _MD_LINK_RE.finditer(block):
            is_img, anchor, target = match.group(1), match.group(2), match.group(3)
            if is_img:
                continue
            rel_path = _normalize_rel_target(target, base_dir)
            if not rel_path or rel_path.lower().endswith(_IMAGE_LINK_EXTS):
                continue
            key = (rel_path.lower(), section_ctx)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            found.append(
                {
                    "path": rel_path,
                    "anchor": re.sub(r"\s+", " ", anchor).strip()[:200],
                    "heading": heading[:200],
                    "context": section_ctx,
                }
            )
        for match in _HTML_LINK_RE.finditer(block):
            target, anchor_raw = match.group(1), match.group(2)
            rel_path = _normalize_rel_target(target, base_dir)
            if not rel_path or rel_path.lower().endswith(_IMAGE_LINK_EXTS):
                continue
            anchor = re.sub(r"<[^>]+>", " ", anchor_raw)
            anchor = re.sub(r"\s+", " ", anchor).strip()[:200]
            key = (rel_path.lower(), section_ctx)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            found.append(
                {
                    "path": rel_path,
                    "anchor": anchor,
                    "heading": heading[:200],
                    "context": section_ctx,
                }
            )
    return found


def build_readme_context_map(readme_text: str, readme_path: str = "README.md") -> dict[str, str]:
    """Маппинг `rel_path_lower -> section_context` для обогащения дочерних файлов."""
    mapping: dict[str, str] = {}
    for link in extract_readme_links(readme_text, readme_path=readme_path):
        rel = link["path"].lower().rstrip("/")
        ctx = link["context"]
        if not rel or not ctx:
            continue
        existing = mapping.get(rel, "")
        if ctx not in existing:
            mapping[rel] = f"{existing}\n{ctx}".strip()[:1200] if existing else ctx[:1200]
    return mapping


def context_for_file(context_map: dict[str, str] | None, file_path: str) -> str:
    """Возвращает контекст README для файла (прямое совпадение пути или родительской папки)."""
    if not context_map:
        return ""
    norm = str(file_path or "").replace("\\", "/").strip("/").lower()
    if not norm:
        return ""
    parts: list[str] = []
    if norm in context_map:
        parts.append(context_map[norm])
    parent = norm.rsplit("/", 1)[0] if "/" in norm else ""
    while parent:
        if parent in context_map and context_map[parent] not in parts:
            parts.append(context_map[parent])
        parent = parent.rsplit("/", 1)[0] if "/" in parent else ""
    return "\n".join(parts)[:1500]


__all__ = [
    "build_readme_context_map",
    "clean_latex_markup",
    "context_for_file",
    "extract_readme_links",
    "is_index_only_readme",
    "is_template_readme",
    "looks_like_toc",
    "meaningful_length",
    "strip_readme_links",
]
