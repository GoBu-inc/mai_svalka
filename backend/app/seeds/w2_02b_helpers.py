"""Вспомогательные функции инвентаризации, скачивания и восстановления заголовков W2-02b (<= 650 L)."""
from __future__ import annotations

import json
import logging
import os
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
from ..db import is_pgbouncer_enabled
from ..redis_client import get_sync_redis
from ..services import original_upgrade, source_commands
from ..services.ai_cache import bump_ai_cache_epoch_sync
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
    sync_url = _sync_db_url()
    connect_args = (
        {}
        if is_pgbouncer_enabled(sync_url)
        else {"options": "-c statement_timeout=30000"}
    )
    return create_engine(
        sync_url,
        future=True,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=2,
        pool_recycle=1800,
        connect_args=connect_args,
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


def _restore_titles_from_backup(engine: Engine, backup_path: str = TITLES_BACKUP_PATH) -> dict[str, Any]:
    """Восстанавливает заголовки `materials.title` из JSON-бэкапа `TITLES_BACKUP_PATH`."""
    path = Path(backup_path)
    if not path.is_file():
        return {"status": "backup_not_found", "path": str(path), "restored": 0}
    entries = json.loads(path.read_text(encoding="utf-8"))
    restored = 0
    for entry in entries:
        mid = int(entry["id"])
        old_title = str(entry["old_title"])[:200]
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    text("SELECT description, discipline, teacher, content_text FROM materials WHERE id = :mid"),
                    {"mid": mid},
                ).mappings().first()
                if row is None:
                    continue
                tsv_text = search_tsv_source(
                    old_title, row["description"], row["discipline"], row["teacher"], row["content_text"]
                )
                conn.execute(
                    text(
                        "UPDATE materials SET title = :title, "
                        "search_tsv = to_tsvector('russian', :tsv_text), updated_at = now() "
                        "WHERE id = :mid"
                    ),
                    {"title": old_title, "tsv_text": tsv_text, "mid": mid},
                )
                restored += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("restore title failed mid=%s: %s", mid, exc)
    if restored:
        bump_ai_cache_epoch_sync()
    return {"status": "restored", "path": str(path), "restored": restored}


def _read_minio_bytes(key: str) -> bytes:
    resp = storage.client().get_object(settings.minio_bucket, key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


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
