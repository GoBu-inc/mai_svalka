"""Текстовый щит `BinarySanitizer`: ПДн, пути, секреты, OCR-инициалы и токены закраски (Фаза F.2)."""
from __future__ import annotations

import difflib
import inspect
import re
from dataclasses import dataclass
from typing import Any

import mai_common.privacy_core as _privacy_core
from mai_common.privacy_core import (
    CODE_AT_TOKENS,
    OFFICIAL_DOMAINS,
    REDACTED,
    _ANY_URL_RE,
    _EMAIL_RE,
    _GROUP_ANY_RE,
    _GROUP_SHORT_DETECT_RE,
    _NICK_RE,
    _PHONE_RE,
    _STUDENT_ID_RE,
    _TEACHER_LINE_RE,
    _TELEGRAM_RE,
    is_official_domain,
    residual_pii as _core_residual_pii,
    sanitize_text as _core_sanitize_text,
    sanitize_title as _core_sanitize_title,
)

if hasattr(_privacy_core, "SanitizeContext"):
    SanitizeContext = _privacy_core.SanitizeContext
else:
    @dataclass
    class SanitizeContext:  # type: ignore[no-redef]
        teacher_budget: int = 0
        student_budget: int = 0
        in_bibliography: bool = False
        page_index: int = 0
        body_mode: bool = False


_CORE_SANITIZE_PARAMS = inspect.signature(_core_sanitize_text).parameters
_CORE_RESIDUAL_PARAMS = inspect.signature(_core_residual_pii).parameters
_SUPPORTS_BODY_MODE = "body_mode" in _CORE_SANITIZE_PARAMS
_SUPPORTS_CONTEXT = "context" in _CORE_SANITIZE_PARAMS
_RESIDUAL_SUPPORTS_BODY_MODE = "body_mode" in _CORE_RESIDUAL_PARAMS

_LOCAL_PATH_RE = re.compile(
    r"(?:file:///+(?:[A-Za-z]:[/\\])?(?:Users|home|mnt/[a-z]/Users)[/\\][^\s\"'<>)\],;]*"
    r"|[A-Za-z]:[/\\]Users[/\\][^\s\"'<>)\],;]*"
    r"|/mnt/[a-z]/Users/[^\s\"'<>)\],;]*"
    r"|/Users/[^\s\"'<>)\],;]*"
    r"|/home/[^\s\"'<>)\],;]*"
    r"|[a-z0-9._-]+@[a-z0-9._-]+:(?:~(?:/[^\s$#]*)?|/[^\s$#]*)[$#])",
    re.IGNORECASE,
)

_SECRET_TOKEN_RE = re.compile(
    r"(?i)(?P<prefix>(?:api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|bot_token)"
    r"\s*[:=]\s*)(?P<quote>['\"])(?P<secret>[A-Za-z0-9_\-./+=]{12,128})(?P=quote)"
    r"|\b(?:sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|xox[baprs]-[A-Za-z0-9-]{20,}|AIza[0-9A-Za-z\-_]{35})\b"
    r"|\bBearer\s+[A-Za-z0-9\-._~+/]{12,}=*"
)

_LEADING_NOISE_BEFORE_CAP_RE = re.compile(r"(?:^|(?<=\s))(_+|\d{1,3})(?=[А-ЯЁ][а-яё]{2,})")

_OCR_INIT_CHAR = r"[А-ЯЁABCEHKMOPTX]"
_PERSON_INITIALS_OCR_RE = re.compile(
    rf"(?<![0-9A-Za-zА-Яа-яЁё])[А-ЯЁ][а-яё\-]{{1,20}}\s+{_OCR_INIT_CHAR}\.\s*(?:{_OCR_INIT_CHAR}\.?)?"
)
_PERSON_INITIALS_OCR_REV_RE = re.compile(
    rf"(?<![0-9A-Za-zА-Яа-яЁё]){_OCR_INIT_CHAR}\.\s*{_OCR_INIT_CHAR}\.\s*[А-ЯЁ][а-яё\-]{{2,20}}(?![0-9A-Za-zА-Яа-яЁё])"
)

