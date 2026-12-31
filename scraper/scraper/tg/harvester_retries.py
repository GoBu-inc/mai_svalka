"""Обработка отложенных загрузок медиа Telegram (`tg_media_retries`)."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from ..extract.page_grouping import is_photo_item
from ..logging_setup import get_logger
from ..settings import Settings
from . import staging
from .harvester_albums import load_source_defaults, process_staged_entry
from .harvester_context import censor_unit, post_from_view
from .harvester_types import HARD_MAX_FILE_BYTES, SyncStats
from .types import message_view

logger = get_logger("tg.harvester")


def _hv():
    from . import harvester as _mod

    return _mod


def enqueue_retry_safe(
    source_id: int | None, chat_id: int, message_id: int, *, error: str
) -> None:
    fn = getattr(_hv().repository, "enqueue_media_retry", None)
    if not callable(fn):
        return
    try:
        fn(source_id, int(chat_id), int(message_id), error=error)
    except Exception as exc:  # noqa: BLE001
        logger.debug("enqueue_media_retry недоступен: %s", exc)


def _due_retries_safe(limit: int) -> list[dict[str, Any]]:
    fn = getattr(_hv().repository, "due_media_retries", None)
    if not callable(fn):
        return []
    try:
        return list(fn(limit=limit) or [])
    except Exception as exc:  # noqa: BLE001
        logger.debug("due_media_retries недоступен: %s", exc)
        return []


def _mark_retry_done_safe(retry_id: int) -> None:
    fn = getattr(_hv().repository, "mark_media_retry_done", None)
    if callable(fn):
        try:
            fn(int(retry_id))
        except Exception:  # noqa: BLE001
            pass


def _mark_retry_failed_safe(retry_id: int, *, error: str) -> str:
    fn = getattr(_hv().repository, "mark_media_retry_failed", None)
    if not callable(fn):
        return "pending"
    try:
        return str(fn(int(retry_id), error=error) or "pending")
    except Exception:  # noqa: BLE001
        return "pending"


def _get_source_safe(repo: Any, source_id: int) -> dict[str, Any]:
    if not source_id:
        return {}
    getter = getattr(repo, "get_source", None)
    if not callable(getter):
        return {}
    try:
        row = getter(int(source_id)) or {}
        return dict(row) if isinstance(row, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _fallback_chat_ref(row: dict[str, Any], source_row: dict[str, Any]) -> str:
    for candidate in (
        row.get("username"),
        row.get("chat_ref"),
        source_row.get("chat_ref"),
        source_row.get("tg_username"),
    ):
        val = str(candidate or "").strip()
        if val:
            return val
    base_url = str(source_row.get("base_url") or "").strip()
    if "t.me/" in base_url.lower():
        slug = base_url.rstrip("/").rsplit("/", 1)[-1].lstrip("@")
        if slug and not slug.startswith("+"):
            return f"@{slug}"
    return ""


async def stage_due_retries(
    gateway: Any,
    settings: Settings,
    *,
    tmp_dir: Path,
    stats: SyncStats,
    limit: int = 20,
    deadline: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Фаза A для отложенных загрузок `tg_media_retries` (под `telegram.lock`)."""
    summary = {"checked": 0, "done": 0, "requeued": 0, "dead": 0}
    due_rows = await asyncio.to_thread(_due_retries_safe, int(limit))
    if not due_rows:
        return [], summary

    staged: list[dict[str, Any]] = []
    entity_cache: dict[int, Any] = {}
    for row in due_rows:
        if deadline is not None and time.monotonic() >= deadline:
            break
        summary["checked"] += 1
        retry_id = int(row["id"])
        chat_id = int(row["chat_id"])
        message_id = int(row["message_id"])
        source_id = int(row["source_id"]) if row.get("source_id") else 0

        source_row = await asyncio.to_thread(_get_source_safe, _hv().repository, source_id)
        fallback_ref = _fallback_chat_ref(row, source_row)
        entity = entity_cache.get(chat_id)
        if entity is None:
            try:
                entity = await gateway.resolve_chat(str(chat_id))
                entity_cache[chat_id] = entity
            except Exception as exc:  # noqa: BLE001
                if fallback_ref and fallback_ref != str(chat_id):
                    try:
                        entity = await gateway.resolve_chat(fallback_ref)
                        entity_cache[chat_id] = entity
                    except Exception as fb_exc:  # noqa: BLE001
                        exc = fb_exc
                if entity is None:
                    new_status = await asyncio.to_thread(
                        _mark_retry_failed_safe, retry_id, error=f"resolve:{type(exc).__name__}:{exc}"
                    )
                    summary["dead" if new_status == "dead" else "requeued"] += 1
                    continue

        try:
            refreshed = await gateway.refresh_messages(entity, [message_id])
        except Exception as exc:  # noqa: BLE001
            new_status = await asyncio.to_thread(
                _mark_retry_failed_safe, retry_id, error=f"refresh:{type(exc).__name__}:{exc}"
            )
            summary["dead" if new_status == "dead" else "requeued"] += 1
            continue
        if not refreshed:
            await asyncio.to_thread(_mark_retry_done_safe, retry_id)
            summary["done"] += 1
            continue

        raw_msg = refreshed[0]
        title = str(getattr(entity, "title", "") or getattr(entity, "username", "") or chat_id)
        username = str(getattr(entity, "username", "") or "")
        post = post_from_view(message_view(raw_msg, chat_title=title, chat_username=username))
        if censor_unit([post]) is not None:
            await asyncio.to_thread(_mark_retry_done_safe, retry_id)
            summary["done"] += 1
            continue

        inst_def, subj_def = await asyncio.to_thread(
            load_source_defaults, _hv().repository, source_id
        )
        handle = username or str(chat_id)
        if is_photo_item(post):
            retry_errs: list[tuple[int, str]] = []
            pages, skipped = await _hv()._download_photo_unit_to_tmp(
                gateway, settings, chat_id=chat_id, posts=[post],
                stats=stats, entity=entity, tmp_dir=tmp_dir, retryable_errors=retry_errs,
            )
            if pages:
                staged.append({
                    "retry_id": retry_id, "kind": "photo", "unit": [post], "head": post,
                    "context_text": post.text or "", "pages": pages, "pre_skipped": skipped,
                    "handle": handle, "chat_id": chat_id, "source_id": source_id,
                    "default_institute_id": inst_def, "default_subject_id": subj_def,
                })
            else:
                err_msg = retry_errs[0][1] if retry_errs else "photo_download_failed"
                new_status = await asyncio.to_thread(_mark_retry_failed_safe, retry_id, error=err_msg)
                summary["dead" if new_status == "dead" else "requeued"] += 1
        elif post.has_document:
            tmp_path, safe_name, dl_state = await _hv()._download_document_to_tmp(
                gateway, settings, chat_id=chat_id, post=post,
                stats=stats, entity=entity, tmp_dir=tmp_dir,
            )
            if tmp_path is not None:
                staged.append({
                    "retry_id": retry_id, "kind": "document", "unit": [post], "head": post,
                    "context_text": post.text or "", "path": tmp_path, "filename": safe_name,
                    "handle": handle, "chat_id": chat_id, "source_id": source_id,
                    "default_institute_id": inst_def, "default_subject_id": subj_def,
                })
            elif dl_state.startswith("retryable:"):
                new_status = await asyncio.to_thread(
                    _mark_retry_failed_safe, retry_id, error=dl_state[len("retryable:"):]
                )
                summary["dead" if new_status == "dead" else "requeued"] += 1
            else:
                await asyncio.to_thread(_mark_retry_done_safe, retry_id)
                summary["done"] += 1
        else:
            await asyncio.to_thread(_mark_retry_done_safe, retry_id)
            summary["done"] += 1
    return staged, summary


