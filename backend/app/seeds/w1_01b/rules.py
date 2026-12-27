"""Правила детекции дефектов заголовков и whitelist учёных (W1-01b)."""
from __future__ import annotations

import re

from mai_common import privacy_core

_ALL_SCIENTIST_FORMS: frozenset[str] = (
    privacy_core._SCIENTIST_EPONYM_FORMS
    | privacy_core._AMBIGUOUS_SCIENTIST_FORMS
    | privacy_core._HYPHEN_EPONYM_FORMS
)

_VISION_RE = re.compile(r"\[Vision:\s*([^\]]+)\]")
_VISION_NOTE_RE = re.compile(r"AI Vision:\s*учебный материал\s*\((.+)\)\s*$")
_BROKEN_BFU_RE = re.compile(r'Конспект\s+лекций\s+БФУ\s+им\.\s*\.\s*"?.*$', re.IGNORECASE)
_MD_H2_RE = re.compile(r"^##\s*\d+\.\s*(.+)$", re.MULTILINE)
_QUOTED_RE = re.compile(r"«([^»]+)»")

_VALID_SCIENCE_ENDINGS_RE = re.compile(
    r"(?i)(?:"
    r"численн\w*\s+метод\w*"
    r"|простейш\w*\s+интеграл\w*"
    r"|,\s*ряды$"
    r"|дифференциальн\w*\s+уравнени[ея]"
    r"|линейн\w*\s+уравнени[ея]"
    r"|алгебраическ\w*\s+уравнени[ея]"
    r"|характеристическ\w*\s+уравнени[ея]"
    r"|основн\w*\s+уравнени[ея]"
    r"|обыкновенн\w*\s+дифференциальн\w*\s+уравнени[ея]"
    r"|уравнени[ея]\s+в\s+частных\s+производных"
    r"|числов\w*\s+ряд[аы]?"
    r"|функциональн\w*\s+ряд[аы]?"
    r"|степенн\w*\s+ряд[аы]?"
    r"|тригонометрическ\w*\s+ряд[аы]?"
    r"|бесконечн\w*\s+числового\s+ряда"
    r"|определ[её]нн\w*\s+интеграл[аы]?"
    r"|неопредел[её]нн\w*\s+интеграл[аы]?"
    r"|несобственн\w*\s+интеграл[аы]?"
    r"|кратн\w*\s+интеграл[аы]?"
    r"|криволинейн\w*\s+интеграл[аы]?"
    r"|поверхностн\w*\s+интеграл[аы]?"
    r"|двойн\w*\s+интеграл[аы]?"
    r"|тройн\w*\s+интеграл[аы]?"
    r"|комплексн\w*\s+числ[ао]"
    r"|непрерывн\w*\s+распределени[ея]"
    r"|дискретн\w*\s+распределени[ея]"
    r"|равномерн\w*\s+распределени[ея]"
    r"|пуассоновск\w*\s+распределени[ея]"
    r"|биномиальн\w*\s+распределени[ея]"
    r"|подъ[её]мн\w*\s+сил[ыа]"
    r"|аэродинамическ\w*\s+сил[ыа]"
    r"|момент\s+силы"
    r"|его\s+признаки|е[её]\s+признаки|\d+\s+признак"
    r"|кронкеровск\w*\s+формул[ыа]"
    r"|схема\s+и\s+формулы"
    r"|обратн\w*\s+матриц[аы]|матрицы"
    r"|производн\w*\s+и\s+дифференциал"
    r"|случайной\s+величины"
    r"|табличн\w*\s+интеграл[аы]?|без\s+формулы"
    r"|задачи|исследование\s+функций|и\s+примеры|и\s+методы|метод,\s*система"
    r"|условия\s+когерентности"
    r"|график\s+функции"
    r"|приближ[её]нн\w*\s+метод[аы]?"
    r"|последовательност[ьи]\s+и\s+ряд[аы]?"
    r"|линейн\w*\s+преобразовани[ея]"
    r"|законы\s+и\s+уравнения"
    r"|форма,\s*уравнения"
    r"|\(обобщ[её]нные\)\s+интегралы"
    r"|(?:,|\s+и)\s+(?:интегралы|производные|пределы|ряды|законы|теоремы|формулы|уравнения|матрицы|векторы|функции)"
    r")$"
)