_OCR_GROUP_FUZZY_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])(?:"
    r"[МMТTНH][0-9ОOоЗ3]{1,2}[ОOо0ВBвЗ3](?:[-–—]|\s+)\d{2,3}(?:\.\d{1,2})?"
    r"\.?[А-ЯЁA-Zа-яё0-9]{0,4}(?:(?:[-–—]|\s+)\d{2,4})?"
    r"|(?:1[0-2]|[1-9]0?)[-–—\s]+\d{3}[А-ЯЁA-Z]{1,3}[-–—\s]+\d{2}"
    r"|\d{3}[-–—]\d{3}\s+[0-9А-ЯЁA-Z]{1,3}[-–—]\d{2}"
    r")(?![0-9A-Za-zА-Яа-яЁё])"
)

_CODE_AT_RE = re.compile(r"(?<![\w@.])@([A-Za-z][A-Za-z0-9_]*)\b")

_EXTRA_CODE_AT_TOKENS = frozenset(
    {
        "dataclass", "property", "staticmethod", "classmethod", "abstractmethod",
        "override", "overload", "lru_cache", "pytest", "fixture", "mark", "router",
        "app", "celery_app", "validator", "field_validator", "model_validator",
        "cached_property", "contextmanager", "asynccontextmanager", "wraps",
        "total_ordering", "final", "runtime_checkable", "SuppressWarnings",
        "Override", "Deprecated", "Component", "Service", "Repository",
        "Controller", "Autowired", "Test", "Bean",
    }
)
_ALL_CODE_AT_LOWER = frozenset(
    {t.lower() for t in CODE_AT_TOKENS} | {t.lower() for t in _EXTRA_CODE_AT_TOKENS}
)


