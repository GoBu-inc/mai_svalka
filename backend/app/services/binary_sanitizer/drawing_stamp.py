"""Детектор чертежей ГОСТ 2.104 (ЕСКД) и точечная санитизация основной надписи (Milestone 2B)."""
from __future__ import annotations

import logging
import re
import statistics
from typing import Sequence

from mai_common.privacy_core.names_dict import (
    _has_surname_suffix, _is_camel_case_person, _is_two_word_person, _teacher_matches,
)
from mai_common.privacy_core.patterns import (
    CODE_AT_TOKENS, _ANY_URL_RE, _EMAIL_RE, _GIT_RE, _GROUP_ANY_RE,
    _GROUP_SHORT_DETECT_RE, _LOCAL_PATH_RE, _NICK_RE, _OCR_GROUP_FUZZY_RE,
    _OCR_INIT_CHAR, _PERSON_FULL_RE, _PERSON_INITIALS_RE, _PHONE_RE,
    _SECRET_TOKEN_RE, _SOCIAL_RE, _STUDENT_ID_RE, _TELEGRAM_RE, _looks_like_group_code,
)
from mai_common.privacy_core.scientists import (
    _HISTORICAL_PERSONS, _TITLE_KEEP_WORDS, _is_non_surname_word,
    _is_protected_scientist_token, _norm_ru,
)
from .drawing_stamp_grid import (  # noqa: F401
    _DRAWING_MAX_TEXT_RATIO,
    _DRAWING_MIN_PATHS,
    _ESKD_CORE_ANCHORS,
    _ESKD_EXTRA_ANCHORS,
    _RASTER_EDGE_THRESHOLD,
    _RASTER_MIN_EDGE_DENSITY,
    DrawingClassification,
    WordBox,
    _detect_stamp_orientation_and_bbox,
    _from_upright,
    _match_anchor_names,
    _to_upright,
    _tok_norm,
    _upright_dims,
    _words_from_fitz_page,
    _words_from_ocr_data,
    classify_drawing_page,
    classify_raster_drawing_page,
    classify_vector_drawing_page,
    compute_edge_density,
)
from .text_shield import SanitizeContext

_STUDENT_ROLE_RE = re.compile(
    r"^(?:разраб\.?|разработал[аи]?|чертил[аи]?|выполнил[аи]?|студент(?:ка|ки|ы)?|группа|гр\.?|исполнитель)$",
    re.IGNORECASE,
)
_TEACHER_ROLE_RE = re.compile(
    r"^(?:пров\.?|проверил[аи]?|[нт]\.?\s*контр\.?|утв\.?|утвердил[аи]?|рук\.?|руководитель|консульт\.?|конс\.?|консультант|нормоконтроль)$",
    re.IGNORECASE,
)
_STAMP_FIELD_RESET_RE = re.compile(
    r"^(?:лит\.?|лист(?:ов)?|масса|масштаб|формат|сталь|гост|ост|ту|изм\.?|докум\.?|подп\.?|дата|маи|каф\.?|кафедра|институт)$",
    re.IGNORECASE,
)
_TEACHER_BIGRAMS = frozenset({
    ("н.", "контр."), ("н.", "контр"), ("н", "контр."), ("н", "контр"),
    ("т.", "контр."), ("т.", "контр"), ("т", "контр."), ("т", "контр"),
    ("зав.", "каф."), ("зав.", "каф"), ("науч.", "рук."), ("научн.", "рук."), ("ст.", "преп."),
})
_HEADER_BIGRAMS = frozenset({("№", "докум."), ("№", "докум")})
_OCR_PERSON_INIT_RE = re.compile(
    rf"(?<![0-9A-Za-zА-Яа-яЁё])(?:[А-ЯЁ][а-яё\-]{{1,20}}\s+{_OCR_INIT_CHAR}\.\s*(?:{_OCR_INIT_CHAR}\.?)?|{_OCR_INIT_CHAR}\.\s*{_OCR_INIT_CHAR}\.\s*[А-ЯЁ][а-яё\-]{{2,20}})(?![0-9A-Za-zА-Яа-яЁё])"
)
_CODE_AT_LOWER = frozenset(t.lower() for t in CODE_AT_TOKENS)
logger = logging.getLogger(__name__)