_DEFECT_REGEXES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("empty_quotes", re.compile(r'«\s*»|""|“\s*”|\'\s*\'|\(\s*\)')),
    ("space_before_punct", re.compile(r"\s,|,\s*,|:\s*,|;\s*,|\s;|\s:|\s\.(?!\.)")),
    ("broken_brackets", re.compile(r"\(\s*[,.;:]|[,:;]\s*\)|«\s+|\s+»")),
    ("broken_abbrev", re.compile(r"(?i)им\.\s*\.|К\.\s*:|\bгр\.\s*\)|\(\s*6В\s*\)")),
    ("double_space", re.compile(r"  +")),
    ("broken_bfu", re.compile(r'(?i)БФУ\s+им\.\s*\.|БФУ\s+им\.\s*"')),
    ("unclosed_quote", re.compile(r"«[^»]*$")),
    ("dangling_prep_conj", re.compile(r"(?i)\s+(?:и|или|по|в|на|для|о|об|от|из|с|к)\s*(?:\[|$)")),
    ("truncated_tail_punct", re.compile(r"[,:;]\s*$")),
    (
        "truncated_science_mid",
        re.compile(
            r"(?i)\b(?:опыты?|закон[аы]?|теорем[аы]|формул[аы]|сил[аы]|признак[иа]?"
            r"|метод[аы]?|интеграл[аы]?|преобразовани[ея]|распределени[ея]|атом"
            r"|гипотез[аы]|эффект|правил[оа]|критери[йя]|принцип|смещени[яе]"
            r"|диаграмм[аы]|уравнени[ея]|матриц[аы]|алгоритм|оду|игра|задачник"
            r"|тетрадь|через)\s*[,:;)]"
        ),
    ),
    (
        "truncated_science_end",
        re.compile(
            r"(?i)\b(?:опыты?|закон[аы]?|теорем[аы]|формул[аы]|сил[аы]|признак[иа]?"
            r"|метод[аы]?|интеграл[аы]?|ряд[аы]?|преобразовани[ея]|распределени[ея]"
            r"|атом|гипотез[аы]|эффект|правил[оа]|уравнени[ея]|критери[йя]"
            r"|принцип|смещени[яе]|матриц[аы]|алгоритм)\s*(?:\[Фото|$)"
        ),
    ),
    ("group_noise_in_title", re.compile(r"МЗО\s*107БВ\s*25")),
    ("empty_formula_parens", re.compile(r"(?i)\(\s*формула\s*\)")),
    ("missing_leading_word", re.compile(r"^1\s+и\s+3\s+по\s+начертательной\s+геометрии:")),
    ("dangling_where_comma", re.compile(r"(?i)\bгде,\s*функция\b")),
)

_BENIGN_MID_PUNCT_RE = re.compile(
    r"(?i)(?:,\s*метод,\s*система|,\s*уравнения,|,\s*матрицы,|,\s*силы,|,\s*алгоритмы?,"
    r"|,\s*законы,|,\s*интегралы,|,\s*ряды,|,\s*признаки,|,\s*формулы,|,\s*теоремы,"
    r"|,\s*распределения,|,\s*диаграммы,|,\s*опыты,|,\s*уравнение,)"
)

_SLOT_STEMS: tuple[tuple[str, str], ...] = (
    (r"опыты", r"опыт\w*"),
    (r"законы", r"закон\w*"),
    (r"закон", r"закон\w*"),
    (r"теорема", r"теорем\w*"),
    (r"формула", r"формул\w*"),
    (r"сила", r"сил\w*"),
    (r"признаки", r"признак\w*"),
    (r"метод", r"метод\w*"),
    (r"уравнение", r"уравнени\w*"),
    (r"диаграммы", r"диаграмм\w*"),
    (r"эффект", r"эффект\w*"),
    (r"распределения", r"распределени\w*"),
    (r"атом", r"атом\w*"),
    (r"матрица", r"матриц\w*"),
    (r"критерий", r"критери\w*"),
    (r"алгоритм", r"алгоритм\w*"),
    (r"гипотеза", r"гипотез\w*"),
    (r"смещения", r"смещени\w*"),
    (r"ОДУ", r"ОДУ"),
    (r"игра", r"игр\w*"),
    (r"ряда", r"ряд\w*"),
)

