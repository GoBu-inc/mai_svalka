"""Этапы `phashes`, `reviews` и `text-dupes` для `dedup_w2_04_subjects_and_media` (<= 650 L)."""
from __future__ import annotations

import gc
import json
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import settings
from app.services.outbox import collect_file_minio_keys, stage_delete_minio_object_sync
from app.services.ugc_dedup import dhash_bands, dhash_from_bytes, dhash_from_pdf_bytes, phash_hex
from app.storage import client as get_minio_client
from mai_common.text_dedup import (
    normalized_text_sha256,
    simhash_hamming,
    strip_material_service_text,
    text_simhash64,
)
from .w2_04_subjects import _SPACE_RE, _backup_jsonl

#: Хардкод-ID из существующих смоук/E2E-тестов: никогда не отклонять автоматически.
_PROTECTED_MATERIAL_IDS: frozenset[int] = frozenset({659, 661, 1078, 1567, 2669})
_PHASH_CHECKPOINT_PATH = Path("/app/.state/w2_04_phash_checkpoint.json")
_TEXT_DUPES_REPORT_PATH = Path("/tmp/w2_04_text_dupes_report.json")
MAX_PHASH_IMAGE_BYTES = 50 * 1024 * 1024


def _load_phash_checkpoint() -> dict[str, str]:
    if _PHASH_CHECKPOINT_PATH.is_file():
        try:
            data = json.loads(_PHASH_CHECKPOINT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_phash_checkpoint(data: dict[str, str]) -> None:
    _PHASH_CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PHASH_CHECKPOINT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _PHASH_CHECKPOINT_PATH)


