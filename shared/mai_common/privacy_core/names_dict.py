"""Словарь личных имён, фамильных суффиксов и антропоним-критерий (stdlib)."""
from __future__ import annotations

import re

from .patterns import (
    REDACTED,
    _CAMEL_CYR_SPLIT_RE,
    _COLON_STUDENT_CONTEXT_RE,
    _KNOWN_LEAKED_SURNAMES_RE,
    _LEADING_NOISE_BEFORE_CAP_RE,
    _OCR_INIT_CHAR,
    _PERSON_FULL_RE,
    _PERSON_INITIALS_RE,
    _STUDENT_CONTEXT_RE,
    _SURNAME_AFTER_LABEL_RE,
)
from .scientists import (
    _AMBIGUOUS_SCIENTIST_FORMS,
    _HISTORICAL_HEAD_RE,
    _HISTORICAL_PERSONS,
    _SCIENCE_HEAD_RE,
    _SCIENTIST_EPONYM_FORMS,
    _TITLE_KEEP_WORDS,
    _TOKEN_SPAN_RE,
    _is_known_scientist_with_initials,
    _is_non_surname_word,
    _is_protected_scientist_token,
    _norm_ru,
)


from .scientists_rulers_data import (  # noqa: F401
    _KNOWN_PUBLIC_PERSON_PAIRS,
    _NON_SURNAME_WORDS,
    _build_first_names,
    _build_public_pairs,
    _decline_first_name,
)


