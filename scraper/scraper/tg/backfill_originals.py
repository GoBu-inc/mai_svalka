"""W2-02b: read-only добор оригинальных файлов (PDF/DOCX/PPTX) из Telegram под `telegram.lock`.

Инварианты:
* 0 импортов `fitz`, `pymupdf`, `torch`, `backend` и прямых импортов Telethon (все вызовы
  идут строго через `TelegramGateway`).
* Перед скачиванием проверяется `raw_msg.document.id == expected_tg_document_id`
  (защита от подмены сообщения).
* При `FloodWaitError <= 120 c` — сон `seconds + 5` и 1 повтор; при `> 120 c` —
  сохранение чекпоинта и штатная остановка волны.
* Сырые байты передаются во внутренний endpoint backend
  `POST /internal/materials/{mid}/upgrade-original` с `X-Ingest-Token`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import text

from .. import repository
from ..db import session
from ..logging_setup import get_logger
from ..settings import Settings
from .limiter import TgRateLimiter, flood_wait_seconds
from .telethon import TelegramConfigError, TelegramGateway

logger = get_logger("tg.backfill_originals")

DEFAULT_CHECKPOINT = "/app/.state/w2_02b_tg_checkpoint.json"
DEFAULT_REPORT = "/tmp/w2_02b_tg_report.json"
TG_RECOVERABLE_EXTS = ("pdf", "docx", "pptx")
FLOOD_WAIT_MAX_SLEEP_SECONDS = 120


class FloodWaitStopError(RuntimeError):
    """Длинный FloodWait (> 120 с): штатная остановка с сохранением чекпоинта."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"flood_wait_{int(seconds)}s")
        self.seconds = int(seconds)


def _upgrade_url(settings: Settings, material_id: int) -> str:
    ingest_url = str(settings.ingest_url or "").strip()
    if "/internal/" in ingest_url:
        base = ingest_url.rsplit("/internal/", 1)[0]
    else:
        base = ingest_url.rstrip("/")
    return f"{base}/internal/materials/{int(material_id)}/upgrade-original"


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


def _extract_ext(filename: str) -> str:
    name = str(filename or "").strip().lower()
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].strip()


def load_tg_candidates(stage: str = "all") -> list[dict[str, Any]]:
    """Читает из БД `approved` `.md`-материалы от `telethon` с оригиналами PDF/DOCX/PPTX."""
    with session() as db:
        rows = db.execute(
            text(
                """
                SELECT m.id AS material_id,
                       m.type,
                       m.title,
                       mf.id AS file_id,
                       mf.size,
                       siq.chat_ref,
                       siq.payload_json
                FROM material_files mf
                JOIN materials m ON m.id = mf.material_id
                JOIN LATERAL (
                    SELECT s.payload_json, ws.chat_ref, ws.adapter_name
                    FROM scraped_items_queue s
                    JOIN web_sources ws ON ws.id = s.source_id
                    WHERE s.material_id = m.id
                    ORDER BY s.id DESC
                    LIMIT 1
                ) siq ON true
                WHERE m.moderation_status = 'approved'
                  AND (mf.mime_type = 'text/markdown' OR lower(mf.filename) LIKE '%.md')
                  AND siq.adapter_name = 'telethon'
                ORDER BY
                    CASE
                        WHEN m.title ~* '\\((PDF|MD|TXT)([, )]|$)' THEN 0
                        WHEN m.type = 'coursework' THEN 1
                        WHEN m.type = 'lab' THEN 2
                        ELSE 3
                    END,
                    m.id ASC
                """
            )
        ).mappings().all()

    candidates: list[dict[str, Any]] = []
    for row in rows:
        payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
        orig_fn = str(payload.get("original_filename") or "")
        ext = _extract_ext(orig_fn)
        if ext not in TG_RECOVERABLE_EXTS:
            continue
        chat_id = int(payload.get("tg_chat_id") or 0)
        msg_id = int(payload.get("tg_message_id") or 0)
        doc_id = int(payload.get("tg_document_id") or 0)
        if not chat_id or not msg_id or not doc_id:
            continue
        title = str(row["title"] or "")
        m_type = str(row["type"] or "other")
        is_false_pdf = any(tok in title.upper() for tok in ("(PDF)", "(PDF,", "(MD)", "(MD,", "(TXT)"))
        if stage == "false-pdf" and not is_false_pdf:
            continue
        if stage == "courseworks" and m_type != "coursework":
            continue
        if stage == "labs" and m_type != "lab":
            continue
        if stage == "rest" and (is_false_pdf or m_type in ("coursework", "lab")):
            continue
        candidates.append(
            {
                "material_id": int(row["material_id"]),
                "file_id": int(row["file_id"]),
                "type": m_type,
                "title": title,
                "size": int(row["size"] or 0),
                "orig_filename": orig_fn,
                "orig_ext": ext,
                "tg_chat_id": chat_id,
                "tg_message_id": msg_id,
                "tg_document_id": doc_id,
                "chat_ref": str(row["chat_ref"] or payload.get("channel") or chat_id),
                "is_false_pdf": is_false_pdf,
            }
        )
    return candidates


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


