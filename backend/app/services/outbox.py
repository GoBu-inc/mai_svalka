"""Transactional Outbox (`outbox_events`): постановка событий внутри транзакции БД (W1-04 / B-2.1).

Модуль не тянет `celery`/`torch` и не делает сетевых вызовов внутри транзакции.
Доставкой событий занимается `app.worker_relay`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage

logger = logging.getLogger(__name__)

EVENT_INDEX_MATERIAL = "index_material"
EVENT_DELETE_MINIO_OBJECT = "delete_minio_object"

STATUS_PENDING = "pending"
STATUS_CLAIMED = "claimed"
STATUS_DONE = "done"
STATUS_DEAD = "dead"

MAX_DEDUP_KEY_LEN = 160

_UPSERT_INDEX_SQL = text(
    """
    INSERT INTO outbox_events (
        event_type, payload, dedup_key, status, attempts, available_at, created_at, updated_at
    )
    VALUES (
        :event_type, CAST(:payload AS jsonb), :dedup_key, 'pending', 0, now(), now(), now()
    )
    ON CONFLICT (dedup_key)
    WHERE status IN ('pending', 'claimed') AND dedup_key IS NOT NULL
    DO UPDATE SET
        payload = EXCLUDED.payload,
        available_at = LEAST(outbox_events.available_at, EXCLUDED.available_at),
        updated_at = now()
    WHERE outbox_events.status <> 'claimed'
    """
)

_UPSERT_DELETE_SQL = text(
    """
    INSERT INTO outbox_events (
        event_type, payload, dedup_key, status, attempts, available_at, created_at, updated_at
    )
    VALUES (
        :event_type, CAST(:payload AS jsonb), :dedup_key, 'pending', 0, now(), now(), now()
    )
    ON CONFLICT (dedup_key)
    WHERE status IN ('pending', 'claimed') AND dedup_key IS NOT NULL
    DO UPDATE SET
        available_at = LEAST(outbox_events.available_at, EXCLUDED.available_at),
        updated_at = now()
    """
)


def _normalize_queue(queue: str | None) -> str:
    q = str(queue or "").strip().lower()
    return q if q in ("bulk", "bulk-fast") else "high"


def index_dedup_key(
    material_id: int,
    storage_key: str | int = "",
    *,
    file_id: int | None = None,
) -> str:
    """Детерминированный ключ дедупликации длиной строго <= 160 символов."""
    mid = int(material_id)
    if file_id is None and isinstance(storage_key, int) and not isinstance(storage_key, bool):
        file_id = int(storage_key)
        storage_key = ""
    if file_id is not None:
        return f"index:{mid}:file:{int(file_id)}"
    key = str(storage_key or "")
    candidate = f"index:{mid}:{key}"
    if len(candidate) <= MAX_DEDUP_KEY_LEN:
        return candidate
    digest = hashlib.sha256(key.encode("utf-8", errors="ignore")).hexdigest()
    return f"index:{mid}:sha256:{digest}"


def delete_minio_dedup_key(storage_key: str) -> str:
    """Детерминированный ключ дедупликации удаления MinIO длиной строго <= 160 символов."""
    key = str(storage_key or "")
    candidate = f"del_s3:{key}"
    if len(candidate) <= MAX_DEDUP_KEY_LEN:
        return candidate
    digest = hashlib.sha256(key.encode("utf-8", errors="ignore")).hexdigest()
    return f"del_s3:sha256:{digest}"


def _index_params(
    material_id: int,
    storage_key: str,
    queue: str,
    *,
    file_id: int | None = None,
) -> dict[str, Any]:
    mid = int(material_id)
    key = str(storage_key or "")
    target_queue = _normalize_queue(queue)
    dedup_key = index_dedup_key(mid, key, file_id=file_id)
    payload: dict[str, Any] = {
        "material_id": mid,
        "storage_key": key,
        "queue": target_queue,
    }
    if file_id is not None:
        payload["file_id"] = int(file_id)
    return {
        "event_type": EVENT_INDEX_MATERIAL,
        "payload": json.dumps(payload, ensure_ascii=False),
        "dedup_key": dedup_key,
    }


def _delete_params(
    storage_key: str, material_id: int | None, reason: str
) -> dict[str, Any]:
    key = str(storage_key or "")
    dedup_key = delete_minio_dedup_key(key)
    payload = {
        "storage_key": key,
        "material_id": int(material_id) if material_id is not None else None,
        "reason": str(reason or "")[:200],
    }
    return {
        "event_type": EVENT_DELETE_MINIO_OBJECT,
        "payload": json.dumps(payload, ensure_ascii=False),
        "dedup_key": dedup_key,
    }


async def stage_index_material(
    db: AsyncSession,
    *,
    material_id: int,
    storage_key: str,
    queue: str = "high",
    file_id: int | None = None,
) -> str:
    """Добавляет `index_material` в `outbox_events` внутри текущей async-транзакции."""
    params = _index_params(material_id, storage_key, queue, file_id=file_id)
    await db.execute(_UPSERT_INDEX_SQL, params)
    return str(params["dedup_key"])


def stage_index_material_sync(
    conn: Connection,
    *,
    material_id: int,
    storage_key: str,
    queue: str = "high",
    file_id: int | None = None,
) -> str:
    """Добавляет `index_material` в `outbox_events` внутри текущей sync-транзакции."""
    params = _index_params(material_id, storage_key, queue, file_id=file_id)
    conn.execute(_UPSERT_INDEX_SQL, params)
    return str(params["dedup_key"])


async def stage_delete_minio_object(
    db: AsyncSession,
    *,
    storage_key: str,
    material_id: int | None = None,
    reason: str = "",
) -> str:
    """Добавляет `delete_minio_object` в `outbox_events` внутри текущей async-транзакции."""
    params = _delete_params(storage_key, material_id, reason)
    await db.execute(_UPSERT_DELETE_SQL, params)
    return str(params["dedup_key"])


def stage_delete_minio_object_sync(
    conn: Connection,
    *,
    storage_key: str,
    material_id: int | None = None,
    reason: str = "",
) -> str:
    """Добавляет `delete_minio_object` в `outbox_events` внутри текущей sync-транзакции."""
    params = _delete_params(storage_key, material_id, reason)
    conn.execute(_UPSERT_DELETE_SQL, params)
    return str(params["dedup_key"])


async def stage_orphan_deletions_best_effort(
    keys: Sequence[str],
    *,
    reason: str = "db_commit_rollback",
) -> None:
    """Компенсирующая очистка объектов MinIO после отката транзакции БД.

    Сначала пытается записать `delete_minio_object` в новой короткой сессии БД
    (надёжные ретраи через Outbox); если сама БД недоступна — удаляет напрямую.
    """
    clean_keys = [str(key) for key in keys if key]
    if not clean_keys:
        return
    try:
        from ..db import SessionLocal

        async with SessionLocal() as cleanup_db:
            for key in clean_keys:
                await stage_delete_minio_object(
                    cleanup_db,
                    storage_key=key,
                    reason=reason,
                )
            await cleanup_db.commit()
    except Exception as exc:  # noqa: BLE001 — fallback на прямое удаление при сбое БД
        logger.warning(
            "outbox: не удалось записать компенсирующее удаление (%s) для %d ключей (%s) — удаляю напрямую",
            reason,
            len(clean_keys),
            exc,
        )
        for key in clean_keys:
            await asyncio.to_thread(storage.remove, key)
        return

    try:
        from ..worker_relay import drain_outbox_best_effort

        await drain_outbox_best_effort(limit=max(20, len(clean_keys)))
    except Exception as exc:  # noqa: BLE001 — событие уже надёжно сохранено в outbox_events
        logger.warning("outbox: компенсирующий drain не выполнен (подхватит relay): %s", exc)


def collect_file_minio_keys(files: Sequence[Any]) -> tuple[list[str], list[str]]:
    """Собирает уникальные MinIO-ключи набора `material_files`.

    Возвращает `(primary_keys, aux_keys)`:
    * `primary_keys` — основные `storage_key`;
    * `aux_keys` — дополнительные `raw_storage_key`, `legacy_storage_key` и
      `preview/{file_id}/p{1..preview_pages}.webp` (без дублей).
    """
    primary: list[str] = []
    seen: set[str] = set()
    aux: list[str] = []

    def _get(obj: Any, attr: str, default: Any = None) -> Any:
        if isinstance(obj, dict):
            return obj.get(attr, default)
        return getattr(obj, attr, default)

    for item in files:
        key = str(_get(item, "storage_key") or "").strip()
        if key and key not in seen:
            seen.add(key)
            primary.append(key)

    for item in files:
        for attr in ("raw_storage_key", "legacy_storage_key"):
            extra = str(_get(item, attr) or "").strip()
            if extra and extra not in seen:
                seen.add(extra)
                aux.append(extra)
        fid = _get(item, "id")
        try:
            pages = int(_get(item, "preview_pages") or 0)
        except (TypeError, ValueError):
            pages = 0
        if fid is not None and pages > 0:
            for page_no in range(1, pages + 1):
                p_key = f"preview/{int(fid)}/p{page_no}.webp"
                if p_key not in seen:
                    seen.add(p_key)
                    aux.append(p_key)
    return primary, aux


__all__ = [
    "EVENT_DELETE_MINIO_OBJECT",
    "EVENT_INDEX_MATERIAL",
    "MAX_DEDUP_KEY_LEN",
    "STATUS_CLAIMED",
    "STATUS_DEAD",
    "STATUS_DONE",
    "STATUS_PENDING",
    "collect_file_minio_keys",
    "delete_minio_dedup_key",
    "index_dedup_key",
    "stage_delete_minio_object",
    "stage_delete_minio_object_sync",
    "stage_index_material",
    "stage_index_material_sync",
    "stage_orphan_deletions_best_effort",
]
