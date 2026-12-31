"""Текстовый санитайзер ПДн с контекстным окном (`SanitizeContext`, `TextSanitizer`)."""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import patterns as _p
from .names_dict import (
    _FIRST_NAMES,
    _has_surname_suffix,
    _is_camel_case_person,
    _is_historical_initials_text,
    _is_in_student_clause,
    _is_likely_anthroponym,
    _is_two_word_person,
    _is_valid_person_full,
    _mask_colon_student_surnames,
    _mask_persons,
    _mask_two_word_and_camel,
    _normalize_leading_noise_for_fio,
    _replace_person_full,
    _teacher_matches,
)
from .patterns import REDACTED, _mask_group_codes, mask_local_paths, mask_secrets
from .public_contacts import (
    _line_is_student_identity,
    _mask_inline_student_signatures,
    _mask_links_and_contacts,
    _redact_names_after_labels,
    _split_teacher_line,
    _student_signature_line,
    _sub_identity,
    is_code_at_token,
    looks_like_person,
    sanitize_student_pii,
    split_multicolumn_student_teacher,
)
from .scientists import (
    _TOKEN_SPAN_RE,
    _is_hyphen_eponym,
    _is_non_surname_word,
    _is_protected_historical_token,
    _is_protected_scientist_token,
    _line_has_science_head,
    _norm_ru,
)

_FORMULA_OR_LATIN_RE = re.compile(r"(?:[=≈%$]|(?<![A-Za-z])[A-Z][A-Za-z]{1,6}(?![A-Za-z]))")
_NUMBERED_ROSTER_RE = re.compile(r"^\s*\d{1,3}(?:[.)]\s*|\s*)[А-ЯЁ][а-яё\-]{2,}")


@dataclass
class SanitizeContext:
    """Многострочный контекст санитизации страницы/документа."""

    teacher_budget: int = 0
    student_budget: int = 0
    in_bibliography: bool = False
    page_index: int = 0
    body_mode: bool = False
    science_context_budget: int = 0
    protected_teachers: object = None


def _is_biblio_line(line: str, ctx: SanitizeContext | None) -> bool:
    if ctx is None or not ctx.body_mode:
        return False
    if ctx.student_budget > 0 or _p._STUDENT_CONTEXT_RE.search(line):
        return False
    if ctx.in_bibliography:
        return True
    return bool(ctx.page_index >= 2 and _p._GOST_LINE_RE.search(line))


