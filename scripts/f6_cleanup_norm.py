"""Алгоритмы нормализации ФИО, снятия диакритики/гомоглифов и склейки HTML-осколков (Pillar 2)."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

_SPACE_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^а-яa-z0-9\-\s]+", re.IGNORECASE)
_CYR_CHAR_RE = re.compile(r"[А-Яа-яЁё]")
_PATRONYMIC_NOM_RE = re.compile(r"(?:ович|евич|ич|овна|евна|ична|инична)$", re.IGNORECASE)
_PATRONYMIC_OBLIQUE_RE = re.compile(
    r"^(.+?)(?:(ович|евич|ич)(?:у|а|ем|ом|е)|(овн|евн|ичн)(?:е|ы|ой|ою|у))$",
    re.IGNORECASE,
)
_SPLIT_SOFT_SIGN_RE = re.compile(
    r"([А-ЯЁ][а-яё]{2,})\s+ь\s+(евич|евна|ич|ична)\b",
    re.IGNORECASE,
)

_LATIN_TO_CYR_HOMOGLYPHS: dict[str, str] = {
    "a": "а", "c": "с", "e": "е", "k": "к", "o": "о", "p": "р", "x": "х", "y": "у",
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
}

_FIRST_OBLIQUE_TO_NOM: dict[str, str] = {
    "александру": "александр", "александра": "александр",
    "алексею": "алексей", "алексея": "алексей",
    "анатолию": "анатолий", "анатолия": "анатолий",
    "андрею": "андрей", "андрея": "андрей",
    "антону": "антон", "антона": "антон",
    "аркадию": "аркадий", "аркадия": "аркадий",
    "артему": "артем", "артема": "артем",
    "артемию": "артемий", "артемия": "артемий",
    "борису": "борис", "бориса": "борис",
    "вадиму": "вадим", "вадима": "вадим",
    "валентину": "валентин", "валентина": "валентин",
    "валерию": "валерий", "валерия": "валерий",
    "василию": "василий", "василия": "василий",
    "виктору": "виктор", "виктора": "виктор",
    "виталию": "виталий", "виталия": "виталий",
    "владимиру": "владимир", "владимира": "владимир",
    "владиславу": "владислав", "владислава": "владислав",
    "вячеславу": "вячеслав", "вячеслава": "вячеслав",
    "геннадию": "геннадий", "геннадия": "геннадий",
    "георгию": "георгий", "георгия": "георгий",
    "григорию": "григорий", "григория": "григорий",
    "даниилу": "даниил", "даниила": "даниил",
    "денису": "денис", "дениса": "денис",
    "дмитрию": "дмитрий", "дмитрия": "дмитрий",
    "евгению": "евгений", "евгения": "евгений",
    "егору": "егор", "егора": "егор",
    "ивану": "иван", "ивана": "иван",
    "игорю": "игорь", "игоря": "игорь",
    "илье": "илья", "ильи": "илья",
    "кириллу": "кирилл", "кирилла": "кирилл",
    "константину": "константин", "константина": "константин",
    "леониду": "леонид", "леонида": "леонид",
    "льву": "лев", "льва": "лев",
    "максиму": "максим", "максима": "максим",
    "михаилу": "михаил", "михаила": "михаил",
    "никите": "никита", "никиты": "никита",
    "николаю": "николай", "николая": "николай",
    "олегу": "олег", "олега": "олег",
    "павлу": "павел", "павла": "павел",
    "петру": "петр", "петра": "петр",
    "роману": "роман", "романа": "роман",
    "руслану": "руслан", "руслана": "руслан",
    "сергею": "сергей", "сергея": "сергей",
    "станиславу": "станислав", "станислава": "станислав",
    "степану": "степан", "степана": "степан",
    "тимофею": "тимофей", "тимофея": "тимофей",
    "федору": "федор", "федора": "федор",
    "юрию": "юрий", "юрия": "юрий",
    "якову": "яков", "якова": "яков",
    "ярославу": "ярослав", "ярослава": "ярослав",
    "алле": "алла", "аллы": "алла",
    "анастасии": "анастасия", "анне": "анна", "анны": "анна",
    "валентине": "валентина", "валентины": "валентина",
    "валерии": "валерия", "вере": "вера", "веры": "вера",
    "виктории": "виктория", "галине": "галина", "галины": "галина",
    "дарье": "дарья", "дарьи": "дарья",
    "екатерине": "екатерина", "екатерины": "екатерина",
    "елене": "елена", "елены": "елена",
    "елизавете": "елизавета", "елизаветы": "елизавета",
    "зое": "зоя", "зои": "зоя",
    "ирине": "ирина", "ирины": "ирина",
    "ксении": "ксения", "ларисе": "лариса", "ларисы": "лариса",
    "любови": "любовь", "любви": "любовь",
    "людмиле": "людмила", "людмилы": "людмила",
    "маргарите": "маргарита", "маргариты": "маргарита",
    "марине": "марина", "марины": "марина",
    "марии": "мария", "надежде": "надежда", "надежды": "надежда",
    "наталии": "наталия", "наталье": "наталья", "натальи": "наталья",
    "нине": "нина", "нины": "нина",
    "оксане": "оксана", "оксаны": "оксана",
    "ольге": "ольга", "ольги": "ольга",
    "полине": "полина", "полины": "полина",
    "светлане": "светлана", "светланы": "светлана",
    "софии": "софия", "софье": "софья", "софьи": "софья",
    "тамаре": "тамара", "тамары": "тамара",
    "татьяне": "татьяна", "татьяны": "татьяна",
    "юлии": "юлия",
}


def strip_display_diacritics_and_homoglyphs(text: str | None) -> str:
    """Убирает постороннюю диакритику (`é->е`, сохраняя `ё` и `й`) и латинские гомоглифы в кириллице."""
    raw = str(text or "")
    if not raw:
        return ""
    out_chars: list[str] = []
    for ch in raw:
        if ch in ("й", "Й", "ё", "Ё"):
            out_chars.append(ch)
            continue
        decomposed = unicodedata.normalize("NFKD", ch)
        for sub in decomposed:
            if not unicodedata.combining(sub):
                out_chars.append(sub)
    cleaned = "".join(out_chars)
    if _CYR_CHAR_RE.search(cleaned):
        cleaned = "".join(_LATIN_TO_CYR_HOMOGLYPHS.get(c, c) for c in cleaned)
    return _SPACE_RE.sub(" ", cleaned).strip()


def strip_diacritics_and_homoglyphs(text: str | None) -> str:
    """Убирает диакритику (`é->е`, `ё->е`, сохраняя `й`) и латинские гомоглифы в кириллице."""
    return strip_display_diacritics_and_homoglyphs(text).replace("ё", "е").replace("Ё", "Е")


def norm_yo(text: str | None) -> str:
    return strip_diacritics_and_homoglyphs(text).lower().strip()


def fio_tokens(full_name: str | None) -> list[str]:
    cleaned = _NON_WORD_RE.sub(" ", norm_yo(full_name))
    return [tok for tok in cleaned.split() if tok]


def canonical_review_hash(teacher_id: int, raw_text: str) -> str:
    norm_text = norm_yo(raw_text)
    return hashlib.sha256(f"t:{int(teacher_id)}|{norm_text[:2000]}".encode("utf-8")).hexdigest()


def build_canonical_teacher_registry(teachers: list[dict[str, Any]]) -> dict[tuple[str, str], list[str]]:
    """Реестр `(first_norm, patronymic_norm) -> [surname_display, ...]` по `schedule_guid IS NOT NULL`."""
    reg: dict[tuple[str, str], list[str]] = {}
    for t in teachers:
        if not t.get("schedule_guid"):
            continue
        parts = _SPACE_RE.sub(" ", strip_diacritics_and_homoglyphs(t.get("full_name"))).split()
        if len(parts) == 3 and _PATRONYMIC_NOM_RE.search(parts[2]):
            key = (parts[1].lower(), parts[2].lower())
            reg.setdefault(key, []).append(parts[0])
    return reg


def _cap_word(word: str) -> str:
    if not word:
        return word
    return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-") if p)


def glue_html_fragments(
    full_name: str | None,
    canonical_registry: dict[tuple[str, str], list[str]] | None = None,
) -> str:
    """Склеивает разорванные inline-тегами фрагменты ФИО (`Б а ... лыш` -> `Балыш ...`)."""
    work = strip_display_diacritics_and_homoglyphs(full_name)
    if not work:
        return ""
    work = _SPLIT_SOFT_SIGN_RE.sub(r"\1\2", work)
    words = work.split()
    if (
        len(words) >= 4
        and words[0][:1].islower()
        and (_PATRONYMIC_NOM_RE.search(words[2]) or _PATRONYMIC_OBLIQUE_RE.match(words[2]))
        and any(len(w) <= 2 for w in words[3:])
    ):
        reconstructed = "".join(words[3:]) + words[0]
        surname = _cap_word(reconstructed)
        if canonical_registry:
            cands = canonical_registry.get((words[1].lower(), words[2].lower())) or []
            for cand in cands:
                if cand.lower() == surname.lower():
                    surname = cand
                    break
        return f"{surname} {words[1]} {words[2]}"
    return " ".join(words)


def _oblique_surname_to_nom(surname: str, *, is_female: bool) -> str:
    s = surname.lower()
    if is_female:
        for suf in ("овой", "евой", "иной", "ыной", "овой", "овою", "евою"):
            if s.endswith(suf) and len(s) > len(suf) + 1:
                return s[:-len(suf)] + suf[:2] + "а"
        if s.endswith(("ской", "цкой")) and len(s) > 5:
            return s[:-2] + "ая"
        if s.endswith(("ове", "еве", "ине", "ыне")) and len(s) > 4:
            return s[:-1] + "а"
        return s
    for suf in ("ову", "ова", "еву", "ева", "ину", "ина", "ыну", "ына"):
        if s.endswith(suf) and len(s) > len(suf) + 1:
            return s[:-1]
    if s.endswith(("скому", "ского", "цкому", "цкого")) and len(s) > 6:
        idx = -3 if s.endswith(("ому", "ого")) else -2
        return s[:idx] + "ий"
    return s


def normalize_dative_genitive_fio(tokens: list[str]) -> list[str]:
    """Приводит 3-словные дательные/родительные формы (`Аркадию Максимовичу Медведеву`) к именительному."""
    if len(tokens) != 3:
        return tokens
    m_pat = _PATRONYMIC_OBLIQUE_RE.match(tokens[1])
    if not m_pat:
        return tokens
    if m_pat.group(2):
        nom_pat = f"{m_pat.group(1)}{m_pat.group(2)}"
        is_female = False
    else:
        nom_pat = f"{m_pat.group(3)}{m_pat.group(4)}а"
        is_female = True
    t0 = tokens[0].lower()
    nom_first = _FIRST_OBLIQUE_TO_NOM.get(t0, t0)
    nom_surname = _oblique_surname_to_nom(tokens[2], is_female=is_female)
    return [nom_surname, nom_first, nom_pat]


def canonical_fio_tokens(
    full_name: str | None,
    canonical_registry: dict[tuple[str, str], list[str]] | None = None,
) -> list[str]:
    """Канонические токены ФИО (без диакритики/гомоглифов, со склейкой HTML и нормализацией падежа)."""
    glued = glue_html_fragments(full_name, canonical_registry=canonical_registry)
    toks = fio_tokens(glued)
    if len(toks) == 3:
        toks = normalize_dative_genitive_fio(toks)
    return toks


def repair_teacher_display_name(
    row: dict[str, Any],
    canonical_registry: dict[tuple[str, str], list[str]] | None = None,
) -> dict[str, Any] | None:
    """Возвращает `{id, old_full_name, full_name, surname, normalized_name}` для битой карточки или None."""
    raw_full = str(row.get("full_name") or "").strip()
    if not raw_full:
        return None
    glued = glue_html_fragments(raw_full, canonical_registry=canonical_registry)
    old_norm = str(row.get("normalized_name") or "").strip()
    norm_has_defect = old_norm != norm_yo(old_norm)
    if glued == _SPACE_RE.sub(" ", raw_full).strip() and not norm_has_defect:
        return None
    parts = glued.split()
    if len(parts) < 2:
        return None
    surname_clean = _cap_word(parts[0])
    rest = [_cap_word(p) for p in parts[1:]]
    new_full = " ".join([surname_clean, *rest])

    new_surname = norm_yo(surname_clean)
    if len(parts) == 3:
        new_norm = f"{new_surname} {norm_yo(parts[1])[:1]}{norm_yo(parts[2])[:1]}"
    elif len(parts) == 2:
        new_norm = f"{new_surname} {norm_yo(parts[1])[:1]}"
    else:
        initials = "".join(norm_yo(p)[:1] for p in parts[1:] if norm_yo(p))
        new_norm = f"{new_surname} {initials}".strip()

    old_surname = str(row.get("surname") or "").strip()
    if new_full == raw_full and new_surname == old_surname and new_norm == old_norm:
        return None
    return {
        "id": int(row["id"]),
        "old_full_name": raw_full,
        "full_name": new_full,
        "surname": new_surname,
        "normalized_name": new_norm,
    }
