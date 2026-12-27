"""Этап `vision-split`: разводка `[Vision:]`, коды уведомлений, теги заголовков и карантин."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ...services import material_naming
from ...services.ai_cache import bump_ai_cache_epoch_sync
from ...services.public_sanitize import sanitize_vision_summary
from .helpers import (
    _QUARANTINE_IDS,
    _QUARANTINE_NOTE,
    _VISION_MARKER_RE,
    _append_backup,
    _classify_notice,
    _detect_source_kind,
    _extract_pages_from_tags,
    _is_noncritical_info_note,
    _title_has_legacy_marker,
)


class VisionSplitStage:
    """Разводка `error_message` -> `vision_summary`/`indexing_notice_code` и очистка legacy-тегов."""

    @staticmethod
    def run(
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


def stage_vision_split(
    engine: Engine,
    *,
    apply: bool,
    backup_path: Path,
    limit: int = 0,
) -> dict[str, Any]:
    return VisionSplitStage.run(engine, apply=apply, backup_path=backup_path, limit=limit)