def _is_surname_line(
    line: str,
    *,
    body_mode: bool = False,
    ctx: SanitizeContext | None = None,
) -> bool:
    """Строка целиком — фамилия (или «Фамилия И.О.») на титульнике/в подписи."""
    raw = (line or "").strip()
    if _p._TEACHER_LINE_RE.match(raw):
        return False
    effective_body = body_mode or bool(ctx and ctx.body_mode)
    if _is_biblio_line(raw, ctx):
        return False

    norm_raw = _p._LEADING_NOISE_BEFORE_CAP_RE.sub(" ", raw).strip()
    text_value = norm_raw.strip(".,;:()[]«»\"'")
    if not text_value or len(text_value) > 40:
        return False
    has_line_student_ctx = bool(_p._STUDENT_CONTEXT_RE.search(text_value))
    has_student_ctx = has_line_student_ctx or bool(ctx and ctx.student_budget > 0)
    protected_teachers = ctx.protected_teachers if ctx else None
    has_prev_science = bool(ctx and ctx.science_context_budget > 0)
    if not has_student_ctx and _teacher_matches(protected_teachers, text_value):
        return False
    if _p._PERSON_INITIALS_RE.fullmatch(text_value):
        return not _is_historical_initials_text(text_value, has_student_ctx=has_line_student_ctx)
    if _p._PERSON_FULL_RE.fullmatch(text_value):
        return _is_valid_person_full(text_value.split())

    tokens_raw = text_value.split()
    if not 1 <= len(tokens_raw) <= 3:
        return False
    if len(tokens_raw) == 2 and _is_two_word_person(tokens_raw[0], tokens_raw[1]):
        return True
    if len(tokens_raw) == 1 and _is_camel_case_person(tokens_raw[0]):
        return True

    token_spans = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(text_value)]

    if not has_line_student_ctx:
        for idx, (tok, _s, _e) in enumerate(token_spans):
            if _is_protected_historical_token(text_value, token_spans, idx, has_student_ctx=False):
                return False

    for token in tokens_raw:
        core = token.rstrip(".")
        if _p._PERSON_INITIALS_RE.fullmatch(core):
            continue
        if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{2,19}", core):
            return False

    if not has_line_student_ctx:
        if len(tokens_raw) == 1:
            single_core = tokens_raw[0].rstrip(".")
            if _is_non_surname_word(single_core):
                return False
            norm_single = _norm_ru(single_core)
            if _is_hyphen_eponym(norm_single) and not _p._KNOWN_LEAKED_SURNAMES_RE.fullmatch(single_core):
                return False
            if token_spans and (
                _is_protected_scientist_token(
                    text_value, token_spans, 0, has_student_ctx=False, has_prev_science_ctx=has_prev_science
                )
                or _is_protected_historical_token(text_value, token_spans, 0, has_student_ctx=False)
            ):
                return False
            is_numbered = bool(_NUMBERED_ROSTER_RE.match(raw))
            if not (
                is_numbered
                or _p._KNOWN_LEAKED_SURNAMES_RE.fullmatch(single_core)
                or _has_surname_suffix(single_core)
                or norm_single in _FIRST_NAMES
            ):
                return False
        else:
            all_safe = True
            has_science_or_keep = False
            for idx, (tok, _s, _e) in enumerate(token_spans):
                if _is_non_surname_word(tok):
                    has_science_or_keep = True
                    continue
                if _is_protected_scientist_token(
                    text_value, token_spans, idx, has_student_ctx=False, has_prev_science_ctx=has_prev_science
                ):
                    has_science_or_keep = True
                    continue
                if _is_protected_historical_token(text_value, token_spans, idx, has_student_ctx=False):
                    has_science_or_keep = True
                    continue
                all_safe = False
                break
            if all_safe and has_science_or_keep:
                return False
            if effective_body and not _NUMBERED_ROSTER_RE.match(raw):
                return False

    return not any(_is_non_surname_word(t.rstrip(".")) for t in tokens_raw)