_FIRST_NAME_SPEC: tuple[tuple[str, str], ...] = (
    # Мужские имена (~135 базовых → ~700 словоформ)
    ("александр", "cons"), ("алексей", "ey"), ("альберт", "cons"), ("амир", "cons"),
    ("анатолий", "iy"), ("андрей", "ey"), ("антон", "cons"), ("аркадий", "iy"),
    ("арсен", "cons"), ("арсений", "iy"), ("артем", "cons"), ("артемий", "iy"),
    ("артур", "cons"), ("азат", "cons"), ("айдар", "cons"), ("алишер", "cons"),
    ("богдан", "cons"), ("борис", "cons"), ("булат", "cons"), ("вадим", "cons"),
    ("валентин", "cons"), ("валерий", "iy"), ("василий", "iy"), ("венеамин", "cons"),
    ("виктор", "cons"), ("виталий", "iy"), ("владимир", "cons"), ("владислав", "cons"),
    ("всеволод", "cons"), ("вячеслав", "cons"), ("геннадий", "iy"), ("георгий", "iy"),
    ("герман", "cons"), ("глеб", "cons"), ("григорий", "iy"), ("давид", "cons"),
    ("дамир", "cons"), ("даниил", "cons"), ("данила", "a"), ("данил", "cons"),
    ("денис", "cons"), ("дмитрий", "iy"), ("евгений", "iy"), ("егор", "cons"),
    ("елисей", "ey"), ("емельян", "cons"), ("ермолай", "ey"), ("ефим", "cons"),
    ("захар", "cons"), ("иван", "cons"), ("игнат", "cons"), ("игорь", "soft_m"),
    ("ильдар", "cons"), ("илья", "ya"), ("иннокентий", "iy"), ("иосиф", "cons"),
    ("камиль", "soft_m"), ("кирилл", "cons"), ("клим", "cons"), ("константин", "cons"),
    ("кузьма", "a"), ("лев", "cons"), ("леонид", "cons"), ("макар", "cons"),
    ("максим", "cons"), ("марат", "cons"), ("марк", "cons"), ("матвей", "ey"),
    ("мирослав", "cons"), ("михаил", "cons"), ("мурат", "cons"), ("назар", "cons"),
    ("никита", "a"), ("николай", "ey"), ("олег", "cons"), ("павел", "cons"),
    ("петр", "cons"), ("платон", "cons"), ("прохор", "cons"), ("рамиль", "soft_m"),
    ("рафаэль", "soft_m"), ("ренат", "cons"), ("ринат", "cons"), ("роберт", "cons"),
    ("родион", "cons"), ("роман", "cons"), ("ростислав", "cons"), ("руслан", "cons"),
    ("рустам", "cons"), ("савелий", "iy"), ("святослав", "cons"), ("семен", "cons"),
    ("сергей", "ey"), ("станислав", "cons"), ("степан", "cons"), ("тагир", "cons"),
    ("тарас", "cons"), ("тимофей", "ey"), ("тимур", "cons"), ("трофим", "cons"),
    ("фархад", "cons"), ("федор", "cons"), ("феликс", "cons"), ("филипп", "cons"),
    ("харитон", "cons"), ("эдуард", "cons"), ("эльдар", "cons"), ("эмиль", "soft_m"),
    ("юрий", "iy"), ("яков", "cons"), ("ярослав", "cons"),
    # Женские имена (~120 базовых → ~650 словоформ)
    ("аврора", "a"), ("агата", "a"), ("агния", "ya"), ("аделина", "a"),
    ("аида", "a"), ("аксинья", "ya"), ("алевтина", "a"), ("александра", "a"),
    ("алена", "a"), ("алина", "a"), ("алиса", "a"), ("алла", "a"),
    ("альбина", "a"), ("амелия", "ya"), ("амина", "a"), ("анастасия", "ya"),
    ("ангелина", "a"), ("анжела", "a"), ("анжелика", "a"), ("анна", "a"),
    ("антонина", "a"), ("арина", "a"), ("ася", "ya"), ("белла", "a"),
    ("божена", "a"), ("валентина", "a"), ("валерия", "ya"), ("варвара", "a"),
    ("василиса", "a"), ("вера", "a"), ("вероника", "a"), ("виктория", "ya"),
    ("виолетта", "a"), ("влада", "a"), ("владислава", "a"), ("галина", "a"),
    ("гузель", "soft_f"), ("гульназ", "inv"), ("дарья", "ya"), ("диана", "a"),
    ("дина", "a"), ("ева", "a"), ("евгения", "ya"), ("евдокия", "ya"),
    ("екатерина", "a"), ("елена", "a"), ("елизавета", "a"), ("есения", "ya"),
    ("жанна", "a"), ("зарина", "a"), ("злата", "a"), ("зоя", "ya"),
    ("илона", "a"), ("инга", "a"), ("инесса", "a"), ("инна", "a"),
    ("ирина", "a"), ("карина", "a"), ("каролина", "a"), ("кира", "a"),
    ("клавдия", "ya"), ("кристина", "a"), ("ксения", "ya"), ("лада", "a"),
    ("лариса", "a"), ("лейла", "a"), ("лейсан", "inv"), ("лидия", "ya"),
    ("лилия", "ya"), ("любовь", "soft_f"), ("людмила", "a"), ("мадина", "a"),
    ("майя", "ya"), ("маргарита", "a"), ("марина", "a"), ("мария", "ya"),
    ("марьяна", "a"), ("милана", "a"), ("милена", "a"), ("мирослава", "a"),
    ("надежда", "a"), ("наталья", "ya"), ("наталия", "ya"), ("нелли", "inv"),
    ("ника", "a"), ("нина", "a"), ("нонна", "a"), ("оксана", "a"),
    ("олеся", "ya"), ("ольга", "a"), ("полина", "a"), ("раиса", "a"),
    ("регина", "a"), ("римма", "a"), ("роза", "a"), ("руслана", "a"),
    ("сабина", "a"), ("светлана", "a"), ("серафима", "a"), ("снежана", "a"),
    ("софия", "ya"), ("софья", "ya"), ("стефания", "ya"), ("таисия", "ya"),
    ("тамара", "a"), ("татьяна", "a"), ("ульяна", "a"), ("фаина", "a"),
    ("фатима", "a"), ("эвелина", "a"), ("элеонора", "a"), ("элина", "a"),
    ("эльвира", "a"), ("эмилия", "ya"), ("юлиана", "a"), ("юлия", "ya"),
    ("яна", "a"), ("ярослава", "a"),
    # Уменьшительные и разговорные формы
    ("саша", "a"), ("леша", "a"), ("дима", "a"), ("сережа", "a"),
    ("миша", "a"), ("женя", "ya"), ("ваня", "ya"), ("коля", "ya"),
    ("костя", "ya"), ("вова", "a"), ("паша", "a"), ("рома", "a"),
    ("витя", "ya"), ("гена", "a"), ("гоша", "a"), ("гриша", "a"),
    ("толя", "ya"), ("тема", "a"), ("даня", "ya"), ("маша", "a"),
    ("даша", "a"), ("катя", "ya"), ("лена", "a"), ("настя", "ya"),
    ("наташа", "a"), ("оля", "ya"), ("таня", "ya"), ("юля", "ya"),
    ("лиза", "a"), ("соня", "ya"), ("вика", "a"), ("лера", "a"),
    ("ксюша", "a"), ("света", "a"), ("ира", "a"), ("галя", "a"),
    ("валя", "ya"), ("надя", "ya"), ("люда", "a"), ("люба", "a"),
)

