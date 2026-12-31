"""Логика защиты учёных, конструкторов, правителей, топонимов и не-фамилий (stdlib)."""
from __future__ import annotations

import re

from .patterns import _KNOWN_LEAKED_SURNAMES_RE, _OCR_INIT_CHAR, _STUDENT_CONTEXT_RE
from .scientists_data import (  # noqa: F401
    _AMBIGUOUS_SCIENTIST_FORMS,
    _AMBIGUOUS_SCIENTIST_SPEC,
    _HISTORICAL_HEAD_RE,
    _HISTORICAL_PERSONS,
    _HISTORICAL_RULER_NAMES,
    _HYPHEN_EPONYM_FORMS,
    _HYPHEN_EPONYMS,
    _LATIN_TITLE_KEEP_WORDS,
    _NON_SURNAME_SUFFIX_RE,
    _PARTICLE_SURNAME_PAIRS,
    _ROMAN_NUMERAL_RE,
    _SCIENCE_HEAD_RE,
    _SCIENTIST_EPONYM_FORMS,
    _SCIENTIST_EPONYM_SPEC,
    _TITLE_KEEP_WORDS,
    _TOPONYM_FORMS,
    _build_forms,
    _decline_ru_surname,
    _norm_ru,
)
from .scientists_rulers_data import (  # noqa: F401
    _ROMAN_FORBIDDEN_NEXT_RE,
    _ROMAN_RULER_FIRST_NAMES,
)

#: Предлоги и союзы удалены, чтобы они не провоцировали съедание 1-го слова (OWN-01).
_NON_SAVING_NEXT_WORDS: frozenset[str] = frozenset()

_TOKEN_SPAN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:-[A-Za-zА-Яа-яЁё0-9]+)*")

_OCR_TO_CYR_MAP = str.maketrans("ABCEHKMOPTXabcehkmoptx", "АВСЕНКМОРТХавсенкмортх")

_SCIENTIST_INITIALS_SPEC: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("циолковский", "adj", ("К.Э.", "К.")),
    ("менделеев", "poss", ("Д.И.", "Д.")),
    ("гаусс", "cons", ("К.Ф.", "К.")),
    ("колмогоров", "poss", ("А.Н.", "А.")),
    ("ляпунов", "poss", ("А.М.", "А.")),
    ("глушко", "inv", ("В.П.", "В.")),
    ("ландау", "inv", ("Л.Д.", "Л.")),
    ("королев", "poss", ("С.П.", "С.")),
    ("жуковский", "adj", ("Н.Е.", "Н.")),
    ("туполев", "poss", ("А.Н.", "А.")),
    ("эйлер", "cons", ("Л.",)),
    ("кузнецов", "poss", ("Н.Д.",)),
    ("чаплыгин", "poss", ("С.А.",)),
    ("чебышев", "poss", ("П.Л.",)),
    ("остроградский", "adj", ("М.В.",)),
    ("котельников", "poss", ("В.А.",)),
    ("понтрягин", "poss", ("Л.С.",)),
    ("канторович", "cons", ("Л.В.",)),
    ("лобачевский", "adj", ("Н.И.",)),
    ("келдыш", "cons", ("М.В.",)),
    ("курчатов", "poss", ("И.В.",)),
    ("сахаров", "poss", ("А.Д.",)),
    ("гагарин", "poss", ("Ю.А.",)),
    ("ломоносов", "poss", ("М.В.",)),
    ("павлов", "poss", ("И.П.",)),
    ("тимирязев", "poss", ("К.А.",)),
    ("сухой", "adj", ("П.О.",)),
    ("ильюшин", "poss", ("С.В.",)),
    ("яковлев", "poss", ("А.С.",)),
    ("микоян", "cons", ("А.И.",)),
    ("гуревич", "cons", ("М.И.",)),
    ("лавочкин", "poss", ("С.А.",)),
    ("антонов", "poss", ("О.К.",)),
    ("миль", "soft", ("М.Л.",)),
    ("камов", "poss", ("Н.И.",)),
    ("челомей", "ey", ("В.Н.",)),
    ("бериев", "poss", ("Г.М.",)),
    ("петляков", "poss", ("В.М.",)),
    ("мясищев", "poss", ("В.М.",)),
    ("поликарпов", "poss", ("Н.Н.",)),
    ("люлька", "fem", ("А.М.",)),
    ("сикорский", "adj", ("И.И.",)),
    ("можайский", "adj", ("А.Ф.",)),
    ("ньютон", "cons", ("И.",)),
    ("ом", "cons", ("Г.С.", "Г.")),
    ("ампер", "cons", ("А.М.", "А.")),
    ("фарадей", "ey", ("М.",)),
    ("максвелл", "cons", ("Д.К.", "Д.")),
    ("эйнштейн", "cons", ("А.",)),
    ("кирхгоф", "cons", ("Г.Р.", "Г.")),
    ("кирхгофф", "cons", ("Г.Р.", "Г.")),
    ("планк", "cons", ("М.",)),
    ("бор", "cons", ("Н.",)),
    ("дирак", "cons", ("П.А.", "П.")),
    ("шредингер", "cons", ("Э.",)),
    ("гейзенберг", "cons", ("В.",)),
    ("коши", "inv", ("О.Л.", "О.")),
    ("лагранж", "cons", ("Ж.Л.", "Ж.")),
    ("лаплас", "cons", ("П.С.", "П.")),
    ("фурье", "inv", ("Ж.Б.", "Ж.")),
    ("тейлор", "cons", ("Б.",)),
    ("ферма", "inv", ("П.",)),
    ("паскаль", "soft", ("Б.",)),
    ("лейбниц", "cons", ("Г.В.", "Г.")),
    ("декарт", "cons", ("Р.",)),
    ("пуассон", "cons", ("С.Д.", "С.")),
    ("пушкин", "poss", ("А.С.",)),
    ("лермонтов", "poss", ("М.Ю.",)),
    ("толстой", "adj", ("Л.Н.",)),
    ("достоевский", "adj", ("Ф.М.",)),
    ("чехов", "poss", ("А.П.",)),
    ("гоголь", "soft", ("Н.В.",)),
    ("тургенев", "poss", ("И.С.",)),
    ("булгаков", "poss", ("М.А.",)),
    ("маяковский", "adj", ("В.В.",)),
    ("есенин", "poss", ("С.А.",)),
    ("некрасов", "poss", ("Н.А.",)),
    ("островский", "adj", ("А.Н.",)),
    ("грибоедов", "poss", ("А.С.",)),
    ("ахматова", "fem", ("А.А.",)),
    ("цветаева", "fem", ("М.И.",)),
    ("суворов", "poss", ("А.В.",)),
    ("кутузов", "poss", ("М.И.",)),
    ("рокоссовский", "adj", ("К.К.",)),
)


