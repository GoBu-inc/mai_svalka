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
    _HISTORICAL_PERSONS,
    _NICK_RE,
    _PHONE_RE,
    _STUDENT_ID_RE,
    _TEACHER_LINE_RE,
    _TELEGRAM_RE,
    _is_protected_scientist_token,
    is_official_domain,
    residual_pii as _core_residual_pii,
    sanitize_text as _core_sanitize_text,
    sanitize_title as _core_sanitize_title,
)
from mai_common.privacy_core.names_dict import (
    _is_historical_initials_text,
    _is_in_student_clause,
    _teacher_matches,
)
from mai_common.privacy_core.public_contacts import (
    _split_teacher_line,
    split_multicolumn_student_teacher,
)
from mai_common.privacy_core.scientists import (
    _TOKEN_SPAN_RE,
    _is_non_surname_word,
    _is_protected_historical_token,
    _norm_ru,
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
_SUPPORTS_PROTECTED_TEACHERS = "protected_teachers" in _CORE_SANITIZE_PARAMS
_RESIDUAL_SUPPORTS_BODY_MODE = "body_mode" in _CORE_RESIDUAL_PARAMS
_RESIDUAL_SUPPORTS_CONTEXT = "context" in _CORE_RESIDUAL_PARAMS
_RESIDUAL_SUPPORTS_PROTECTED_TEACHERS = "protected_teachers" in _CORE_RESIDUAL_PARAMS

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
    rf"(?<![0-9A-Za-zА-Яа-яЁё])[А-ЯЁ][а-яё\-]{{1,20}}[ \t]+{_OCR_INIT_CHAR}\.[ \t]*{_OCR_INIT_CHAR}\.?(?![0-9A-Za-zА-Яа-яЁё])"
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


def _default_teacher_index() -> object:
    """Возвращает закэшированный `TeacherNameIndex` (без сбоев при отсутствии БД)."""
    try:
        from ..teacher_name_index import get_teacher_name_index

        return get_teacher_name_index()
    except Exception:  # noqa: BLE001
        return None


def _resolve_sanitize_context(
    *,
    body_mode: bool = True,
    page_index: int = 0,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> tuple[SanitizeContext, object]:
    teachers = (
        protected_teachers
        if protected_teachers is not None
        else (getattr(context, "protected_teachers", None) if context is not None else None)
    )
    if teachers is None:
        teachers = _default_teacher_index()
    if context is not None:
        if getattr(context, "protected_teachers", None) is None and teachers is not None and hasattr(context, "protected_teachers"):
            context.protected_teachers = teachers
        return context, teachers
    return SanitizeContext(body_mode=body_mode, page_index=page_index, protected_teachers=teachers), teachers


def _call_core_sanitize(
    work: str,
    *,
    owner_login: str,
    repo_name: str,
    body_mode: bool,
    context: SanitizeContext | None,
    protected_teachers: object = None,
) -> str:
    kwargs: dict[str, Any] = {"owner_login": owner_login, "repo_name": repo_name, "strict": True}
    if _SUPPORTS_BODY_MODE:
        kwargs["body_mode"] = body_mode
    if _SUPPORTS_CONTEXT and context is not None:
        kwargs["context"] = context
    if _SUPPORTS_PROTECTED_TEACHERS and protected_teachers is not None:
        kwargs["protected_teachers"] = protected_teachers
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


def _should_preserve_ocr_initials_match(
    line: str,
    match: re.Match[str],
    *,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> bool:
    """True, если `Фамилия И.О.` — защищённый учёный/историческая персона или преподаватель."""
    chunk = match.group(0)
    if _is_in_student_clause(line, match.start(), match.end()):
        return False
    in_student_budget = context is not None and context.student_budget > 0
    teachers = (
        protected_teachers
        if protected_teachers is not None
        else (getattr(context, "protected_teachers", None) if context is not None else None)
    )
    if not in_student_budget and _teacher_matches(teachers, chunk):
        return True
    if _is_historical_initials_text(chunk, has_student_ctx=False, line_prefix=line[: match.start()]):
        return True
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(line)]
    has_prev_sci = bool(context is not None and getattr(context, "science_context_budget", 0) > 0)
    for idx, (tok, ts, te) in enumerate(tokens):
        if ts >= match.end() or te <= match.start():
            continue
        if len(tok.rstrip(".")) <= 2:
            continue
        if _norm_ru(tok) in _HISTORICAL_PERSONS or _is_non_surname_word(tok):
            return True
        if _is_protected_scientist_token(
            line, tokens, idx, has_student_ctx=False, has_prev_science_ctx=has_prev_sci
        ):
            return True
        if _is_protected_historical_token(line, tokens, idx, has_student_ctx=False):
            return True
    return False


def _mask_ocr_initials_in_segment(
    segment: str,
    *,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> str:
    def _repl(m: re.Match[str]) -> str:
        if _should_preserve_ocr_initials_match(
            segment, m, context=context, protected_teachers=protected_teachers
        ):
            return m.group(0)
        return REDACTED

    cleaned = _PERSON_INITIALS_OCR_RE.sub(_repl, segment)
    return _PERSON_INITIALS_OCR_REV_RE.sub(_repl, cleaned)


def _mask_ocr_latin_initials_if_needed(
    text: str,
    *,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> str:
    if not text:
        return text
    out_lines: list[str] = []
    for line in text.split("\n"):
        multicol = split_multicolumn_student_teacher(line)
        if multicol is not None:
            left_s, sep, right_t = multicol
            cleaned_left = _mask_ocr_initials_in_segment(
                left_s, context=context, protected_teachers=protected_teachers
            )
            head, tail = _split_teacher_line(right_t)
            cleaned_tail = (
                _mask_ocr_initials_in_segment(tail, context=context, protected_teachers=protected_teachers)
                if tail
                else ""
            )
            out_lines.append(cleaned_left + sep + head + cleaned_tail)
            continue
        if _TEACHER_LINE_RE.match(line):
            head, tail = _split_teacher_line(line)
            cleaned_tail = (
                _mask_ocr_initials_in_segment(tail, context=context, protected_teachers=protected_teachers)
                if tail
                else ""
            )
            out_lines.append(head + cleaned_tail)
            continue
        if context is not None and (context.teacher_budget > 0 or context.in_bibliography):
            out_lines.append(line)
            continue
        out_lines.append(
            _mask_ocr_initials_in_segment(line, context=context, protected_teachers=protected_teachers)
        )
    return "\n".join(out_lines)


def _sanitize_text_strict(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    preserve_code_at: bool = False,
    body_mode: bool = True,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> str:
    if not text:
        return ""
    eff_ctx, eff_teachers = _resolve_sanitize_context(
        body_mode=body_mode, context=context, protected_teachers=protected_teachers
    )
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
        context=eff_ctx,
        protected_teachers=eff_teachers,
    )
    cleaned = _mask_ocr_latin_initials_if_needed(
        cleaned, context=eff_ctx, protected_teachers=eff_teachers
    )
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
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> list[str]:
    if not text:
        return []
    eff_ctx, eff_teachers = _resolve_sanitize_context(
        body_mode=body_mode, context=context, protected_teachers=protected_teachers
    )
    work = _strip_code_at_false_positives(text) if preserve_code_at else text
    res_kwargs: dict[str, Any] = {}
    if _RESIDUAL_SUPPORTS_BODY_MODE:
        res_kwargs["body_mode"] = body_mode
    if _RESIDUAL_SUPPORTS_CONTEXT and eff_ctx is not None:
        res_kwargs["context"] = eff_ctx
    if _RESIDUAL_SUPPORTS_PROTECTED_TEACHERS and eff_teachers is not None:
        res_kwargs["protected_teachers"] = eff_teachers
    issues = list(_core_residual_pii(work, **res_kwargs))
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
        multicol = split_multicolumn_student_teacher(line)
        check_segments: list[str]
        if multicol is not None:
            left_s, _sep, right_t = multicol
            _head, t_tail = _split_teacher_line(right_t)
            check_segments = [left_s] + ([t_tail] if t_tail else [])
        elif _TEACHER_LINE_RE.match(line):
            _head, t_tail = _split_teacher_line(line)
            has_inline = bool(_PERSON_INITIALS_OCR_RE.search(_head) or _PERSON_INITIALS_OCR_REV_RE.search(_head))
            teacher_budget = 0 if (has_inline or t_tail) else 2
            check_segments = [t_tail] if t_tail else []
        else:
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
            check_segments = [line]

        found_ocr_person = False
        for seg in check_segments:
            for pat in (_PERSON_INITIALS_OCR_RE, _PERSON_INITIALS_OCR_REV_RE):
                for m in pat.finditer(seg):
                    if not _should_preserve_ocr_initials_match(
                        seg, m, protected_teachers=eff_teachers
                    ):
                        found_ocr_person = True
                        break
                if found_ocr_person:
                    break
            if found_ocr_person:
                break
        if found_ocr_person and "person" not in issues:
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
        has_non_code_nick = any(
            (m.group(0).lstrip("@").lower() not in _ALL_CODE_AT_LOWER)
            and (m.group(0).lstrip("@").lower().split("_")[0] not in _ALL_CODE_AT_LOWER)
            for m in _NICK_RE.finditer(tok)
        )
        if (
            _EMAIL_RE.search(tok)
            or _TELEGRAM_RE.search(tok)
            or _LOCAL_PATH_RE.search(tok)
            or _SECRET_TOKEN_RE.search(tok)
            or _ANY_URL_RE.search(tok)
            or _PHONE_RE.search(tok)
            or has_non_code_nick
            or _STUDENT_ID_RE.search(tok)
            or (ocr_fuzzy and _OCR_GROUP_FUZZY_RE.search(tok) and _looks_like_group_code(tok))
        ):
            bad_indices.add(idx)
    return sorted(bad_indices)
