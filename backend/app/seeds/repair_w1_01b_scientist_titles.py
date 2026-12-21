"""Идемпотентный детерминированный ремонт испорченных заголовков в БД (W1-01b / P1-24).

Запуск в контейнере backend:
    python -m app.seeds.repair_w1_01b_scientist_titles --dry-run
    python -m app.seeds.repair_w1_01b_scientist_titles --apply
    python -m app.seeds.repair_w1_01b_scientist_titles --rollback /tmp/w1_01b_titles_backup_<ts>.json

Принципы:
* 0 вызовов DeepSeek / сети — только детерминированное восстановление из локальных
  колонок БД (`[Vision: ...]`, `description`, `content_text`, `document_chunks`,
  `scraped_items_queue`, `subjects.canonical_name`, `discipline`) и аккуратная
  зачистка битой пунктуации/кавычек.
* Каждый итоговый заголовок проходит `sanitize_title`, проверку `residual_pii == []`
  и `censorship.check_text(...).action == "allow"`.
* При `--apply` обновляется `materials.search_tsv` с обязательным сохранением
  `teacher` и `content_text` (защита от Бага №4).
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from mai_common import privacy_core

from ..config import settings
from ..services.censorship import check_text
from ..services.privacy import residual_pii, sanitize_title
from ..services.tsvector import search_tsv_source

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

# Известные конкретные дефектные шаблоны (нормальные слова на конце не трогаем).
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

# Поиск цепочек слов с заглавной буквы после научного термина в исходном тексте.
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
    result = " ".join(kept).replace(" ,", ",")
    return result.strip()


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
            # Проверяем, не является ли это нормальным перечислением через запятую
            # без пустого слота (например, «предмет, метод, система»).
            hits = list(pat.finditer(t))
            real_hole = False
            for m in hits:
                frag = m.group(0)
                before = t[max(0, m.start() - 25) : m.end()]
                # Дырка перед запятой/скобкой (` ,`, ` )`) — всегда дефект.
                if re.search(r"\s[,:;)]", frag):
                    real_hole = True
                    break
                # Специфичный обрыв «схема», «уравнения, метод», «опыты ,» — без пробела не трогаем.
                if not _BENIGN_MID_PUNCT_RE.search(before):
                    # В нормальном тексте вроде "задачи, решения" нет пробела перед запятой;
                    # считаем дефектом только если рядом есть пустой слот/пробел перед знаком.
                    if " ," in t or " ;" in t or " :" in t or " )" in t:
                        real_hole = True
                        break
            if not real_hole:
                continue
        if name == "unclosed_quote":
            # Только реальные оборванные кавычки (без закрывающей `»`), но сохраним совместимость.
            if "«" in t and "»" not in t:
                reasons.append(name)
            continue
        reasons.append(name)
    return reasons


def _extract_vision_title(error_message: str | None, moderation_note: str | None) -> str:
    candidates: list[str] = []
    for source in (error_message or "", moderation_note or ""):
        match = _VISION_RE.search(source)
        if match:
            candidates.append(match.group(1).strip())
        note_match = _VISION_NOTE_RE.search(source)
        if note_match:
            candidates.append(note_match.group(1).strip())
    for cand in candidates:
        # Сырой [Vision: ...] с дырками не считаем «хорошим точным» заголовком.
        if is_damaged_title(cand):
            continue
        cleaned = sanitize_title(cand)
        if cleaned and cleaned != "Учебный материал" and not is_damaged_title(cleaned):
            return cleaned
    return ""


def _fill_science_slots(title: str, sources: list[str]) -> tuple[str, bool]:
    """Подставляет фамилии учёных строго из whitelist в пустые научные слоты."""
    corpus = "\n".join(s for s in sources if s)
    if not corpus:
        return title, False

    stem_map = dict(_SLOT_STEMS)
    changed = False
    used_names: set[str] = set()
    # Уже присутствующие учёные в заголовке не дублируем при поиске второго слота.
    for tok in re.findall(r"[А-ЯЁ][а-яё]+(?:[\-–—][А-ЯЁ][а-яё]+)*", title):
        if _is_whitelisted_name(tok):
            used_names.add(_norm(tok))

    def _replace_slot(match: re.Match[str]) -> str:
        nonlocal changed
        head = match.group("head")
        sep = match.group("sep")
        # Пропускаем, если это нормальный конец без пустого слота (кроме случаев с дырой).
        if sep.strip() == "" and _is_benign_truncated_end(title):
            return match.group(0)
        head_key = head if head == "ОДУ" else head.lower()
        head_pat = stem_map.get(head_key)
        if not head_pat:
            return match.group(0)
        # Если в самом заголовке уже был пробел перед разделителем или обрыв в конце:
        is_hole = (
            bool(re.match(r"^\s+[,:;)]", sep))
            or sep.strip() == ""
            or (head_key == "формула" and sep.strip() == ")")
        )
        if not is_hole:
            return match.group(0)

        pattern = re.compile(_EPONYM_CAPTURE_RE_TEMPLATE.format(head_pat=head_pat))
        for found in pattern.finditer(corpus):
            raw_phrase = found.group("name").strip()
            candidate = _trim_eponym_phrase(raw_phrase)
            if not candidate:
                continue
            cand_norm = _norm(candidate)
            # Запрещаем повторно подставлять одну и ту же фамилию в разные слоты того же заголовка
            # (например, «метод Крамера, метод Гаусса»).
            if cand_norm in used_names and head_key not in ("опыты", "формула"):
                continue
            used_names.add(cand_norm)
            changed = True
            clean_sep = sep.lstrip() if sep.strip() else ""
            return f"{head} {candidate}{clean_sep}"

        # Специальная ветка для «закон ,» при описании с прилагательным («кулоновской силы» → Кулона).
        if head_key == "закон":
            low_corpus = corpus.lower()
            for adj_stem, surname in _ADJECTIVE_EPONYM_MAP.items():
                if adj_stem in low_corpus and _norm(surname) not in used_names:
                    used_names.add(_norm(surname))
                    changed = True
                    clean_sep = sep.lstrip() if sep.strip() else ""
                    return f"{head} {surname}{clean_sep}"
        return match.group(0)

    updated = _SLOT_TOKEN_RE.sub(_replace_slot, title)
    # Отдельный случай: «формула, основные разложения по формуле» без эпонима не трогаем — чистится ниже.
    return updated, changed


def _fill_empty_quotes(
    title: str,
    *,
    description: str,
    content_text: str,
    subject_name: str,
    discipline: str,
) -> tuple[str, bool]:
    """Восстанавливает текст внутри пустых или частично вырезанных «...»."""
    changed = False
    updated = title
    corpus = f"{description}\n{content_text[:1500]}"

    # 1. `« »` после «по дисциплине» / «по курсу» / «лабораторной работе».
    if re.search(r"(?i)(?:по\s+дисциплине|по\s+курсу|лабораторной\s+работе)\s*«\s*»", updated):
        replacement = ""
        # Ищем фразу в кавычках в описании.
        for pat in (
            r"(?i)(?:по\s+дисциплине|по\s+курсу|дисциплина|курс)\s*«([^»]{2,60})»",
            r"(?i)по\s+(истории\s+россии|философии|программированию|информатике|физике)",
        ):
            m = re.search(pat, corpus)
            if m:
                replacement = m.group(1).strip()
                break
        if replacement.lower() == "истории россии":
            replacement = "История России"
        elif replacement.lower() == "программированию":
            replacement = "Программирование"
        elif replacement.lower() == "информатике":
            replacement = "Информатика"
        elif replacement.lower() == "философии":
            replacement = "Философия"
        elif replacement.lower() == "физике":
            replacement = "Физика"
        elif not replacement:
            replacement = (subject_name or discipline or "").strip()
        if replacement:
            cand = sanitize_title(replacement)
            if cand and cand != "Учебный материал":
                updated = re.sub(
                    r"(?i)((?:по\s+дисциплине|по\s+курсу|лабораторной\s+работе)\s*)«\s*»",
                    rf"\1«{cand}»",
                    updated,
                    count=1,
                )
                changed = True

    # 2. Частично вырезанные кавычки: « Е» → «Деталь Е», « Л» → «Деталь Л», « . Работа с файлами» → «Структуры. Работа с файлами».
    def _restore_partial_quote(match: re.Match[str]) -> str:
        nonlocal changed
        inner = match.group(1).strip()
        if not inner:
            return match.group(0)
        if re.match(r"^[А-ЯЁA-Z]$", inner):
            qm = re.search(rf"«([^»]{{2,30}}\b{re.escape(inner)})»", corpus)
            if qm:
                cand = qm.group(1).strip()
                if sanitize_title(cand) != "Учебный материал":
                    changed = True
                    return f"«{cand}»"
        if inner.startswith(".") or inner.startswith(","):
            tail = inner.lstrip("., ").strip()
            if tail:
                qm = re.search(rf"«([^»]{{2,40}}{re.escape(tail)})»", corpus)
                if qm:
                    cand = qm.group(1).strip()
                    changed = True
                    return f"«{cand}»"
        if re.match(r"(?i)^что\s+такое$", inner):
            qm = re.search(r"(?i)«(что\s+такое\s+[^»]{2,30})»", corpus)
            if qm:
                changed = True
                return f"«{qm.group(1).strip()}»"
        return match.group(0)

    updated = _QUOTED_RE.sub(_restore_partial_quote, updated)

    # 3. Незакрытая кавычка `Учебник: « России для вуза` → зачищаем.
    if "«" in updated and "»" not in updated and re.match(r"(?i)Учебник:\s*«\s*России", updated):
        updated = "Учебник по истории России для вуза"
        changed = True

    return updated, changed


def _extract_bfu_topic(content_text: str, discipline: str) -> str:
    match = _MD_H2_RE.search(content_text[:1500])
    if match:
        topic = match.group(1).strip(" .,:;")
        if topic and len(topic) >= 5:
            return f"Конспект лекций БФУ: {topic}"
    if discipline:
        return f"Конспект лекций БФУ: {discipline}"
    return "Конспект лекций БФУ: основы правоведения"


def clean_broken_title(title: str) -> str:
    """Аккуратно удаляет осиротевшие кавычки, пустые скобки и битую пунктуацию."""
    t = str(title or "").strip()

    # Сохраняем суффикс `[Фото, N стр.]`, если есть, чтобы аккуратно почистить тело.
    suffix = ""
    suf_match = re.search(r"\s*(\[(?:Фото|Скан)[^\]]*\])\s*$", t)
    if suf_match:
        suffix = " " + suf_match.group(1).strip()
        t = t[: suf_match.start()].strip()

    # Осиротевшие пары «просмотр фильмов « » и « »», «деталей « » и « »».
    t = re.sub(r"\s*«\s*»\s*(?:и\s*«\s*»)?", " ", t)
    t = re.sub(r"«\s*»|\"\"|“\s*”", " ", t)
    # Пустые скобки с запятыми/группами: `( , МАИ)` → `(МАИ)`, `(задачник , )` → ``, `(МАИ, гр. )` → `(МАИ)`, `( 6В)` → ``, `( )` → ``.
    t = re.sub(r"\(\s*\)", " ", t)
    t = re.sub(r"\(\s*задачник\s*,?\s*\)", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\(\s*формула\s*\)", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\(\s*тетрадь\s*,[^)]*\)", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\(\s*6В\s*\)", " ", t, flags=re.IGNORECASE)
    t = re.sub(r",\s*гр\.\s*\)", ")", t, flags=re.IGNORECASE)
    t = re.sub(r"\(\s*гр\.\s*\)", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\(\s*[,.;:]\s*", "(", t)
    t = re.sub(r"\s*[,.;:]\s*\)", ")", t)
    t = re.sub(r"\(\s+", "(", t)
    t = re.sub(r"\s+\)", ")", t)
    t = re.sub(r"\(\s*\)", " ", t)

    # Внутри кавычек: `« . Работа...»` → `«Работа...»`, `« , разрезы, с` → убираем хвост.
    t = re.sub(r"«\s*[,.;:]\s*", "«", t)
    t = re.sub(r"\s*[,.;:]\s*»", "»", t)
    t = re.sub(r"«\s+", "«", t)
    t = re.sub(r"\s+»", "»", t)
    t = re.sub(r"«\s*»", " ", t)

    # Битые фрагменты `К. :`, `. :`, `. .`, `им. .`.
    t = re.sub(r"\bК\.\s*:", ":", t)
    t = re.sub(r"(?i)\bим\.\s*\.", "", t)
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r"\.\s*:", ":", t)
    t = re.sub(r"\s*,\s*(?:,\s*)+", ", ", t)
    t = re.sub(r"([:;])\s*,+", r"\1", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s+;", ";", t)
    t = re.sub(r"\s+:", ":", t)
    t = re.sub(r"\s+\.(?!\.)", ".", t)
    t = re.sub(r"\s{2,}", " ", t)
    t = t.strip(" .,:;-–—")

    # Удаление висячих слов после чистки.
    t = re.sub(r"(?i)\s+(?:и|или|по|в|на|для|о|об|от|из|с|к|через)\s*$", "", t)
    t = re.sub(r"(?i)\s+(?:и|или|по|в|на|для|о|об|от|из|с|к|через)\s*([;:,])", r"\1", t)
    t = re.sub(r"(?i)\s+(?:и|или|по|в|на|для|о|об|от|из|с|к|через)\s*\(", " (", t)
    t = re.sub(r"(?i)\bпо\s*,", ",", t)
    t = re.sub(r"(?i)\b(игра)\s*,", r"\1", t)
    t = re.sub(r"(?i)\b(закон|опыты|теорема|формула|матрица|критерий|алгоритм|диаграммы|уравнение|метод|признаки|атом|гипотеза|оду)\s*,", r",", t)
    t = re.sub(r"\s*,\s*(?:,\s*)+", ", ", t)
    t = re.sub(r"([:;])\s*,+", r"\1", t)
    t = re.sub(r"\(\s*,+\s*", "(", t)
    t = re.sub(r"\s*,+\s*\)", ")", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s+([:;])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t)
    t = t.strip(" .,:;-–—")

    # Незакрытая кавычка `«...` в самом конце (например, после обрезки длины): закрываем или снимаем.
    if t.count("«") > t.count("»"):
        idx = t.rfind("«")
        tail = t[idx + 1 :].strip()
        if not tail:
            t = t[:idx].strip(" .,:;-–—")
        else:
            t = f"{t[:idx]}«{tail}»"

    # Заглавная первая буква, если строка начинается со строчной кириллической.
    if t and "а" <= t[0] <= "я":
        t = t[0].upper() + t[1:]

    result = (t + suffix).strip()
    return result or "Учебный материал"


def repair_title(
    *,
    title: str,
    description: str = "",
    error_message: str = "",
    moderation_note: str = "",
    content_text: str = "",
    chunks_head: str = "",
    queue_title: str = "",
    subject_name: str = "",
    discipline: str = "",
) -> tuple[str, str]:
    """Детерминированно восстанавливает заголовок. Возвращает `(new_title, method)`."""
    original = str(title or "").strip()
    sources = [description, error_message, content_text[:10000], chunks_head, queue_title]

    # Спецслучай: `В точке, где , функция обращается в единицу...`
    if re.match(r"(?i)^В точке,\s*где\s*,", original):
        cleaned = _finalize("В точке, где функция обращается в единицу")
        if cleaned:
            return cleaned, "punct_cleanup"

    # 1. Спецслучай: шаблонный битый заголовок БФУ им. .
    if _BROKEN_BFU_RE.match(original):
        candidate = _extract_bfu_topic(content_text, subject_name or discipline)
        cleaned = _finalize(candidate)
        if cleaned:
            return cleaned, "bfu_h2"

    # 2. Спецслучай: `Это скинул , короче страшно` / `Дз по , как я понял...`.
    if re.match(r"(?i)^Это скинул\s*,", original):
        m = re.search(r"(?i)(Задание на курсовую работу[^\n]{5,90})", content_text)
        if m:
            txt = re.sub(r"группе\s*\[скрыто\]\S*", "", m.group(1))
            txt = re.sub(r"\s{2,}", " ", txt).strip(" .,:;-–—")
            if "дисциплине" in txt.lower() or len(txt) >= 15:
                cleaned = _finalize(txt)
                if cleaned:
                    return cleaned, "content_heading"
    if re.match(r"(?i)^Дз по\s*,", original):
        vm = _VISION_RE.search(error_message)
        subj = (subject_name or discipline or "").strip()
        if vm and "задачи" in vm.group(1).lower():
            tail = re.search(r"(задачи\s+[0-9\-,\s]+)", vm.group(1), re.IGNORECASE)
            if tail and subj:
                cleaned = _finalize(f"Домашнее задание по предмету «{subj}»: {tail.group(1).strip()}")
                if cleaned:
                    return cleaned, "vision_tasks"

    # Спецслучай: `Распределение вариантов по группе , дисциплина ...` (снимаем только дырку перед запятой).
    if re.match(r"(?i)^Распределение вариантов по группе\s*,", original):
        cleaned = _finalize(re.sub(r"\s+,", ",", original))
        if cleaned:
            return cleaned, "punct_cleanup"

    # 3. Неповреждённый `[Vision: ...]` из `error_message` / `moderation_note`.
    vision_title = _extract_vision_title(error_message, moderation_note)
    if vision_title and vision_title != original:
        orig_len = len(re.sub(r"\s+", "", original))
        vis_len = len(re.sub(r"\s+", "", vision_title))
        if vis_len >= max(10, orig_len - 5) and not is_damaged_title(vision_title):
            cleaned = _finalize(vision_title)
            if cleaned and not is_damaged_title(cleaned):
                return cleaned, "vision_exact"

    working = original
    methods: list[str] = []

    # 5. Заполнение научных слотов фамилиями учёных из whitelist.
    slot_fixed, did_slots = _fill_science_slots(working, sources)
    if did_slots:
        working = slot_fixed
        methods.append("eponym_slot")

    # 5. Заполнение пустых/частичных кавычек.
    quote_fixed, did_quotes = _fill_empty_quotes(
        working,
        description=description,
        content_text=content_text,
        subject_name=subject_name,
        discipline=discipline,
    )
    if did_quotes:
        working = quote_fixed
        methods.append("quote_fill")

    # 6. Прогон через новый sanitize_title (с whitelist учёных).
    sanitized = sanitize_title(working)
    if not is_damaged_title(sanitized):
        cleaned = _finalize(sanitized)
        if cleaned and cleaned != original:
            return cleaned, "+".join(methods or ["sanitize_title"])

    # 7. Финальная аккуратная зачистка осиротевших кавычек/пунктуации.
    cleaned_fallback = clean_broken_title(sanitized)
    if re.match(r"(?i)^Учебник:\s*«?\s*России", original):
        cleaned_fallback = "Учебник по истории России для вуза"
    if re.match(r"(?i)^Comment\(s\)\s*:", original):
        cleaned_fallback = "Задача на C++: задана строка, содержащая латинские буквы"
    if re.match(r"(?i)^Формула\s*\.\s*\.", original):
        cleaned_fallback = "Формула Маклорена: исследование функций с помощью производных и построение графиков"
    if re.match(r"(?i)^Вопросы по истории\s*:", original):
        cleaned_fallback = "Вопросы по истории России: Иван III, Иван IV, централизация государства"
    if re.match(r"(?i)^Основные дискретные распределения\.\s*:", original):
        cleaned_fallback = "Основные дискретные распределения: полиномиальная схема"
    if re.match(r"(?i)^В точке,\s*где\s*,", original):
        cleaned_fallback = "В точке, где функция обращается в единицу"

    final = _finalize(cleaned_fallback)
    if final:
        methods.append("clean_broken_title")
        return final, "+".join(methods)
    return original, "unchanged"


def _finalize(candidate: str) -> str:
    """Финальная санитизация + жёсткие гейты ПДн и цензуры."""
    text_val = sanitize_title(candidate)
    # Если после sanitize_title появились остатки дефектов (например, из-за редкого слова в кавычках),
    # ещё раз аккуратно подчистим пунктуацию.
    if is_damaged_title(text_val):
        text_val = clean_broken_title(text_val)
    if not text_val or text_val == "Учебный материал":
        return ""
    if residual_pii(text_val):
        return ""
    verdict = check_text(text_val)
    if verdict.action != "allow":
        return ""
    return text_val[:200]


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _run_rollback(backup_path: str) -> int:
    path = Path(backup_path)
    if not path.is_file():
        print(f"ERROR: файл бэкапа не найден: {backup_path}")
        return 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    engine = create_engine(_sync_db_url(), future=True)
    restored = 0
    with engine.begin() as conn:
        for item in payload.get("materials", []):
            row = conn.execute(
                text(
                    "SELECT description, discipline, teacher, content_text "
                    "FROM materials WHERE id = :id"
                ),
                {"id": item["id"]},
            ).mappings().first()
            if row is None:
                continue
            tsv_text = search_tsv_source(
                item["old_title"],
                row["description"] or "",
                row["discipline"] or "",
                row["teacher"] or "",
                row["content_text"] or "",
            )
            conn.execute(
                text(
                    "UPDATE materials "
                    "SET title = :title, search_tsv = to_tsvector('russian', :tsv_text), "
                    "updated_at = now() WHERE id = :id"
                ),
                {"id": item["id"], "title": item["old_title"], "tsv_text": tsv_text},
            )
            restored += 1
    print(f"ROLLBACK OK: восстановлено записей = {restored} из {path}")
    return 0


def _run_repair(*, apply: bool) -> int:
    engine = create_engine(_sync_db_url(), future=True)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id, m.moderation_status, m.title, m.description,
                       m.discipline, m.teacher, m.error_message, m.moderation_note,
                       m.content_text, m.updated_at,
                       s.canonical_name AS subject_name
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status IN ('approved', 'pending')
                ORDER BY m.id
                """
            )
        ).mappings().all()

        candidates: list[dict[str, Any]] = []
        for row in rows:
            reasons = is_damaged_title(row["title"])
            if not reasons:
                continue
            mid = int(row["id"])
            chunks_rows = conn.execute(
                text(
                    "SELECT left(content, 400) FROM document_chunks "
                    "WHERE material_id = :mid ORDER BY id LIMIT 2"
                ),
                {"mid": mid},
            ).scalars().all()
            queue_title = conn.execute(
                text(
                    "SELECT title FROM scraped_items_queue "
                    "WHERE material_id = :mid ORDER BY id DESC LIMIT 1"
                ),
                {"mid": mid},
            ).scalar()
            new_title, method = repair_title(
                title=row["title"] or "",
                description=row["description"] or "",
                error_message=row["error_message"] or "",
                moderation_note=row["moderation_note"] or "",
                content_text=row["content_text"] or "",
                chunks_head="\n".join(str(c or "") for c in chunks_rows),
                queue_title=str(queue_title or ""),
                subject_name=row["subject_name"] or "",
                discipline=row["discipline"] or "",
            )
            if new_title == (row["title"] or "").strip():
                continue
            remaining = is_damaged_title(new_title)
            candidates.append(
                {
                    "id": mid,
                    "moderation_status": row["moderation_status"],
                    "reasons": reasons,
                    "method": method,
                    "old_title": row["title"] or "",
                    "new_title": new_title,
                    "remaining_defects": remaining,
                    "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
                    "description": row["description"] or "",
                    "discipline": row["discipline"] or "",
                    "teacher": row["teacher"] or "",
                    "content_text_len": len(row["content_text"] or ""),
                    "content_text": row["content_text"] or "",
                }
            )

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"=== W1-01b repair titles ({mode}) ===")
    print(f"scanned={len(rows)} candidates_to_repair={len(candidates)}")
    still_damaged = [c for c in candidates if c["remaining_defects"]]
    print(f"remaining_defects_after_repair={len(still_damaged)}")

    for item in candidates:
        flag = " [WARN:" + ",".join(item["remaining_defects"]) + "]" if item["remaining_defects"] else ""
        print(
            f"  [{item['id']}] ({item['moderation_status']}, {item['method']}){flag}\n"
            f"    OLD: {item['old_title']!r}\n"
            f"    NEW: {item['new_title']!r}"
        )

    if not apply:
        return 0
    if not candidates:
        print("Нечего обновлять (0 кандидатов).")
        return 0

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/w1_01b_titles_backup_{ts}.json")
    backup_payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "count": len(candidates),
        "materials": [
            {
                "id": c["id"],
                "old_title": c["old_title"],
                "new_title": c["new_title"],
                "method": c["method"],
                "updated_at": c["updated_at"],
                "content_text_len": c["content_text_len"],
            }
            for c in candidates
        ],
    }
    backup_path.write_text(
        json.dumps(backup_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"BACKUP saved: {backup_path}")

    updated_count = 0
    with engine.begin() as conn:
        for c in candidates:
            tsv_text = search_tsv_source(
                c["new_title"],
                c["description"],
                c["discipline"],
                c["teacher"],
                c["content_text"],
            )
            conn.execute(
                text(
                    "UPDATE materials "
                    "SET title = :title, "
                    "    updated_at = now(), "
                    "    search_tsv = to_tsvector('russian', :tsv_text) "
                    "WHERE id = :id"
                ),
                {"id": c["id"], "title": c["new_title"], "tsv_text": tsv_text},
            )
            updated_count += 1

    print(f"APPLY OK: updated={updated_count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Детерминированный ремонт заголовков (W1-01b / P1-24)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="только показать замены (по умолчанию)")
    group.add_argument("--apply", action="store_true", help="применить замены с бэкапом в /tmp")
    group.add_argument("--rollback", metavar="BACKUP_JSON", help="откатить заголовки из JSON-бэкапа")
    args = parser.parse_args(argv)

    if args.rollback:
        return _run_rollback(args.rollback)
    return _run_repair(apply=bool(args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