_FIRST_NAMES: frozenset[str] = _build_first_names(_FIRST_NAME_SPEC)

#: Имена, омонимичные нарицательным существительным (`Любовь`, `Вера`, `Надежда`, `Слава`).
_AMBIGUOUS_NOUN_FIRST_NAMES: frozenset[str] = frozenset(
    {
        "вера", "веры", "вере", "веру", "верой",
        "любовь", "любви", "любовью",
        "надежда", "надежды", "надежде", "надежду", "надеждой",
        "слава", "славы", "славе", "славу", "славой",
        "заря", "роза", "лилия", "майя", "ника",
    }
)

_PATRONYMIC_RE = re.compile(
    r"(?:ович|евич|ич|овна|евна|ична|инична)(?:а|у|ом|ем|е|ы|ой|ую)?$",
    re.IGNORECASE,
)

#: Типичные суффиксы русских/украинских/СНГ фамилий (с падежами).
_SURNAME_SUFFIX_RE = re.compile(
    r"(?:ов|ова|ову|овым|ове|овы|овых|"
    r"ев|ева|еву|евым|еве|евы|евых|"
    r"ёв|ёва|ёву|ёвым|ёве|"
    r"ин|ина|ину|иным|ине|ины|иных|"
    r"ын|ына|ыну|ыным|ыне|"
    r"ский|ская|ского|ской|скому|ским|скую|ских|"
    r"цкий|цкая|цкого|цкой|цкому|цким|цкую|цких|"
    r"енко|ук|юк|ич|ича|ичу|ичем|идзе|швили|"
    r"ян|яна|яну|яном|унов|унова|аков|акова|яков|якова)$",
    re.IGNORECASE,
)


def _has_surname_suffix(word: str) -> bool:
    raw = str(word or "").strip(".,;:()[]«»\"'")
    if len(raw) < 4 or _is_non_surname_word(raw):
        return False
    norm = _norm_ru(raw)
    if norm in _NON_SURNAME_WORDS or norm in _TITLE_KEEP_WORDS:
        return False
    return bool(_SURNAME_SUFFIX_RE.search(norm))


def _is_likely_anthroponym(word: str) -> bool:
    """True, если слово с заглавной буквы похоже на фамилию или личное имя."""
    raw = str(word or "").strip(".,;:()[]«»\"'")
    if not re.fullmatch(r"[А-ЯЁ][а-яё\-]{1,24}", raw):
        return False
    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(raw):
        return True
    if _is_non_surname_word(raw):
        return False
    norm = _norm_ru(raw)
    if norm in _NON_SURNAME_WORDS or norm in _TITLE_KEEP_WORDS:
        return False
    return norm in _FIRST_NAMES or _has_surname_suffix(raw)


