"""Relay-диспетчер Transactional Outbox (`outbox_events`) — W1-04 / B-2.1.

Строго трёхфазная работа (транзакция БД никогда не держится во время I/O к Redis/MinIO):
1. Короткая транзакция: `SELECT ... FOR UPDATE SKIP LOCKED` → `status='claimed'`, `COMMIT`.
2. Вне транзакции: публикация задачи `process_document` в Celery или `storage.remove_strict`.
3. Короткая транзакция: `done`, либо `pending` с экспоненциальным backoff, либо `dead` (DLQ).

Запускается как фоновая задача в `FastAPI lifespan` (0 лишних контейнеров), а также
поддерживает CLI: `python -m app.worker_relay [--once] [--batch-size N]`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import threading
import uuid
from typing import Any

from sqlalchemy import create_engine, text

from . import storage
from .config import settings
from .db import is_pgbouncer_enabled
from .services.outbox import EVENT_DELETE_MINIO_OBJECT, EVENT_INDEX_MATERIAL

logger = logging.getLogger(__name__)

_DEFAULT_BROKER_CONNECT_TIMEOUT = 1.5
_DEFAULT_BROKER_SOCKET_TIMEOUT = 2.0
_CLEANUP_EVERY_TICKS = 150

_producer_lock = threading.Lock()
_producer_app: Any = None
_producer_url: str = ""

_sync_engine_lock = threading.Lock()
_sync_engine: Any = None

_wakeup_events: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}


_CLAIM_SQL = text(
    """
    WITH due AS (
        SELECT id
        FROM outbox_events
        WHERE (status = 'pending' AND available_at <= now())
           OR (
               status = 'claimed'
               AND (
                   claimed_at IS NULL
                   OR claimed_at < now() - make_interval(secs => :claim_timeout)
               )
           )
        ORDER BY available_at ASC, id ASC
        LIMIT :batch_size
        FOR UPDATE SKIP LOCKED
    )
    UPDATE outbox_events o
    SET status = 'claimed',
        claimed_at = now(),
        locked_by = :worker_id,
        updated_at = now()
    FROM due
    WHERE o.id = due.id
    RETURNING o.id, o.event_type, o.payload, o.attempts
    """
)

class PoisonPayloadError(ValueError):
    """Некорректный/невосстановимый payload в outbox_events (сразу в dead)."""


_MARK_DONE_SQL = text(
    """
    UPDATE outbox_events
    SET status = 'done',
        last_error = NULL,
        updated_at = now()
    WHERE id = :id AND status = 'claimed' AND locked_by = :worker_id
    """
)

_MARK_RETRY_SQL = text(
    """
    UPDATE outbox_events
    SET status = 'pending',
        attempts = :attempts,
        available_at = now() + make_interval(secs => :delay_seconds),
        claimed_at = NULL,
        locked_by = NULL,
        last_error = :last_error,
        updated_at = now()
    WHERE id = :id AND status = 'claimed' AND locked_by = :worker_id
    """
)

_MARK_DEAD_SQL = text(
    """
    UPDATE outbox_events
    SET status = 'dead',
        attempts = :attempts,
        last_error = :last_error,
        updated_at = now()
    WHERE id = :id AND status = 'claimed' AND locked_by = :worker_id
    """
)

_CLEANUP_DONE_SQL = text(
    """
    DELETE FROM outbox_events
    WHERE id IN (
        SELECT id
        FROM outbox_events
        WHERE status = 'done'
          AND updated_at < now() - make_interval(days => :retention_days)
        ORDER BY updated_at ASC, id ASC
        LIMIT :limit
    )
    """
)


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"[:120]


def backoff_seconds(attempts: int) -> int:
    """Экспоненциальный backoff с потолком 300 секунд."""
    return min(300, 2 ** max(1, int(attempts)))


def _get_or_create_wakeup_event() -> asyncio.Event:
    loop = asyncio.get_running_loop()
    stale = [key for key, (saved_loop, _ev) in _wakeup_events.items() if saved_loop.is_closed()]
    for key in stale:
        _wakeup_events.pop(key, None)
    entry = _wakeup_events.get(id(loop))
    if entry is not None and entry[0] is loop:
        return entry[1]
    event = asyncio.Event()
    _wakeup_events[id(loop)] = (loop, event)
    return event


def notify_outbox() -> None:
    """Мгновенно будит фоновый `outbox_relay_loop` в текущем event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    stale = [key for key, (saved_loop, _ev) in _wakeup_events.items() if saved_loop.is_closed()]
    for key in stale:
        _wakeup_events.pop(key, None)
    entry = _wakeup_events.get(id(loop))
    if entry is not None and entry[0] is loop:
        entry[1].set()