def _group_words_into_rows(words: Sequence[WordBox]) -> list[list[WordBox]]:
    if not words:
        return []
    ordered = sorted(words, key=lambda wb: (wb.yc, wb.x0))
    med_h = statistics.median(wb.h for wb in ordered)
    rows: list[list[WordBox]] = []
    for wb in ordered:
        if rows:
            last = rows[-1]
            if abs(wb.yc - statistics.mean(i.yc for i in last)) <= 0.55 * max(med_h, statistics.mean(i.h for i in last)):
                last.append(wb)
                continue
        rows.append([wb])
    for row in rows:
        row.sort(key=lambda item: item.x0)
    return rows


def _explicit_contact_spans(line_text: str, *, owner_login: str = "", repo_name: str = "") -> list[tuple[int, int, str]]:
    """Ищет ТОЛЬКО явные контакты/пути ОС/секреты (без NLP по фамилиям)."""
    spans: list[tuple[int, int, str]] = []
    for cat, pat in (
        ("email", _EMAIL_RE), ("phone", _PHONE_RE), ("telegram", _TELEGRAM_RE),
        ("social", _SOCIAL_RE), ("git", _GIT_RE), ("url", _ANY_URL_RE),
        ("local_path", _LOCAL_PATH_RE), ("secret", _SECRET_TOKEN_RE),
    ):
        spans.extend((m.start(), m.end(), cat) for m in pat.finditer(line_text))
    for m in _NICK_RE.finditer(line_text):
        if m.group(0).lstrip("@").lower() not in _CODE_AT_LOWER:
            spans.append((m.start(), m.end(), "nick"))
    for token, cat in ((owner_login, "owner_login"), (repo_name, "repo_name")):
        val = str(token or "").strip()
        if len(val) >= 3:
            spans.extend((m.start(), m.end(), cat) for m in re.finditer(re.escape(val), line_text, re.IGNORECASE))
    return spans


def _word_indices_for_spans(row: Sequence[WordBox], spans: Sequence[tuple[int, int, str]]) -> set[int]:
    if not row or not spans:
        return set()
    offsets: list[tuple[int, int]] = []
    cur = 0
    for wb in row:
        offsets.append((cur, cur + len(wb.text)))
        cur += len(wb.text) + 1
    return {idx for s, e, _ in spans for idx, (ws, we) in enumerate(offsets) if ws < e and we > s}


def _group_code_word_indices(row: Sequence[WordBox], line_text: str) -> set[int]:
    spans: list[tuple[int, int, str]] = []
    for pat in (_GROUP_ANY_RE, _GROUP_SHORT_DETECT_RE, _STUDENT_ID_RE):
        spans.extend((m.start(), m.end(), "group") for m in pat.finditer(line_text))
    for m in _OCR_GROUP_FUZZY_RE.finditer(line_text):
        if _looks_like_group_code(m.group(0)):
            spans.append((m.start(), m.end(), "group"))
    return _word_indices_for_spans(row, spans)


def _tokenize_stamp_row(row: Sequence[WordBox]) -> list[tuple[str, list[int]]]:
    """Размечает токены строки штампа на `student_label`, `teacher_label`, `reset`, `word`."""
    out: list[tuple[str, list[int]]] = []
    i, n = 0, len(row)
    while i < n:
        low = _tok_norm(row[i].text)
        pair = (low, _tok_norm(row[i + 1].text)) if i + 1 < n else None
        if pair in _TEACHER_BIGRAMS:
            out.append(("teacher_label", [i, i + 1]))
            i += 2
            continue
        if pair in _HEADER_BIGRAMS:
            out.append(("reset", [i, i + 1]))
            i += 2
            continue
        tag = (
            "student_label" if _STUDENT_ROLE_RE.match(low)
            else "teacher_label" if _TEACHER_ROLE_RE.match(low)
            else "reset" if _STAMP_FIELD_RESET_RE.match(low)
            else "word"
        )
        out.append((tag, [i]))
        i += 1
    return out