def _build_known_initials_map() -> dict[str, frozenset[str]]:
    mapping: dict[str, set[str]] = {}
    for base, kind, inits in _SCIENTIST_INITIALS_SPEC:
        allowed = {str(i).upper() for i in inits if i}
        for form in _decline_ru_surname(base, kind):
            mapping.setdefault(form, set()).update(allowed)
    return {k: frozenset(v) for k, v in mapping.items()}


_KNOWN_SCIENTIST_INITIALS_BY_FORM: dict[str, frozenset[str]] = _build_known_initials_map()


def _normalize_initials(raw: str) -> str:
    """Нормализует строку инициалов (`К. Э.` / `K.E.`) к виду `К.Э.` или `Л.`."""
    cleaned = str(raw or "").translate(_OCR_TO_CYR_MAP).upper()
    letters = re.findall(r"[А-ЯЁ]", cleaned)
    if not letters:
        return ""
    return ".".join(letters[:2]) + "."


def _is_known_scientist_with_initials(norm_word: str, raw_initials: str) -> bool:
    """True, если `(слово, инициалы)` совпадают с известным учёным/конструктором/классиком."""
    allowed = _KNOWN_SCIENTIST_INITIALS_BY_FORM.get(norm_word)
    if not allowed:
        return False
    norm_inits = _normalize_initials(raw_initials)
    if not norm_inits:
        return False
    return norm_inits in allowed


def _is_non_surname_word(word: str) -> bool:
    """True, если слово морфологически/словарно является термином или топонимом."""
    raw = str(word or "").strip(".,;:()[]«»\"'")
    if not raw:
        return True
    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(raw):
        return False
    norm = _norm_ru(raw)
    if (
        norm in _TITLE_KEEP_WORDS
        or norm in _TOPONYM_FORMS
        or _SCIENCE_HEAD_RE.match(norm)
        or _HISTORICAL_HEAD_RE.match(norm)
    ):
        return True
    return bool(_NON_SURNAME_SUFFIX_RE.search(norm))


def _is_hyphen_eponym(norm_word: str) -> bool:
    if "-" not in norm_word:
        return False
    if norm_word in _HYPHEN_EPONYM_FORMS:
        return True
    parts = norm_word.split("-")
    if len(parts) < 2:
        return False
    return all(part in _SCIENTIST_EPONYM_FORMS or part in _AMBIGUOUS_SCIENTIST_FORMS for part in parts)


def _has_science_head_before(tokens: list[tuple[str, int, int]], index: int) -> bool:
    for pos in range(0, index):
        for sub in tokens[pos][0].split("-"):
            if _SCIENCE_HEAD_RE.match(_norm_ru(sub)):
                return True
    return False


