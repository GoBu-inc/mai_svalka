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
import os
import random
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .. import storage
from ..config import settings
from ..redis_client import get_sync_redis
from ..services import extractors, original_upgrade, source_commands
from ..services.ai_cache import bump_ai_cache_epoch_sync
from ..services.privacy import is_anonymous_material, mask_contacts, residual_pii, sanitize_text
from ..services.tsvector import search_tsv_source

logger = logging.getLogger("backfill_w2_02b")

DEFAULT_CHECKPOINT = "/app/.state/w2_02b_backfill_checkpoint.json"
DEFAULT_REPORT = "/tmp/w2_02b_report.json"
TITLES_BACKUP_PATH = "/tmp/w2_02b_titles_backup.json"

GITHUB_RECOVERABLE_EXTS = frozenset({"pdf", "docx", "pptx", "xlsx", "ipynb", "tex"})
TG_RECOVERABLE_EXTS = frozenset({"pdf", "docx", "pptx"})
TEXT_GENUINE_EXTS = frozenset({"md", "txt"})
LEGACY_DOC_EXTS = frozenset({"doc"})

_ALLOWED_GH_HOST = "raw.githubusercontent.com"
_NON_ALNUM_EXT_RE = re.compile(r"[^a-z0-9]")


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


def _resolve_checkpoint_path(raw: str | None) -> Path:
    candidate = Path(raw or DEFAULT_CHECKPOINT)
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        probe = candidate.parent / ".w202b_probe"
        probe.touch(exist_ok=True)
        probe.unlink(missing_ok=True)
        return candidate
    except OSError:
        fallback = Path("/tmp/w2_02b_backfill_checkpoint.json")
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


