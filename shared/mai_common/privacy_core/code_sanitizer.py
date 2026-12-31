"""Санитайзер исходного кода без статистической замазки идентификаторов (stdlib)."""
from __future__ import annotations

import re

from .names_dict import _mask_two_word_and_camel
from .patterns import (
    CODE_AT_TOKENS,
    REDACTED,
    _EMAIL_RE,
    _GIT_RE,
    _GROUP_ANY_RE,
    _GROUP_SHORT_DETECT_RE,
    _LOCAL_PATH_RE,
    _NICK_RE,
    _OCR_GROUP_FUZZY_RE,
    _PERSON_FULL_RE,
    _PERSON_INITIALS_RE,
    _PHONE_RE,
    _SECRET_TOKEN_RE,
    _SOCIAL_RE,
    _STUDENT_CONTEXT_RE,
    _STUDENT_ID_RE,
    _SURNAME_AFTER_LABEL_RE,
    _TELEGRAM_RE,
    _looks_like_group_code,
    _mask_group_codes,
    mask_local_paths,
    mask_secrets,
)
from .public_contacts import _sub_identity, is_code_at_token, is_official_domain

_EXTRA_CODE_AT_LOWER: frozenset[str] = frozenset(
    {
        "tparam", "retval", "details", "todo", "brief", "param", "return", "returns",
        "note", "warning", "throws", "exception", "see", "since", "deprecated",
        "author", "date", "version", "file", "class", "struct", "enum", "typedef",
        "override", "suppresswarnings", "dataclass", "staticmethod", "classmethod",
        "abstractmethod", "overload", "lru_cache", "pytest", "fixture", "mark",
        "router", "app", "celery_app", "validator", "field_validator",
        "model_validator", "cached_property", "contextmanager", "asynccontextmanager",
        "wraps", "total_ordering", "runtime_checkable", "component", "service",
        "repository", "controller", "autowired", "test", "bean", "injectable",
        "ngmodule", "input", "output", "viewchild", "hostlistener", "mediatype",
        "property", "namespace", "package", "private", "public", "protected",
    }
) | frozenset(t.lower() for t in CODE_AT_TOKENS)