def _unlabeled_fio_indices(row: Sequence[WordBox], line_text: str, *, protected_teachers: object = None) -> set[int]:
    """Находит незаметченные ФИО (только для строк внутри штампа с шифром группы)."""
    spans: list[tuple[int, int, str]] = []
    for pat in (_PERSON_INITIALS_RE, _OCR_PERSON_INIT_RE, _PERSON_FULL_RE):
        for m in pat.finditer(line_text):
            chunk = m.group(0)
            if _teacher_matches(protected_teachers, chunk):
                continue
            words = re.findall(r"[А-ЯЁ][а-яё\-]{1,24}", chunk)
            if words and all(_norm_ru(w) in _HISTORICAL_PERSONS or _is_non_surname_word(w) or _norm_ru(w) in _TITLE_KEEP_WORDS for w in words):
                continue
            spans.append((m.start(), m.end(), "person"))
    hits = _word_indices_for_spans(row, spans)
    for idx, wb in enumerate(row):
        if idx in hits:
            continue
        tok = wb.text.strip(".,;:()[]«»\"'")
        if _is_camel_case_person(tok):
            hits.add(idx)
        elif idx + 1 < len(row):
            nxt = row[idx + 1].text.strip(".,;:()[]«»\"'")
            if _is_two_word_person(tok, nxt) and not _teacher_matches(protected_teachers, f"{tok} {nxt}"):
                hits.update({idx, idx + 1})
                continue
        if re.fullmatch(r"(?:[А-ЯЁ][а-яё\-]{2,24}|[А-ЯЁ]{3,24})", tok) and not _is_non_surname_word(tok):
            norm = _norm_ru(tok)
            if norm not in _TITLE_KEEP_WORDS and norm not in _HISTORICAL_PERSONS and not _STAMP_FIELD_RESET_RE.match(norm) and _has_surname_suffix(tok):
                if not _is_protected_scientist_token(line_text, [(tok, 0, len(tok))], 0):
                    hits.add(idx)
    return hits


def _boxes_from_row_indices(
    row: Sequence[WordBox], indices: set[int], *, max_gap: float | None = None,
) -> list[tuple[float, float, float, float]]:
    if not indices:
        return []
    runs: list[list[int]] = []
    for idx in sorted(indices):
        if runs and idx == runs[-1][-1] + 1 and (max_gap is None or (row[idx].x0 - row[runs[-1][-1]].x1) <= max_gap):
            runs[-1].append(idx)
        else:
            runs.append([idx])
    return [(min(row[i].x0 for i in r), min(row[i].y0 for i in r), max(row[i].x1 for i in r), max(row[i].y1 for i in r)) for r in runs]


def _surname_zone_right_bound(
    stamp_x0: float,
    stamp_w: float,
    label_x1: float,
    v_lines: Sequence[float] = (),
) -> float:
    """Правая граница колонки фамилий: фактическая вертикальная линия сетки или 0.36 * stamp_w."""
    fallback = min(stamp_x0 + 0.36 * stamp_w, label_x1 + 0.36 * stamp_w)
    candidates = [vx for vx in v_lines if (label_x1 + 0.08 * stamp_w) < vx <= (label_x1 + 0.42 * stamp_w)]
    if candidates:
        return min(candidates)
    return max(fallback, label_x1 + 0.26 * stamp_w) if fallback < label_x1 else fallback


def _is_stamp_person_word(text: str) -> bool:
    clean = str(text or "").strip(".,;:()[]«»\"'")
    if not clean or _STAMP_FIELD_RESET_RE.match(_tok_norm(clean)):
        return False
    if re.search(r"(?:[А-ЯЁA-Z][а-яёa-z]{1,}|[А-ЯЁ]\.[А-ЯЁ]\.?)", clean):
        return True
    if re.fullmatch(r"[А-ЯЁ]{3,24}", clean) and not _is_non_surname_word(clean) and _norm_ru(clean) not in _TITLE_KEEP_WORDS:
        return True
    return False