def _load_checkpoint(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"processed": {}, "updated_at": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("processed"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"processed": {}, "updated_at": None}


def _save_checkpoint(path: Path, data: dict[str, Any]) -> None:
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _extract_ext_from_str(value: str | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    # Убираем query/fragment для URL
    if "://" in raw:
        raw = urlsplit(raw).path
    if "." not in raw:
        return ""
    ext = raw.rsplit(".", 1)[-1].lower().strip()
    ext = _NON_ALNUM_EXT_RE.sub("", ext)[:16]
    if ext == "markdown":
        return "md"
    if ext == "jpeg":
        return "jpg"
    return ext


def _parse_gh_owner_repo(url: str) -> tuple[str, str]:
    parsed = urlsplit(str(url or ""))
    if (parsed.hostname or "").lower() != _ALLOWED_GH_HOST:
        return "", ""
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2:
        return parts[0], parts[1]
    return "", ""


def _load_md_inventory(engine: Engine) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT m.id AS material_id,
               m.type,
               m.title,
               m.description,
               m.discipline,
               m.teacher,
               m.tags,
               m.content_text,
               mf.id AS file_id,
               mf.filename,
               mf.storage_key,
               mf.legacy_storage_key,
               mf.size,
               mf.mime_type,
               mf.original_ext,
               mf.sanitization_status,
               siq.adapter_name,
               siq.url AS siq_url,
               siq.payload_json
        FROM material_files mf
        JOIN materials m ON m.id = mf.material_id
        LEFT JOIN LATERAL (
            SELECT s.url, s.payload_json, ws.adapter_name
            FROM scraped_items_queue s
            LEFT JOIN web_sources ws ON ws.id = s.source_id
            WHERE s.material_id = m.id
            ORDER BY s.id DESC
            LIMIT 1
        ) siq ON true
        WHERE m.moderation_status = 'approved'
          AND (mf.mime_type = 'text/markdown' OR lower(mf.filename) LIKE '%.md')
        ORDER BY m.id ASC
        """
    )
    items: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for row in conn.execute(sql).mappings():
            payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
            adapter = str(row["adapter_name"] or "other")
            orig_fn = str(
                payload.get("original_filename")
                or payload.get("repo_file")
                or ""
            )
            raw_url = str(payload.get("raw_github") or row["siq_url"] or "")
            orig_ext = _extract_ext_from_str(orig_fn) or _extract_ext_from_str(raw_url) or "unknown"
            owner, repo = _parse_gh_owner_repo(raw_url)
            raw_sha = str(payload.get("raw_sha256") or "").strip().lower()
            title = str(row["title"] or "")
            has_false_fmt = original_upgrade.has_false_format_suffix(title)

            if adapter == "github_mai" and orig_ext in GITHUB_RECOVERABLE_EXTS:
                category = "github_recoverable"
            elif adapter == "telethon" and orig_ext in TG_RECOVERABLE_EXTS:
                category = "tg_recoverable"
            elif orig_ext in TEXT_GENUINE_EXTS:
                category = "text_genuine"
            elif orig_ext in LEGACY_DOC_EXTS:
                category = "legacy_doc"
            else:
                category = "other"

            items.append(
                {
                    "material_id": int(row["material_id"]),
                    "file_id": int(row["file_id"]),
                    "type": str(row["type"] or "other"),
                    "title": title,
                    "description": str(row["description"] or ""),
                    "discipline": str(row["discipline"] or ""),
                    "teacher": str(row["teacher"] or ""),
                    "tags": list(row["tags"] or []),
                    "content_text": str(row["content_text"] or ""),
                    "filename": str(row["filename"] or ""),
                    "storage_key": str(row["storage_key"] or ""),
                    "legacy_storage_key": row["legacy_storage_key"],
                    "size": int(row["size"] or 0),
                    "mime_type": str(row["mime_type"] or ""),
                    "current_original_ext": str(row["original_ext"] or ""),
                    "sanitization_status": str(row["sanitization_status"] or ""),
                    "adapter": adapter,
                    "orig_ext": orig_ext,
                    "orig_filename": orig_fn or f"file.{orig_ext}",
                    "raw_url": raw_url,
                    "owner_login": owner,
                    "repo_name": repo,
                    "raw_sha256": raw_sha,
                    "has_false_format_title": has_false_fmt,
                    "category": category,
                }
            )
    return items


def _queue_depth(engine: Engine) -> int:
    depth = 0
    try:
        depth = int(get_sync_redis().llen("bulk") or 0)
    except Exception:  # noqa: BLE001
        depth = 0
    try:
        with engine.connect() as conn:
            proc = int(
                conn.execute(
                    text("SELECT count(*) FROM materials WHERE status = 'processing'")
                ).scalar()
                or 0
            )
            depth = max(depth, proc)
    except Exception:  # noqa: BLE001
        pass
    return depth


def _wait_backpressure(engine: Engine, max_queue: int, max_wait_s: float = 180.0) -> None:
    if max_queue <= 0:
        return
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        depth = _queue_depth(engine)
        if depth < max_queue:
            return
        time.sleep(2.0)


def _make_gh_client() -> httpx.Client:
    headers = {"User-Agent": "mai-svalka-backfill/1.0"}
    tok = (os.getenv("GITHUB_TOKEN") or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    client = httpx.Client(
        headers=headers,
        follow_redirects=False,
        timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
    )
    source_commands.install_ssrf_pinning(client)
    return client


def _download_github_raw(
    client: httpx.Client,
    url: str,
    *,
    limit_bytes: int,
) -> tuple[bytes | None, str]:
    parsed = urlsplit(str(url or ""))
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != _ALLOWED_GH_HOST:
        return None, "invalid_github_host"

    for attempt in range(1, 4):
        try:
            with client.stream("GET", url) as resp:
                if resp.status_code in (404, 410):
                    return None, "http_404"
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt < 3:
                        time.sleep(3.0 * attempt)
                        continue
                    return None, f"http_{resp.status_code}"
                if resp.status_code >= 300:
                    return None, f"http_{resp.status_code}"
                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=65536):
                    buf.extend(chunk)
                    if len(buf) > limit_bytes:
                        return None, "too_large"
                return bytes(buf), "ok"
        except Exception as exc:  # noqa: BLE001
            if attempt < 3:
                time.sleep(2.0 * attempt)
                continue
            return None, f"net_error:{type(exc).__name__}"
    return None, "net_error"


def _select_canary(items: list[dict[str, Any]], max_total: int = 10) -> list[dict[str, Any]]:
    by_ext: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item["category"] != "github_recoverable":
            continue
        by_ext.setdefault(item["orig_ext"], []).append(item)
    picked: list[dict[str, Any]] = []
    for ext in ("pdf", "docx", "ipynb", "tex", "pptx"):
        group = by_ext.get(ext) or []
        picked.extend(group[:2])
        if len(picked) >= max_total:
            break
    return picked[:max_total]


def _strip_title_in_db(engine: Engine, item: dict[str, Any], backup_list: list[dict[str, Any]]) -> bool:
    old_title = item["title"]
    new_title = original_upgrade.strip_false_format_suffix(old_title)
    if not new_title or new_title == old_title:
        return False
    backup_list.append(
        {
            "id": item["material_id"],
            "old_title": old_title,
            "new_title": new_title,
        }
    )
    tsv_text = search_tsv_source(
        new_title,
        item["description"],
        item["discipline"],
        item["teacher"],
        item["content_text"],
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE materials
                SET title = :title,
                    search_tsv = to_tsvector('russian', :tsv_text),
                    updated_at = now()
                WHERE id = :mid
                """
            ),
            {"title": new_title[:200], "tsv_text": tsv_text, "mid": item["material_id"]},
        )
    return True