def _is_two_word_person(word1: str, word2: str, *, allow_any_surname: bool = True) -> bool:
    """Определяет 2-словное ФИО (`Фамилия Имя` или `Имя Фамилия`)."""
    w1 = str(word1 or "").strip(".,;:()[]«»\"'")
    w2 = str(word2 or "").strip(".,;:()[]«»\"'")
    if not (
        re.fullmatch(r"[А-ЯЁ][а-яё\-]{1,24}", w1)
        and re.fullmatch(r"[А-ЯЁ][а-яё\-]{1,24}", w2)
    ):
        return False
    n1, n2 = _norm_ru(w1), _norm_ru(w2)
    if (n1, n2) in _KNOWN_PUBLIC_PERSON_PAIRS or (n2, n1) in _KNOWN_PUBLIC_PERSON_PAIRS:
        return False
    if n1 in _NON_SURNAME_WORDS or n2 in _NON_SURNAME_WORDS:
        return False
    if _is_non_surname_word(w1) or _is_non_surname_word(w2):
        return False

    in1, in2 = n1 in _FIRST_NAMES, n2 in _FIRST_NAMES
    if not (in1 or in2):
        return False

    # Защита от омонимов (`Любовь Родина`, `Вера Наука`): второе слово должно иметь фамильный суффикс.
    if (in1 and n1 in _AMBIGUOUS_NOUN_FIRST_NAMES and not _has_surname_suffix(w2)) or (
        in2 and n2 in _AMBIGUOUS_NOUN_FIRST_NAMES and not _has_surname_suffix(w1)
    ):
        return False

    other = w2 if (in1 and not in2) else (w1 if (in2 and not in1) else "")
    if not other:
        # Оба слова в словаре имён — это Имя + Имя или Фамилия-омоним + Имя (напр. `Петров Иван`).
        return _has_surname_suffix(w1) or _has_surname_suffix(w2)

    other_norm = _norm_ru(other)
    if other_norm in _SCIENTIST_EPONYM_FORMS | _AMBIGUOUS_SCIENTIST_FORMS | _HISTORICAL_PERSONS:
        return bool(_KNOWN_LEAKED_SURNAMES_RE.fullmatch(other))
    if _has_surname_suffix(other) or _KNOWN_LEAKED_SURNAMES_RE.fullmatch(other):
        return True
    first_norm = _norm_ru(w1 if in1 else w2)
    if first_norm in _HISTORICAL_PERSONS and not _has_surname_suffix(other):
        return False
    return allow_any_surname and len(other) >= 3


def _is_camel_case_person(token: str) -> bool:
    """True для кириллических `CamelCase`-склеек ФИО (`ИвченкоМатвей`)."""
    raw = str(token or "").strip(".,;:()[]«»\"'")
    if not re.fullmatch(r"[А-ЯЁ][а-яё]{2,20}[А-ЯЁ][а-яё]{2,20}", raw):
        return False
    parts = _CAMEL_CYR_SPLIT_RE.split(raw)
    if len(parts) != 2:
        return False
    p1, p2 = parts
    if _norm_ru(p1) == _norm_ru(p2):
        return False
    if _is_non_surname_word(p1) or _is_non_surname_word(p2):
        return False
    return _is_two_word_person(p1, p2, allow_any_surname=True) or (
        _is_likely_anthroponym(p1) and _is_likely_anthroponym(p2)
    )


def _teacher_matches(protected_teachers: object, chunk: str) -> bool:
    if protected_teachers is None or not chunk:
        return False
    fn = getattr(protected_teachers, "is_protected_teacher", None)
    if callable(fn):
        return bool(fn(chunk))
    if callable(protected_teachers):
        return bool(protected_teachers(chunk))
    return False


def _is_in_student_clause(text: str, start: int, end: int) -> bool:
    """True, если перед [start:end] или сразу после в той же клаузе стоит студенческая метка/группа."""
    clause_start = max(text.rfind(";", 0, start), text.rfind("|", 0, start), 0)
    if _STUDENT_CONTEXT_RE.search(text[clause_start:start]):
        return True
    tail = text[end:]
    next_sep = min([pos for pos in (tail.find(";"), tail.find("|")) if pos >= 0] + [len(tail)])
    after_seg = tail[:next_sep]
    return bool(
        re.match(
            r"^[ \t,()\-–—]*(?:(?<![а-яёa-z])гр\.|групп\w*|студ\.?\s*билет|зач[её]тк|[МMТTНH]?\d{1,2}[ОOо0ВBвЗ3]?\s*[-–—]\s*\d{2,3})",
            after_seg,
            re.IGNORECASE,
        )
    )


def _mask_two_word_and_camel(
    text: str,
    *,
    protected_teachers: object = None,
    has_student_ctx: bool = False,
) -> str:
    """Маскирует 2-словные ФИО и `CamelCase`-склейки."""
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_SPAN_RE.finditer(text)]
    if not tokens:
        return text
    spans: list[tuple[int, int]] = []
    idx = 0
    while idx < len(tokens):
        w1, s1, e1 = tokens[idx]
        if _is_camel_case_person(w1):
            spans.append((s1, e1))
            idx += 1
            continue
        if idx + 1 < len(tokens):
            w2, s2, e2 = tokens[idx + 1]
            if re.fullmatch(r"[ \t]+", text[e1:s2]) and _is_two_word_person(w1, w2):
                in_st = has_student_ctx or _is_in_student_clause(text, s1, e2)
                if not (not in_st and _teacher_matches(protected_teachers, f"{w1} {w2}")):
                    spans.append((s1, e2))
                idx += 2
                continue
        idx += 1
    if not spans:
        return text
    out: list[str] = []
    cur = 0
    for s, e in spans:
        out.append(text[cur:s])
        out.append(REDACTED)
        cur = e
    out.append(text[cur:])
    return "".join(out)