def _mask_local_paths(text: str) -> tuple[str, int]:
    count = 0

    def _repl(_m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return REDACTED

    out = _LOCAL_PATH_RE.sub(_repl, text)
    core_fn = getattr(_privacy_core, "mask_local_paths", None)
    if callable(core_fn):
        out2 = core_fn(out)
        if out2 != out:
            count += 1
            out = out2
    return out, count


def _mask_secrets(text: str) -> tuple[str, int]:
    count = 0

    def _repl(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if m.group("prefix") is not None:
            q = m.group("quote")
            return f"{m.group('prefix')}{q}{REDACTED}{q}"
        if m.group(0).lower().startswith("bearer "):
            return f"Bearer {REDACTED}"
        return REDACTED

    out = _SECRET_TOKEN_RE.sub(_repl, text)
    core_fn = getattr(_privacy_core, "mask_secrets", None)
    if callable(core_fn):
        out2 = core_fn(out)
        if out2 != out:
            count += 1
            out = out2
    return out, count


def _strip_code_at_false_positives(text: str) -> str:
    """Временно заменяет `@param`/`@dataclass` и т.п., чтобы `_NICK_RE` не считал их ПДн."""

    def _repl(match: re.Match[str]) -> str:
        token = match.group(1)
        return f"__AT_TOK_{token}__" if token.lower() in _ALL_CODE_AT_LOWER else match.group(0)

    return _CODE_AT_RE.sub(_repl, text)


def _restore_code_at_tokens(text: str) -> str:
    return re.sub(r"__AT_TOK_([A-Za-z][A-Za-z0-9_]*)__", r"@\1", text)


def _call_core_sanitize(
    work: str,
    *,
    owner_login: str,
    repo_name: str,
    body_mode: bool,
    context: SanitizeContext | None,
) -> str:
    kwargs: dict[str, Any] = {"owner_login": owner_login, "repo_name": repo_name, "strict": True}
    if _SUPPORTS_BODY_MODE:
        kwargs["body_mode"] = body_mode
    if _SUPPORTS_CONTEXT and context is not None:
        kwargs["context"] = context
    return _core_sanitize_text(work, **kwargs)


def _split_leading_noise(text: str) -> tuple[str, list[tuple[str, str]]]:
    pairs: list[tuple[str, str]] = []

    def _repl(m: re.Match[str]) -> str:
        noise = m.group(1)
        tail = text[m.end() :]
        word_m = re.match(r"[А-ЯЁ][а-яё\-]{2,24}", tail)
        if word_m:
            pairs.append((noise, word_m.group(0)))
        return f"{noise} "

    return _LEADING_NOISE_BEFORE_CAP_RE.sub(_repl, text), pairs


def _restore_unredacted_noise(text: str, pairs: list[tuple[str, str]]) -> str:
    out = text
    for noise, word in pairs:
        out = out.replace(f"{noise} {REDACTED}", REDACTED)
        out = out.replace(f"{noise} {word}", f"{noise}{word}")
    return out


def _mask_ocr_latin_initials_if_needed(text: str, *, context: SanitizeContext | None) -> str:
    if not text:
        return text
    out_lines: list[str] = []
    for line in text.split("\n"):
        if _TEACHER_LINE_RE.match(line):
            out_lines.append(line)
            continue
        if context is not None and (context.teacher_budget > 0 or context.in_bibliography):
            out_lines.append(line)
            continue
        cleaned = _PERSON_INITIALS_OCR_RE.sub(REDACTED, line)
        cleaned = _PERSON_INITIALS_OCR_REV_RE.sub(REDACTED, cleaned)
        out_lines.append(cleaned)
    return "\n".join(out_lines)


def _sanitize_text_strict(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    preserve_code_at: bool = False,
    body_mode: bool = True,
    context: SanitizeContext | None = None,
) -> str:
    if not text:
        return ""
    work, _ = _mask_local_paths(text)
    work, _ = _mask_secrets(work)
    if preserve_code_at:
        work = _strip_code_at_false_positives(work)
    work, noise_pairs = _split_leading_noise(work)
    cleaned = _call_core_sanitize(
        work,
        owner_login=owner_login,
        repo_name=repo_name,
        body_mode=body_mode,
        context=context,
    )
    cleaned = _mask_ocr_latin_initials_if_needed(cleaned, context=context)
    if noise_pairs:
        cleaned = _restore_unredacted_noise(cleaned, noise_pairs)
    if preserve_code_at:
        cleaned = _restore_code_at_tokens(cleaned)
    return cleaned


def _looks_like_group_code(token: str) -> bool:
    t = str(token or "").strip()
    if not t:
        return False
    if _GROUP_ANY_RE.search(t) or _GROUP_SHORT_DETECT_RE.search(t):
        return True
    if _OCR_GROUP_FUZZY_RE.search(t):
        return True
    norm = (
        t.upper()
        .replace("O", "О")
        .replace("0", "О")
        .replace("З", "3")
        .replace("H", "Н")
        .replace("В", "B")
    )
    return bool(re.search(r"^[МMТTН][1-9О0]{1,2}[ОOB][-–—\s]+\d{2,3}", norm))


def _detect_residual_pii(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    preserve_code_at: bool = False,
    check_ocr_fuzzy: bool = False,
    body_mode: bool = True,
) -> list[str]:
    if not text:
        return []
    work = _strip_code_at_false_positives(text) if preserve_code_at else text
    if _RESIDUAL_SUPPORTS_BODY_MODE:
        issues = list(_core_residual_pii(work, body_mode=body_mode))
    else:
        issues = list(_core_residual_pii(work))
    if _LOCAL_PATH_RE.search(work) and "local_path" not in issues:
        issues.append("local_path")
    if _SECRET_TOKEN_RE.search(work) and "secret" not in issues:
        issues.append("secret")
    if owner_login and len(owner_login.strip()) >= 3:
        pat = re.compile(re.escape(owner_login.strip()), re.IGNORECASE)
        if pat.search(work) and "owner_login" not in issues:
            issues.append("owner_login")
    if repo_name and len(repo_name.strip()) >= 4:
        pat = re.compile(re.escape(repo_name.strip()), re.IGNORECASE)
        if pat.search(work) and "repo_name" not in issues:
            issues.append("repo_name")
    _BIBLIO_START_RE = getattr(
        _privacy_core,
        "_BIBLIO_START_RE",
        re.compile(
            r"^(?:список\s+(?:литературы|источников)|библиографическ\w+\s+список|источники|литература)\s*[:.]?$",
            re.IGNORECASE,
        ),
    )
    _STUDENT_CTX_RE = getattr(
        _privacy_core,
        "_STUDENT_CONTEXT_RE",
        re.compile(
            r"(?i)(?:студент\w*|обучающ\w*|выполнил\w*|подпис\w*|фамили\w*|групп\w*|(?<![а-яёa-z])гр\.)"
        ),
    )
    teacher_budget = 0
    in_biblio = False
    for line in work.split("\n"):
        stripped = line.strip()
        if _BIBLIO_START_RE.match(stripped):
            in_biblio = True
            teacher_budget = 0
            continue
        if _TEACHER_LINE_RE.match(line):
            has_inline = bool(_PERSON_INITIALS_OCR_RE.search(line) or _PERSON_INITIALS_OCR_REV_RE.search(line))
            teacher_budget = 0 if has_inline else 2
            continue
        if teacher_budget > 0:
            if not stripped:
                continue
            if _STUDENT_CTX_RE.search(line):
                teacher_budget = 0
            elif _PERSON_INITIALS_OCR_RE.search(stripped) or _PERSON_INITIALS_OCR_REV_RE.search(stripped):
                teacher_budget -= 1
                continue
            else:
                teacher_budget = 0
        if in_biblio and not _STUDENT_CTX_RE.search(line):
            continue
        if (
            (_PERSON_INITIALS_OCR_RE.search(line) or _PERSON_INITIALS_OCR_REV_RE.search(line))
            and "person" not in issues
        ):
            issues.append("person")
            break
    if check_ocr_fuzzy:
        for match in _OCR_GROUP_FUZZY_RE.finditer(work):
            if _looks_like_group_code(match.group(0)) and "group_ocr" not in issues:
                issues.append("group_ocr")
                break
    return issues


def _is_official_url(url: str) -> bool:
    low = str(url or "").lower()
    if low.startswith("#") or low.startswith("mailto:"):
        if low.startswith("mailto:"):
            domain = low.split("@", 1)[-1].split("?", 1)[0]
            return is_official_domain(domain)
        return True
    m = re.match(r"https?://([^/:\s?]+)", low)
    if not m:
        return False
    host = m.group(1)
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS)


def _find_changed_token_indices(
    orig_tokens: list[str],
    sanitized_text: str,
    *,
    ocr_fuzzy: bool = False,
) -> list[int]:
    if not orig_tokens:
        return []
    new_tokens = sanitized_text.split()
    bad_indices: set[int] = set()
    if orig_tokens != new_tokens:
        matcher = difflib.SequenceMatcher(None, orig_tokens, new_tokens)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if tag in ("replace", "delete"):
                for idx in range(i1, i2):
                    bad_indices.add(idx)
            if j1 == j2 and i1 == i2:
                continue
        # Снимаем ложную пометку только если склеенный префикс (`1Введение`) был разбит без замены на ПДн.
        for idx in list(bad_indices):
            tok = orig_tokens[idx]
            m_noise = _LEADING_NOISE_BEFORE_CAP_RE.match(tok)
            if m_noise:
                split_pair = [m_noise.group(1), tok[m_noise.end() :]]
                if any(new_tokens[j : j + 2] == split_pair for j in range(max(0, len(new_tokens) - 1))):
                    bad_indices.discard(idx)
    for idx, tok in enumerate(orig_tokens):
        if (
            _EMAIL_RE.search(tok)
            or _TELEGRAM_RE.search(tok)
            or _LOCAL_PATH_RE.search(tok)
            or _SECRET_TOKEN_RE.search(tok)
            or _ANY_URL_RE.search(tok)
            or _PHONE_RE.search(tok)
            or _NICK_RE.search(tok)
            or _STUDENT_ID_RE.search(tok)
            or (ocr_fuzzy and _OCR_GROUP_FUZZY_RE.search(tok) and _looks_like_group_code(tok))
        ):
            bad_indices.add(idx)
    return sorted(bad_indices)