def _has_science_head_nearby(
    tokens: list[tuple[str, int, int]],
    index: int,
    window: int = 5,
    *,
    has_prev_science_ctx: bool = False,
) -> bool:
    if has_prev_science_ctx:
        return True
    lo = max(0, index - window)
    hi = min(len(tokens), index + window + 1)
    for pos in range(lo, hi):
        if pos == index:
            continue
        for sub in tokens[pos][0].split("-"):
            if _SCIENCE_HEAD_RE.match(_norm_ru(sub)):
                return True
    # Также учитываем научное заголовочное слово ранее в строке (напр. длинное «Принцип ... Ферма»).
    if _has_science_head_before(tokens, index):
        return True
    # Соседство в одном перечне с однозначным учёным/авиаконструктором.
    for pos, (tok, _s, _e) in enumerate(tokens):
        if pos == index:
            continue
        norm_tok = _norm_ru(tok)
        if norm_tok in _SCIENTIST_EPONYM_FORMS:
            return True
    return False


def _line_has_science_head(line: str) -> bool:
    """True, если строка содержит научный заголовок/эпоним (для многострочного окна)."""
    for m in _TOKEN_SPAN_RE.finditer(str(line or "")):
        for sub in m.group(0).split("-"):
            if _SCIENCE_HEAD_RE.match(_norm_ru(sub)):
                return True
    return False


def _is_particle_eponym(tokens: list[tuple[str, int, int]], index: int) -> bool:
    if index <= 0:
        return False
    prev = _norm_ru(tokens[index - 1][0])
    cur = _norm_ru(tokens[index][0])
    return any(prev == particle and cur in forms for particle, forms in _PARTICLE_SURNAME_PAIRS)


def _is_protected_scientist_token(
    line: str,
    tokens: list[tuple[str, int, int]],
    index: int,
    *,
    has_student_ctx: bool | None = None,
    has_prev_science_ctx: bool = False,
) -> bool:
    raw_word, _start, end = tokens[index]
    norm = _norm_ru(raw_word)

    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(raw_word):
        return False

    student_ctx = (
        has_student_ctx
        if has_student_ctx is not None
        else bool(_STUDENT_CONTEXT_RE.search(line))
    )
    if student_ctx:
        return False

    tail = line[end : end + 12]
    m_init = re.match(rf"[ \t]+({_OCR_INIT_CHAR}\.(?:[ \t]*{_OCR_INIT_CHAR}\.)?)", tail)
    has_initials = bool(m_init)
    if has_initials and not _has_science_head_before(tokens, index):
        return _is_known_scientist_with_initials(norm, m_init.group(1) if m_init else "")

    if _is_hyphen_eponym(norm) or norm in _SCIENTIST_EPONYM_FORMS:
        return True

    if _is_particle_eponym(tokens, index):
        return True

    if norm in _AMBIGUOUS_SCIENTIST_FORMS and _has_science_head_nearby(
        tokens, index, window=5, has_prev_science_ctx=has_prev_science_ctx
    ):
        return True

    return False


def _is_protected_historical_token(
    line: str,
    tokens: list[tuple[str, int, int]],
    index: int,
    *,
    has_student_ctx: bool | None = None,
) -> bool:
    """Защищает исторические персоны, правителей и `<Имя правителя> <I..XX>` вне студенческой строки."""
    raw_word, _start, end = tokens[index]
    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(raw_word):
        return False
    student_ctx = (
        has_student_ctx
        if has_student_ctx is not None
        else bool(_STUDENT_CONTEXT_RE.search(line))
    )
    if student_ctx:
        return False

    norm = _norm_ru(raw_word)

    # Правило <Имя правителя> + <I..XX> (`Ивана IV`, `Александра I`), но НЕ `Иванов II курс`.
    if (
        index + 1 < len(tokens)
        and _ROMAN_NUMERAL_RE.fullmatch(tokens[index + 1][0])
        and norm in _ROMAN_RULER_FIRST_NAMES
    ):
        if index + 2 >= len(tokens) or not _ROMAN_FORBIDDEN_NEXT_RE.fullmatch(_norm_ru(tokens[index + 2][0])):
            return True

    tail = line[end : end + 12]
    m_init = re.match(rf"[ \t]+({_OCR_INIT_CHAR}\.(?:[ \t]*{_OCR_INIT_CHAR}\.)?)", tail)
    has_initials = bool(m_init)
    if has_initials and not _has_science_head_before(tokens, index):
        return _is_known_scientist_with_initials(norm, m_init.group(1) if m_init else "")

    if norm in _HISTORICAL_PERSONS:
        return True

    if norm in _HISTORICAL_RULER_NAMES:
        for pos, (tok, _s, _e) in enumerate(tokens):
            if pos == index:
                continue
            ntok = _norm_ru(tok)
            if _HISTORICAL_HEAD_RE.match(ntok) or ntok in _HISTORICAL_PERSONS:
                return True

    return False
