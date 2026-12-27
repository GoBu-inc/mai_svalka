"""Константы, чекпоинты, бэкапы и pure-хелперы нормализации заголовков W2-03."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from ...config import settings
from ...services import material_naming
from ...services.censorship import ACTION_ALLOW, censor_mask, check_text
from ...services.privacy import REDACTED, residual_pii, sanitize_title
from ...services.title_quality import clean_broken_title, is_garbage_or_broken_title

DEFAULT_CHECKPOINT = "/app/.state/w2_03_checkpoint.json"
DEFAULT_REPORT = "/tmp/w2_03_report.json"

_QUARANTINE_IDS = (1614, 1615, 1825, 2432)
_QUARANTINE_NOTE = "Карантин W2-03: неучебный контент / журнал ПДн"

_VISION_MARKER_RE = re.compile(r"\[Vision:\s*([^\]]*)\]", re.IGNORECASE)
_CONTEXT_HEADER_RE = re.compile(r"^Предмет:\s*[^\n]*\.\s*Документ:\s*[^\n]*\.\n\n")
_GENERIC_DISC = frozenset({"", "общее", "другое", "прочее", "new_subject", "new subject", "none", "null"})
_STOP_SUBJECTS = frozenset(
    {
        "общее",
        "другое",
        "прочее",
        "введение",
        "практика",
        "проект",
        "проектирование",
        "методы",
        "системы",
        "теория",
        "основы",
        "анализ",
        "модели",
        "технологии",
        "управление",
        "моделирование",
        "лабораторная",
        "курс",
        "дисциплина",
    }
)
_VALID_SOURCE_KINDS = frozenset({"digital", "photo", "scan", "handwritten", "slides", "archive"})
_BAD_EXTRACTED_TITLE_RE = re.compile(
    r"^(?:учебное\s+пособие|методические\s+указания|порядок\s+выполнения|цель\s+работы|"
    r"ход\s+работы|теоретическая\s+часть|выводы?|список\s+литературы|содержание|оглавление|"
    r"учреждение\s+высшего\s+образования|федеральное\s+государственное|министерство\s+науки|"
    r"тема\s*:\s*(?:и|или|в|на|по|с|о|об|для|к)\b)\s*$",
    re.IGNORECASE,
)


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _make_engine() -> Engine:
    return create_engine(
        _sync_db_url(),
        future=True,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=2,
        pool_recycle=1800,
        connect_args={"options": "-c statement_timeout=30000"},
    )


def _norm_key(value: str | None) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower().replace("ё", "е")


def _classify_notice(note: str | None, *, status: str = "ready") -> str | None:
    raw = str(note or "").strip()
    st = str(status or "ready").strip().lower()
    if not raw:
        return "processing_failed" if st == "failed" else None
    low = raw.lower()
    if "текст на изображении не распознан" in low or "текст не извлечён" in low:
        return "ocr_empty"
    if "распознан ocr только на первых" in low:
        return "ocr_partial_5p"
    if "формат .doc" in low:
        return "doc_legacy"
    if "формат файла не поддерживается" in low:
        return "unsupported_format"
    if st == "failed" or "мягкий лимит времени обработки" in low or "не осталось валидных чанков" in low:
        return "processing_failed"
    return None


def _is_noncritical_info_note(note: str | None) -> bool:
    low = str(note or "").strip().lower()
    return low.startswith(
        (
            "эмбеддинги рассчитаны",
            "мягкий лимит времени: эмбеддинги",
            "текст обрезан до",
            "очень большой файл",
        )
    )


def _load_checkpoint(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"changed_chunk_ids": [], "stages": {}, "updated_at": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("changed_chunk_ids", [])
            data.setdefault("stages", {})
            return data
    except (OSError, ValueError):
        pass
    return {"changed_chunk_ids": [], "stages": {}, "updated_at": None}


def _save_checkpoint(path: Path, data: dict[str, Any]) -> None:
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _append_backup(backup_path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    with backup_path.open("a", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _detect_source_kind(
    *,
    current_kind: str | None,
    parsed_kind: str | None,
    tags: list[str] | None,
    filename: str | None,
) -> str:
    if current_kind in _VALID_SOURCE_KINDS and current_kind != "digital":
        return str(current_kind)
    if parsed_kind in _VALID_SOURCE_KINDS:
        return str(parsed_kind)
    tag_set = {str(t).strip().lower() for t in (tags or [])}
    if "scan-material" in tag_set:
        return "scan"
    if "photo-material" in tag_set:
        return "photo"
    ext = str(filename or "").rsplit(".", 1)[-1].lower() if "." in str(filename or "") else ""
    if ext in ("ppt", "pptx"):
        return "slides"
    if ext in ("zip", "rar", "7z", "tar", "gz"):
        return "archive"
    if ext in ("png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"):
        return "photo"
    return "digital"


def _extract_pages_from_tags(tags: list[str] | None) -> int | None:
    for raw in tags or []:
        m = re.fullmatch(r"photo-pages-(\d{1,4})", str(raw).strip().lower())
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def _title_has_legacy_marker(title: str | None) -> bool:
    raw = str(title or "")
    parsed = material_naming.extract_legacy_title_tags(raw)
    return parsed.clean_title != re.sub(r"\s+", " ", raw).strip() or bool(
        re.search(
            r"\[(Фото|Скан|Рукопись)|\((?:PDF|DOCX|DOC|MD|TXT|PPTX|XLSX)\)|стр\.\]",
            raw,
            re.IGNORECASE,
        )
    )


def _is_good_public_title(title: str | None, *, min_len: int = 10) -> bool:
    text_val = str(title or "").strip()
    if not text_val or len(text_val) < min_len or len(text_val) > 120:
        return False
    if REDACTED in text_val.lower() or "[vision:" in text_val.lower():
        return False
    if _title_has_legacy_marker(text_val):
        return False
    if material_naming.is_generic_title(text_val):
        return False
    if material_naming.is_noisy_title(text_val):
        return False
    if material_naming.is_noise_title(text_val):
        return False
    if is_garbage_or_broken_title(text_val):
        return False
    if material_naming.has_broken_punctuation(text_val):
        return False
    if residual_pii(text_val):
        return False
    if check_text(text_val).action != ACTION_ALLOW:
        return False
    return True


def _is_good_extracted_title(title: str | None) -> bool:
    val = str(title or "").strip()
    if not _is_good_public_title(val, min_len=10):
        return False
    if any(ch in val for ch in ("|", "`", "\t", "\n", "{", "}", "\\")):
        return False
    if re.search(r"тема\s*:\s*(?:и|или|в|на|по|с|о|об|для|к)\b", val, re.IGNORECASE):
        return False
    if _BAD_EXTRACTED_TITLE_RE.match(val):
        return False
    if re.search(r"(?:порядок\s+выполнения|учреждение\s+высшего|министерство\s+науки|цель\s+работы)", val, re.IGNORECASE):
        return False
    letters = [c for c in val if c.isalpha()]
    if letters and sum(1 for c in letters if c.isupper()) / len(letters) > 0.65:
        return False
    words = re.findall(r"[а-яёa-z]{5,}", val.lower())
    if words and max(Counter(words).values()) >= 2 and len(words) <= 6:
        return False
    return True


def _clean_candidate_title(raw: str | None, *, max_len: int = 115) -> str:
    text_val = str(raw or "").replace("\x00", "")
    text_val = _VISION_MARKER_RE.sub(r"\1", text_val)
    text_val = re.sub(r"\[/?Vision:?", " ", text_val, flags=re.IGNORECASE)
    text_val = material_naming.extract_legacy_title_tags(text_val).clean_title
    text_val = re.sub(r"\s*\[скрыто\]?\s*", " ", text_val, flags=re.IGNORECASE)
    text_val = re.sub(r"[\[\]]", " ", text_val)
    text_val = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", text_val)
    text_val = re.sub(r"\bим\.\s*\.", " ", text_val, flags=re.IGNORECASE)
    text_val = re.sub(r"^\s*\d{1,3}\s*:\s+", "", text_val)
    text_val = sanitize_title(text_val)
    text_val = text_val.replace(REDACTED, " ")
    text_val = censor_mask(text_val)
    if len(text_val) > max_len:
        parts = re.split(r"(?<=[.!?])\s+", text_val)
        if parts and 12 <= len(parts[0]) <= max_len:
            text_val = parts[0].rstrip(".")
        else:
            cut = text_val[:max_len]
            if " " in cut:
                cut = cut.rsplit(" ", 1)[0]
            text_val = cut
    text_val = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", text_val)
    text_val = re.sub(r"\s+([,.;:!?])", r"\1", text_val)
    text_val = re.sub(r",\s*,+", ",", text_val)
    text_val = re.sub(r"\s+", " ", text_val).strip(" \t\r\n·•-–—,:;.")
    cleaned = clean_broken_title(text_val)
    if cleaned:
        text_val = cleaned
    text_val = re.sub(r"\s+", " ", text_val).strip(" \t\r\n·•-–—,:;.")
    if text_val and text_val[0].islower():
        text_val = text_val[0].upper() + text_val[1:]
    return text_val[:120]


def _compose_heuristic_title(
    *,
    clean_existing: str,
    material_type: str,
    discipline: str,
    course: int | None,
    material_id: int,
) -> str:
    type_label = material_naming.TYPE_LABELS.get(str(material_type or "other"), "Учебные материалы")
    disc = str(discipline or "").strip()
    if disc.lower() in _GENERIC_DISC:
        disc = ""
    base = clean_existing.strip()
    if base and base.lower() == "[скрыто]":
        base = ""
    if disc and base and base.lower() not in disc.lower() and disc.lower() not in base.lower():
        if len(base) <= 32 and not material_naming.is_generic_title(base):
            candidate = f"{disc}: {base}"
        elif re.match(
            r"^(?:конспект|лекци[яи]|лабораторн\w*\s+работ\w*|лаба|практик\w*|кп|лр|дз|ргр|реферат)(?:\s|$)",
            base,
            re.IGNORECASE,
        ):
            num_m = re.search(r"(?:№\s*\d{1,3}|v\d{1,2}|\b\d{1,3}\b)", base, re.IGNORECASE)
            candidate = f"{type_label} {num_m.group(0)}: {disc}" if num_m else f"{type_label}: {disc}"
        else:
            candidate = f"{type_label}: {disc}"
    elif disc:
        candidate = (
            f"{type_label}: {disc} ({int(course)} курс)"
            if course and 1 <= int(course) <= 6
            else f"{type_label}: {disc}"
        )
    elif base and len(base) >= 4 and not material_naming.is_generic_title(base):
        candidate = base if base.lower().startswith(f"{type_label.lower()}:") else f"{type_label}: {base}"
    else:
        candidate = (
            f"{type_label} МАИ ({int(course)} курс)"
            if course and 1 <= int(course) <= 6
            else f"{type_label} МАИ"
        )
    candidate = _clean_candidate_title(candidate, max_len=118)
    if not candidate or len(candidate) < 10:
        candidate = f"Учебные материалы МАИ №{material_id}"
    return candidate[:120]