async def _call_with_flood_limit(
    factory: Callable[[], Awaitable[Any]],
    *,
    max_wait: int = FLOOD_WAIT_MAX_SLEEP_SECONDS,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    for attempt in range(2):
        try:
            return await factory()
        except BaseException as exc:  # noqa: BLE001
            secs = flood_wait_seconds(exc)
            if secs is None:
                raise
            if secs > max_wait:
                raise FloodWaitStopError(secs) from exc
            if attempt >= 1:
                raise FloodWaitStopError(secs) from exc
            logger.warning("tg-backfill: FloodWait %ss — сон %ss и повтор", secs, secs + 5)
            await sleep_fn(secs + 5)
    raise RuntimeError("unreachable")


def _post_upgrade_to_backend(
    settings: Settings,
    *,
    material_id: int,
    file_path: Path,
    original_filename: str,
    original_ext: str,
    original_sha256: str,
    reindex_mode: str = "smart",
    http_client: httpx.Client,
) -> dict[str, Any]:
    url = _upgrade_url(settings, material_id)
    enqueue = "0" if reindex_mode == "never" else "1"
    smart = "1" if reindex_mode == "smart" else "0"
    with file_path.open("rb") as fh:
        try:
            resp = http_client.post(
                url,
                data={
                    "original_ext": original_ext,
                    "original_sha256": original_sha256,
                    "enqueue_reindex": enqueue,
                    "smart_reindex": smart,
                },
                files={"file": (original_filename, fh, "application/octet-stream")},
                headers={"X-Ingest-Token": settings.ingest_token},
            )
        except httpx.HTTPError as exc:
            return {
                "status": f"backend_http_error:{type(exc).__name__}",
                "note": str(exc)[:200],
            }
    if resp.status_code >= 400:
        return {
            "status": f"backend_http_{resp.status_code}",
            "note": resp.text[:240],
        }
    try:
        body = resp.json()
        return body if isinstance(body, dict) else {"status": "bad_backend_json"}
    except ValueError:
        return {"status": "bad_backend_json", "note": resp.text[:160]}


async def _wait_backend_queue(max_processing: int = 10, max_wait_s: float = 120.0) -> None:
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        try:
            proc = await asyncio.to_thread(repository.count_processing_materials)
        except Exception:  # noqa: BLE001
            return
        if proc < max_processing:
            return
        await asyncio.sleep(2.0)


async def run_tg_backfill_async(
    settings: Settings,
    *,
    candidates: list[dict[str, Any]],
    apply: bool = False,
    stage: str = "all",
    limit: int = 0,
    reindex_mode: str = "smart",
    checkpoint_path: str | Path = DEFAULT_CHECKPOINT,
    delay_min: float = 2.0,
    delay_max: float = 4.0,
    gateway_factory: Callable[[], Any] | None = None,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    max_flood_wait: int = FLOOD_WAIT_MAX_SLEEP_SECONDS,
) -> dict[str, Any]:
    """Выполняет dry-run или apply волну восстановления Telegram-оригиналов."""
    ckpt_file = Path(checkpoint_path)
    ckpt = _load_checkpoint(ckpt_file)
    processed_map: dict[str, Any] = ckpt.setdefault("processed", {})
    selected = candidates[:limit] if limit > 0 else list(candidates)

    counts: Counter[str] = Counter()
    by_ext_ok: Counter[str] = Counter()
    issues: list[dict[str, Any]] = []
    stopped_reason: str | None = None

    if not apply:
        for item in selected:
            counts[f"dry_run:{item['orig_ext']}"] += 1
        return {
            "mode": "dry-run",
            "stage": stage,
            "candidates_total": len(candidates),
            "selected": len(selected),
            "counts": dict(counts),
            "stopped_reason": None,
        }

    max_bytes = min(int(settings.tg_max_file_bytes), int(settings.max_file_bytes))
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=180.0)
    entity_cache: dict[int, Any] = {}

    try:
        try:
            gw = (
                gateway_factory()
                if gateway_factory is not None
                else TelegramGateway(settings, limiter=TgRateLimiter(delay_min, delay_max))
            )
            async with gw:
                for idx, item in enumerate(selected, start=1):
                    mid = int(item["material_id"])
                    ckey = str(mid)
                    if ckey in processed_map:
                        prev = str((processed_map[ckey] or {}).get("status") or "")
                        if prev in (
                            "upgraded",
                            "already_upgraded",
                            "tg_message_deleted_or_no_doc",
                            "tg_document_id_mismatch",
                            "duplicate_clean_hash",
                            "too_large",
                            "sanitizer_failed",
                            "sanitizer_manual_review",
                            "no_text_layer_skipped",
                            "backend_http_451",
                            "takedown_blocked",
                            "backend_http_error:ReadTimeout",
                        ):
                            counts[f"skipped_ckpt:{prev}"] += 1
                            continue

                    await _wait_backend_queue(max_processing=10)

                    chat_id = int(item["tg_chat_id"])
                    entity = entity_cache.get(chat_id)
                    if entity is None:
                        try:
                            target_ref = str(item["chat_ref"] or "").strip()
                            if not target_ref.startswith("@"):
                                target_ref = str(chat_id) if str(chat_id).startswith("-100") else target_ref
                            entity = await _call_with_flood_limit(
                                lambda ref=target_ref: gw.resolve_chat_paced(ref),
                                max_wait=max_flood_wait,
                                sleep_fn=sleep_fn,
                            )
                        except FloodWaitStopError as fw:
                            stopped_reason = str(fw)
                            break
                        except Exception as exc:  # noqa: BLE001
                            st = f"tg_chat_error:{type(exc).__name__}"
                            counts[st] += 1
                            issues.append({"material_id": mid, "chat_id": chat_id, "status": st})
                            continue
                        entity_cache[chat_id] = entity

                    try:
                        raw_msg = await _call_with_flood_limit(
                            lambda e=entity, m=int(item["tg_message_id"]): gw.fetch_message_paced(e, m),
                            max_wait=max_flood_wait,
                            sleep_fn=sleep_fn,
                        )
                    except FloodWaitStopError as fw:
                        stopped_reason = str(fw)
                        break
                    except Exception as exc:  # noqa: BLE001
                        st = f"tg_fetch_error:{type(exc).__name__}"
                        counts[st] += 1
                        issues.append({"material_id": mid, "status": st, "note": str(exc)[:160]})
                        continue

                    doc = getattr(raw_msg, "document", None) if raw_msg is not None else None
                    if raw_msg is None or doc is None:
                        st = "tg_message_deleted_or_no_doc"
                        counts[st] += 1
                        issues.append({"material_id": mid, "status": st})
                        processed_map[ckey] = {"status": st, "stage": stage, "ext": item["orig_ext"]}
                        _save_checkpoint(ckpt_file, ckpt)
                        continue

                    # Защита от подмены сообщения: строгая сверка document.id
                    actual_doc_id = int(getattr(doc, "id", 0) or 0)
                    expected_doc_id = int(item["tg_document_id"])
                    if expected_doc_id and actual_doc_id != expected_doc_id:
                        st = "tg_document_id_mismatch"
                        counts[st] += 1
                        issues.append(
                            {
                                "material_id": mid,
                                "status": st,
                                "expected": expected_doc_id,
                                "actual": actual_doc_id,
                            }
                        )
                        processed_map[ckey] = {"status": st, "stage": stage, "ext": item["orig_ext"]}
                        _save_checkpoint(ckpt_file, ckpt)
                        continue

                    doc_size = int(getattr(doc, "size", 0) or 0)
                    if max_bytes > 0 and doc_size > max_bytes:
                        st = "too_large"
                        counts[st] += 1
                        issues.append({"material_id": mid, "status": st, "size": doc_size})
                        processed_map[ckey] = {"status": st, "stage": stage, "ext": item["orig_ext"]}
                        _save_checkpoint(ckpt_file, ckpt)
                        continue

                    with tempfile.TemporaryDirectory(prefix="w202b_tg_") as tmp_dir:
                        dest = Path(tmp_dir) / f"orig_{mid}.{item['orig_ext']}"
                        try:
                            await _call_with_flood_limit(
                                lambda r=raw_msg, d=dest: gw.download_media_paced(r, d),
                                max_wait=max_flood_wait,
                                sleep_fn=sleep_fn,
                            )
                        except FloodWaitStopError as fw:
                            stopped_reason = str(fw)
                            break
                        except Exception as exc:  # noqa: BLE001
                            st = f"tg_download_error:{type(exc).__name__}"
                            counts[st] += 1
                            issues.append({"material_id": mid, "status": st, "note": str(exc)[:160]})
                            processed_map[ckey] = {"status": st, "stage": stage, "ext": item["orig_ext"]}
                            _save_checkpoint(ckpt_file, ckpt)
                            continue

                        if not dest.is_file():
                            st = "tg_download_empty"
                            counts[st] += 1
                            issues.append({"material_id": mid, "status": st})
                            continue

                        raw_sha = await asyncio.to_thread(_sha256_file, dest)
                        resp = await asyncio.to_thread(
                            _post_upgrade_to_backend,
                            settings,
                            material_id=mid,
                            file_path=dest,
                            original_filename=item["orig_filename"],
                            original_ext=item["orig_ext"],
                            original_sha256=raw_sha,
                            reindex_mode=reindex_mode,
                            http_client=client,
                        )

                    st = str(resp.get("status") or "unknown")
                    counts[st] += 1
                    if st == "upgraded":
                        by_ext_ok[str(resp.get("ext") or item["orig_ext"])] += 1
                    else:
                        issues.append(
                            {
                                "material_id": mid,
                                "ext": item["orig_ext"],
                                "status": st,
                                "note": resp.get("note"),
                                "duplicate_of": resp.get("duplicate_of"),
                            }
                        )
                    processed_map[ckey] = {
                        "status": st,
                        "stage": stage,
                        "ext": str(resp.get("ext") or item["orig_ext"]),
                        "note": resp.get("note"),
                        "duplicate_of": resp.get("duplicate_of"),
                    }
                    _save_checkpoint(ckpt_file, ckpt)
                    if idx % 15 == 0:
                        logger.info("tg-backfill [%s] %d/%d counts=%s", stage, idx, len(selected), dict(counts))
        except TelegramConfigError as exc:
            if "занята" in str(exc).lower():
                stopped_reason = "lock_busy"
                logger.warning("tg-backfill: %s", exc)
            else:
                raise
    finally:
        if owns_client:
            client.close()

    return {
        "mode": "apply",
        "stage": stage,
        "candidates_total": len(candidates),
        "selected": len(selected),
        "counts": dict(counts),
        "upgraded_by_ext": dict(by_ext_ok),
        "issues_sample": issues[:80],
        "issues_total": len(issues),
        "stopped_reason": stopped_reason,
        "checkpoint": str(ckpt_file),
    }


def run_tg_backfill(
    settings: Settings,
    *,
    apply: bool = False,
    stage: str = "all",
    limit: int = 0,
    reindex_mode: str = "smart",
    checkpoint_path: str | Path = DEFAULT_CHECKPOINT,
    delay_min: float = 2.0,
    delay_max: float = 4.0,
    report_path: str | Path = DEFAULT_REPORT,
) -> dict[str, Any]:
    candidates = load_tg_candidates(stage=stage)
    report = asyncio.run(
        run_tg_backfill_async(
            settings,
            candidates=candidates,
            apply=apply,
            stage=stage,
            limit=limit,
            reindex_mode=reindex_mode,
            checkpoint_path=checkpoint_path,
            delay_min=delay_min,
            delay_max=delay_max,
        )
    )
    out = Path(report_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    return report


__all__ = [
    "DEFAULT_CHECKPOINT",
    "DEFAULT_REPORT",
    "FLOOD_WAIT_MAX_SLEEP_SECONDS",
    "FloodWaitStopError",
    "TG_RECOVERABLE_EXTS",
    "load_tg_candidates",
    "run_tg_backfill",
    "run_tg_backfill_async",
]
