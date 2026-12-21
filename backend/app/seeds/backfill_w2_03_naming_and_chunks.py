"""Идемпотентный CLI-бэкфилл W2-03 (0 вызовов DeepSeek).

Этапы (`--stage`):
- `vision-split`: разводка `[Vision: ...]` из `error_message` в `vision_summary`/`vision_meta`,
  коды `indexing_notice_code`, пересчёт `chunk_count`, снятие `[Фото]`/`[Скан]`/`(PDF)` из
  `title` с заполнением `source_kind`/`page_count`, карантин `id IN (1614, 1615, 1825, 2432)`.
- `anomalies`: очистка аномальных дат `teacher_reviews` (`< 1990` или `> today + 1y`) и
  дедупликация `teachers.subjects_json` (`lower + strip + collapse spaces + ё→е`).
- `titles`: детерминированный ремонт шаблонных/коротких/битых заголовков из `vision_summary`
  (`title_source='vision'`) или текста/предмета/типа (`title_source='heuristic'`).
- `chunks`: синхронизация `materials.discipline`, детерминированная привязка `subject_id IS NULL`
  и `subject_id=24`, пересборка шаблонных/устаревших шапок `document_chunks` с сохранением
  валидных `embedding` и защитой от `uq_document_chunks_material_content_md5`.
- `reembed-sample`: контрольный пересчёт `--limit N` эмбеддингов локальным `USER-bge-m3`.
- `all`: выполняет `vision-split`, `anomalies`, `titles`, `chunks` (без `reembed-sample`).

Примеры:
    python -m app.seeds.backfill_w2_03_naming_and_chunks --dry-run --stage all
    python -m app.seeds.backfill_w2_03_naming_and_chunks --apply --stage vision-split
    python -m app.seeds.backfill_w2_03_naming_and_chunks --rollback /tmp/w2_03_backup_*.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..services import material_naming
from ..services.ai_cache import bump_ai_cache_epoch_sync
from ..services.censorship import ACTION_ALLOW, censor_mask, check_text
from ..services.privacy import REDACTED, residual_pii, sanitize_title
from ..services.public_sanitize import sanitize_vision_summary
from ..services.title_quality import (
    clean_broken_title,
    is_garbage_or_broken_title,
)

logger = logging.getLogger("backfill_w2_03")

DEFAULT_CHECKPOINT = "/app/.state/w2_03_checkpoint.json"
DEFAULT_REPORT = "/tmp/w2_03_report.json"

_QUARANTINE_IDS = (1614, 1615, 1825, 2432)
_QUARANTINE_NOTE = "Карантин W2-03: неучебный контент / журнал ПДн"

_VISION_MARKER_RE = re.compile(r"\[Vision:\s*([^\]]*)\]", re.IGNORECASE)
_CONTEXT_HEADER_RE = re.compile(
    r"^Предмет:\s*[^\n]*\.\s*Документ:\s*[^\n]*\.\n\n"
)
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
    ext = (str(filename or "").rsplit(".", 1)[-1].lower() if "." in str(filename or "") else "")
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
        re.search(r"\[(Фото|Скан|Рукопись)|\((?:PDF|DOCX|DOC|MD|TXT|PPTX|XLSX)\)|стр\.\]", raw, re.IGNORECASE)
    )


_BAD_EXTRACTED_TITLE_RE = re.compile(
    r"^(?:учебное\s+пособие|методические\s+указания|порядок\s+выполнения|цель\s+работы|"
    r"ход\s+работы|теоретическая\s+часть|выводы?|список\s+литературы|содержание|оглавление|"
    r"учреждение\s+высшего\s+образования|федеральное\s+государственное|министерство\s+науки|"
    r"тема\s*:\s*(?:и|или|в|на|по|с|о|об|для|к)\b)\s*$",
    re.IGNORECASE,
)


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
    # Проверка повтора слова из >=5 букв подряд или >=3 раза
    words = re.findall(r"[а-яёa-z]{5,}", val.lower())
    if words and max(Counter(words).values()) >= 2 and len(words) <= 6:
        return False
    return True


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
    # Берём первое предложение, если слишком длинно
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
            if num_m:
                candidate = f"{type_label} {num_m.group(0)}: {disc}"
            else:
                candidate = f"{type_label}: {disc}"
        else:
            candidate = f"{type_label}: {disc}"
    elif disc:
        if course and 1 <= int(course) <= 6:
            candidate = f"{type_label}: {disc} ({int(course)} курс)"
        else:
            candidate = f"{type_label}: {disc}"
    elif base and len(base) >= 4 and not material_naming.is_generic_title(base):
        if base.lower().startswith(f"{type_label.lower()}:"):
            candidate = base
        else:
            candidate = f"{type_label}: {base}"
    else:
        if course and 1 <= int(course) <= 6:
            candidate = f"{type_label} МАИ ({int(course)} курс)"
        else:
            candidate = f"{type_label} МАИ"
    candidate = _clean_candidate_title(candidate, max_len=118)
    if not candidate or len(candidate) < 10:
        candidate = f"Учебные материалы МАИ №{material_id}"
    return candidate[:120]


def stage_vision_split(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
    limit: int = 0,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "vision_split": 0,
        "vision_combined_with_notice": 0,
        "other_notice_mapped": 0,
        "info_error_cleared": 0,
        "chunk_count_synced": 0,
        "title_tags_stripped": 0,
        "source_kind_updated": 0,
        "page_count_updated": 0,
        "quarantined_ids": [],
        "quarantine_chunks_deleted": 0,
    }
    backup_rows: list[dict[str, Any]] = []

    with engine.begin() as conn:
        # 1. Разводка [Vision: ...] из error_message
        vision_rows = conn.execute(
            text(
                """
                SELECT id, status, moderation_status, error_message, vision_summary, vision_meta,
                       indexing_notice_code
                FROM materials
                WHERE error_message LIKE '%[Vision:%'
                ORDER BY id
                """
            )
        ).mappings().all()
        if limit > 0:
            vision_rows = vision_rows[:limit]

        for row in vision_rows:
            mid = int(row["id"])
            raw_err = str(row["error_message"] or "")
            matches = _VISION_MARKER_RE.findall(raw_err)
            vision_body = " ".join(m.strip() for m in matches if m.strip())
            prefix = _VISION_MARKER_RE.sub(" ", raw_err).strip()
            notice_code = _classify_notice(prefix, status=str(row["status"] or "ready"))
            if notice_code:
                stats["vision_combined_with_notice"] += 1
            cleaned_summary = sanitize_vision_summary(vision_body)
            vm_patch = {"backfilled": True, "source": "legacy_error_message"}
            if apply:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": mid,
                        "fields": {
                            "error_message": row["error_message"],
                            "vision_summary": row["vision_summary"],
                            "vision_meta": row["vision_meta"],
                            "indexing_notice_code": row["indexing_notice_code"],
                        },
                    }
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET vision_summary = COALESCE(
                                NULLIF(CAST(:vs AS text), ''),
                                vision_summary
                            ),
                            vision_meta = COALESCE(vision_meta, '{}'::jsonb) || CAST(:vm AS jsonb),
                            error_message = NULL,
                            indexing_notice_code = :nc
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": mid,
                        "vs": cleaned_summary or "",
                        "vm": json.dumps(vm_patch, ensure_ascii=False),
                        "nc": notice_code,
                    },
                )
            stats["vision_split"] += 1

        # 2. Остальные непустые error_message (без [Vision:)
        other_rows = conn.execute(
            text(
                """
                SELECT id, status, moderation_status, error_message, indexing_notice_code
                FROM materials
                WHERE error_message IS NOT NULL
                  AND error_message <> ''
                  AND error_message NOT LIKE '%[Vision:%'
                  AND moderation_status IN ('approved', 'pending')
                ORDER BY id
                """
            )
        ).mappings().all()
        for row in other_rows:
            mid = int(row["id"])
            raw_err = str(row["error_message"] or "")
            st = str(row["status"] or "ready")
            notice_code = _classify_notice(raw_err, status=st)
            clear_err = False
            if st == "ready" and row["moderation_status"] == "approved":
                if notice_code is None and _is_noncritical_info_note(raw_err):
                    clear_err = True
                    stats["info_error_cleared"] += 1
                elif notice_code is not None:
                    clear_err = True
                    stats["other_notice_mapped"] += 1
            elif notice_code is not None:
                stats["other_notice_mapped"] += 1
            else:
                continue

            if apply:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": mid,
                        "fields": {
                            "error_message": row["error_message"],
                            "indexing_notice_code": row["indexing_notice_code"],
                        },
                    }
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET indexing_notice_code = :nc,
                            error_message = CASE WHEN :clr THEN NULL ELSE error_message END
                        WHERE id = :id
                        """
                    ),
                    {"id": mid, "nc": notice_code, "clr": clear_err},
                )

        # 3. Карантин не-учебных набросков и журнала ПДн (1614, 1615, 1825, 2432)
        q_rows = conn.execute(
            text(
                """
                SELECT id, moderation_status, moderation_note, chunk_count,
                       (SELECT count(*) FROM document_chunks dc WHERE dc.material_id = m.id) AS actual_chunks
                FROM materials m
                WHERE m.id = ANY(:ids)
                ORDER BY m.id
                """
            ),
            {"ids": list(_QUARANTINE_IDS)},
        ).mappings().all()
        for row in q_rows:
            mid = int(row["id"])
            need_mod = mid in (1614, 1615, 1825) and row["moderation_status"] == "approved"
            has_chunks = int(row["actual_chunks"] or 0) > 0 or int(row["chunk_count"] or 0) > 0
            if not need_mod and not has_chunks:
                continue
            stats["quarantined_ids"].append(mid)
            stats["quarantine_chunks_deleted"] += int(row["actual_chunks"] or 0)
            if apply:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": mid,
                        "fields": {
                            "moderation_status": row["moderation_status"],
                            "moderation_note": row["moderation_note"],
                            "chunk_count": row["chunk_count"],
                        },
                    }
                )
                if need_mod:
                    conn.execute(
                        text(
                            """
                            UPDATE materials
                            SET moderation_status = 'pending',
                                moderation_note = :note,
                                moderated_at = now()
                            WHERE id = :id
                            """
                        ),
                        {"id": mid, "note": _QUARANTINE_NOTE},
                    )
                if int(row["actual_chunks"] or 0) > 0:
                    conn.execute(
                        text("DELETE FROM document_chunks WHERE material_id = :id"),
                        {"id": mid},
                    )
                conn.execute(
                    text("UPDATE materials SET chunk_count = 0 WHERE id = :id"),
                    {"id": mid},
                )

        # 4. Снятие legacy-тегов `[Фото]`, `[Скан]`, `(PDF)` из title + source_kind / page_count
        tag_rows = conn.execute(
            text(
                """
                SELECT m.id, m.title, m.type, m.tags, m.source_kind, m.page_count,
                       (SELECT f.filename FROM material_files f
                         WHERE f.material_id = m.id ORDER BY f.id LIMIT 1) AS filename
                FROM materials m
                WHERE m.moderation_status IN ('approved', 'pending')
                ORDER BY m.id
                """
            )
        ).mappings().all()
        for row in tag_rows:
            mid = int(row["id"])
            old_title = str(row["title"] or "")
            parsed = material_naming.extract_legacy_title_tags(old_title)
            new_source_kind = _detect_source_kind(
                current_kind=row["source_kind"],
                parsed_kind=parsed.source_kind,
                tags=row["tags"],
                filename=row["filename"],
            )
            new_page_count = row["page_count"]
            if new_page_count is None:
                new_page_count = parsed.page_count or _extract_pages_from_tags(row["tags"])

            new_title = old_title
            if _title_has_legacy_marker(old_title):
                if parsed.clean_title:
                    new_title = parsed.clean_title
                else:
                    new_title = material_naming.TYPE_LABELS.get(
                        str(row["type"] or "other"), "Учебные материалы"
                    )

            title_changed = new_title != old_title
            sk_changed = new_source_kind != str(row["source_kind"] or "digital")
            pc_changed = new_page_count != row["page_count"]
            if not (title_changed or sk_changed or pc_changed):
                continue
            if title_changed:
                stats["title_tags_stripped"] += 1
            if sk_changed:
                stats["source_kind_updated"] += 1
            if pc_changed:
                stats["page_count_updated"] += 1

            if apply:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": mid,
                        "fields": {
                            "title": row["title"],
                            "source_kind": row["source_kind"],
                            "page_count": row["page_count"],
                        },
                    }
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET title = :title,
                            source_kind = :sk,
                            page_count = :pc
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": mid,
                        "title": new_title[:300],
                        "sk": new_source_kind,
                        "pc": new_page_count,
                    },
                )

        # 5. Синхронизация materials.chunk_count одним агрегатом
        mismatch_count = conn.execute(
            text(
                """
                SELECT count(*)
                FROM materials m
                LEFT JOIN (
                    SELECT material_id, count(*)::int AS cnt
                    FROM document_chunks
                    GROUP BY material_id
                ) c ON c.material_id = m.id
                WHERE m.chunk_count <> COALESCE(c.cnt, 0)
                """
            )
        ).scalar_one()
        stats["chunk_count_synced"] = int(mismatch_count or 0)
        if apply and stats["chunk_count_synced"] > 0:
            conn.execute(
                text(
                    """
                    UPDATE materials m
                    SET chunk_count = COALESCE(c.cnt, 0)
                    FROM (
                        SELECT m2.id, count(dc.id)::int AS cnt
                        FROM materials m2
                        LEFT JOIN document_chunks dc ON dc.material_id = m2.id
                        GROUP BY m2.id
                    ) c
                    WHERE m.id = c.id
                      AND m.chunk_count <> COALESCE(c.cnt, 0)
                    """
                )
            )

    if apply and backup_rows:
        _append_backup(backup_path, backup_rows)
        bump_ai_cache_epoch_sync()
    return stats


