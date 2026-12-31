"""Вспомогательные операции слияния карточек-папок вариантов в транзакции (B3.2, B3.7)."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..services.outbox import stage_delete_minio_object_sync
from ..services.tsvector import search_tsv_source

_CHUNK_HEADER_LINE_RE = re.compile(r"^(\[[^\n\]]+)(\]\s*\n)", re.UNICODE)
_TITLE_VARIANT_SUFFIX_RE = re.compile(
    r"\s*[,;–—-]?\s*\(?\b(?:вариант|вар\.?|var\.?)\s*(?:№|no\.?|#|n)?\s*[-–—]?\s*\d{1,3}\b\)?",
    re.IGNORECASE,
)


def build_series_title(
    base_title: str | None,
    *,
    discipline: str | None = None,
    series_base: str | None = None,
    tgt_variant_label: str | None = None,
    series_key: str | None = None,
) -> str | None:
    """Формирует общий заголовок папки серии без номера конкретного варианта."""
    sk = str(series_key or "").strip().lower()
    if sk.startswith(("code:", "zip:", "cloud:", "tg_album:")):
        return None
    raw = str(base_title or "").strip()
    if not raw:
        return None
    cleaned = _TITLE_VARIANT_SUFFIX_RE.sub("", raw)
    sb = str(series_base or "").strip()
    tvl = str(tgt_variant_label or "").strip()
    if sb and tvl and sb.lower() != tvl.lower() and not tvl.lower().startswith("вариант "):
        pat = re.compile(rf"(?<!\w){re.escape(tvl)}(?!\w)", re.IGNORECASE)
        if pat.search(cleaned):
            cleaned = pat.sub("" if sb.lower() in cleaned.lower() else sb, cleaned, count=1)
    cleaned = re.sub(r"\s*([,;–—-])\s*([,;–—-])+\s*", r"\1 ", cleaned)
    cleaned = re.sub(r"\s*[,;:–—-]+\s*$", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if len(cleaned) < 5:
        disc = str(discipline or "").strip()
        if sb and disc and disc.lower() not in ("общее", "другое"):
            cleaned = f"{disc}: {sb}" if sb.lower() not in disc.lower() else disc
        elif sb:
            cleaned = sb
        else:
            return None
    cleaned = cleaned[:200].strip()
    return cleaned if cleaned and cleaned != raw else None


def _inject_variant_into_chunk(content: str, variant_label: str) -> str:
    label = str(variant_label or "").strip()
    if not label or f"Вариант: {label}" in content:
        return content
    m = _CHUNK_HEADER_LINE_RE.match(content)
    if m:
        hdr = m.group(1)
        if "Файл:" in hdr or "Вариант:" in hdr:
            return content
        return f"{hdr} | Вариант: {label}{m.group(2)}{content[m.end():]}"
    return f"[Вариант: {label}]\n{content}"


def _prepare_src_chunks_for_merge_sync(
    conn: Connection, *, target_id: int, src_id: int, variant_label: str | None
) -> None:
    if variant_label:
        src_chunks = conn.execute(
            text("SELECT id, content FROM document_chunks WHERE material_id = :src ORDER BY id ASC"),
            {"src": int(src_id)},
        ).all()
        existing_md5: dict[str, int] = {
            hashlib.md5(str(rc or "").encode("utf-8")).hexdigest(): int(cid)
            for cid, rc in src_chunks
        }
        seen_md5: set[str] = set()
        for cid, raw_content in src_chunks:
            cid_i = int(cid)
            raw_s = str(raw_content or "")
            old_digest = hashlib.md5(raw_s.encode("utf-8")).hexdigest()
            updated = _inject_variant_into_chunk(raw_s, variant_label)
            digest = hashlib.md5(updated.encode("utf-8")).hexdigest()
            conflict_cid = existing_md5.get(digest)
            if digest in seen_md5 or (conflict_cid is not None and conflict_cid != cid_i):
                conn.execute(text("DELETE FROM document_chunks WHERE id = :cid"), {"cid": cid_i})
                if existing_md5.get(old_digest) == cid_i:
                    existing_md5.pop(old_digest, None)
                continue
            seen_md5.add(digest)
            if updated != raw_s:
                if existing_md5.get(old_digest) == cid_i:
                    existing_md5.pop(old_digest, None)
                existing_md5[digest] = cid_i
                conn.execute(
                    text(
                        "UPDATE document_chunks "
                        "SET content = :cnt, search_tsv = to_tsvector('russian', :tsv) "
                        "WHERE id = :cid"
                    ),
                    {"cnt": updated, "tsv": updated[:16000], "cid": cid_i},
                )

    conn.execute(
        text(
            "DELETE FROM document_chunks "
            "WHERE material_id = :src "
            "  AND md5(content) IN ("
            "      SELECT md5(content) FROM document_chunks WHERE material_id = :target"
            "  )"
        ),
        {"src": int(src_id), "target": int(target_id)},
    )
    conn.execute(
        text(
            "DELETE FROM document_chunks a "
            "USING document_chunks b "
            "WHERE a.material_id = :src AND b.material_id = :src "
            "  AND a.id > b.id AND md5(a.content) = md5(b.content)"
        ),
        {"src": int(src_id)},
    )
    conn.execute(
        text(
            "UPDATE document_chunks SET material_id = :target "
            "WHERE material_id = :src "
            "  AND NOT EXISTS ("
            "      SELECT 1 FROM document_chunks t "
            "      WHERE t.material_id = :target AND md5(t.content) = md5(document_chunks.content)"
            "  )"
        ),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(
        text("DELETE FROM document_chunks WHERE material_id = :src"),
        {"src": int(src_id)},
    )


def _refresh_target_content_and_tsv_sync(conn: Connection, target_id: int) -> None:
    from ..worker_helpers import _strip_context_header

    meta = conn.execute(
        text(
            "SELECT title, description, discipline, vision_summary, content_text "
            "FROM materials WHERE id = :id"
        ),
        {"id": int(target_id)},
    ).fetchone()
    if not meta:
        return
    title, desc, disc, vis, existing_txt = meta
    rows = conn.execute(
        text(
            "SELECT content FROM document_chunks WHERE material_id = :id "
            "ORDER BY file_id NULLS LAST, chunk_index ASC, id ASC"
        ),
        {"id": int(target_id)},
    ).fetchall()
    parts = [_strip_context_header(r[0]) for r in rows if r and r[0]]
    parts = [p for p in parts if p]
    agg_text = "\n\n".join(parts)[:2_000_000] if parts else (existing_txt or "")
    vl_rows = conn.execute(
        text(
            "SELECT variant_label FROM material_files "
            "WHERE material_id = :id AND variant_label IS NOT NULL AND variant_label <> '' "
            "ORDER BY sort_order ASC, id ASC"
        ),
        {"id": int(target_id)},
    ).fetchall()
    vl_text = " ".join(str(r[0]).strip() for r in vl_rows if r and r[0])[:4000]
    conn.execute(
        text(
            "UPDATE materials "
            "SET content_text = :agg_text, "
            "    search_tsv = to_tsvector('russian', :agg_tsv) "
            "WHERE id = :id"
        ),
        {
            "id": int(target_id),
            "agg_text": agg_text,
            "agg_tsv": search_tsv_source(title, desc, disc, vis, agg_text),
        },
    )
    if vl_text:
        conn.execute(
            text(
                "UPDATE materials "
                "SET search_tsv = COALESCE(search_tsv, ''::tsvector) "
                "    || setweight(to_tsvector('russian', :vl_tsv), 'B') "
                "WHERE id = :id"
            ),
            {"id": int(target_id), "vl_tsv": vl_text},
        )


def _stage_merged_raw_cleanup_sync(
    conn: Connection,
    target_id: int,
    *,
    file_id: int | None = None,
) -> list[str]:
    """Ставит в Outbox удаление `raw_storage_key` ТОЛЬКО для конкретного слитого `src_file_id`."""
    if file_id is None:
        return []
    rows = conn.execute(
        text(
            "SELECT id, storage_key, raw_storage_key FROM material_files "
            "WHERE material_id = :mid AND id = :fid "
            "  AND sanitization_status IN ('clean', 'skipped_official') "
            "  AND raw_storage_key IS NOT NULL AND raw_storage_key <> ''"
        ),
        {"mid": int(target_id), "fid": int(file_id)},
    ).fetchall()
    staged: list[str] = []
    for fid_val, cur_key, raw_key in rows:
        raw_s = str(raw_key or "").strip()
        if raw_s and raw_s != str(cur_key or ""):
            conn.execute(
                text("UPDATE material_files SET raw_storage_key = NULL WHERE id = :fid"),
                {"fid": int(fid_val)},
            )
            stage_delete_minio_object_sync(
                conn,
                storage_key=raw_s,
                material_id=int(target_id),
                reason="variant_merge_raw_cleanup",
            )
            staged.append(raw_s)
    return staged


def execute_merge_in_tx_sync(
    conn: Connection,
    *,
    target_id: int,
    src_id: int,
    file_id: int | None,
    series_key: str,
    variant_label: str | None,
    sort_order: int,
    series_base: str | None = None,
    has_file_phashes: bool = False,
) -> tuple[bool, list[str]]:
    """Выполняет атомарное слияние `:src -> :target` (блокировки уже взяты)."""
    from .variant_folder_repo import fetch_material_state_sync

    tgt = fetch_material_state_sync(conn, target_id)
    src = fetch_material_state_sync(conn, src_id)
    if tgt is None or src is None:
        return False, []
    tgt_mod = str(tgt.get("moderation_status") or "").strip().lower()
    src_mod = str(src.get("moderation_status") or "").strip().lower()
    tgt_status = str(tgt.get("status") or "").strip().lower()
    if tgt_mod != "approved" or src_mod != "approved" or tgt_status != "ready":
        return False, []
    tgt_unclean = conn.execute(
        text(
            "SELECT 1 FROM material_files "
            "WHERE material_id = :target "
            "  AND COALESCE(sanitization_status, 'pending') NOT IN ('clean', 'skipped_official') "
            "LIMIT 1"
        ),
        {"target": int(target_id)},
    ).fetchone()
    if tgt_unclean is not None:
        return False, []

    merged_fid = file_id if file_id is not None else src.get("first_file_id")
    if merged_fid is not None and variant_label:
        conn.execute(
            text(
                "UPDATE material_files SET variant_label = :vl "
                "WHERE id = :fid AND variant_label IS NULL"
            ),
            {"vl": str(variant_label)[:120], "fid": int(merged_fid)},
        )
    if merged_fid is not None and sort_order:
        conn.execute(
            text(
                "UPDATE material_files SET sort_order = :so "
                "WHERE id = :fid AND material_id = :src AND sort_order = 0 AND :so <> 0"
            ),
            {"so": int(sort_order), "fid": int(merged_fid), "src": int(src_id)},
        )

    _prepare_src_chunks_for_merge_sync(
        conn, target_id=target_id, src_id=src_id, variant_label=variant_label
    )

    conn.execute(
        text("UPDATE material_files SET material_id = :target WHERE material_id = :src"),
        {"target": int(target_id), "src": int(src_id)},
    )

    if has_file_phashes:
        conn.execute(
            text("UPDATE material_file_phashes SET material_id = :target WHERE material_id = :src"),
            {"target": int(target_id), "src": int(src_id)},
        )
        if merged_fid is not None:
            conn.execute(
                text(
                    "INSERT INTO material_file_phashes "
                    "(file_id, material_id, phash, b0, b1, b2, b3, b4, b5, b6, created_at) "
                    "SELECT :fid, :target, phash, b0, b1, b2, b3, b4, b5, b6, created_at "
                    "FROM material_phashes WHERE material_id = :src "
                    "ON CONFLICT (file_id) DO NOTHING"
                ),
                {"fid": int(merged_fid), "target": int(target_id), "src": int(src_id)},
            )
    conn.execute(
        text(
            "INSERT INTO material_phashes (material_id, phash, b0, b1, b2, b3, b4, b5, b6, created_at) "
            "SELECT :target, phash, b0, b1, b2, b3, b4, b5, b6, created_at "
            "FROM material_phashes WHERE material_id = :src "
            "ON CONFLICT (material_id) DO NOTHING"
        ),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(text("DELETE FROM material_phashes WHERE material_id = :src"), {"src": int(src_id)})

    conn.execute(
        text(
            "INSERT INTO votes (token_hash, material_id, value, created_at) "
            "SELECT token_hash, :target, value, created_at "
            "FROM votes WHERE material_id = :src "
            "ON CONFLICT (token_hash, material_id) DO NOTHING"
        ),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(text("DELETE FROM votes WHERE material_id = :src"), {"src": int(src_id)})

    conn.execute(
        text(
            "INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id, created_at) "
            "SELECT user_token_hash, entity_type, :target, created_at "
            "FROM anon_favorites WHERE entity_type = 'material' AND entity_id = :src "
            "ON CONFLICT (user_token_hash, entity_type, entity_id) DO NOTHING"
        ),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(
        text("DELETE FROM anon_favorites WHERE entity_type = 'material' AND entity_id = :src"),
        {"src": int(src_id)},
    )

    conn.execute(
        text("UPDATE scraped_items_queue SET material_id = :target WHERE material_id = :src"),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(
        text("UPDATE user_reports SET material_id = :target WHERE material_id = :src"),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(
        text("UPDATE unmapped_subject_candidates SET sample_material_id = :target WHERE sample_material_id = :src"),
        {"target": int(target_id), "src": int(src_id)},
    )
    conn.execute(
        text(
            "UPDATE outbox_events "
            "SET status = 'done', locked_by = NULL, claimed_at = NULL, updated_at = now() "
            "WHERE status IN ('pending', 'claimed') AND event_type = 'index_material' "
            "  AND payload->>'material_id' = :src_str "
            "  AND NOT EXISTS (SELECT 1 FROM material_files WHERE material_id = :src)"
        ),
        {"src_str": str(int(src_id)), "src": int(src_id)},
    )

    merged_tags: list[str] = []
    seen_tags: set[str] = set()
    for tag in list(tgt.get("tags") or []) + list(src.get("tags") or []):
        t_clean = str(tag or "").strip()
        if t_clean and t_clean not in seen_tags and len(merged_tags) < 16:
            seen_tags.add(t_clean)
            merged_tags.append(t_clean)

    series_title = build_series_title(
        tgt.get("title"),
        discipline=tgt.get("discipline") or src.get("discipline"),
        series_base=series_base,
        tgt_variant_label=tgt.get("first_variant_label"),
        series_key=series_key,
    )
    conn.execute(
        text(
            "UPDATE materials "
            "SET is_folder = true, "
            "    series_key = COALESCE(NULLIF(series_key, ''), :sk), "
            "    raw_title = CASE WHEN :series_title IS NOT NULL AND raw_title IS NULL "
            "                     THEN NULLIF(title, '') ELSE raw_title END, "
            "    title = COALESCE(CAST(:series_title AS text), title), "
            "    tags = :tags, "
            "    files_count = (SELECT count(*) FROM material_files WHERE material_id = :target), "
            "    chunk_count = (SELECT count(*) FROM document_chunks WHERE material_id = :target), "
            "    score = COALESCE((SELECT sum(value) FROM votes WHERE material_id = :target), score), "
            "    subject_id = COALESCE(subject_id, :src_sid), "
            "    discipline = COALESCE(NULLIF(discipline, ''), :src_disc), "
            "    course = COALESCE(course, :src_course), "
            "    semester = COALESCE(semester, :src_sem), "
            "    updated_at = now() "
            "WHERE id = :target"
        ),
        {
            "target": int(target_id),
            "sk": str(series_key)[:160],
            "series_title": series_title,
            "tags": merged_tags,
            "src_sid": src.get("subject_id"),
            "src_disc": (src.get("discipline") or None),
            "src_course": src.get("course"),
            "src_sem": src.get("semester"),
        },
    )
    _refresh_target_content_and_tsv_sync(conn, target_id)
    staged_raw = _stage_merged_raw_cleanup_sync(
        conn, target_id, file_id=(int(merged_fid) if merged_fid is not None else None)
    )

    conn.execute(
        text(
            "DELETE FROM materials WHERE id = :src "
            "  AND NOT EXISTS (SELECT 1 FROM material_files WHERE material_id = :src)"
        ),
        {"src": int(src_id)},
    )
    return True, staged_raw


__all__ = [
    "_inject_variant_into_chunk",
    "_prepare_src_chunks_for_merge_sync",
    "_refresh_target_content_and_tsv_sync",
    "_stage_merged_raw_cleanup_sync",
    "build_series_title",
    "execute_merge_in_tx_sync",
]