def _strip_lone_surnames(
    text: str,
    *,
    body_mode: bool = False,
    ctx: SanitizeContext | None = None,
) -> str:
    """Убирает одиночные фамилии с учётом морфологии, учёных, истории и `body_mode`."""
    value = str(text or "")
    if not value:
        return ""
    effective_body = body_mode or bool(ctx and ctx.body_mode)
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(value)]
    if not tokens:
        return value

    has_line_student_ctx = bool(_p._STUDENT_CONTEXT_RE.search(value))
    has_student_ctx = has_line_student_ctx or bool(ctx and ctx.student_budget > 0)
    is_numbered = bool(_NUMBERED_ROSTER_RE.match(value))
    no_roman = re.sub(r"\b(?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)\b", "", value)
    has_formula = bool(_FORMULA_OR_LATIN_RE.search(no_roman))
    replacements: list[tuple[int, int]] = []
    skip_idx: set[int] = set()

    for idx, (word, start, end) in enumerate(tokens):
        if idx in skip_idx:
            continue
        num_split = re.fullmatch(r"(\d{1,3})([А-ЯЁ][а-яё\-]{2,20})", word)
        if num_split and idx == 0 and is_numbered:
            if not _is_non_surname_word(num_split.group(2)):
                replacements.append((start, end))
            continue
        if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{2,25}", word):
            continue
        if start > 0 and (value[start - 1].isalpha() or value[start - 1] in "_-"):
            continue
        if end < len(value) and (value[end].isalpha() or value[end] in "_-"):
            continue
        if _p._KNOWN_LEAKED_SURNAMES_RE.fullmatch(word):
            replacements.append((start, end))
            continue
        if _is_non_surname_word(word):
            continue
        scientist_ctx = has_line_student_ctx
        has_prev_science = bool(ctx and ctx.science_context_budget > 0)
        if _is_protected_scientist_token(
            value, tokens, idx, has_student_ctx=scientist_ctx, has_prev_science_ctx=has_prev_science
        ):
            continue
        if _is_protected_historical_token(value, tokens, idx, has_student_ctx=scientist_ctx):
            continue
        if idx + 2 < len(tokens) and _norm_ru(tokens[idx + 1][0]) == "и":
            w2, s2, e2 = tokens[idx + 2]
            if _is_likely_anthroponym(word) and _is_likely_anthroponym(w2):
                replacements.extend(((start, end), (s2, e2)))
                skip_idx.update({idx + 1, idx + 2})
                continue
        after = value[end:]
        if not (is_numbered and _has_surname_suffix(word)):
            if (after.startswith(" ") or after.startswith("\t")) and re.match(r"^[ \t]+(?:[а-яё]+|\()", after):
                continue
        if effective_body:
            if has_line_student_ctx or is_numbered:
                replacements.append((start, end))
            elif ctx and ctx.student_budget > 0 and (_has_surname_suffix(word) or len(tokens) <= 2):
                replacements.append((start, end))
            elif len(tokens) <= 3 and not has_formula and _has_surname_suffix(word):
                replacements.append((start, end))
            continue
        if idx == 0 and not has_line_student_ctx and not is_numbered:
            if not (
                _has_surname_suffix(word)
                or _norm_ru(word) in _FIRST_NAMES
                or bool(_p._KNOWN_LEAKED_SURNAMES_RE.fullmatch(word))
            ):
                continue
        replacements.append((start, end))

    if not replacements:
        return value
    pieces: list[str] = []
    cursor = 0
    for start, end in sorted(set(replacements)):
        if start < cursor:
            continue
        pieces.extend((value[cursor:start], " "))
        cursor = end
    pieces.append(value[cursor:])
    return "".join(pieces)


def _has_non_code_nick(text: str) -> bool:
    return any(not is_code_at_token(m.group(0)[1:]) for m in _p._NICK_RE.finditer(text))


def _has_strict_pii_marker(line: str, *, protected_teachers: object = None) -> bool:
    for pattern in _p._PII_MARKERS:
        if pattern is _p._PERSON_INITIALS_RE:
            for m in pattern.finditer(line):
                chunk = m.group(0)
                in_st = _is_in_student_clause(line, m.start(), m.end())
                if not in_st and _teacher_matches(protected_teachers, chunk):
                    continue
                if not _is_historical_initials_text(chunk, has_student_ctx=in_st, line_prefix=line[: m.start()]):
                    return True
        elif pattern is _p._NICK_RE:
            if _has_non_code_nick(line):
                return True
        elif pattern.search(line):
            return True
    return False


def _strict_pass(
    text: str,
    *,
    skip_indices: set[int] | None = None,
    protected_teachers: object = None,
) -> str:
    """Второй проход: строки с остаточными ПДн гасятся целиком (с CORE-103 сегментацией)."""
    result: list[str] = []
    protected = skip_indices or set()
    for idx, line in enumerate(text.split("\n")):
        if idx in protected:
            result.append(line)
            continue
        multicol = split_multicolumn_student_teacher(line)
        if multicol is not None:
            left_s, sep, right_t = multicol
            cleaned_left = REDACTED if _has_strict_pii_marker(left_s, protected_teachers=protected_teachers) else left_s
            head, tail = _split_teacher_line(right_t)
            cleaned_head = _p._STUDENT_ID_RE.sub(
                lambda m: m.group("lead") + REDACTED,
                _mask_group_codes(_mask_links_and_contacts(head)),
            )
            cleaned_tail = (
                (REDACTED if _has_strict_pii_marker(tail, protected_teachers=protected_teachers) else tail)
                if tail
                else ""
            )
            result.append(cleaned_left + sep + cleaned_head + cleaned_tail)
            continue
        if _p._TEACHER_LINE_RE.match(line):
            head, tail = _split_teacher_line(line)
            cleaned_head = _p._STUDENT_ID_RE.sub(
                lambda m: m.group("lead") + REDACTED,
                _mask_group_codes(_mask_links_and_contacts(head)),
            )
            cleaned_tail = (
                (REDACTED if _has_strict_pii_marker(tail, protected_teachers=protected_teachers) else tail)
                if tail
                else ""
            )
            result.append(cleaned_head + cleaned_tail)
            continue
        result.append(REDACTED if _has_strict_pii_marker(line, protected_teachers=protected_teachers) else line)
    return "\n".join(result)


