"""S3/MinIO-клиент скрапера на официальном SDK `minio` (W5-02).

Заменил самописную подпись AWS SigV4 и ручной XML-парсер на `minio.Minio`
с общим пулом `urllib3.PoolManager(maxsize=16, timeout=...)`. Публичные
сигнатуры (`bucket`, `delete_object`, `download_object`, `list_objects`)
сохранены 1:1.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from .logging_setup import get_logger

logger = get_logger("storage")

_CLIENT_LOCK = threading.Lock()
_MINIO_CLIENT: Any = None
_MINIO_CONFIG_KEY: tuple[str, bool, str, str] | None = None


def _config() -> tuple[str, bool, str, str] | None:
    """`(endpoint, secure, access_key, secret_key)` из env или `None`."""
    raw = (os.getenv("MINIO_ENDPOINT") or "").strip()
    access = (os.getenv("MINIO_ACCESS_KEY") or "").strip()
    secret = (os.getenv("MINIO_SECRET_KEY") or "").strip()
    if not raw or not access or not secret:
        return None
    secure_env = (os.getenv("MINIO_SECURE") or "").strip().lower() in ("1", "true", "yes")
    if raw.startswith(("http://", "https://")):
        parts = urlsplit(raw)
        secure = parts.scheme == "https" or secure_env
        endpoint = (parts.netloc or parts.path).rstrip("/")
    else:
        secure = secure_env
        endpoint = raw.rstrip("/")
    return endpoint, secure, access, secret


def _client() -> Any | None:
    """Ленивый кэшированный `minio.Minio` с общим `urllib3.PoolManager`."""
    global _MINIO_CLIENT, _MINIO_CONFIG_KEY
    cfg = _config()
    if cfg is None:
        return None
    with _CLIENT_LOCK:
        if _MINIO_CLIENT is not None and _MINIO_CONFIG_KEY == cfg:
            return _MINIO_CLIENT
        try:
            import urllib3
            from minio import Minio
        except ImportError as exc:
            logger.warning("SDK `minio` не установлен в окружении: %s", exc)
            return None
        endpoint, secure, access, secret = cfg
        http_client = urllib3.PoolManager(
            maxsize=16,
            timeout=urllib3.Timeout(connect=5.0, read=30.0),
            retries=urllib3.Retry(total=2, backoff_factor=0.3),
        )
        _MINIO_CLIENT = Minio(
            endpoint,
            access_key=access,
            secret_key=secret,
            secure=secure,
            http_client=http_client,
        )
        _MINIO_CONFIG_KEY = cfg
        return _MINIO_CLIENT


def bucket() -> str:
    return (os.getenv("MINIO_BUCKET") or "materials").strip() or "materials"


def delete_object(key: str) -> bool:
    """Удаляет объект из bucket. `True` — удалён (или уже отсутствовал)."""
    target = (key or "").strip().lstrip("/")
    if not target:
        return False
    client = _client()
    if client is None:
        logger.warning("MINIO_* не заданы или SDK недоступен — объект %s не удалён", target)
        return False
    try:
        client.remove_object(bucket(), target)
        logger.info("Объект MinIO удалён: %s", target)
        return True
    except Exception as exc:  # noqa: BLE001 — не роняем selftest/maintenance
        code = str(getattr(exc, "code", "") or "")
        if code in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
            logger.info("Объект MinIO уже отсутствует: %s", target)
            return True
        logger.warning("MinIO отказал/недоступен при удалении %s: %s", target, exc)
        return False


def download_object(key: str) -> bytes | None:
    """Скачивает объект из bucket через MinIO SDK. `None` — ошибка/404."""
    target = (key or "").strip().lstrip("/")
    if not target:
        return None
    client = _client()
    if client is None:
        logger.warning("MINIO_* не заданы или SDK недоступен — объект %s не скачан", target)
        return None
    response = None
    try:
        response = client.get_object(bucket(), target)
        return bytes(response.read())
    except Exception as exc:  # noqa: BLE001
        logger.warning("MinIO отказал/недоступен при скачивании %s: %s", target, exc)
        return None
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                response.release_conn()
            except Exception:  # noqa: BLE001
                pass


def list_objects(prefix: str = "", *, max_pages: int = 200) -> list[dict[str, Any]]:
    """Список объектов bucket: `[{key, size, last_modified}]`."""
    client = _client()
    if client is None:
        logger.warning("MINIO_* не заданы или SDK недоступен — листинг bucket недоступен")
        return []
    collected: list[dict[str, Any]] = []
    max_items = max(1, int(max_pages)) * 1000
    try:
        for obj in client.list_objects(bucket(), prefix=prefix or None, recursive=True):
            name = str(getattr(obj, "object_name", "") or "").strip()
            if not name:
                continue
            size = int(getattr(obj, "size", 0) or 0)
            last_mod = getattr(obj, "last_modified", None)
            if isinstance(last_mod, datetime) and last_mod.tzinfo is None:
                last_mod = last_mod.replace(tzinfo=timezone.utc)
            collected.append({"key": name, "size": size, "last_modified": last_mod})
            if len(collected) >= max_items:
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("MinIO недоступен при листинге: %s", exc)
    return collected


__all__ = [
    "bucket",
    "delete_object",
    "download_object",
    "list_objects",
]