_COLON_SAFE_LABELS: frozenset[str] = frozenset(
    {
        "примечание", "вывод", "выводы", "заключение", "литература", "источник",
        "источники", "описание", "ответ", "ответы", "решение", "решения",
        "условие", "условия", "задание", "задания", "цель", "цели", "введение",
        "теорема", "определение", "доказательство", "лемма", "следствие",
        "пример", "примеры", "задача", "задачи", "преподаватель", "проверил",
        "проверила", "проверили", "принял", "приняла", "руководитель",
        "тема", "вариант", "дано", "найти", "содержание", "оглавление",
        "аннотация", "таблица", "рисунок", "график", "схема", "формула",
        "глава", "раздел", "пункт", "этап", "итог", "итого", "результат",
        "результаты", "программа", "код", "ошибка", "предупреждение",
        "внимание", "совет", "справка", "назначение", "требования", "телефон",
        "почта", "репозиторий", "адрес", "контакт", "контакты", "ссылка",
        "аксиома", "гипотеза", "правило", "алгоритм", "метод", "способ",
        "свойство", "замечание", "комментарий", "шаг", "вопрос", "вопросы",
    }
)


def _is_safe_colon_word(
    word: str,
    full_line: str = "",
    span: tuple[int, int] = (0, 0),
    *,
    has_prev_science_ctx: bool = False,
) -> bool:
    if _KNOWN_LEAKED_SURNAMES_RE.fullmatch(word):
        return False
    norm = _norm_ru(word)
    if (
        norm in _COLON_SAFE_LABELS
        or norm in _TITLE_KEEP_WORDS
        or norm in _NON_SURNAME_WORDS
        or norm in _HISTORICAL_PERSONS
        or _is_non_surname_word(word)
    ):
        return True
    if full_line:
        tokens = [(word, span[0], span[1])]
        if _is_protected_scientist_token(
            full_line, tokens, 0, has_prev_science_ctx=has_prev_science_ctx
        ):
            return True
    return False


def _mask_colon_student_surnames(text: str, *, has_prev_science_ctx: bool = False) -> str:
    """Маскирует `Фамилия:` в начале длинной строки и в студенческом контексте."""
    def _repl_start(match: re.Match[str]) -> str:
        word = match.group(2)
        if _is_safe_colon_word(
            word, text, (match.start(2), match.end(2)), has_prev_science_ctx=has_prev_science_ctx
        ):
            return match.group(0)
        return f"{match.group(1)}{REDACTED}{match.group(3)}"

    out = re.sub(r"^([ \t]*(?:[*•\-–—]\s*)?)([А-ЯЁ][а-яё\-]{2,20})(\s*:)", _repl_start, text)
    if not _COLON_STUDENT_CONTEXT_RE.search(out):
        return out

    def _repl_ctx(match: re.Match[str]) -> str:
        word = match.group(2)
        if _is_safe_colon_word(
            word, out, (match.start(2), match.end(2)), has_prev_science_ctx=has_prev_science_ctx
        ):
            return match.group(0)
        return f"{match.group(1)}{REDACTED}:"

    return re.sub(r"(^|[\s*(])([А-ЯЁ][а-яё\-]{2,20}):(?=\s)", _repl_ctx, out)


def _is_historical_initials_text(
    chunk: str,
    *,
    has_student_ctx: bool = False,
    line_prefix: str = "",
) -> bool:
    if has_student_ctx:
        return False
    words = re.findall(r"[А-ЯЁ][а-яё\-]{2,20}", chunk)
    if not words:
        return False
    if any(_KNOWN_LEAKED_SURNAMES_RE.fullmatch(w) for w in words):
        return False
    dict_forms = _HISTORICAL_PERSONS | _SCIENTIST_EPONYM_FORMS
    if line_prefix:
        has_head = any(
            _SCIENCE_HEAD_RE.match(_norm_ru(tok)) or _HISTORICAL_HEAD_RE.match(_norm_ru(tok))
            for tok in re.findall(r"[А-Яа-яЁё]+", line_prefix)
        )
        if has_head and all(
            _norm_ru(w) in (dict_forms | _AMBIGUOUS_SCIENTIST_FORMS)
            for w in words
        ):
            return True
    inits_raw = re.sub(r"[А-ЯЁ][а-яё\-]{2,20}", "", chunk)
    return all(_is_known_scientist_with_initials(_norm_ru(w), inits_raw) for w in words)