def _get_producer_app():
    """Ленивый лёгкий продюсер Celery (без импорта `app.worker` и ML-моделей)."""
    global _producer_app, _producer_url
    url = str(settings.redis_url or "").strip()
    with _producer_lock:
        if _producer_app is not None and _producer_url == url:
            return _producer_app
        from celery import Celery

        app = Celery("hub-outbox-relay", broker=url)
        app.conf.update(
            task_ignore_result=True,
            task_store_errors_even_if_ignored=False,
            broker_connection_retry=False,
            broker_connection_retry_on_startup=False,
            broker_connection_max_retries=0,
            broker_connection_timeout=_DEFAULT_BROKER_CONNECT_TIMEOUT,
            broker_transport_options={
                "socket_connect_timeout": _DEFAULT_BROKER_CONNECT_TIMEOUT,
                "socket_timeout": _DEFAULT_BROKER_SOCKET_TIMEOUT,
                "max_retries": 0,
                "max_connections": 4,
            },
        )
        _producer_app = app
        _producer_url = url
        return app


def close_outbox_producer() -> None:
    """Закрывает пул брокера Celery-продюсера (вызывается в `lifespan` shutdown)."""
    global _producer_app, _producer_url
    with _producer_lock:
        app = _producer_app
        _producer_app = None
        _producer_url = ""
    if app is not None:
        try:
            app.close()
        except Exception as exc:  # noqa: BLE001 — штатный shutdown
            logger.debug("outbox_relay: ошибка закрытия продюсера Celery: %s", exc)


def publish_index_material(
    material_id: int, storage_key: str, *, queue: str = "high"
) -> None:
    """Публикует задачу `app.worker.process_document` с fail-fast таймаутом Redis (~1.5–2 с)."""
    q = str(queue or "").strip().lower()
    target = q if q in ("bulk", "bulk-fast") else "high"
    app = _get_producer_app()
    with app.connection_for_write(connect_timeout=_DEFAULT_BROKER_CONNECT_TIMEOUT) as conn:
        conn.connect()
        app.send_task(
            "app.worker.process_document",
            args=[int(material_id), str(storage_key)],
            queue=target,
            connection=conn,
            retry=False,
        )


def delete_minio_object(storage_key: str) -> None:
    """Строгое удаление объекта в MinIO для Outbox-relay."""
    storage.remove_strict(str(storage_key))


def _decode_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise PoisonPayloadError(f"invalid_json: {exc}") from exc
        if isinstance(parsed, dict):
            return parsed
        raise PoisonPayloadError(f"payload_not_dict: {type(parsed).__name__}")
    raise PoisonPayloadError(f"invalid_payload_type: {type(raw).__name__}")