def stage_anomalies(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "teacher_reviews_bad_dates": 0,
        "teachers_subjects_deduped": 0,
    }
    backup_rows: list[dict[str, Any]] = []

    with engine.begin() as conn:
        bad_reviews = conn.execute(
            text(
                """
                SELECT id, teacher_id, review_date
                FROM teacher_reviews
                WHERE review_date > CURRENT_DATE + INTERVAL '1 year'
                   OR review_date < DATE '1990-01-01'
                ORDER BY id
                """
            )
        ).mappings().all()
        stats["teacher_reviews_bad_dates"] = len(bad_reviews)
        if apply and bad_reviews:
            for row in bad_reviews:
                backup_rows.append(
                    {
                        "table": "teacher_reviews",
                        "id": int(row["id"]),
                        "fields": {"review_date": str(row["review_date"])},
                    }
                )
            conn.execute(
                text(
                    """
                    UPDATE teacher_reviews
                    SET review_date = NULL
                    WHERE review_date > CURRENT_DATE + INTERVAL '1 year'
                       OR review_date < DATE '1990-01-01'
                    """
                )
            )

        teacher_rows = conn.execute(
            text(
                """
                SELECT id, subjects_json
                FROM teachers
                WHERE subjects_json IS NOT NULL
                ORDER BY id
                """
            )
        ).mappings().all()
        for row in teacher_rows:
            raw_val = row["subjects_json"]
            if isinstance(raw_val, str):
                try:
                    parsed = json.loads(raw_val)
                except ValueError:
                    continue
            elif isinstance(raw_val, list):
                parsed = raw_val
            else:
                continue
            if not isinstance(parsed, list):
                continue
            seen: set[str] = set()
            deduped: list[str] = []
            for item in parsed:
                s = re.sub(r"\s+", " ", str(item or "")).strip()
                if not s:
                    continue
                k = _norm_key(s)
                if k not in seen:
                    seen.add(k)
                    deduped.append(s)
            if deduped != parsed:
                stats["teachers_subjects_deduped"] += 1
                if apply:
                    backup_rows.append(
                        {
                            "table": "teachers",
                            "id": int(row["id"]),
                            "fields": {"subjects_json": raw_val},
                        }
                    )
                    conn.execute(
                        text(
                            "UPDATE teachers SET subjects_json = CAST(:sj AS jsonb) WHERE id = :id"
                        ),
                        {
                            "id": int(row["id"]),
                            "sj": json.dumps(deduped, ensure_ascii=False),
                        },
                    )

    if apply and backup_rows:
        _append_backup(backup_path, backup_rows)
    return stats


