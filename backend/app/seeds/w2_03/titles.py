"""Этапы `anomalies` (даты/subjects_json) и `titles` (ремонт заголовков W2-03)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ...services import material_naming
from ...services.ai_cache import bump_ai_cache_epoch_sync
from ...services.privacy import REDACTED
from ...services.title_quality import is_garbage_or_broken_title
from .helpers import (
    _GENERIC_DISC,
    _append_backup,
    _clean_candidate_title,
    _compose_heuristic_title,
    _is_good_extracted_title,
    _is_good_public_title,
    _norm_key,
    _title_has_legacy_marker,
)


def stage_anomalies(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
) -> dict[str, Any]:
    """Очистка аномальных дат `teacher_reviews` и дедупликация `teachers.subjects_json`."""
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
    """Детерминированный ремонт шаблонных/коротких/битых заголовков."""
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

            vs = str(row["vision_summary"] or "").strip()
            if vs:
                cand_vs = _clean_candidate_title(vs, max_len=115)
                if _is_good_public_title(cand_vs, min_len=10):
                    new_title = cand_vs
                    new_src = "vision"

            if not new_title:
                cand_cur = _clean_candidate_title(old_title, max_len=115)
                if _is_good_public_title(cand_cur, min_len=10):
                    new_title = cand_cur
                    new_src = "heuristic"

            if not new_title and row["content_head"]:
                extracted = material_naming.title_from_text(str(row["content_head"]))
                if extracted:
                    cand_txt = _clean_candidate_title(extracted, max_len=115)
                    if _is_good_extracted_title(cand_txt):
                        new_title = cand_txt
                        new_src = "heuristic"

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
