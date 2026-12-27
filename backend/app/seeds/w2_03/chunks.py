"""Этап `chunks`: привязка предметов и пересборка шапок `document_chunks`."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from ...services.ai_cache import bump_ai_cache_epoch_sync
from .helpers import (
    _CONTEXT_HEADER_RE,
    _GENERIC_DISC,
    _STOP_SUBJECTS,
    _append_backup,
    _load_checkpoint,
    _norm_key,
    _save_checkpoint,
)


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
    """Синхронизация `discipline`, привязка `subject_id` и пересборка шапок чанков."""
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
                if not apply:
                    stats["chunks_dedup_deleted"] += 1
            else:
                seen_by_mat[mid].add(new_h)
                updates.append((cid, mid, new_content))
                if not apply:
                    stats["chunks_header_updated"] += 1

        if not apply:
            continue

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