def stage_titles(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
    limit: int = 0,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "candidates": 0,
        "renamed_vision": 0,
        "renamed_heuristic": 0,
        "unchanged": 0,
        "examples_vision": [],
        "examples_heuristic": [],
    }
    backup_rows: list[dict[str, Any]] = []

    with engine.begin() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id, m.title, m.title_source, m.type, m.course, m.discipline,
                       m.subject_id, s.canonical_name AS subject_name,
                       m.vision_summary, left(COALESCE(m.content_text, ''), 4000) AS content_head
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status = 'approved'
                ORDER BY m.id
                """
            )
        ).mappings().all()

        to_update: list[dict[str, Any]] = []
        for row in rows:
            mid = int(row["id"])
            old_title = str(row["title"] or "")
            old_src = str(row["title_source"] or "legacy")
            stripped_old = old_title.strip()
            bad = (
                not stripped_old
                or len(stripped_old) < 10
                or REDACTED in stripped_old.lower()
                or "[vision:" in stripped_old.lower()
                or _title_has_legacy_marker(old_title)
                or material_naming.is_generic_title(old_title)
                or material_naming.is_noisy_title(old_title)
                or is_garbage_or_broken_title(old_title)
                or material_naming.has_broken_punctuation(old_title)
            )
            if not bad:
                continue
            stats["candidates"] += 1

            eff_disc = str(row["discipline"] or "").strip()
            if eff_disc.lower() in _GENERIC_DISC and row["subject_id"] and int(row["subject_id"]) != 24:
                eff_disc = str(row["subject_name"] or "").strip()

            new_title: str | None = None
            new_src: str | None = None

            # 1) Из vision_summary (если он есть и даёт осмысленное название)
            vs = str(row["vision_summary"] or "").strip()
            if vs:
                cand_vs = _clean_candidate_title(vs, max_len=115)
                if _is_good_public_title(cand_vs, min_len=10):
                    new_title = cand_vs
                    new_src = "vision"

            # 2) Очистка текущего заголовка (если там просто битая пунктуация / тег)
            if not new_title:
                cand_cur = _clean_candidate_title(old_title, max_len=115)
                if _is_good_public_title(cand_cur, min_len=10):
                    new_title = cand_cur
                    new_src = "heuristic"

            # 3) Из первых строк content_text (строгий фильтр от таблиц/КАПС/обрывков)
            if not new_title and row["content_head"]:
                extracted = material_naming.title_from_text(str(row["content_head"]))
                if extracted:
                    cand_txt = _clean_candidate_title(extracted, max_len=115)
                    if _is_good_extracted_title(cand_txt):
                        new_title = cand_txt
                        new_src = "heuristic"

            # 4) Детерминированный композит (тип + предмет + контекст/курс)
            if not new_title:
                clean_old = material_naming.extract_legacy_title_tags(old_title).clean_title
                cand_comp = _compose_heuristic_title(
                    clean_existing=clean_old,
                    material_type=str(row["type"] or "other"),
                    discipline=eff_disc,
                    course=row["course"],
                    material_id=mid,
                )
                if cand_comp and not _title_has_legacy_marker(cand_comp):
                    new_title = cand_comp
                    new_src = "heuristic"

            if not new_title or new_title == old_title:
                stats["unchanged"] += 1
                continue

            if new_src == "vision":
                stats["renamed_vision"] += 1
                if len(stats["examples_vision"]) < 10:
                    stats["examples_vision"].append(
                        {"id": mid, "source": new_src, "old": old_title, "new": new_title}
                    )
            else:
                stats["renamed_heuristic"] += 1
                if len(stats["examples_heuristic"]) < 10:
                    stats["examples_heuristic"].append(
                        {"id": mid, "source": new_src, "old": old_title, "new": new_title}
                    )
            to_update.append(
                {
                    "id": mid,
                    "old_title": old_title,
                    "old_source": old_src,
                    "new_title": new_title[:300],
                    "new_source": new_src or "heuristic",
                }
            )
            if limit > 0 and len(to_update) >= limit:
                break

        if apply:
            for item in to_update:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": item["id"],
                        "fields": {
                            "title": item["old_title"],
                            "title_source": item["old_source"],
                        },
                    }
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET title = :title,
                            title_source = :src
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": item["id"],
                        "title": item["new_title"],
                        "src": item["new_source"],
                    },
                )

    if apply and backup_rows:
        _append_backup(backup_path, backup_rows)
        bump_ai_cache_epoch_sync()
    return stats


def _compile_subject_matchers(
    rows: list[Any],
) -> tuple[dict[str, tuple[int, str]], list[tuple[int, str, re.Pattern[str], bool]]]:
    exact_map: dict[str, tuple[int, str]] = {}
    regexes: list[tuple[int, str, re.Pattern[str], bool]] = []
    for row in rows:
        sid = int(row["id"])
        cname = str(row["canonical_name"] or "").strip()
        if sid == 24 or len(cname) < 5:
            continue
        nk = _norm_key(cname)
        if nk in _STOP_SUBJECTS:
            continue
        exact_map[nk] = (sid, cname)
        # Для regex берём характерные названия (>= 8 симв. или многословные >= 12 симв.)
        is_multiword = len(nk.split()) >= 2 and len(nk) >= 12
        if is_multiword or len(nk) >= 8:
            pat = re.compile(rf"(?<!\w){re.escape(nk)}(?!\w)", re.IGNORECASE)
            regexes.append((sid, cname, pat, is_multiword))
    return exact_map, regexes


def _match_subject(
    *,
    title: str,
    discipline: str,
    vision_summary: str,
    content_head: str,
    exact_map: dict[str, tuple[int, str]],
    regexes: list[tuple[int, str, re.Pattern[str], bool]],
) -> tuple[int, str] | None:
    nd = _norm_key(discipline)
    if nd and nd not in _GENERIC_DISC and nd in exact_map:
        return exact_map[nd]

    nt = _norm_key(title)
    nvs = _norm_key(vision_summary)
    nch = _norm_key(content_head[:2000])
    if not (nt or nvs or nch):
        return None

    scores: Counter[int] = Counter()
    names: dict[int, str] = {}
    for sid, cname, pat, is_multiword in regexes:
        sc = 0
        if nt and pat.search(nt):
            sc += 30
        if nvs and pat.search(nvs):
            sc += 25
        if nch:
            hits = len(pat.findall(nch))
            if hits > 0 and (is_multiword or hits >= 2):
                sc += 20
        if sc > 0:
            scores[sid] = sc + min(9, len(cname) // 6)
            names[sid] = cname
    if not scores:
        return None
    top = scores.most_common(2)
    best_id, best_score = top[0]
    if best_score < 20:
        return None
    if len(top) > 1 and best_score < top[1][1] * 1.5:
        # Неоднозначное совпадение — не привязываем наугад
        return None
    return best_id, names[best_id]


def stage_chunks(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
    checkpoint_path: Path,
    limit: int = 0,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "discipline_synced_from_subject": 0,
        "subject_matched_from_rules": 0,
        "materials_chunks_checked": 0,
        "chunks_header_updated": 0,
        "chunks_dedup_deleted": 0,
        "chunks_skipped_collision": 0,
    }
    backup_rows: list[dict[str, Any]] = []
    changed_chunk_ids: list[int] = []

    with engine.begin() as conn:
        # 1. Синхронизация materials.discipline = subjects.canonical_name
        sync_rows = conn.execute(
            text(
                """
                SELECT m.id, m.discipline, s.canonical_name
                FROM materials m
                JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status = 'approved'
                  AND m.subject_id IS NOT NULL
                  AND m.subject_id <> 24
                  AND (
                      m.discipline IS NULL
                      OR trim(m.discipline) = ''
                      OR lower(trim(m.discipline)) IN ('общее', 'другое', 'new_subject')
                  )
                ORDER BY m.id
                """
            )
        ).mappings().all()
        stats["discipline_synced_from_subject"] = len(sync_rows)
        if apply and sync_rows:
            for row in sync_rows:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": int(row["id"]),
                        "fields": {"discipline": row["discipline"]},
                    }
                )
            conn.execute(
                text(
                    """
                    UPDATE materials m
                    SET discipline = s.canonical_name
                    FROM subjects s
                    WHERE m.subject_id = s.id
                      AND m.moderation_status = 'approved'
                      AND m.subject_id IS NOT NULL
                      AND m.subject_id <> 24
                      AND (
                          m.discipline IS NULL
                          OR trim(m.discipline) = ''
                          OR lower(trim(m.discipline)) IN ('общее', 'другое', 'new_subject')
                      )
                    """
                )
            )

        # 2. Детерминированный подбор subject_id для NULL и 24 ('Другое')
        subjects_rows = conn.execute(
            text("SELECT id, canonical_name FROM subjects WHERE id <> 24 ORDER BY id")
        ).mappings().all()
        exact_map, regexes = _compile_subject_matchers(list(subjects_rows))

        unassigned_rows = conn.execute(
            text(
                """
                SELECT id, title, discipline, subject_id,
                       COALESCE(vision_summary, '') AS vision_summary,
                       left(COALESCE(content_text, ''), 2000) AS content_head
                FROM materials
                WHERE moderation_status = 'approved'
                  AND (subject_id IS NULL OR subject_id = 24)
                ORDER BY id
                """
            )
        ).mappings().all()
        for row in unassigned_rows:
            matched = _match_subject(
                title=str(row["title"] or ""),
                discipline=str(row["discipline"] or ""),
                vision_summary=str(row["vision_summary"] or ""),
                content_head=str(row["content_head"] or ""),
                exact_map=exact_map,
                regexes=regexes,
            )
            if not matched:
                continue
            new_sid, new_disc = matched
            stats["subject_matched_from_rules"] += 1
            if apply:
                backup_rows.append(
                    {
                        "table": "materials",
                        "id": int(row["id"]),
                        "fields": {
                            "subject_id": row["subject_id"],
                            "discipline": row["discipline"],
                        },
                    }
                )
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET subject_id = :sid,
                            discipline = :disc
                        WHERE id = :id
                        """
                    ),
                    {"id": int(row["id"]), "sid": new_sid, "disc": new_disc},
                )

    if apply and backup_rows:
        _append_backup(backup_path, backup_rows)

    # 3. Пересборка шаблонных/устаревших шапок чанков батчами по 50 материалов (без потери embedding!)
    with engine.connect() as conn:
        target_mats = conn.execute(
            text(
                """
                SELECT m.id, m.title,
                       COALESCE(
                           NULLIF(NULLIF(NULLIF(NULLIF(trim(m.discipline), ''), 'Общее'), 'Другое'), 'new_subject'),
                           CASE WHEN m.subject_id IS NOT NULL AND m.subject_id <> 24 THEN s.canonical_name END,
                           'Общее'
                       ) AS eff_disc
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status = 'approved'
                  AND EXISTS (SELECT 1 FROM document_chunks dc WHERE dc.material_id = m.id)
                ORDER BY m.id
                """
            )
        ).mappings().all()

    if limit > 0:
        target_mats = target_mats[:limit]

    batch_size = 20
    chunk_commit_limit = 250
    for start in range(0, len(target_mats), batch_size):
        batch = target_mats[start : start + batch_size]
        mat_ids = [int(r["id"]) for r in batch]
        mat_meta = {
            int(r["id"]): (
                str(r["eff_disc"] or "Общее").strip() or "Общее",
                str(r["title"] or "Без названия").strip() or "Без названия",
            )
            for r in batch
        }
        stats["materials_chunks_checked"] += len(mat_ids)

        if not apply:
            with engine.connect() as conn:
                chunk_rows = conn.execute(
                    text(
                        """
                        SELECT id, material_id, content
                        FROM document_chunks
                        WHERE material_id = ANY(:mids)
                        ORDER BY material_id, id
                        """
                    ),
                    {"mids": mat_ids},
                ).mappings().all()
            seen_by_mat: dict[int, set[str]] = {}
            for ch in chunk_rows:
                mid = int(ch["material_id"])
                eff_disc, eff_title = mat_meta[mid]
                header = f"Предмет: {eff_disc}. Документ: {eff_title}.\n\n"
                content = str(ch["content"] or "")
                if content.startswith(header):
                    h = hashlib.md5(content.encode("utf-8", errors="ignore")).hexdigest()
                    seen_by_mat.setdefault(mid, set()).add(h)
                    continue
                if _CONTEXT_HEADER_RE.match(content):
                    new_content = _CONTEXT_HEADER_RE.sub(lambda _m: header, content, count=1)
                else:
                    continue
                new_h = hashlib.md5(new_content.encode("utf-8", errors="ignore")).hexdigest()
                if new_h in seen_by_mat.setdefault(mid, set()):
                    stats["chunks_dedup_deleted"] += 1
                else:
                    seen_by_mat[mid].add(new_h)
                    stats["chunks_header_updated"] += 1
            continue

        with engine.connect() as conn:
            chunk_rows = conn.execute(
                text(
                    """
                    SELECT id, material_id, content
                    FROM document_chunks
                    WHERE material_id = ANY(:mids)
                    ORDER BY material_id, id
                    """
                ),
                {"mids": mat_ids},
            ).mappings().all()

        seen_by_mat = {}
        updates: list[tuple[int, int, str]] = []
        deletes: list[tuple[int, int]] = []
        for ch in chunk_rows:
            cid = int(ch["id"])
            mid = int(ch["material_id"])
            eff_disc, eff_title = mat_meta[mid]
            header = f"Предмет: {eff_disc}. Документ: {eff_title}.\n\n"
            content = str(ch["content"] or "")
            if content.startswith(header):
                seen_by_mat.setdefault(mid, set()).add(
                    hashlib.md5(content.encode("utf-8", errors="ignore")).hexdigest()
                )
                continue
            if not _CONTEXT_HEADER_RE.match(content):
                continue
            new_content = _CONTEXT_HEADER_RE.sub(lambda _m: header, content, count=1)
            if new_content == content:
                continue
            new_h = hashlib.md5(new_content.encode("utf-8", errors="ignore")).hexdigest()
            if new_h in seen_by_mat.setdefault(mid, set()):
                deletes.append((cid, mid))
            else:
                seen_by_mat[mid].add(new_h)
                updates.append((cid, mid, new_content))

        touched_mats: set[int] = set()
        if deletes:
            with engine.begin() as conn:
                for cid, mid in deletes:
                    conn.execute(text("DELETE FROM document_chunks WHERE id = :cid"), {"cid": cid})
                    stats["chunks_dedup_deleted"] += 1
                    touched_mats.add(mid)

        for u_start in range(0, len(updates), chunk_commit_limit):
            u_slice = updates[u_start : u_start + chunk_commit_limit]
            with engine.begin() as conn:
                for cid, mid, new_content in u_slice:
                    safe_tsv = new_content.replace("\x00", "")[:200000]
                    nested = conn.begin_nested()
                    try:
                        conn.execute(
                            text(
                                """
                                UPDATE document_chunks
                                SET content = :content,
                                    search_tsv = to_tsvector('russian', :tsv)
                                WHERE id = :cid
                                """
                            ),
                            {"cid": cid, "content": new_content, "tsv": safe_tsv},
                        )
                        nested.commit()
                        stats["chunks_header_updated"] += 1
                        if len(changed_chunk_ids) < 200:
                            changed_chunk_ids.append(cid)
                    except IntegrityError:
                        nested.rollback()
                        conn.execute(text("DELETE FROM document_chunks WHERE id = :cid"), {"cid": cid})
                        stats["chunks_skipped_collision"] += 1
                        touched_mats.add(mid)

        if touched_mats:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE materials m
                        SET chunk_count = (SELECT count(*)::int FROM document_chunks dc WHERE dc.material_id = m.id)
                        WHERE m.id = ANY(:mids)
                        """
                    ),
                    {"mids": list(touched_mats)},
                )

    if apply:
        ckpt = _load_checkpoint(checkpoint_path)
        if changed_chunk_ids:
            ckpt["changed_chunk_ids"] = changed_chunk_ids
        ckpt["stages"]["chunks"] = stats
        _save_checkpoint(checkpoint_path, ckpt)
        bump_ai_cache_epoch_sync()
    return stats


def stage_reembed_sample(
    engine: Engine,
    *,
    apply: bool,
    checkpoint_path: Path,
    limit: int = 100,
) -> dict[str, Any]:
    stats: dict[str, Any] = {"selected": 0, "reembedded": 0, "seconds": 0.0, "chunks_per_sec": 0.0}
    ckpt = _load_checkpoint(checkpoint_path)
    ids = [int(x) for x in (ckpt.get("changed_chunk_ids") or [])][: max(1, limit)]

    with engine.connect() as conn:
        if ids:
            rows = conn.execute(
                text(
                    """
                    SELECT dc.id, dc.content
                    FROM document_chunks dc
                    JOIN materials m ON m.id = dc.material_id
                    WHERE dc.id = ANY(:ids)
                      AND m.moderation_status = 'approved'
                    ORDER BY dc.id
                    """
                ),
                {"ids": ids},
            ).mappings().all()
        else:
            rows = conn.execute(
                text(
                    """
                    SELECT dc.id, dc.content
                    FROM document_chunks dc
                    JOIN materials m ON m.id = dc.material_id
                    WHERE m.moderation_status = 'approved'
                      AND dc.embedding IS NOT NULL
                    ORDER BY dc.id
                    LIMIT :lim
                    """
                ),
                {"lim": max(1, limit)},
            ).mappings().all()

    stats["selected"] = len(rows)
    if not apply or not rows:
        return stats

    from ..ml_embed import get_embeddings

    t0 = time.monotonic()
    batch_size = 32
    updated = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        texts = [str(r["content"] or "") for r in batch]
        vectors = get_embeddings(texts)
        with engine.begin() as conn:
            for row, vec in zip(batch, vectors):
                vec_str = "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"
                conn.execute(
                    text(
                        "UPDATE document_chunks SET embedding = CAST(:vec AS vector) WHERE id = :id"
                    ),
                    {"id": int(row["id"]), "vec": vec_str},
                )
                updated += 1
    elapsed = max(0.001, time.monotonic() - t0)
    stats["reembedded"] = updated
    stats["seconds"] = round(elapsed, 2)
    stats["chunks_per_sec"] = round(updated / elapsed, 2)
    return stats


def rollback_from_backup(engine: Engine, backup_path: Path) -> dict[str, int]:
    counts: Counter[str] = Counter()
    if not backup_path.is_file():
        raise FileNotFoundError(f"Бэкап не найден: {backup_path}")
    lines = [ln for ln in backup_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    # Восстанавливаем в обратном порядке (последнее изменение откатывается первым)
    with engine.begin() as conn:
        for line in reversed(lines):
            rec = json.loads(line)
            table = rec["table"]
            row_id = int(rec["id"])
            fields = rec["fields"]
            if table not in ("materials", "teacher_reviews", "teachers"):
                continue
            sets = []
            params: dict[str, Any] = {"id": row_id}
            for col, val in fields.items():
                if not re.fullmatch(r"[a-z_]+", col):
                    continue
                if col in ("vision_meta", "subjects_json") and val is not None:
                    sets.append(f"{col} = CAST(:{col} AS jsonb)")
                    params[col] = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
                else:
                    sets.append(f"{col} = :{col}")
                    params[col] = val
            if not sets:
                continue
            conn.execute(text(f"UPDATE {table} SET {', '.join(sets)} WHERE id = :id"), params)
            counts[table] += 1
    bump_ai_cache_epoch_sync()
    return dict(counts)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="W2-03 idempotent backfill (0 DeepSeek calls)")
    parser.add_argument("--dry-run", action="store_true", help="Только посчитать изменения (по умолчанию)")
    parser.add_argument("--apply", action="store_true", help="Применить изменения в БД")
    parser.add_argument(
        "--stage",
        choices=("all", "vision-split", "anomalies", "titles", "chunks", "reembed-sample"),
        default="all",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--checkpoint", default=DEFAULT_CHECKPOINT)
    parser.add_argument("--backup", default="")
    parser.add_argument("--rollback", default="")
    parser.add_argument("--report", default=DEFAULT_REPORT)
    args = parser.parse_args()

    engine = _make_engine()
    if args.rollback:
        res = rollback_from_backup(engine, Path(args.rollback))
        print(json.dumps({"rollback": res}, ensure_ascii=False, indent=2))
        return

    apply = bool(args.apply) and not bool(args.dry_run)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(args.backup or f"/tmp/w2_03_backup_{ts}.jsonl")
    checkpoint_path = Path(args.checkpoint)
    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "stage": args.stage,
        "backup_path": str(backup_path) if apply else None,
        "results": {},
    }

    stages = (
        ["vision-split", "anomalies", "titles", "chunks"]
        if args.stage == "all"
        else [args.stage]
    )
    for st in stages:
        if st == "vision-split":
            report["results"][st] = stage_vision_split(
                engine, apply=apply, backup_path=backup_path, limit=args.limit
            )
        elif st == "anomalies":
            report["results"][st] = stage_anomalies(
                engine, apply=apply, backup_path=backup_path
            )
        elif st == "titles":
            report["results"][st] = stage_titles(
                engine, apply=apply, backup_path=backup_path, limit=args.limit
            )
        elif st == "chunks":
            report["results"][st] = stage_chunks(
                engine,
                apply=apply,
                backup_path=backup_path,
                checkpoint_path=checkpoint_path,
                limit=args.limit,
            )
        elif st == "reembed-sample":
            report["results"][st] = stage_reembed_sample(
                engine,
                apply=apply,
                checkpoint_path=checkpoint_path,
                limit=args.limit or 100,
            )

    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