def _save_titles_backup(entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    path = Path(TITLES_BACKUP_PATH)
    existing: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = loaded
        except (OSError, ValueError):
            pass
    seen_ids = {int(e["id"]) for e in existing if "id" in e}
    for entry in entries:
        if int(entry["id"]) not in seen_ids:
            existing.append(entry)
            seen_ids.add(int(entry["id"]))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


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


def _read_minio_bytes(key: str) -> bytes:
    resp = storage.client().get_object(settings.minio_bucket, key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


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


def _inventory_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    by_cat: Counter[str] = Counter()
    by_adapter_ext: Counter[str] = Counter()
    false_fmt_total = 0
    false_pdf_exact = 0
    for it in items:
        by_cat[it["category"]] += 1
        by_adapter_ext[f"{it['adapter']}:{it['orig_ext']}"] += 1
        if it["has_false_format_title"]:
            false_fmt_total += 1
        if "(pdf)" in it["title"].lower():
            false_pdf_exact += 1
    return {
        "total_approved_md": len(items),
        "by_category": dict(by_cat),
        "by_adapter_ext": dict(sorted(by_adapter_ext.items())),
        "false_format_titles": false_fmt_total,
        "false_pdf_exact": false_pdf_exact,
        "courseworks_github_recoverable": sum(
            1 for it in items if it["category"] == "github_recoverable" and it["type"] == "coursework"
        ),
        "labs_github_recoverable": sum(
            1 for it in items if it["category"] == "github_recoverable" and it["type"] == "lab"
        ),
        "rest_github_recoverable": sum(
            1
            for it in items
            if it["category"] == "github_recoverable" and it["type"] not in ("coursework", "lab")
        ),
        "courseworks_tg_recoverable": sum(
            1 for it in items if it["category"] == "tg_recoverable" and it["type"] == "coursework"
        ),
        "labs_tg_recoverable": sum(
            1 for it in items if it["category"] == "tg_recoverable" and it["type"] == "lab"
        ),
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
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = _make_engine()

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
                gh_false = [it for it in false_items if it["category"] == "github_recoverable"]
                gh_res = _process_github_batch(
                    engine, gh_client, gh_false,
                    apply=apply, limit=args.limit if stage == "false-pdf" else 0,
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "always"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="false-pdf-github",
                )
                title_backup: list[dict[str, Any]] = []
                titles_stripped = 0
                if apply:
                    # Перечитываем заголовки всех false-pdf (часть могла уже обновиться при апгрейде).
                    for it in false_items:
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
                    apply=apply, limit=args.limit if stage == "courseworks" else 0,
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
                    apply=apply, limit=args.limit if stage == "labs" else 0,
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
                    apply=apply, limit=args.limit if stage == "github-rest" else 0,
                    max_queue=args.max_queue,
                    reindex_mode=(explicit_mode or "smart"),
                    checkpoint=checkpoint, checkpoint_path=ckpt_path, stage_name="github-rest",
                )

        if stage in ("text-norm", "all"):
            report["stages"]["text-norm"] = _run_text_norm(
                engine, items, apply=apply, limit=args.limit if stage == "text-norm" else 0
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