def run_phashes_stage(engine, *, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id AS material_id,
                       mf.id AS file_id,
                       mf.storage_key,
                       mf.mime_type
                FROM materials m
                JOIN LATERAL (
                    SELECT f.id, f.storage_key, f.mime_type
                    FROM material_files f
                    WHERE f.material_id = m.id
                    ORDER BY CASE WHEN f.mime_type LIKE 'image/%' THEN 0
                                  WHEN f.mime_type = 'application/pdf' THEN 1
                                  ELSE 2 END,
                             f.id ASC
                    LIMIT 1
                ) mf ON true
                WHERE m.moderation_status IN ('approved', 'pending')
                  AND (
                      m.source_kind IN ('photo','scan','handwritten')
                      OR m.tags && ARRAY['photo-material','scan-material']::varchar[]
                      OR EXISTS (
                          SELECT 1 FROM material_files mf2
                          WHERE mf2.material_id = m.id AND mf2.mime_type LIKE 'image/%'
                      )
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM material_phashes mp WHERE mp.material_id = m.id
                  )
                ORDER BY m.id
                """
            )
        ).mappings().all()

    total = len(rows)
    if not apply:
        by_mime: dict[str, int] = defaultdict(int)
        for r in rows:
            by_mime[str(r["mime_type"] or "unknown")] += 1
        return {"missing_media_total": total, "by_mime": dict(by_mime), "computed": 0}

    checkpoint = _load_phash_checkpoint()
    client = get_minio_client()
    bucket = settings.minio_bucket

    computed = 0
    skipped_non_visual = 0
    failed = 0
    pending_inserts: list[dict[str, Any]] = []
    started = time.monotonic()

    def _flush_batch() -> None:
        nonlocal computed
        if not pending_inserts:
            return
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60000'"))
            res = conn.execute(
                text(
                    "INSERT INTO material_phashes (material_id, phash, b0, b1, b2, b3, b4, b5, b6) "
                    "VALUES (:mid, :ph, :b0, :b1, :b2, :b3, :b4, :b5, :b6) "
                    "ON CONFLICT (material_id) DO NOTHING"
                ),
                pending_inserts,
            )
            computed += int(res.rowcount or 0)
        pending_inserts.clear()
        _save_phash_checkpoint(checkpoint)

    for idx, r in enumerate(rows, 1):
        mid = int(r["material_id"])
        mid_key = str(mid)
        if checkpoint.get(mid_key) in ("skipped_non_visual", "failed_corrupt", "skipped_too_large"):
            if checkpoint[mid_key] in ("skipped_non_visual", "skipped_too_large"):
                skipped_non_visual += 1
            else:
                failed += 1
            continue

        mime = str(r["mime_type"] or "").lower()
        key = str(r["storage_key"] or "")
        if not key or (not mime.startswith("image/") and mime != "application/pdf"):
            skipped_non_visual += 1
            checkpoint[mid_key] = "skipped_non_visual"
            continue

        try:
            stat = client.stat_object(bucket, key)
            obj_size = int(getattr(stat, "size", 0) or 0)
            if obj_size > MAX_PHASH_IMAGE_BYTES:
                print(f"[phashes] skip oversized mid={mid} key={key} size={obj_size}", flush=True)
                skipped_non_visual += 1
                checkpoint[mid_key] = "skipped_too_large"
                continue
        except Exception as exc:
            print(f"[phashes] MinIO stat error mid={mid} key={key}: {exc}", flush=True)
            failed += 1
            continue

        raw_bytes = b""
        resp = None
        try:
            resp = client.get_object(bucket, key)
            buf = bytearray()
            too_large = False
            for chunk in resp.stream(65536):
                buf.extend(chunk)
                if len(buf) > MAX_PHASH_IMAGE_BYTES:
                    too_large = True
                    break
            if too_large:
                skipped_non_visual += 1
                checkpoint[mid_key] = "skipped_too_large"
                continue
            raw_bytes = bytes(buf)
        except Exception as exc:
            print(f"[phashes] MinIO read error mid={mid} key={key}: {exc}", flush=True)
            failed += 1
            continue
        finally:
            if resp is not None:
                try:
                    resp.close()
                    resp.release_conn()
                except Exception:
                    pass

        try:
            if mime.startswith("image/"):
                val = dhash_from_bytes(raw_bytes)
            else:
                val = dhash_from_pdf_bytes(raw_bytes)
        finally:
            del raw_bytes

        if val is None:
            failed += 1
            checkpoint[mid_key] = "failed_corrupt"
            continue

        b0, b1, b2, b3, b4, b5, b6 = dhash_bands(val)
        pending_inserts.append(
            {
                "mid": mid,
                "ph": phash_hex(val),
                "b0": b0,
                "b1": b1,
                "b2": b2,
                "b3": b3,
                "b4": b4,
                "b5": b5,
                "b6": b6,
            }
        )
        checkpoint[mid_key] = "ok"

        if len(pending_inserts) >= 50:
            _flush_batch()
            gc.collect()
            elapsed = max(0.1, time.monotonic() - started)
            print(
                f"[phashes] {idx}/{total} computed={computed} skipped={skipped_non_visual} "
                f"failed={failed} rate={idx/elapsed:.1f}/s",
                flush=True,
            )

    _flush_batch()
    gc.collect()
    return {
        "missing_media_total": total,
        "computed": computed,
        "skipped_non_visual": skipped_non_visual,
        "failed": failed,
    }


def run_reviews_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, teacher_id, source_url, raw_text, rating, review_date,
                       review_hash, moderation_status, created_at
                FROM teacher_reviews
                ORDER BY teacher_id, id
                """
            )
        ).mappings().all()

    groups: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        norm = _SPACE_RE.sub(" ", str(r["raw_text"] or "").strip().lower().replace("ё", "е"))
        groups[(int(r["teacher_id"]), norm)].append(dict(r))

    to_delete: list[dict[str, Any]] = []
    touched_teachers: set[int] = set()
    dupe_groups = 0

    for (tid, _), grp in groups.items():
        if len(grp) < 2:
            continue
        dupe_groups += 1
        grp.sort(
            key=lambda x: (
                1 if (x["moderation_status"] or "approved") == "approved" else 0,
                1 if x["rating"] is not None else 0,
                1 if x["review_date"] is not None else 0,
                -int(x["id"]),
            ),
            reverse=True,
        )
        winner = grp[0]
        for loser in grp[1:]:
            loser_copy = dict(loser)
            loser_copy["winner_id"] = int(winner["id"])
            to_delete.append(loser_copy)
            touched_teachers.add(tid)

    deleted_count = 0
    if apply and to_delete:
        for item in to_delete:
            _backup_jsonl(backup_path, "teacher_review_delete", item)
        del_ids = [int(x["id"]) for x in to_delete]
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            res = conn.execute(
                text("DELETE FROM teacher_reviews WHERE id = ANY(:ids)"),
                {"ids": del_ids},
            )
            deleted_count = int(res.rowcount or 0)
            for tid in sorted(touched_teachers):
                conn.execute(
                    text(
                        """
                        UPDATE teachers t
                        SET reviews_count = COALESCE(r.cnt, 0),
                            reviews_hash = r.calc,
                            updated_at = now()
                        FROM (
                            SELECT count(*) AS cnt,
                                   md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
                            FROM teacher_reviews
                            WHERE teacher_id = :tid
                              AND moderation_status = 'approved'
                        ) r
                        WHERE t.id = :tid
                        """
                    ),
                    {"tid": tid},
                )

    return {
        "dupe_groups": dupe_groups,
        "excess_rows": len(to_delete),
        "deleted_rows": deleted_count,
        "touched_teachers": len(touched_teachers),
    }