_CODE_HEADER_COMMENT_RE = re.compile(
    r"^([ \t]*(?:#|//+|/\*+|\*|%|--)\s*)"
    r"(?:author|created\s+by|автор(?:ы)?(?:\s+работы)?|выполнил(?:а|и)?|"
    r"разраб\.?|разработал(?:а|и)?|чертил(?:а|и)?|исполнитель|"
    r"студент(?:ка|ки|ы)?|группа|гр\.|фио|контакты?)"
    r"(?:[ \t]*[:\-–—][^\r\n]*|[ \t]+[А-ЯЁA-Z][^\r\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)

_TEX_AUTHOR_RE = re.compile(r"\\(?:author|thanks)\s*\{(?:[^{}]|\{[^{}]*\})*\}", re.IGNORECASE)
_DECORATOR_LINE_RE = re.compile(
    r"^[ \t]*@([A-Za-z_][A-Za-z0-9_.]*)(?:[ \t]*\(|[ \t]*(?:#[^\r\n]*)?$)"
)
_DECORATOR_NEXT_CODE_RE = re.compile(r"^[ \t]*(?:(?:async[ \t]+)?def\b|class\b|@)")
_AT_TAG_RE = re.compile(r"(?<![\w@.])@([A-Za-z_][A-Za-z0-9_]*)\b")
_PY_DOCSTRING_RE = re.compile(r'("""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\')')
_DOCSTRING_STUDENT_LINE_RE = re.compile(
    r"^([ \t]*(?:author|created\s+by|автор(?:ы)?(?:\s+работы)?|выполнил(?:а|и)?|"
    r"разраб\.?|разработал(?:а|и)?|чертил(?:а|и)?|исполнитель|"
    r"студент(?:ка|ки|ы)?|группа|гр\.|фио|контакты?)\b[\s:.\-–—]*)(.*)$",
    re.IGNORECASE,
)


def _repl_header_comment(m: re.Match[str]) -> str:
    line_text = m.group(0)
    prefix = m.group(1)
    if "/*" in prefix and "*/" in line_text[len(prefix) :]:
        end_pos = line_text.find("*/", len(prefix))
        after = line_text[end_pos:]
        return f"{prefix}{REDACTED} {after}"
    return f"{prefix}{REDACTED}"


def _decorator_followed_by_def(lines: list[str], line_idx: int) -> bool:
    for nxt in lines[line_idx + 1 :]:
        stripped = nxt.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return bool(_DECORATOR_NEXT_CODE_RE.match(nxt))
    return False


def _is_preserved_code_at(
    line: str,
    token: str,
    match_start: int,
    match_end: int,
    *,
    lines: list[str] | None = None,
    line_idx: int = 0,
) -> bool:
    low = token.lower()
    if low in _EXTRA_CODE_AT_LOWER or is_code_at_token(low):
        return True
    before = line[:match_start]
    stripped_line = line.lstrip()
    is_comment = stripped_line.startswith(("#", "//", "/*", "*", "%", "--"))
    if not is_comment and before.rstrip().endswith((")", "]")):
        return True
    tail = line[match_end:]
    if tail.startswith((".", "(")):
        return True
    m_dec = _DECORATOR_LINE_RE.match(line)
    if m_dec and m_dec.group(1).split(".")[0].lower() == low:
        if "(" in line[match_end:] or "." in m_dec.group(1):
            return True
        if lines is not None and _decorator_followed_by_def(lines, line_idx):
            return True
    return False


def _sanitize_docstring_block(block: str) -> str:
    quote = block[:3]
    inner = block[3:-3]
    out_lines: list[str] = []
    student_budget = 0
    for line in inner.split("\n"):
        m = _DOCSTRING_STUDENT_LINE_RE.match(line)
        if m:
            lead, rest = m.group(1), m.group(2)
            student_budget = 2
            if rest.strip():
                out_lines.append(f"{lead}{REDACTED}")
            else:
                out_lines.append(line)
            continue
        has_st_ctx = bool(_STUDENT_CONTEXT_RE.search(line)) or student_budget > 0
        if has_st_ctx:
            cleaned = _PERSON_FULL_RE.sub(REDACTED, line)
            cleaned = _PERSON_INITIALS_RE.sub(REDACTED, cleaned)
            cleaned = _SURNAME_AFTER_LABEL_RE.sub(lambda mm: mm.group("lead") + REDACTED, cleaned)
            cleaned = _mask_two_word_and_camel(cleaned, has_student_ctx=True)
            out_lines.append(cleaned)
            student_budget = max(0, student_budget - 1) if line.strip() else student_budget
        else:
            out_lines.append(line)
            if line.strip():
                student_budget = 0
    return f"{quote}" + "\n".join(out_lines) + f"{quote}"


def _docstring_has_student_pii(text: str) -> bool:
    for m in _PY_DOCSTRING_RE.finditer(text):
        inner = m.group(0)[3:-3]
        student_budget = 0
        for line in inner.split("\n"):
            dm = _DOCSTRING_STUDENT_LINE_RE.match(line)
            if dm:
                rest = dm.group(2).strip()
                if rest and rest != REDACTED:
                    return True
                student_budget = 2
                continue
            if (_STUDENT_CONTEXT_RE.search(line) or student_budget > 0) and (
                _PERSON_FULL_RE.search(line)
                or _PERSON_INITIALS_RE.search(line)
                or _SURNAME_AFTER_LABEL_RE.search(line)
                or _mask_two_word_and_camel(line, has_student_ctx=True) != line
            ):
                return True
            if line.strip():
                student_budget = max(0, student_budget - 1)
    return False


def _mask_code_contacts_line(
    line: str,
    *,
    strict: bool = True,
    lines: list[str] | None = None,
    line_idx: int = 0,
) -> str:
    work = _GIT_RE.sub(REDACTED, line)
    work = _TELEGRAM_RE.sub(REDACTED, work)
    work = _SOCIAL_RE.sub(REDACTED, work)

    def _repl_email(m: re.Match[str]) -> str:
        email = m.group(0)
        if not strict and is_official_domain(email.rsplit("@", 1)[-1]):
            return email
        return REDACTED

    work = _EMAIL_RE.sub(_repl_email, work)
    work = _PHONE_RE.sub(REDACTED, work)

    def _repl_at(m: re.Match[str]) -> str:
        token = m.group(1)
        if _is_preserved_code_at(work, token, m.start(), m.end(), lines=lines, line_idx=line_idx):
            return m.group(0)
        return REDACTED

    return _AT_TAG_RE.sub(_repl_at, work)


def sanitize_code_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    strict: bool = True,
    is_tex: bool = False,
) -> str:
    """Точечная санитизация исходного кода: секреты, пути ОС, контакты, шапки-комментарии."""
    if not text:
        return ""
    work = str(text).replace("\r\n", "\n").replace("\r", "\n")
    work = _CODE_HEADER_COMMENT_RE.sub(_repl_header_comment, work)
    work = _PY_DOCSTRING_RE.sub(lambda m: _sanitize_docstring_block(m.group(0)), work)
    if is_tex:
        work = _TEX_AUTHOR_RE.sub(rf"\\author{{{REDACTED}}}", work)

    work = mask_secrets(mask_local_paths(work))
    lines = work.split("\n")
    work = "\n".join(
        _mask_code_contacts_line(line, strict=strict, lines=lines, line_idx=idx)
        for idx, line in enumerate(lines)
    )
    work = _STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, work)
    work = _mask_group_codes(work)
    return _sub_identity(work, owner_login, repo_name)