def _analyze_stamp_words(
    u_words: Sequence[WordBox],
    u_stamp_bbox: tuple[float, float, float, float],
    *,
    owner_login: str = "",
    repo_name: str = "",
    protected_teachers: object = None,
    stamp_v_lines: Sequence[float] = (),
) -> tuple[list[tuple[float, float, float, float]], list[str]]:
    """Возвращает прямоугольники замазки внутри штампа и остаточные категории ПДн."""
    stamp_x0 = u_stamp_bbox[0]
    stamp_w = max(1.0, u_stamp_bbox[2] - u_stamp_bbox[0])
    rows = _group_words_into_rows(u_words)
    med_h = statistics.median(wb.h for wb in u_words) if u_words else 10.0
    redact_boxes: list[tuple[float, float, float, float]] = []
    issues: list[str] = []
    active_zone: tuple[float, float, float] | None = None
    zone_rows_left = 0

    for row in rows:
        line_text = " ".join(wb.text for wb in row)
        explicit_spans = _explicit_contact_spans(line_text, owner_login=owner_login, repo_name=repo_name)
        for _s, _e, cat in explicit_spans:
            if cat not in issues:
                issues.append(cat)
        group_idx = _group_code_word_indices(row, line_text)
        if group_idx and "group" not in issues:
            issues.append("group")

        tokens = _tokenize_stamp_row(row)
        row_fio_idx = _unlabeled_fio_indices(row, line_text, protected_teachers=protected_teachers)
        row_redacted: set[int] = _word_indices_for_spans(row, explicit_spans) | group_idx

        if active_zone is not None and any(
            kind in ("student_label", "teacher_label", "reset")
            and row[idxs[0]].x0 <= active_zone[1] + 0.04 * stamp_w
            for kind, idxs in tokens
        ):
            active_zone, zone_rows_left = None, 0

        inherited_zone = active_zone if (active_zone is not None and zone_rows_left > 0) else None
        mode: str | None = None
        label_x1 = 0.0
        zone_right_x = 0.0
        st_tail = tch_tail = inh_tail = saw_teacher = False
        new_zone: tuple[float, float, float] | None = None

        for t_idx, (kind, idxs) in enumerate(tokens):
            first_wb = row[idxs[0]]
            if t_idx > 0:
                gap = first_wb.x0 - row[tokens[t_idx - 1][1][-1]].x1
                if mode is not None and (st_tail if mode == "student" else tch_tail) and gap > max(4.5 * med_h, 0.14 * stamp_w):
                    mode = None
                if inherited_zone is not None and inh_tail and gap > max(4.5 * med_h, 0.14 * stamp_w):
                    inherited_zone = None

            if kind == "student_label":
                mode, label_x1, st_tail = "student", row[idxs[-1]].x1, False
                zone_right_x = _surname_zone_right_bound(stamp_x0, stamp_w, label_x1, stamp_v_lines)
                new_zone = (first_wb.x0, label_x1, zone_right_x)
                inherited_zone = None
                continue
            if kind == "teacher_label":
                mode, label_x1, tch_tail, saw_teacher = "teacher", row[idxs[-1]].x1, False, True
                inherited_zone = None
                continue
            if kind == "reset":
                mode, inherited_zone = None, None
                continue

            i0 = idxs[0]
            if mode == "student":
                if first_wb.x0 <= zone_right_x:
                    row_redacted.add(i0)
                    st_tail = True
                    if _is_stamp_person_word(first_wb.text) and "person" not in issues:
                        issues.append("person")
                else:
                    mode = None
            elif mode == "teacher":
                tch_tail = True
            elif inherited_zone is not None and (inherited_zone[0] - 0.02 * stamp_w) <= first_wb.x0 <= inherited_zone[2]:
                row_redacted.add(i0)
                inh_tail = True
                if _is_stamp_person_word(first_wb.text) and "person" not in issues:
                    issues.append("person")
            elif group_idx and i0 in row_fio_idx:
                row_redacted.add(i0)
                if "person" not in issues:
                    issues.append("person")

        if new_zone is not None and not saw_teacher:
            active_zone, zone_rows_left = new_zone, 2
        elif saw_teacher:
            active_zone, zone_rows_left = None, 0
        elif active_zone is not None:
            zone_rows_left -= 1
            if zone_rows_left <= 0:
                active_zone = None

        if row_redacted:
            redact_boxes.extend(_boxes_from_row_indices(row, row_redacted, max_gap=max(2.5 * med_h, 0.05 * stamp_w)))

    return redact_boxes, issues


def _split_upright_words(
    words: Sequence[WordBox],
    classification: DrawingClassification,
    page_size: tuple[float, float],
) -> tuple[list[WordBox], list[WordBox], tuple[float, float, float, float], float, float, int]:
    w, h = max(1.0, page_size[0]), max(1.0, page_size[1])
    rot = classification.rotation
    u_words = [WordBox(*_to_upright((wb.x0, wb.y0, wb.x1, wb.y1), w, h, rot), wb.text) for wb in words]
    assert classification.stamp_bbox is not None
    u_stamp = classification.upright_stamp_bbox or _to_upright(classification.stamp_bbox, w, h, rot)
    sx0, sy0, sx1, sy1 = u_stamp
    outside, inside = [], []
    for wb in u_words:
        xc = 0.5 * (wb.x0 + wb.x1)
        (inside if (sx0 <= xc <= sx1 and sy0 <= wb.yc <= sy1) else outside).append(wb)
    return outside, inside, u_stamp, w, h, rot


