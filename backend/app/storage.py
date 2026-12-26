"""Потокобезопасный клиент MinIO с пулом соединений `urllib3` (W1-02 / P2-06)."""
from __future__ import annotations

import io
import logging
import threading
from typing import BinaryIO

import urllib3
from minio import Minio
from minio.error import S3Error

from .config import settings

logger = logging.getLogger(__name__)

_client_lock = threading.Lock()
_client: Minio | None = None
_http_pool: urllib3.PoolManager | None = None


def _build_http_pool() -> urllib3.PoolManager:
    return urllib3.PoolManager(
        maxsize=32,
        timeout=urllib3.Timeout(connect=3.0, read=30.0),
        retries=urllib3.Retry(
            total=2,
            backoff_factor=0.2,
            status_forcelist=(502, 503, 504),
        ),
    )


def client() -> Minio:
    """Возвращает ленивый singleton-клиент MinIO (double-checked locking)."""
    global _client, _http_pool
    if _client is None:
        with _client_lock:
            if _client is None:
                http_pool = _build_http_pool()
                try:
                    instance = Minio(
                        settings.minio_endpoint,
                        access_key=settings.minio_access_key,
                        secret_key=settings.minio_secret_key,
                        secure=bool(settings.minio_secure),
                        http_client=http_pool,
                    )
                    if not instance.bucket_exists(settings.minio_bucket):
                        instance.make_bucket(settings.minio_bucket)
                except Exception:
                    try:
                        http_pool.clear()
                    except Exception:  # noqa: BLE001
                        pass
                    raise
                _http_pool = http_pool
                _client = instance
    return _client


def close() -> None:
    """Закрывает пул HTTP-соединений MinIO и сбрасывает singleton-клиент."""
    global _client, _http_pool
    with _client_lock:
        pool = _http_pool
        _http_pool = None
        _client = None
    if pool is not None:
        try:
            pool.clear()
        except Exception as exc:  # noqa: BLE001 — штатный shutdown
            logger.debug("Ошибка очистки пула MinIO: %s", exc)


def upload(key: str, data: bytes, content_type: str) -> None:
    client().put_object(
        settings.minio_bucket,
        key,
        io.BytesIO(data),
        len(data),
        content_type=content_type,
    )


def upload_fileobj(key: str, fileobj: BinaryIO, length: int, content_type: str) -> None:
    """Потоковая загрузка file-like объекта в MinIO без удержания файла в RAM."""
    if hasattr(fileobj, "seek"):
        fileobj.seek(0)
    client().put_object(
        settings.minio_bucket,
        key,
        fileobj,
        int(length),
        content_type=content_type,
        part_size=10 * 1024 * 1024,
    )


_NOT_FOUND_S3_CODES = frozenset({"NoSuchKey", "NoSuchBucket", "ResourceNotFound"})


def remove(key: str) -> None:
    """Удаляет объект (для откатов: файл-дубликат, осиротевший после ON CONFLICT)."""
    try:
        client().remove_object(settings.minio_bucket, key)
    except S3Error as exc:
        if getattr(exc, "code", "") in _NOT_FOUND_S3_CODES:
            logger.debug("MinIO remove(%r): объект уже отсутствует (%s)", key, getattr(exc, "code", ""))
        else:
            logger.warning("MinIO remove(%r) failed (S3Error %s): %s", key, getattr(exc, "code", ""), exc)
    except Exception as exc:  # noqa: BLE001 — очистка не должна ронять основной поток
        logger.warning("MinIO remove(%r) failed: %s", key, exc)


def remove_strict(key: str) -> None:
    """Строгое удаление для Outbox-relay: `NoSuchKey`/`NoSuchBucket` → ok, прочие ошибки бросает."""
    try:
        client().remove_object(settings.minio_bucket, key)
    except S3Error as exc:
        if getattr(exc, "code", "") in _NOT_FOUND_S3_CODES:
            logger.debug(
                "MinIO remove_strict(%r): объект уже отсутствует (%s)",
                key,
                getattr(exc, "code", ""),
            )
            return
        raise
