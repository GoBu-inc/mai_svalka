"""Возобновляемый CLI-бэкфилл W2-02b: `.md` → оригинальные форматы, зачистка `(PDF)` и аудит бинарников.

Примеры запуска в контейнере backend:
    python -m app.seeds.backfill_w2_02b_originals --dry-run --stage all
    python -m app.seeds.backfill_w2_02b_originals --apply --stage canary
    python -m app.seeds.backfill_w2_02b_originals --apply --stage false-pdf
    python -m app.seeds.backfill_w2_02b_originals --apply --stage courseworks
    python -m app.seeds.backfill_w2_02b_originals --apply --stage labs
    python -m app.seeds.backfill_w2_02b_originals --apply --stage github-rest
    python -m app.seeds.backfill_w2_02b_originals --apply --stage text-norm
    python -m app.seeds.backfill_w2_02b_originals --dry-run --stage audit-binaries
    python -m app.seeds.backfill_w2_02b_originals --rollback 2669

Жёсткие инварианты:
* 0 вызовов DeepSeek (`text_calls` и `vision_calls`).
* `materials.id` не меняется; старый `.md` сохраняется в `legacy_storage_key`.
* При 404/sha_mismatch/fail-closed/duplicate_clean_hash существующий `approved`
  материал и его `.md` остаются полностью рабочими.
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..config import settings
from ..services import extractors, original_upgrade
from ..services.ai_cache import bump_ai_cache_epoch_sync
from ..services.privacy import is_anonymous_material, mask_contacts, residual_pii, sanitize_text
from .w2_02b_helpers import (  # noqa: F401 — реэкспорт для совместимости
    DEFAULT_CHECKPOINT,
    DEFAULT_REPORT,
    GITHUB_RECOVERABLE_EXTS,
    LEGACY_DOC_EXTS,
    TEXT_GENUINE_EXTS,
    TG_RECOVERABLE_EXTS,
    TITLES_BACKUP_PATH,
    _ALLOWED_GH_HOST,
    _NON_ALNUM_EXT_RE,
    _download_github_raw,
    _extract_ext_from_str,
    _inventory_summary,
    _load_checkpoint,
    _load_md_inventory,
    _make_engine,
    _make_gh_client,
    _parse_gh_owner_repo,
    _queue_depth,
    _read_minio_bytes,
    _resolve_checkpoint_path,
    _restore_titles_from_backup,
    _save_checkpoint,
    _save_titles_backup,
    _select_canary,
    _strip_title_in_db,
    _sync_db_url,
    _wait_backpressure,
)

logger = logging.getLogger("backfill_w2_02b")


def _process_github_batch(
    engine: Engine,
    client: httpx.Client,
    items: list[dict[str, Any]],
    *,
    apply: bool,
    limit: int,
    max_queue: int,
    reindex_mode: str = "smart",
    checkpoint: dict[str, Any],
    checkpoint_path: Path,
    stage_name: str,
) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    by_ext_ok: Counter[str] = Counter()
    issues: list[dict[str, Any]] = []
    size_before_sum = 0
    size_after_sum = 0
    reindexed_count = 0
    limit_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    enqueue_reindex = reindex_mode != "never"
    smart_reindex = reindex_mode == "smart"

    selected = items[:limit] if limit > 0 else items
    processed_map: dict[str, Any] = checkpoint.setdefault("processed", {})

    for idx, item in enumerate(selected, start=1):
        mid = int(item["material_id"])
        key = str(mid)
        if apply and key in processed_map:
            prev_st = str((processed_map[key] or {}).get("status") or "")
            if prev_st in ("upgraded", "already_upgraded", "http_404", "sha_mismatch", "duplicate_clean_hash"):
                counts[f"skipped_ckpt:{prev_st}"] += 1
                continue

        if not apply:
            counts["dry_run_candidate"] += 1
            by_ext_ok[item["orig_ext"]] += 1
            continue

        if enqueue_reindex and not smart_reindex and max_queue > 0:
            _wait_backpressure(engine, max_queue)
        time.sleep(random.uniform(0.2, 0.4))

        raw_bytes, dl_status = _download_github_raw(client, item["raw_url"], limit_bytes=limit_bytes)
        if raw_bytes is None:
            counts[dl_status] += 1
            issues.append({"material_id": mid, "ext": item["orig_ext"], "status": dl_status, "url": item["raw_url"]})
            processed_map[key] = {"status": dl_status, "stage": stage_name, "ext": item["orig_ext"]}
            _save_checkpoint(checkpoint_path, checkpoint)
            continue

        try:
            res = original_upgrade.upgrade_material_file(
                mid,
                raw_bytes,
                item["orig_filename"],
                item["orig_ext"],
                expected_sha256=item["raw_sha256"] or None,
                owner_login=item["owner_login"] or None,
                repo_name=item["repo_name"] or None,
                enqueue_reindex=enqueue_reindex,
                smart_reindex=smart_reindex,
                file_id=item["file_id"],
                engine=engine,
            )
        except Exception as exc:  # noqa: BLE001
            err_status = f"upgrade_error:{type(exc).__name__}"
            counts[err_status] += 1
            issues.append({"material_id": mid, "ext": item["orig_ext"], "status": err_status, "note": str(exc)[:200]})
            processed_map[key] = {"status": err_status, "stage": stage_name, "ext": item["orig_ext"]}
            _save_checkpoint(checkpoint_path, checkpoint)
            continue

        counts[res.status] += 1
        if res.status == "upgraded":
            by_ext_ok[res.ext] += 1
            size_before_sum += res.size_before
            size_after_sum += res.size_after
            if res.reindexed:
                reindexed_count += 1
        else:
            issues.append(
                {
                    "material_id": mid,
                    "ext": item["orig_ext"],
                    "status": res.status,
                    "note": res.note,
                    "duplicate_of": res.duplicate_of,
                }
            )
        processed_map[key] = {
            "status": res.status,
            "stage": stage_name,
            "ext": res.ext or item["orig_ext"],
            "note": res.note,
            "duplicate_of": res.duplicate_of,
            "reindexed": res.reindexed,
        }
        _save_checkpoint(checkpoint_path, checkpoint)
        if idx % 25 == 0:
            print(f"  [{stage_name}] {idx}/{len(selected)} reindexed={reindexed_count} counts={dict(counts)}", flush=True)

    return {
        "stage": stage_name,
        "reindex_mode": reindex_mode,
        "selected": len(selected),
        "reindexed_enqueued": reindexed_count,
        "counts": dict(counts),
        "upgraded_by_ext": dict(by_ext_ok),
        "size_before_bytes": size_before_sum,
        "size_after_bytes": size_after_sum,
        "size_delta_bytes": size_after_sum - size_before_sum,
        "issues_sample": issues[:80],
        "issues_total": len(issues),
    }


def _run_text_norm(
    engine: Engine,
    items: list[dict[str, Any]],
    *,
    apply: bool,
    limit: int,
) -> dict[str, Any]:
    candidates = [it for it in items if it["category"] in ("text_genuine", "legacy_doc")]
    if limit > 0:
        candidates = candidates[:limit]
    counts: Counter[str] = Counter()
    issues: list[dict[str, Any]] = []

    for item in candidates:
        mid = item["material_id"]
        fid = item["file_id"]
        orig_ext = item["orig_ext"]
        is_legacy_doc = item["category"] == "legacy_doc"
        if not apply:
            counts[f"dry_run:{'legacy_doc' if is_legacy_doc else orig_ext}"] += 1
            continue

        try:
            raw = _read_minio_bytes(item["storage_key"])
        except Exception as exc:  # noqa: BLE001
            counts["minio_missing"] += 1
            issues.append({"material_id": mid, "status": "minio_missing", "note": str(exc)[:160]})
            continue

        txt = extractors.extract_plain_text(raw)
        is_anon = is_anonymous_material(item["tags"]) or item["adapter"] == "github_mai"
        residual: list[str] = []
        if is_anon:
            cleaned = sanitize_text(mask_contacts(txt))
            residual = residual_pii(cleaned)
            if residual:
                residual = residual_pii(sanitize_text(cleaned, strict=True))

        if is_legacy_doc:
            new_san = "clean" if not residual else "legacy"
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE material_files
                        SET original_ext = 'md',
                            sanitization_status = :san_st,
                            sanitized_at = CASE WHEN :san_st = 'clean' THEN now() ELSE sanitized_at END,
                            sanitization_note = 'legacy_doc_kept_as_md',
                            preview_status = 'unsupported',
                            preview_pages = 0
                        WHERE id = :fid
                        """
                    ),
                    {"san_st": new_san, "fid": fid},
                )
            counts[f"legacy_doc_marked:{new_san}"] += 1
            continue

        if residual:
            counts["text_norm_residual_pii"] += 1
            issues.append(
                {
                    "material_id": mid,
                    "ext": orig_ext,
                    "status": "text_norm_residual_pii",
                    "note": ",".join(residual[:8]),
                }
            )
            continue

        if orig_ext == "txt":
            new_mime = "text/plain"
            new_ext = "txt"
            fn = item["filename"]
            stem = fn.rsplit(".", 1)[0] if "." in fn else fn
            new_fn = f"{stem}.txt"[:280]
        else:
            new_mime = "text/markdown"
            new_ext = "md"
            new_fn = item["filename"]

        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE material_files
                    SET filename = :fn,
                        mime_type = :mime,
                        original_ext = :ext,
                        sanitization_status = 'clean',
                        sanitized_at = now(),
                        sanitization_note = NULL,
                        preview_status = 'unsupported',
                        preview_pages = 0
                    WHERE id = :fid
                    """
                ),
                {"fn": new_fn, "mime": new_mime, "ext": new_ext, "fid": fid},
            )
        counts[f"normalized:{new_ext}"] += 1

    if apply:
        bump_ai_cache_epoch_sync()

    return {
        "stage": "text-norm",
        "selected": len(candidates),
        "counts": dict(counts),
        "issues_sample": issues[:60],
        "issues_total": len(issues),
    }


def _run_audit_binaries(engine: Engine) -> dict[str, Any]:
    """Этап 4 из B2.2 §3: строго read-only инвентаризация уже хранящихся approved бинарников."""
    with engine.connect() as conn:
        breakdown_rows = conn.execute(
            text(
                """
                SELECT lower(coalesce(nullif(mf.original_ext,''), regexp_replace(mf.filename, '^.*\\.', ''))) AS ext,
                       mf.sanitization_status,
                       mf.preview_status,
                       count(*) AS cnt,
                       coalesce(sum(mf.size), 0) AS total_bytes,
                       count(*) FILTER (WHERE mf.original_ext IS NULL OR mf.original_ext = '') AS missing_original_ext
                FROM material_files mf
                JOIN materials m ON m.id = mf.material_id
                WHERE m.moderation_status = 'approved'
                  AND NOT (mf.mime_type = 'text/markdown' OR lower(mf.filename) LIKE '%.md')
                GROUP BY 1, 2, 3
                ORDER BY cnt DESC
                """
            )
        ).mappings().all()

        special_rows = conn.execute(
            text(
                """
                SELECT m.id AS material_id, mf.id AS file_id, m.title, mf.filename,
                       mf.mime_type, mf.size, mf.sanitization_status, mf.preview_status
                FROM material_files mf
                JOIN materials m ON m.id = mf.material_id
                WHERE m.moderation_status = 'approved'
                  AND lower(coalesce(nullif(mf.original_ext,''), regexp_replace(mf.filename, '^.*\\.', ''))) IN ('doc', 'zip', 'docx')
                ORDER BY mf.mime_type, m.id
                """
            )
        ).mappings().all()

        gh_non_anon_rows = conn.execute(
            text(
                """
                SELECT m.id AS material_id, m.title, mf.filename, mf.mime_type, mf.sanitization_status,
                       siq.url
                FROM materials m
                JOIN material_files mf ON mf.material_id = m.id
                JOIN LATERAL (
                    SELECT s.url, ws.adapter_name
                    FROM scraped_items_queue s
                    JOIN web_sources ws ON ws.id = s.source_id
                    WHERE s.material_id = m.id
                    ORDER BY s.id DESC
                    LIMIT 1
                ) siq ON true
                WHERE m.moderation_status = 'approved'
                  AND siq.adapter_name = 'github_mai'
                  AND NOT (coalesce(m.tags, ARRAY[]::varchar[]) @> ARRAY['anonymous-source']::varchar[])
                ORDER BY m.id
                """
            )
        ).mappings().all()

    return {
        "stage": "audit-binaries",
        "read_only": True,
        "breakdown": [dict(r) for r in breakdown_rows],
        "special_doc_zip_docx": [dict(r) for r in special_rows],
        "github_non_anonymous": [dict(r) for r in gh_non_anon_rows],
        "total_non_md_files": sum(int(r["cnt"]) for r in breakdown_rows),
        "total_non_md_bytes": sum(int(r["total_bytes"]) for r in breakdown_rows),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W2-02b backfill originals CLI")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="только отчёт без изменений (по умолчанию)")
    mode_group.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument(
        "--stage",
        choices=["all", "canary", "courseworks", "false-pdf", "labs", "github-rest", "text-norm", "audit-binaries"],
        default="all",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--max-queue", type=int, default=10)
    parser.add_argument(
        "--reindex-mode",
        choices=["always", "smart", "never"],
        default="",
        help="стратегия переиндексации bulk (по умолчанию: always для canary/false-pdf, smart для остальных)",
    )
    parser.add_argument("--checkpoint", default=DEFAULT_CHECKPOINT)
    parser.add_argument("--report", default=DEFAULT_REPORT)
    parser.add_argument("--rollback", type=int, default=0)
    parser.add_argument("--restore-titles", action="store_true", help="восстановить заголовки из бэкапа")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = _make_engine()

    if args.restore_titles:
        res = _restore_titles_from_backup(engine)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "restored" else 1

    if args.rollback and int(args.rollback) > 0:
        res = original_upgrade.rollback_upgraded_file(int(args.rollback), engine=engine)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "rolled_back" else 1

    apply = bool(args.apply)
    stage = str(args.stage)
    explicit_mode = str(args.reindex_mode or "").strip().lower()
    ckpt_path = _resolve_checkpoint_path(args.checkpoint)
    checkpoint = _load_checkpoint(ckpt_path)

    items = _load_md_inventory(engine)
    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "stage": stage,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "inventory": _inventory_summary(items),
        "stages": {},
    }

    if stage == "audit-binaries":
        report["stages"]["audit-binaries"] = _run_audit_binaries(engine)
    else:
        with _make_gh_client() as gh_client:
            if stage == "canary":
                canary_items = _select_canary(items, max_total=args.limit or 10)
                report["stages"]["canary"] = _process_github_batch(
                    engine, gh_client, canary_items,
                    apply=apply, limit=0, max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "always"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="canary",
                )

            if stage in ("false-pdf", "all"):
                false_items = [it for it in items if it["has_false_format_title"]]
                if args.limit and int(args.limit) > 0:
                    false_items = false_items[: int(args.limit)]
                gh_false = [it for it in false_items if it["category"] == "github_recoverable"]
                gh_res = _process_github_batch(
                    engine, gh_client, gh_false,
                    apply=apply, limit=int(args.limit or 0),
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "always"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="false-pdf-github",
                )
                title_backup: list[dict[str, Any]] = []
                titles_stripped = 0
                if apply:
                    for it in false_items:
                        try:
                            with engine.connect() as conn:
                                cur = conn.execute(
                                    text("SELECT title FROM materials WHERE id = :mid"),
                                    {"mid": it["material_id"]},
                                ).scalar()
                            if cur and original_upgrade.has_false_format_suffix(str(cur)):
                                it_copy = dict(it)
                                it_copy["title"] = str(cur)
                                if _strip_title_in_db(engine, it_copy, title_backup):
                                    titles_stripped += 1
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("strip title failed mid=%s: %s", it["material_id"], exc)
                    _save_titles_backup(title_backup)
                    if titles_stripped:
                        bump_ai_cache_epoch_sync()
                report["stages"]["false-pdf"] = {
                    "candidates_total": len(false_items),
                    "github_recoverable": gh_res,
                    "titles_stripped": titles_stripped if apply else len(false_items),
                    "titles_backup": TITLES_BACKUP_PATH if titles_stripped else None,
                }

            if stage in ("courseworks", "all"):
                cw_items = [
                    it for it in items
                    if it["category"] == "github_recoverable" and it["type"] == "coursework"
                ]
                report["stages"]["courseworks"] = _process_github_batch(
                    engine, gh_client, cw_items,
                    apply=apply, limit=int(args.limit or 0),
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "smart"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="courseworks",
                )

            if stage in ("labs", "all"):
                lab_items = [
                    it for it in items
                    if it["category"] == "github_recoverable" and it["type"] == "lab"
                ]
                report["stages"]["labs"] = _process_github_batch(
                    engine, gh_client, lab_items,
                    apply=apply, limit=int(args.limit or 0),
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "smart"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="labs",
                )

            if stage in ("github-rest", "all"):
                rest_items = [
                    it for it in items
                    if it["category"] == "github_recoverable" and it["type"] not in ("coursework", "lab")
                ]
                report["stages"]["github-rest"] = _process_github_batch(
                    engine, gh_client, rest_items,
                    apply=apply, limit=int(args.limit or 0),
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "smart"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="github-rest",
                )

        if stage in ("text-norm", "all"):
            report["stages"]["text-norm"] = _run_text_norm(
                engine, items, apply=apply, limit=int(args.limit or 0)
            )

        if stage == "all":
            report["stages"]["audit-binaries"] = _run_audit_binaries(engine)

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    report_path = Path(args.report or DEFAULT_REPORT)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