def _replace_person_initials(
    match: re.Match[str],
    *,
    has_student_ctx: bool = False,
    replacement: str = REDACTED,
    protected_teachers: object = None,
    full_line: str = "",
) -> str:
    chunk = match.group(0)
    in_st = has_student_ctx or (
        _is_in_student_clause(full_line, match.start(), match.end()) if full_line else False
    )
    if not in_st and _teacher_matches(protected_teachers, chunk):
        return chunk
    prefix = full_line[: match.start()] if full_line else ""
    if _is_historical_initials_text(chunk, has_student_ctx=in_st, line_prefix=prefix):
        return chunk
    return replacement


def _is_valid_person_full(parts: list[str] | tuple[str, ...]) -> bool:
    if len(parts) != 3:
        return False
    if any(_is_non_surname_word(w) or _norm_ru(w) in _NON_SURNAME_WORDS for w in parts):
        return False
    norms = [_norm_ru(w) for w in parts]
    if (
        (norms[0], norms[1]) in _KNOWN_PUBLIC_PERSON_PAIRS
        or (norms[1], norms[2]) in _KNOWN_PUBLIC_PERSON_PAIRS
        or (norms[0], norms[2]) in _KNOWN_PUBLIC_PERSON_PAIRS
    ):
        return False
    has_first = any(
        (n in _FIRST_NAMES and n not in _AMBIGUOUS_NOUN_FIRST_NAMES)
        for n in norms
    )
    has_patronymic = any(bool(_PATRONYMIC_RE.search(n)) for n in norms)
    has_surname = any(
        _has_surname_suffix(w) or bool(_KNOWN_LEAKED_SURNAMES_RE.fullmatch(w))
        for w in parts
    )
    return has_first or has_patronymic or has_surname


def _replace_person_full(
    match: re.Match[str],
    *,
    protected_teachers: object = None,
    has_student_ctx: bool = False,
    full_line: str = "",
) -> str:
    parts = match.group(0).split()
    if len(parts) != 3:
        return REDACTED
    if not _is_valid_person_full(parts):
        return match.group(0)
    in_st = has_student_ctx or (
        _is_in_student_clause(full_line, match.start(), match.end()) if full_line else False
    )
    if not in_st and _teacher_matches(protected_teachers, match.group(0)):
        return match.group(0)
    return REDACTED


def _normalize_leading_noise_for_fio(text: str) -> str:
    work = re.sub(
        rf"(?:^|(?<=\s))_+(?=[А-ЯЁ][а-яё\-]{{1,20}}\s+(?:{_OCR_INIT_CHAR}\.|[А-ЯЁ][а-яё\-]{{1,20}}))",
        "",
        text,
    )
    return _LEADING_NOISE_BEFORE_CAP_RE.sub(
        lambda m: f"{m.group(1)} " if m.group(1).isdigit() else "",
        work,
    )


def _mask_persons(
    text: str,
    *,
    has_student_ctx: bool = False,
    protected_teachers: object = None,
    has_prev_science_ctx: bool = False,
) -> str:
    """ФИО/инициалы/2-словные/склейки/фамилия после метки (вне строк преподавателя)."""
    work = _normalize_leading_noise_for_fio(text)
    work = _PERSON_FULL_RE.sub(
        lambda m: _replace_person_full(
            m, protected_teachers=protected_teachers, has_student_ctx=has_student_ctx, full_line=work
        ),
        work,
    )
    work = _PERSON_INITIALS_RE.sub(
        lambda m: _replace_person_initials(
            m, has_student_ctx=has_student_ctx, protected_teachers=protected_teachers, full_line=work
        ),
        work,
    )
    work = _mask_two_word_and_camel(
        work, protected_teachers=protected_teachers, has_student_ctx=has_student_ctx
    )
    work = _mask_colon_student_surnames(work, has_prev_science_ctx=has_prev_science_ctx)
    return _SURNAME_AFTER_LABEL_RE.sub(lambda match: match.group("lead") + REDACTED, work)


