"""Детектор серий заданий/чертежей и папок кода для склейки вариантов (M3 / §3.4).

Модуль строго stdlib-only (`shared/mai_common/`): используется в `backend` и `scraper`.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

_GENERIC_DISCIPLINES = frozenset(
    {"", "общее", "другое", "прочее", "new_subject", "new subject", "unknown", "none", "null"}
)

_CODE_SERIES_RE = re.compile(r"^code:[0-9a-f]{8,64}$", re.IGNORECASE)
_EXPLICIT_SERIES_RE = re.compile(r"^(?:code|tg_album|var|zip|cloud):[a-z0-9_.:-]{4,140}$", re.IGNORECASE)
_CODE_PATH_EXT_RE = re.compile(
    r"\.(?:pyw?|cpp|cc|cxx|hpp|hh|hxx|c|h|java|rs|tsx?|jsx?|mjs|cjs|go|sql|m|kt|cs|sh|bash|zsh|ipynb|md|txt|tex)$",
    re.IGNORECASE,
)

_VARIANT_RE = re.compile(
    r"(?<![а-яёa-z0-9])"
    r"(?:вариант|вар\.?|var\.?|v)"
    r"\s*(?:№|no\.?|#|n)?\s*[-–—]?\s*(\d{1,3})"
    r"(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_EPYUR_RE = re.compile(
    r"(?<![а-яёa-z0-9])эпюр[аы]?\s*(?:№|no\.?|#|n)?\s*(\d{1,2})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_DETAIL_RE = re.compile(
    r"(?<![а-яёa-z0-9])детал[ьи]\s*(?:№|no\.?|#|n)?\s*([А-ЯЁA-Z]|\d{1,3})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_RGR_RE = re.compile(
    r"(?<![а-яёa-z0-9])"
    r"(?:ргр|расч[её]тно[\s\-]+графическ\w*\s+работ\w*)"
    r"\s*(?:№|no\.?|#|n)?\s*(\d{1,2})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_TR_RE = re.compile(
    r"(?<![а-яёa-z0-9])"
    r"(?:типов(?:ой|ые)\s+расч[её]т\w*|тр)"
    r"\s*(?:№|no\.?|#|n)?\s*(\d{1,2})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_LAB_NUM_RE = re.compile(
    r"(?<![а-яёa-z0-9])"
    r"(?:лабораторн\w*\s+работ\w*|лаб\.?\s*работ\w*|лр|лаб)"
    r"\s*(?:№|no\.?|#|n)?\s*(\d{1,2})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_HW_NUM_RE = re.compile(
    r"(?<![а-яёa-z0-9])"
    r"(?:домашн\w*\s+(?:задани\w*|работ\w*)|дз|кр|контрольн\w*\s+работ\w*)"
    r"\s*(?:№|no\.?|#|n)?\s*(\d{1,2})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_RU_LETTER_ORDER = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"


@dataclass(frozen=True, slots=True)
class VariantGroupingResult:
    """Результат определения серии вариантов и нормализованной метки файла."""

    series_key: str | None = None
    variant_label: str | None = None
    series_base: str | None = None
    sort_order: int = 0
    reason: str = ""


def _norm_text(value: str | None) -> str:
    raw = str(value or "").replace("\x00", "").replace("№", "\ue000")
    normalized = unicodedata.normalize("NFKC", raw).replace("\ue000", "№")
    return re.sub(r"\s+", " ", normalized).strip()


def _letter_sort_order(token: str) -> int:
    up = str(token or "").strip().upper()
    if not up:
        return 0
    if up.isdigit():
        return int(up)
    ch = up[0]
    idx = _RU_LETTER_ORDER.find(ch)
    if idx >= 0:
        return 100 + idx
    if "A" <= ch <= "Z":
        return 200 + (ord(ch) - ord("A"))
    return 0


def is_code_path_label(raw_label: str | None) -> bool:
    """True для относительных путей исходников/архивов (например `src/v2/graph.hpp`)."""
    raw = _norm_text(raw_label).replace("\\", "/")
    if "/" not in raw:
        return False
    return bool(_CODE_PATH_EXT_RE.search(raw))


def normalize_variant_label(raw_label: str | None) -> tuple[str | None, int]:
    """Нормализует произвольную метку варианта (`Вариант 7`, `Эпюр 2`, `Деталь Е`, `src/v2/graph.hpp`)."""
    raw = _norm_text(raw_label)
    if not raw:
        return None, 0
    if is_code_path_label(raw):
        return raw.replace("\\", "/").lstrip("/")[:120], 0

    if (m := _VARIANT_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 999:
            return f"Вариант {num}", num
    if (m := _EPYUR_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 99:
            return f"Эпюр {num}", num
    if (m := _DETAIL_RE.search(raw)):
        tok = m.group(1).upper()
        return f"Деталь {tok}", _letter_sort_order(tok)
    if (m := _RGR_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 99:
            return f"РГР №{num}", num
    if (m := _TR_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 99:
            return f"Типовой расчёт №{num}", num
    if (m := _LAB_NUM_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 99:
            return f"Лабораторная №{num}", num
    if (m := _HW_NUM_RE.search(raw)):
        num = int(m.group(1))
        if 1 <= num <= 99:
            return f"Работа №{num}", num

    return raw[:120], 0


def extract_variant_label(*texts: str | None) -> tuple[str | None, int]:
    """Ищет и нормализует метку варианта/эпюра/детали/номера задания по набору текстов."""
    for candidate in texts:
        txt = _norm_text(candidate)
        if not txt:
            continue
        if (m := _VARIANT_RE.search(txt)):
            num = int(m.group(1))
            if 1 <= num <= 999:
                return f"Вариант {num}", num
        if (m := _EPYUR_RE.search(txt)):
            num = int(m.group(1))
            if 1 <= num <= 99:
                return f"Эпюр {num}", num
        if (m := _DETAIL_RE.search(txt)):
            tok = m.group(1).upper()
            return f"Деталь {tok}", _letter_sort_order(tok)
        if (m := _RGR_RE.search(txt)):
            num = int(m.group(1))
            if 1 <= num <= 99:
                return f"РГР №{num}", num
        if (m := _TR_RE.search(txt)):
            num = int(m.group(1))
            if 1 <= num <= 99:
                return f"Типовой расчёт №{num}", num
    return None, 0


def build_code_series_key(repo_or_scope: str, rel_dir: str = "") -> str:
    """Формирует канонический ключ папки кода `code:{sha256_prefix16}`."""
    raw = f"{str(repo_or_scope or '').strip().lower()}:{str(rel_dir or '').strip().lower()}"
    digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"code:{digest}"


def _subject_anchor(
    *,
    subject_id: int | None,
    discipline: str | None,
    material_type: str | None,
) -> str | None:
    if subject_id is not None and int(subject_id) > 0 and int(subject_id) != 24:
        return f"s{int(subject_id)}"
    disc_norm = _norm_text(discipline).lower().replace("ё", "е")
    mtype_norm = _norm_text(material_type).lower()
    if disc_norm and disc_norm not in _GENERIC_DISCIPLINES and mtype_norm and mtype_norm != "other":
        digest = hashlib.sha256(f"{disc_norm}:{mtype_norm}".encode("utf-8")).hexdigest()[:12]
        return f"d{digest}"
    return None


def _detect_series_base(joined_text: str) -> tuple[str | None, str | None]:
    """Определяет `(series_kind, series_base)` для задания/чертежа."""
    if (m := _DETAIL_RE.search(joined_text)):
        tok = m.group(1).upper()
        if _VARIANT_RE.search(joined_text):
            return "detail_var", f"Деталь {tok}"
        return "detail", "Деталь"
    if (m := _EPYUR_RE.search(joined_text)):
        num = int(m.group(1))
        if _VARIANT_RE.search(joined_text):
            return "epyur_var", f"Эпюр {num}"
        return "epyur", "Эпюр"
    if (m := _RGR_RE.search(joined_text)):
        num = int(m.group(1))
        if _VARIANT_RE.search(joined_text):
            return "rgr_var", f"РГР №{num}"
        return "rgr", "РГР"
    if (m := _TR_RE.search(joined_text)):
        num = int(m.group(1))
        if _VARIANT_RE.search(joined_text):
            return "tr_var", f"Типовой расчёт №{num}"
        return "tr", "Типовой расчёт"
    if (m := _LAB_NUM_RE.search(joined_text)) and _VARIANT_RE.search(joined_text):
        num = int(m.group(1))
        return "lab_var", f"Лабораторная №{num}"
    if (m := _HW_NUM_RE.search(joined_text)) and _VARIANT_RE.search(joined_text):
        num = int(m.group(1))
        return "hw_var", f"Работа №{num}"
    return None, None


def detect_assignment_series(
    *,
    title: str | None = None,
    raw_title: str | None = None,
    description: str | None = None,
    filename: str | None = None,
    subject_id: int | None = None,
    discipline: str | None = None,
    material_type: str | None = None,
    series_base: str | None = None,
    existing_series_key: str | None = None,
    existing_variant_label: str | None = None,
    code_language: str | None = None,
) -> VariantGroupingResult:
    """Определяет `series_key` и `variant_label` после LLM-синтеза.

    Явные ключи `code:{sha256_prefix16}` и `tg_album:...` сохраняются напрямую.
    Для автосклейки разных постов обязательно наличие `subject_id` (или
    подтверждённой пары `discipline` + `material_type != 'other'`).
    """
    explicit_sk = _norm_text(existing_series_key)[:160]
    is_bundle_sk = explicit_sk.lower().startswith(("code:", "zip:", "cloud:"))
    raw_explicit_vl = _norm_text(existing_variant_label).replace("\\", "/").lstrip("/")[:120]

    # 1. Папки кода, архивы, облака и явные альбомные/вариантные серии
    if explicit_sk and _EXPLICIT_SERIES_RE.match(explicit_sk):
        if is_bundle_sk:
            fn_clean = _norm_text(filename).replace("\\", "/").lstrip("/")[:120]
            vl = raw_explicit_vl or fn_clean or None
            order = 0
        else:
            explicit_vl, explicit_order = normalize_variant_label(existing_variant_label)
            if explicit_vl:
                vl, order = explicit_vl, explicit_order
            elif code_language:
                fn_clean = _norm_text(filename)
                vl = fn_clean[:120] if fn_clean else None
                order = 0
            else:
                vl, order = extract_variant_label(title, raw_title, filename, description)
        return VariantGroupingResult(
            series_key=explicit_sk,
            variant_label=vl,
            series_base=_norm_text(series_base) or None,
            sort_order=order,
            reason="explicit_series_key",
        )

    explicit_vl, explicit_order = normalize_variant_label(existing_variant_label)
    # 2. Извлекаем variant_label из метаданных/заголовков
    vl, order = (explicit_vl, explicit_order) if explicit_vl else extract_variant_label(
        title, raw_title, filename, description
    )

    # 3. Защита от ложной склейки неразмеченных предметов
    anchor = _subject_anchor(
        subject_id=subject_id,
        discipline=discipline,
        material_type=material_type,
    )
    if anchor is None:
        return VariantGroupingResult(
            series_key=None,
            variant_label=vl,
            series_base=_norm_text(series_base) or None,
            sort_order=order,
            reason="missing_subject_anchor",
        )

    joined = " ".join(p for p in (_norm_text(title), _norm_text(raw_title), _norm_text(filename)) if p)
    series_kind, detected_base = _detect_series_base(joined)

    if not detected_base and series_base:
        sb_clean = _norm_text(series_base)
        if sb_clean and (vl or _VARIANT_RE.search(joined)):
            series_kind = "llm_series"
            detected_base = sb_clean

    if not detected_base or not series_kind:
        return VariantGroupingResult(
            series_key=None,
            variant_label=vl,
            series_base=None,
            sort_order=order,
            reason="no_series_pattern",
        )

    base_norm = detected_base.lower().replace("ё", "е")
    digest = hashlib.sha256(f"{anchor}:{series_kind}:{base_norm}".encode("utf-8")).hexdigest()[:16]
    series_key = f"var:{anchor}:{series_kind}:{digest}"[:160]
    return VariantGroupingResult(
        series_key=series_key,
        variant_label=vl,
        series_base=detected_base,
        sort_order=order,
        reason="detected_series",
    )


__all__ = [
    "VariantGroupingResult",
    "build_code_series_key",
    "detect_assignment_series",
    "extract_variant_label",
    "is_code_path_label",
    "normalize_variant_label",
]