async def finish_due_retries(
    staged: list[dict[str, Any]],
    summary: dict[str, int],
    *,
    hv_mod: Any,
    ctx: Any,
    settings: Settings,
    stats: SyncStats,
    phash: Any,
    tmp_dir: Path,
    max_file_bytes: int,
    deadline: float | None = None,
) -> dict[str, int]:
    """Фаза B для отложенных загрузок (после освобождения `telegram.lock`)."""
    try:
        for entry in staged:
            if deadline is not None and time.monotonic() >= deadline:
                break
            retry_id = int(entry["retry_id"])
            try:
                outcome = await process_staged_entry(
                    hv_mod, ctx, settings, entry,
                    handle=str(entry["handle"]), chat_id=int(entry["chat_id"]),
                    source_id=int(entry["source_id"]), stats=stats, phash=phash,
                    tmp_dir=tmp_dir, max_file_bytes=max_file_bytes,
                    default_institute_id=entry.get("default_institute_id"),
                    default_subject_id=entry.get("default_subject_id"),
                )
            except Exception as exc:  # noqa: BLE001
                new_status = await asyncio.to_thread(
                    _mark_retry_failed_safe, retry_id, error=f"process:{type(exc).__name__}:{exc}"
                )
                summary["dead" if new_status == "dead" else "requeued"] += 1
                continue
            if outcome in {"ingested", "skipped", "pending"}:
                await asyncio.to_thread(_mark_retry_done_safe, retry_id)
                summary["done"] += 1
            else:
                new_status = await asyncio.to_thread(
                    _mark_retry_failed_safe, retry_id, error=f"outcome:{outcome}"
                )
                summary["dead" if new_status == "dead" else "requeued"] += 1
    finally:
        for entry in staged:
            if entry.get("kind") == "document" and isinstance(p := entry.get("path"), Path):
                p.unlink(missing_ok=True)
            elif entry.get("kind") == "photo":
                for p, _post in entry.get("pages") or []:
                    if isinstance(p, Path):
                        p.unlink(missing_ok=True)
    return summary


async def process_due_media_retries(
    gateway: Any,
    settings: Settings,
    *,
    ctx: Any | None = None,
    phash: Any | None = None,
    tmp_dir: Path | None = None,
    limit: int = 20,
    deadline: float | None = None,
) -> dict[str, int]:
    """Разбирает отложенные `tg_media_retries` (`status='pending' AND next_retry_at <= now()`)."""
    hv_mod = _hv()
    work_ctx = ctx if ctx is not None else await asyncio.to_thread(lambda: hv_mod.TgIndexContext())
    if tmp_dir is None:
        _inc, work_tmp = await asyncio.to_thread(staging.ensure_dirs, staging.root(settings))
    else:
        work_tmp = tmp_dir
    stats = SyncStats()
    max_file_bytes = max(1, min(int(settings.tg_max_file_bytes), HARD_MAX_FILE_BYTES))
    staged, summary = await stage_due_retries(
        gateway, settings, tmp_dir=work_tmp, stats=stats, limit=limit, deadline=deadline
    )
    if not staged:
        return summary
    return await finish_due_retries(
        staged, summary, hv_mod=hv_mod, ctx=work_ctx, settings=settings,
        stats=stats, phash=phash, tmp_dir=work_tmp,
        max_file_bytes=max_file_bytes, deadline=deadline,
    )


__all__ = [
    "enqueue_retry_safe",
    "finish_due_retries",
    "process_due_media_retries",
    "stage_due_retries",
]