def residual_code_pii(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    strict: bool = True,
) -> list[str]:
    """Проверяет остаточные явные ПДн/секреты в коде без ложных срабатываний на слова/теги."""
    if not text:
        return []
    hits: list[str] = []
    work = str(text)
    if _LOCAL_PATH_RE.search(work):
        hits.append("local_path")
    if _SECRET_TOKEN_RE.search(work):
        hits.append("secret")
    if _TELEGRAM_RE.search(work):
        hits.append("telegram")
    if _SOCIAL_RE.search(work):
        hits.append("social")
    if _GIT_RE.search(work):
        hits.append("git")
    if _PHONE_RE.search(work):
        hits.append("phone")
    for m in _EMAIL_RE.finditer(work):
        if strict or not is_official_domain(m.group(0).rsplit("@", 1)[-1]):
            hits.append("email")
            break
    if _GROUP_ANY_RE.search(work) or _GROUP_SHORT_DETECT_RE.search(work) or any(
        _looks_like_group_code(m.group(0)) for m in _OCR_GROUP_FUZZY_RE.finditer(work)
    ):
        hits.append("group")
    if _STUDENT_ID_RE.search(work):
        hits.append("student_id")
    if _docstring_has_student_pii(work):
        hits.append("person")
    lines = work.split("\n")
    for idx, line in enumerate(lines):
        if "person" not in hits and _CODE_HEADER_COMMENT_RE.match(line):
            hits.append("person")
        for m in _AT_TAG_RE.finditer(line):
            if not _is_preserved_code_at(line, m.group(1), m.start(), m.end(), lines=lines, line_idx=idx):
                if _NICK_RE.match(m.group(0)) and "nick" not in hits:
                    hits.append("nick")
                    break
        if "person" in hits and "nick" in hits:
            break
    for token, cat in ((owner_login, "owner_login"), (repo_name, "repo_name")):
        val = (token or "").strip()
        if len(val) >= 3 and re.search(rf"(?<![\w\-]){re.escape(val)}(?![\w\-])", work, re.IGNORECASE):
            hits.append(cat)
    return hits


__all__ = ["residual_code_pii", "sanitize_code_text"]