def run_text_dupes_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id, m.title, m.subject_id, m.institute_id, m.origin_institute_id,
                       m.downloads, m.vision_summary, m.content_text,
                       EXISTS (
                           SELECT 1 FROM material_files mf
                           WHERE mf.material_id = m.id
                             AND mf.sanitization_status = 'clean'
                             AND mf.mime_type NOT IN ('text/markdown', 'text/plain')
                       ) AS has_clean_binary,
                       (
                           SELECT array_agg(mf.storage_key) FROM material_files mf
                           WHERE mf.material_id = m.id
                       ) AS file_keys
                FROM materials m
                WHERE m.moderation_status = 'approved'
                  AND length(coalesce(m.content_text, '')) >= 300
                ORDER BY m.id
                """
            )
        ).mappings().all()

    by_sha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    simhashes: list[tuple[int, str, int, str]] = []

    for r in rows:
        body = strip_material_service_text(r["content_text"])
        if len(body) < 200:
            continue
        sha = normalized_text_sha256(r["content_text"])
        sh = text_simhash64(body)
        rec = dict(r)
        rec["body_len"] = len(body)
        rec["sha256"] = sha
        rec["simhash64"] = sh
        by_sha[sha].append(rec)
        simhashes.append((int(r["id"]), sha, sh, str(r["title"] or "")))

    exact_groups = [g for g in by_sha.values() if len(g) > 1]

    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (_mid, _sha, sh, _title) in enumerate(simhashes):
        for band in range(4):
            key = (band, (sh >> (band * 16)) & 0xFFFF)
            buckets[key].append(idx)

    near_pairs_seen: set[tuple[int, int]] = set()
    near_dupes: list[dict[str, Any]] = []
    for idx, (mid, sha, sh, title) in enumerate(simhashes):
        candidates: set[int] = set()
        for band in range(4):
            key = (band, (sh >> (band * 16)) & 0xFFFF)
            for other_idx in buckets[key]:
                if other_idx > idx:
                    candidates.add(other_idx)
        for other_idx in candidates:
            omid, osha, osh, otitle = simhashes[other_idx]
            if sha == osha:
                continue
            dist = simhash_hamming(sh, osh)
            if 1 <= dist <= 3:
                pk = (min(mid, omid), max(mid, omid))
                if pk not in near_pairs_seen:
                    near_pairs_seen.add(pk)
                    near_dupes.append(
                        {
                            "id1": pk[0],
                            "title1": title if mid == pk[0] else otitle,
                            "id2": pk[1],
                            "title2": otitle if omid == pk[1] else title,
                            "hamming_distance": dist,
                        }
                    )

    _TEXT_DUPES_REPORT_PATH.write_text(
        json.dumps(
            {
                "exact_groups": [
                    [{"id": x["id"], "title": x["title"], "body_len": x["body_len"]} for x in g]
                    for g in exact_groups
                ],
                "near_dupes_hamming_1_3": near_dupes,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    rejected: list[dict[str, Any]] = []
    skipped_protected: list[int] = []

    def _winner_key(x: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        return (
            1 if x["has_clean_binary"] else 0,
            1 if x["id"] in _PROTECTED_MATERIAL_IDS else 0,
            1 if (x["vision_summary"] or "").strip() else 0,
            1 if x["subject_id"] not in (None, 24) else 0,
            1 if x["institute_id"] is not None else 0,
            int(x["downloads"] or 0),
        )

    for grp in exact_groups:
        grp_sorted = sorted(grp, key=lambda x: (_winner_key(x), -int(x["id"])), reverse=True)
        winner = grp_sorted[0]
        for loser in grp_sorted[1:]:
            lid = int(loser["id"])
            wid = int(winner["id"])
            if lid in _PROTECTED_MATERIAL_IDS:
                skipped_protected.append(lid)
                continue
            if apply:
                _backup_jsonl(
                    backup_path,
                    "text_dupe_reject",
                    {
                        "winner_id": wid,
                        "loser_id": lid,
                        "loser_title": loser["title"],
                        "sha256": loser["sha256"],
                        "file_keys": list(loser.get("file_keys") or []),
                    },
                )
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '60000'"))
                    file_rows = conn.execute(
                        text(
                            "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                            "FROM material_files WHERE material_id = :lid"
                        ),
                        {"lid": lid},
                    ).mappings().all()
                    primary_keys, aux_keys = collect_file_minio_keys([dict(fr) for fr in file_rows])
                    all_keys = primary_keys + aux_keys
                    unique_keys: list[str] = []
                    for key in all_keys:
                        shared = conn.execute(
                            text(
                                "SELECT count(*) FROM material_files "
                                "WHERE (storage_key = :k OR raw_storage_key = :k OR legacy_storage_key = :k) "
                                "  AND material_id <> :lid"
                            ),
                            {"k": key, "lid": lid},
                        ).scalar_one()
                        if int(shared or 0) == 0:
                            unique_keys.append(key)

                    conn.execute(text("DELETE FROM document_chunks WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(text("DELETE FROM material_files WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(text("DELETE FROM material_phashes WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(text("DELETE FROM material_applicability WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(
                        text(
                            """
                            UPDATE materials
                            SET moderation_status = 'rejected',
                                moderation_note = :note,
                                chunk_count = 0,
                                centroid_embedding = NULL,
                                updated_at = now()
                            WHERE id = :lid
                            """
                        ),
                        {"lid": lid, "note": f"W2-04: точный текстовый дубль материала #{wid}"},
                    )
                    for key in unique_keys:
                        stage_delete_minio_object_sync(
                            conn,
                            storage_key=key,
                            material_id=lid,
                            reason="w2_04_text_dupe",
                        )
            rejected.append({"winner_id": wid, "loser_id": lid, "loser_title": loser["title"]})

    return {
        "scanned_materials": len(simhashes),
        "exact_dupe_groups": len(exact_groups),
        "exact_dupes_found": len(rejected),
        "exact_dupes_rejected": len(rejected) if apply else 0,
        "skipped_protected": skipped_protected,
        "near_dupes_hamming_1_3": len(near_dupes),
        "report_path": str(_TEXT_DUPES_REPORT_PATH),
    }