def _dispatch_event_sync(event_type: str, raw_payload: Any) -> None:
    payload = _decode_payload(raw_payload)
    if event_type == EVENT_INDEX_MATERIAL:
        raw_mid = payload.get("material_id")
        raw_key = payload.get("storage_key")
        if raw_mid is None or isinstance(raw_mid, bool):
            raise PoisonPayloadError("missing_material_id")
        try:
            material_id = int(raw_mid)
        except (TypeError, ValueError) as exc:
            raise PoisonPayloadError(f"bad_material_id: {raw_mid!r}") from exc
        storage_key = str(raw_key or "").strip()
        if material_id <= 0 or not storage_key:
            raise PoisonPayloadError("invalid_index_material_fields")
        queue = str(payload.get("queue") or "high")
        publish_index_material(material_id, storage_key, queue=queue)
        return
    if event_type == EVENT_DELETE_MINIO_OBJECT:
        storage_key = str(payload.get("storage_key") or "").strip()
        if not storage_key:
            raise PoisonPayloadError("missing_storage_key")
        delete_minio_object(storage_key)
        return
    raise PoisonPayloadError(f"unknown_event_type: {event_type!r}")


def _get_sync_engine():
    global _sync_engine
    with _sync_engine_lock:
        if _sync_engine is None:
            sync_url = settings.database_url.replace(
                "postgresql+asyncpg://", "postgresql+psycopg2://"
            )
            connect_args = (
                {}
                if is_pgbouncer_enabled(sync_url)
                else {"options": "-c statement_timeout=15000"}
            )
            _sync_engine = create_engine(
                sync_url,
                pool_pre_ping=True,
                pool_size=2,
                max_overflow=2,
                pool_recycle=1800,
                connect_args=connect_args,
            )
        return _sync_engine


def _empty_stats() -> dict[str, int]:
    return {"claimed": 0, "done": 0, "retried": 0, "dead": 0}


def _build_outcome(
    event_id: int,
    event_type: str,
    attempts: int,
    exc: Exception | None,
    max_attempts: int,
    worker_id: str,
) -> tuple[str, dict[str, Any]]:
    if exc is None:
        return "done", {"id": event_id, "worker_id": worker_id}
    next_attempts = int(attempts) + 1
    if isinstance(exc, PoisonPayloadError):
        error_text = f"poison_payload: {exc}"[:1000]
        logger.error(
            "outbox_relay: poison-событие id=%s type=%s переведено в dead: %s",
            event_id,
            event_type,
            error_text,
        )
        return "dead", {
            "id": event_id,
            "attempts": next_attempts,
            "last_error": error_text,
            "worker_id": worker_id,
        }
    error_text = f"{type(exc).__name__}: {exc}"[:1000]
    if next_attempts >= max_attempts:
        logger.error(
            "outbox_relay: событие id=%s type=%s переведено в dead после %d попыток: %s",
            event_id,
            event_type,
            next_attempts,
            error_text,
        )
        return "dead", {
            "id": event_id,
            "attempts": next_attempts,
            "last_error": error_text,
            "worker_id": worker_id,
        }
    delay = backoff_seconds(next_attempts)
    logger.warning(
        "outbox_relay: событие id=%s type=%s ошибка (попытка %d/%d, retry через %ds): %s",
        event_id,
        event_type,
        next_attempts,
        max_attempts,
        delay,
        error_text,
    )
    return "retried", {
        "id": event_id,
        "attempts": next_attempts,
        "delay_seconds": delay,
        "last_error": error_text,
        "worker_id": worker_id,
    }


