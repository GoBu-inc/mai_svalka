"""Сервис отдачи бинарных файлов, превью, счётчиков просмотров/скачиваний и Outbox-relay."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

from sqlalchemy import text
from starlette.background import BackgroundTask

from .. import storage
from ..config import settings
from ..db import SessionLocal
from ..redis_client import AsyncRedisProxy
from ..services import extractors
from ..services.rate_limit import client_ip
from ..worker_relay import drain_outbox_best_effort

logger = logging.getLogger(__name__)

DOWNLOAD_CHUNK_BYTES = 64 * 1024
_view_redis = AsyncRedisProxy(use_cache=True)


def release_minio_response(response) -> None:
    """Закрывает HTTP-ответ MinIO и возвращает соединение в пул (идемпотентно)."""
    try:
        response.close()
    finally:
        try:
            response.release_conn()
        except Exception:  # noqa: BLE001
            pass


async def stat_minio_object(key: str):
    """Читает `stat_object` MinIO в рабочем потоке (вне транзакции БД)."""
    return await asyncio.to_thread(
        lambda: storage.client().stat_object(settings.minio_bucket, key)
    )


async def open_minio_object(
    key: str, *, offset: int | None = None, length: int | None = None
):
    """Открывает объект MinIO в рабочем потоке (не блокируя event loop)."""
    if offset is None and length is None:
        return await asyncio.to_thread(
            lambda: storage.client().get_object(settings.minio_bucket, key)
        )
    return await asyncio.to_thread(
        lambda: storage.client().get_object(
            settings.minio_bucket,
            key,
            offset=max(0, int(offset or 0)),
            length=max(0, int(length or 0)),
        )
    )


async def iter_minio_stream(
    response,
    chunk_size: int = DOWNLOAD_CHUNK_BYTES,
    first_chunk: bytes | None = None,
):
    """Асинхронный генератор чанков из MinIO; читает в потоке, закрывает в finally."""
    try:
        if first_chunk:
            yield first_chunk
        while True:
            chunk = await asyncio.to_thread(response.read, chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            await asyncio.to_thread(release_minio_response, response)
        except BaseException:  # noqa: BLE001
            release_minio_response(response)


def _sniff_minio_head(skey: str) -> str | None:
    resp = None
    try:
        resp = storage.client().get_object(settings.minio_bucket, skey, offset=0, length=4096)
        head = resp.read()
        return extractors.sniff_kind(head)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if resp is not None:
            release_minio_response(resp)


async def sniff_file_kind_from_storage(storage_key: str) -> str | None:
    """Определение формата по magic bytes первых 4 КБ объекта из MinIO."""
    return await asyncio.to_thread(_sniff_minio_head, storage_key)


async def increment_downloads(material_id: int) -> None:
    """+1 к `downloads` ПОСЛЕ полной отдачи файла клиенту (без `updated_at`)."""
    try:
        async with SessionLocal() as session:
            await session.execute(
                text("UPDATE materials SET downloads = downloads + 1 WHERE id = :id"),
                {"id": material_id},
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("materials: не удалось увеличить downloads для %s: %s", material_id, exc)


def make_downloads_background_task(material_id: int) -> BackgroundTask:
    return BackgroundTask(increment_downloads, material_id)


async def should_count_view(mid: int, request) -> bool:
    """Один просмотр на IP+cookie за `VIEW_DEDUP_SECONDS` (Redis NX + TTL)."""
    token = request.cookies.get("anon_token") or ""
    ident = f"{client_ip(request) or ''}|{token[:24]}"
    key = f"mv:{mid}:{hashlib.sha256(ident.encode()).hexdigest()[:16]}"
    try:
        created = await _view_redis.set(
            key, "1", ex=max(1, int(settings.view_dedup_seconds)), nx=True
        )
        return bool(created)
    except Exception as exc:  # noqa: BLE001
        logger.debug("materials: Redis view-dedup недоступен для %s: %s", mid, exc)
        return True


async def release_readonly_session(db: Any) -> None:
    """Освобождает read-only сессию БД до CPU/Redis/MinIO операций (без SQL в роутерах)."""
    if db is None:
        return
    in_tx = getattr(db, "in_transaction", None)
    if callable(in_tx) and in_tx():
        has_dirty = bool(
            getattr(db, "new", None) or getattr(db, "dirty", None) or getattr(db, "deleted", None)
        )
        if not has_dirty and hasattr(db, "rollback"):
            await db.rollback()
    close_fn = getattr(db, "close", None)
    if callable(close_fn):
        await close_fn()


async def drain_outbox_after_tx(*, limit: int | None = None) -> None:
    """Best-effort сброс `outbox_events` после фиксации транзакции."""
    if limit is not None:
        await drain_outbox_best_effort(limit=limit)
    else:
        await drain_outbox_best_effort()