def residual_pii(
    text: str,
    *,
    body_mode: bool = False,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> list[str]:
    """Категории оставшихся ПДн (без самих значений) с трекингом `SanitizeContext`."""
    if not text:
        return []
    cats = (
        ("email", _p._EMAIL_RE), ("phone", _p._PHONE_RE), ("telegram", _p._TELEGRAM_RE),
        ("social", _p._SOCIAL_RE), ("git", _p._GIT_RE),
        ("local_path", _p._LOCAL_PATH_RE), ("secret", _p._SECRET_TOKEN_RE),
        ("group", _p._GROUP_ANY_RE), ("group", _p._GROUP_SHORT_DETECT_RE), ("student_id", _p._STUDENT_ID_RE),
    )
    hits: list[str] = []
    ctx = context if context is not None else SanitizeContext(body_mode=body_mode, protected_teachers=protected_teachers)
    if protected_teachers is not None and ctx.protected_teachers is None:
        ctx.protected_teachers = protected_teachers
    eff_body = body_mode or ctx.body_mode
    t_matcher = ctx.protected_teachers
    for line in str(text).split("\n"):
        if _p._BIBLIO_START_RE.match(line.strip()):
            ctx.in_bibliography = True
        multicol = split_multicolumn_student_teacher(line)
        if multicol is not None:
            left_s, _sep, right_t = multicol
            for h in residual_pii(left_s, body_mode=eff_body, protected_teachers=t_matcher):
                if h not in hits:
                    hits.append(h)
            for h in residual_pii(right_t, body_mode=eff_body, protected_teachers=t_matcher):
                if h not in hits:
                    hits.append(h)
            continue
        if _p._TEACHER_LINE_RE.match(line):
            ctx.student_budget = 0
            head, tail = _split_teacher_line(line)
            has_inl = bool(_p._PERSON_INITIALS_RE.search(head) or _p._PERSON_FULL_RE.search(head))
            ctx.teacher_budget = 0 if (has_inl or tail) else 2
            for name, pat in cats:
                if name not in hits and pat.search(head):
                    hits.append(name)
            if tail:
                hits.extend(
                    h for h in residual_pii(tail, body_mode=eff_body, protected_teachers=t_matcher) if h not in hits
                )
            continue
        norm_line = _normalize_leading_noise_for_fio(line)
        for name, pat in cats:
            if name not in hits and (pat.search(line) or pat.search(norm_line)):
                hits.append(name)
        if "nick" not in hits and (_has_non_code_nick(line) or _has_non_code_nick(norm_line)):
            hits.append("nick")
        if "group" not in hits and any(_p._looks_like_group_code(m.group(0)) for m in _p._OCR_GROUP_FUZZY_RE.finditer(line)):
            hits.append("group")
        if ctx.teacher_budget > 0 and line.strip() and looks_like_person(line):
            ctx.teacher_budget -= 1
            continue
        ctx.teacher_budget = 0
        is_biblio = _is_biblio_line(line, ctx)
        line_explicit_student_ctx = bool(_p._STUDENT_CONTEXT_RE.search(line))
        budget_st = ctx.student_budget > 0
        if "person" not in hits and not is_biblio:
            has_init_pii = any(
                not (
                    not (budget_st or _is_in_student_clause(norm_line, m.start(), m.end()))
                    and _teacher_matches(t_matcher, m.group(0))
                )
                and not _is_historical_initials_text(
                    m.group(0),
                    has_student_ctx=_is_in_student_clause(norm_line, m.start(), m.end()),
                    line_prefix=norm_line[: m.start()],
                )
                for m in _p._PERSON_INITIALS_RE.finditer(norm_line)
            )
            has_two_word_pii = (
                _mask_two_word_and_camel(
                    line,
                    protected_teachers=(None if budget_st else t_matcher),
                    has_student_ctx=budget_st,
                )
                != line
            )
            has_full_pii = any(
                _replace_person_full(
                    m,
                    protected_teachers=(None if budget_st else t_matcher),
                    has_student_ctx=budget_st,
                    full_line=norm_line,
                )
                == REDACTED
                for m in _p._PERSON_FULL_RE.finditer(norm_line)
            )
            has_lone_pii = (
                (
                    (not eff_body and len(line.strip()) <= 80)
                    or (eff_body and (budget_st or _NUMBERED_ROSTER_RE.match(line) or len(line.strip()) <= 40))
                )
                and _strip_lone_surnames(line, body_mode=eff_body, ctx=ctx) != line
            )
            if (
                has_init_pii
                or _is_surname_line(line, body_mode=eff_body, ctx=ctx)
                or has_two_word_pii
                or _mask_colon_student_surnames(
                    line, has_prev_science_ctx=bool(ctx.science_context_budget > 0)
                ) != line
                or has_full_pii
                or has_lone_pii
            ):
                hits.append("person")
        if _is_surname_line(line, body_mode=eff_body, ctx=ctx):
            ctx.student_budget = max(ctx.student_budget - 1, 0)
        elif (_p._STUDENT_LABEL_RE.match(line) and _line_is_student_identity(line)) or line_explicit_student_ctx or _p._STUDENT_SIGNATURE_RE.match(line):
            ctx.student_budget = 2
        elif line.strip():
            ctx.student_budget = max(ctx.student_budget - 1, 0)
        if _line_has_science_head(line):
            ctx.science_context_budget = 1
        elif line.strip():
            ctx.science_context_budget = max(ctx.science_context_budget - 1, 0)
    return hits


def contains_pii(text: str) -> bool:
    return bool(residual_pii(text))


def sanitize_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    redact_student_names: bool = True,
    strict: bool = False,
    body_mode: bool = False,
    context: SanitizeContext | None = None,
    protected_teachers: object = None,
) -> str:
    """Вырезает ПДн студентов из текста, сохраняя преподавателей, учёных и контекст."""
    if not text:
        return ""
    ctx = context if context is not None else SanitizeContext(body_mode=body_mode, protected_teachers=protected_teachers)
    if protected_teachers is not None and ctx.protected_teachers is None:
        ctx.protected_teachers = protected_teachers
    effective_body = body_mode or ctx.body_mode
    t_matcher = ctx.protected_teachers
    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned: list[str] = []
    protected_indices: set[int] = set()

    for line in lines:
        if _p._BIBLIO_START_RE.match(line.strip()):
            ctx.in_bibliography = True
        multicol = split_multicolumn_student_teacher(line)
        if multicol is not None:
            left_s, sep, right_t = multicol
            cleaned_left = sanitize_text(
                left_s,
                owner_login=owner_login,
                repo_name=repo_name,
                redact_student_names=redact_student_names,
                strict=strict,
                body_mode=effective_body,
                protected_teachers=t_matcher,
            )
            cleaned_right = sanitize_text(
                right_t,
                owner_login=owner_login,
                repo_name=repo_name,
                redact_student_names=redact_student_names,
                strict=strict,
                body_mode=effective_body,
                protected_teachers=t_matcher,
            )
            cleaned.append(cleaned_left + sep + cleaned_right)
            ctx.student_budget = 0
            continue
        if _p._TEACHER_LINE_RE.match(line):
            ctx.student_budget = 0
            head, tail = _split_teacher_line(line)
            has_inline = bool(_p._PERSON_INITIALS_RE.search(head) or _p._PERSON_FULL_RE.search(head))
            ctx.teacher_budget = 0 if (has_inline or tail) else 2
            cleaned_head = _p._STUDENT_ID_RE.sub(
                lambda m: m.group("lead") + REDACTED,
                _mask_group_codes(mask_secrets(mask_local_paths(_mask_links_and_contacts(head)))),
            )
            if tail:
                cleaned_tail = sanitize_text(
                    tail,
                    owner_login=owner_login,
                    repo_name=repo_name,
                    redact_student_names=redact_student_names,
                    strict=strict,
                    body_mode=effective_body,
                    protected_teachers=t_matcher,
                )
                cleaned.append(cleaned_head + cleaned_tail)
            else:
                cleaned.append(cleaned_head)
            continue

        if ctx.teacher_budget > 0 and line.strip() and looks_like_person(line):
            ctx.teacher_budget -= 1
            protected_indices.add(len(cleaned))
            cleaned.append(mask_secrets(mask_local_paths(_mask_links_and_contacts(line))))
            continue
        ctx.teacher_budget = 0

        if _is_surname_line(line, body_mode=effective_body, ctx=ctx):
            ctx.student_budget = max(ctx.student_budget - 1, 0)
            cleaned.append(REDACTED)
            continue
        if _p._STUDENT_LABEL_RE.match(line) and _line_is_student_identity(line):
            ctx.student_budget = 2
            cleaned.append(REDACTED)
            continue

        masked = mask_secrets(mask_local_paths(_mask_links_and_contacts(line)))
        is_biblio = _is_biblio_line(line, ctx)
        line_explicit_student = bool(_p._STUDENT_CONTEXT_RE.search(line))
        if is_biblio:
            protected_indices.add(len(cleaned))
        else:
            masked = _mask_persons(
                masked,
                has_student_ctx=False,
                protected_teachers=(None if ctx.student_budget > 0 else t_matcher),
                has_prev_science_ctx=bool(ctx.science_context_budget > 0),
            )
        masked = _p._STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, masked)
        masked = _mask_group_codes(masked)
        if not is_biblio and (
            (not effective_body and len(masked.strip()) <= 80)
            or (effective_body and (ctx.student_budget > 0 or _NUMBERED_ROSTER_RE.match(line) or len(masked.strip()) <= 40))
        ):
            masked = _strip_lone_surnames(masked, body_mode=effective_body, ctx=ctx)

        if line_explicit_student or _p._STUDENT_SIGNATURE_RE.match(line):
            ctx.student_budget = 2
        elif line.strip():
            ctx.student_budget = max(ctx.student_budget - 1, 0)
        if _line_has_science_head(line):
            ctx.science_context_budget = 1
        elif line.strip():
            ctx.science_context_budget = max(ctx.science_context_budget - 1, 0)
        cleaned.append(masked)

    if redact_student_names:
        cleaned = _redact_names_after_labels(cleaned)

    result = _mask_group_codes(mask_secrets(mask_local_paths("\n".join(cleaned))))
    result = _p._STUDENT_ID_RE.sub(lambda m: m.group("lead") + REDACTED, result)
    result = _mask_inline_student_signatures(result)
    result = _p._KNOWN_LEAKED_SURNAMES_RE.sub(REDACTED, result)
    if strict:
        result = _strict_pass(result, skip_indices=protected_indices, protected_teachers=t_matcher)
    return _sub_identity(result, owner_login, repo_name)


class TextSanitizer:
    """Объектный фасад текстовой санитизации (`SPEC.md` §2.1)."""

    @classmethod
    def sanitize_text(
        cls,
        text: str,
        *,
        owner_login: str = "",
        repo_name: str = "",
        redact_student_names: bool = True,
        strict: bool = False,
        body_mode: bool = False,
        context: SanitizeContext | None = None,
        protected_teachers: object = None,
    ) -> str:
        return sanitize_text(
            text,
            owner_login=owner_login,
            repo_name=repo_name,
            redact_student_names=redact_student_names,
            strict=strict,
            body_mode=body_mode,
            context=context,
            protected_teachers=protected_teachers,
        )

    @classmethod
    def residual_pii(
        cls,
        text: str,
        *,
        body_mode: bool = False,
        context: SanitizeContext | None = None,
        protected_teachers: object = None,
    ) -> list[str]:
        return residual_pii(
            text,
            body_mode=body_mode,
            context=context,
            protected_teachers=protected_teachers,
        )