async def drain_outbox_once(
    *,
    limit: int | None = None,
    max_attempts: int | None = None,
    claim_timeout_seconds: int | None = None,
    session_factory: Any = None,
) -> dict[str, int]:
    """Один трёхфазный проход async relay (без удержания транзакции во время I/O)."""
    from .db import SessionLocal

    factory = session_factory or SessionLocal
    batch_size = max(1, int(limit if limit is not None else settings.outbox_batch_size))
    max_tries = max(1, int(max_attempts if max_attempts is not None else settings.outbox_max_attempts))
    claim_timeout = max(
        10,
        int(
            claim_timeout_seconds
            if claim_timeout_seconds is not None
            else settings.outbox_claim_timeout_seconds
        ),
    )
    claim_token = f"{_worker_id()}:{uuid.uuid4().hex[:12]}"[:120]

    # Фаза 1: короткий claim под FOR UPDATE SKIP LOCKED + немедленный COMMIT.
    async with factory() as db:
        rows = (
            await db.execute(
                _CLAIM_SQL,
                {
                    "batch_size": batch_size,
                    "claim_timeout": claim_timeout,
                    "worker_id": claim_token,
                },
            )
        ).all()
        await db.commit()

    stats = _empty_stats()
    stats["claimed"] = len(rows)
    if not rows:
        return stats

    # Фаза 2: исполнение событий строго вне транзакции БД.
    outcomes: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        event_id = int(row[0])
        event_type = str(row[1])
        raw_payload = row[2]
        attempts = int(row[3] or 0)
        exc: Exception | None = None
        try:
            await asyncio.to_thread(_dispatch_event_sync, event_type, raw_payload)
        except Exception as err:  # noqa: BLE001 — фиксируем попытку/backoff/DLQ
            exc = err
        outcomes.append(_build_outcome(event_id, event_type, attempts, exc, max_tries, claim_token))

    # Фаза 3: короткая фиксация итогов в БД.
    async with factory() as db:
        for outcome, params in outcomes:
            if outcome == "done":
                await db.execute(_MARK_DONE_SQL, params)
            elif outcome == "dead":
                await db.execute(_MARK_DEAD_SQL, params)
            else:
                await db.execute(_MARK_RETRY_SQL, params)
            stats[outcome] += 1
        await db.commit()
    return stats


def drain_outbox_sync_once(
    *,
    limit: int | None = None,
    max_attempts: int | None = None,
    claim_timeout_seconds: int | None = None,
    engine: Any = None,
) -> dict[str, int]:
    """Синхронный трёхфазный проход relay (для `worker.py` и CLI)."""
    target_engine = engine if engine is not None else _get_sync_engine()
    batch_size = max(1, int(limit if limit is not None else settings.outbox_batch_size))
    max_tries = max(1, int(max_attempts if max_attempts is not None else settings.outbox_max_attempts))
    claim_timeout = max(
        10,
        int(
            claim_timeout_seconds
            if claim_timeout_seconds is not None
            else settings.outbox_claim_timeout_seconds
        ),
    )
    claim_token = f"{_worker_id()}:{uuid.uuid4().hex[:12]}"[:120]

    with target_engine.begin() as conn:
        rows = conn.execute(
            _CLAIM_SQL,
            {
                "batch_size": batch_size,
                "claim_timeout": claim_timeout,
                "worker_id": claim_token,
            },
        ).fetchall()

    stats = _empty_stats()
    stats["claimed"] = len(rows)
    if not rows:
        return stats

    outcomes: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        event_id = int(row[0])
        event_type = str(row[1])
        raw_payload = row[2]
        attempts = int(row[3] or 0)
        exc: Exception | None = None
        try:
            _dispatch_event_sync(event_type, raw_payload)
        except Exception as err:  # noqa: BLE001
            exc = err
        outcomes.append(_build_outcome(event_id, event_type, attempts, exc, max_tries, claim_token))

    with target_engine.begin() as conn:
        for outcome, params in outcomes:
            if outcome == "done":
                conn.execute(_MARK_DONE_SQL, params)
            elif outcome == "dead":
                conn.execute(_MARK_DEAD_SQL, params)
            else:
                conn.execute(_MARK_RETRY_SQL, params)
            stats[outcome] += 1
    return stats


async def drain_outbox_best_effort(*, limit: int = 20) -> dict[str, int]:
    """Best-effort дренирование после `db.commit()` (не роняет HTTP-запрос)."""
    notify_outbox()
    try:
        return await drain_outbox_once(limit=limit)
    except Exception as exc:  # noqa: BLE001 — события надёжно сохранены в БД
        logger.warning("outbox_relay: best-effort drain не удался (подхватит фон): %s", exc)
        return _empty_stats()