_ADJECTIVE_EPONYM_MAP: dict[str, str] = {
    "кулоновск": "Кулона",
    "гауссов": "Гаусса",
    "ньютонов": "Ньютона",
    "эйлеров": "Эйлера",
    "пуассонов": "Пуассона",
    "максвеллов": "Максвелла",
    "лагранжев": "Лагранжа",
    "фурье": "Фурье",
    "лоренцев": "Лоренца",
}

_SLOT_TOKEN_RE = re.compile(
    r"(?P<head>\b(?:опыты|законы|закон|теорема|формула|сила|признаки|метод|уравнение"
    r"|диаграммы|эффект|распределения|атом|матрица|критерий|алгоритм|гипотеза"
    r"|смещения|ОДУ|игра|ряда)\b)"
    r"(?P<sep>\s*[,:;)]|\s*$)",
    re.IGNORECASE,
)

_EPONYM_CAPTURE_RE_TEMPLATE = (
    r"(?i:\b{head_pat}(?:\s+и\s+\w+|\s+[а-яё]+){{0,2}}\s+)"
    r"(?P<name>[А-ЯЁ][а-яё]+(?:[\-–—][А-ЯЁ][а-яё]+){{0,2}}"
    r"(?:\s*,\s*[А-ЯЁ][а-яё]+(?:\s+и\s+[А-ЯЁ][а-яё]+)?|\s+и\s+[А-ЯЁ][а-яё]+)?)"
)


def _norm(token: str) -> str:
    return token.lower().replace("ё", "е")


def _is_whitelisted_name(name: str) -> bool:
    """Проверяет, что каждое имя в кандидате относится к whitelist учёных."""
    words = [w for w in re.split(r"[\s,]+", name.strip()) if w and _norm(w) != "и"]
    if not words:
        return False
    for word in words:
        norm = _norm(word).replace("–", "-").replace("—", "-")
        if norm in _ALL_SCIENTIST_FORMS:
            continue
        parts = [p for p in norm.split("-") if p]
        if len(parts) >= 2 and all(p in _ALL_SCIENTIST_FORMS for p in parts):
            continue
        return False
    return True


def _trim_eponym_phrase(phrase: str) -> str:
    """Оставляет только непрерывный префикс из whitelist-учёных (и союза `и`)."""
    raw_tokens = re.findall(r"[А-ЯЁа-яё]+(?:[\-–—][А-ЯЁа-яё]+)*|,", phrase)
    kept: list[str] = []
    for tok in raw_tokens:
        if tok == ",":
            if kept and kept[-1] != ",":
                kept.append(",")
            continue
        if _norm(tok) == "и":
            if kept and kept[-1] not in (",", "и"):
                kept.append("и")
            continue
        if _is_whitelisted_name(tok):
            kept.append(tok)
        else:
            break
    while kept and kept[-1] in (",", "и"):
        kept.pop()
    return " ".join(kept).replace(" ,", ",").strip()


def _is_benign_truncated_end(title: str) -> bool:
    stripped = re.sub(r"\s*\[[^\]]+\]\s*$", "", title.strip())
    return bool(_VALID_SCIENCE_ENDINGS_RE.search(stripped))


def is_damaged_title(title: str | None) -> list[str]:
    """Возвращает коды дефектов заголовка (пустой список = заголовок чистый)."""
    t = str(title or "")
    if not t.strip():
        return ["empty"]
    reasons: list[str] = []
    for name, pat in _DEFECT_REGEXES:
        if not pat.search(t):
            continue
        if name == "truncated_science_end" and _is_benign_truncated_end(t):
            continue
        if name == "truncated_science_mid":
            hits = list(pat.finditer(t))
            real_hole = False
            for m in hits:
                frag = m.group(0)
                before = t[max(0, m.start() - 25) : m.end()]
                if re.search(r"\s[,:;)]", frag):
                    real_hole = True
                    break
                if not _BENIGN_MID_PUNCT_RE.search(before):
                    if " ," in t or " ;" in t or " :" in t or " )" in t:
                        real_hole = True
                        break
            if not real_hole:
                continue
        if name == "unclosed_quote":
            if "«" in t and "»" not in t:
                reasons.append(name)
            continue
        reasons.append(name)
    return reasons