def plan_drawing_redactions(
    words: Sequence[WordBox],
    classification: DrawingClassification,
    *,
    page_size: tuple[float, float],
    owner_login: str = "",
    repo_name: str = "",
    context: SanitizeContext | None = None,
    categories_out: list[str] | None = None,
) -> list[tuple[float, float, float, float]]:
    """Планирует точечные прямоугольники замазки на листе-чертеже (вне штампа и внутри штампа)."""
    if not words or not classification.is_drawing or classification.stamp_bbox is None:
        return []
    outside, inside, u_stamp, w, h, rot = _split_upright_words(words, classification, page_size)
    upright_boxes: list[tuple[float, float, float, float]] = []
    cats: list[str] = []
    for row in _group_words_into_rows(outside):
        line_text = " ".join(wb.text for wb in row)
        spans = _explicit_contact_spans(line_text, owner_login=owner_login, repo_name=repo_name)
        for _s, _e, cat in spans:
            if cat not in cats:
                cats.append(cat)
        grp_idx = _group_code_word_indices(row, line_text)
        if grp_idx and "group" not in cats:
            cats.append("group")
        hit_idx = _word_indices_for_spans(row, spans) | grp_idx
        upright_boxes.extend(_boxes_from_row_indices(row, hit_idx))

    protected_teachers = context.protected_teachers if context is not None else None
    stamp_boxes, stamp_issues = _analyze_stamp_words(
        inside, u_stamp, owner_login=owner_login, repo_name=repo_name,
        protected_teachers=protected_teachers, stamp_v_lines=classification.stamp_v_lines,
    )
    if stamp_boxes:
        cats.append("stamp_razrab")
    for item in stamp_issues:
        if item not in cats:
            cats.append(item)
    if categories_out is not None:
        for item in cats:
            if item not in categories_out:
                categories_out.append(item)
    upright_boxes.extend(stamp_boxes)
    draw_mode = "vector" if classification.drawings_count > 0 else "raster"
    logger.info(
        "drawing_stamp: mode=%s rotation=%s boxes=%s anchors=%s",
        draw_mode,
        rot,
        len(upright_boxes),
        ",".join(classification.stamp_anchors) or "none",
    )
    return [_from_upright(box, w, h, rot) for box in upright_boxes]


def verify_drawing_words(
    words: Sequence[WordBox],
    classification: DrawingClassification,
    *,
    page_size: tuple[float, float],
    owner_login: str = "",
    repo_name: str = "",
    context: SanitizeContext | None = None,
) -> list[str]:
    """Пост-проверка подтверждённого чертежа: контакты снаружи + студенты/группы в штампе."""
    if not words or not classification.is_drawing or classification.stamp_bbox is None:
        return []
    outside, inside, u_stamp, _w, _h, _rot = _split_upright_words(words, classification, page_size)
    issues: list[str] = []
    for row in _group_words_into_rows(outside):
        line_text = " ".join(wb.text for wb in row)
        for _s, _e, cat in _explicit_contact_spans(line_text, owner_login=owner_login, repo_name=repo_name):
            if cat not in issues:
                issues.append(cat)
        if _GROUP_ANY_RE.search(line_text) or _GROUP_SHORT_DETECT_RE.search(line_text):
            if "group" not in issues:
                issues.append("group")
        if _STUDENT_ID_RE.search(line_text) and "student_id" not in issues:
            issues.append("student_id")

    protected_teachers = context.protected_teachers if context is not None else None
    _boxes, stamp_issues = _analyze_stamp_words(
        inside, u_stamp, owner_login=owner_login, repo_name=repo_name,
        protected_teachers=protected_teachers, stamp_v_lines=classification.stamp_v_lines,
    )
    for item in stamp_issues:
        if item not in issues:
            issues.append(item)
    return issues


def verify_drawing_explicit_contacts(text: str, *, owner_login: str = "", repo_name: str = "") -> list[str]:
    """Проверка текстового дампа чертежа (`pdftotext`) только на явные контакты/пути/секреты/группы."""
    if not text:
        return []
    issues: list[str] = []
    for line in str(text).splitlines():
        for _s, _e, cat in _explicit_contact_spans(line, owner_login=owner_login, repo_name=repo_name):
            if cat not in issues:
                issues.append(cat)
        if (_GROUP_ANY_RE.search(line) or _GROUP_SHORT_DETECT_RE.search(line)) and "group" not in issues:
            issues.append("group")
        if _STUDENT_ID_RE.search(line) and "student_id" not in issues:
            issues.append("student_id")
    return issues


__all__ = [
    "DrawingClassification", "WordBox", "classify_drawing_page",
    "classify_raster_drawing_page", "classify_vector_drawing_page",
    "compute_edge_density", "plan_drawing_redactions",
    "verify_drawing_explicit_contacts", "verify_drawing_words",
]