def drain_outbox_sync_best_effort(*, limit: int = 20, engine: Any = None) -> dict[str, int]:
    """Sync best-effort дренирование после `commit` (для `worker.py`)."""
    try:
        return drain_outbox_sync_once(limit=limit, engine=engine)
    except Exception as exc:  # noqa: BLE001
        logger.warning("outbox_relay: best-effort sync drain не удался (подхватит фон): %s", exc)
        return _empty_stats()


async def cleanup_done_outbox(
    *,
    retention_days: int | None = None,
    limit: int = 500,
    session_factory: Any = None,
) -> int:
    """Лёгкая уборка старых завершённых записей `done` (не трогает `pending`/`claimed`/`dead`)."""
    from .db import SessionLocal

    factory = session_factory or SessionLocal
    days = max(
        1,
        int(
            retention_days
            if retention_days is not None
            else settings.outbox_done_retention_days
        ),
    )
    async with factory() as db:
        result = await db.execute(
            _CLEANUP_DONE_SQL,
            {"retention_days": days, "limit": max(1, int(limit))},
        )
        await db.commit()
        return int(result.rowcount or 0)


async def outbox_relay_loop() -> None:
    """Фоновый цикл relay внутри `FastAPI lifespan` (мгновенное пробуждение через Event)."""
    poll_interval = max(0.2, float(settings.outbox_poll_interval_seconds))
    batch_size = max(1, int(settings.outbox_batch_size))
    event = _get_or_create_wakeup_event()
    tick = 0
    logger.info(
        "outbox_relay: старт фонового цикла (interval=%.1fs, batch=%d, max_attempts=%d)",
        poll_interval,
        batch_size,
        int(settings.outbox_max_attempts),
    )
    try:
        while True:
            event.clear()
            tick += 1
            claimed = 0
            try:
                stats = await drain_outbox_once(limit=batch_size)
                claimed = int(stats["claimed"])
                if tick % _CLEANUP_EVERY_TICKS == 0:
                    deleted = await cleanup_done_outbox()
                    if deleted:
                        logger.info("outbox_relay: удалено устаревших done-событий: %d", deleted)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — цикл обязан пережить сбой БД/Redis/MinIO
                logger.warning("outbox_relay: ошибка тика: %s", exc)

            if claimed >= batch_size:
                await asyncio.sleep(0)
                continue
            try:
                await asyncio.wait_for(event.wait(), timeout=poll_interval)
            except asyncio.TimeoutError:
                continue
    except asyncio.CancelledError:
        logger.info("outbox_relay: штатная остановка фонового цикла")
        raise


def main(argv: list[str] | None = None) -> int:
    """CLI для ручного/тестового дренирования `outbox_events`."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Диспетчер Transactional Outbox")
    parser.add_argument("--once", action="store_true", help="выполнить один проход и выйти")
    parser.add_argument(
        "--batch-size",
        type=int,
        default=int(settings.outbox_batch_size),
        help="размер пачки claim",
    )
    args = parser.parse_args(argv)

    if args.once:
        stats = drain_outbox_sync_once(limit=args.batch_size)
        logger.info("outbox_relay --once: %s", stats)
        return 0

    try:
        asyncio.run(outbox_relay_loop())
    except KeyboardInterrupt:
        return 0
    return 0


__all__ = [
    "PoisonPayloadError",
    "backoff_seconds",
    "cleanup_done_outbox",
    "close_outbox_producer",
    "delete_minio_object",
    "drain_outbox_best_effort",
    "drain_outbox_once",
    "drain_outbox_sync_best_effort",
    "drain_outbox_sync_once",
    "notify_outbox",
    "outbox_relay_loop",
    "publish_index_material",
]


if __name__ == "__main__":
    raise SystemExit(main())
