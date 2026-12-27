"""Точечные задачи `sync_single_source` из Redis на официальном SDK `redis` (W5-02).

Backend (`services/source_commands.enqueue_sync_request`) кладёт JSON-задачу в
Redis-список `scraper:sync_requests` (`RPUSH`), а scraper на каждом тике
забирает её (`LPOP`) и сразу выкачивает добавленный источник.
"""
from __future__ import annotations

import json
import threading
from typing import Any
from urllib.parse import urlsplit

QUEUE_KEY = "scraper:sync_requests"
_ALLOWED_KINDS = {"tg", "site", "github", "gitlab", "tg_dialogs_refresh"}

_CLIENT_LOCK = threading.Lock()
_REDIS_CLIENTS: dict[str, Any] = {}


def parse_redis_url(url: str) -> tuple[str, int]:
    """`redis://redis:6379/0` → (`redis`, 6379)."""
    raw = str(url or "redis://redis:6379/0").strip()
    if "://" not in raw:
        raw = "redis://" + raw
    parts = urlsplit(raw)
    host = parts.hostname or "redis"
    port = int(parts.port or 6379)
    return host, port


def parse_redis_auth(url: str) -> tuple[str, ...]:
    """Аргументы `AUTH` из URL (`redis://:pass@redis:6379/0` → `('AUTH', 'pass')`)."""
    raw = str(url or "").strip()
    if not raw:
        return ()
    if "://" not in raw:
        raw = "redis://" + raw
    parts = urlsplit(raw)
    password = parts.password or ""
    if not password:
        return ()
    username = parts.username or ""
    return ("AUTH", username, password) if username else ("AUTH", password)


def parse_sync_job(raw: str | bytes | None) -> dict[str, Any] | None:
    """JSON из Redis → валидная задача (`tg|site|github|gitlab|tg_dialogs_refresh`) или None."""
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in _ALLOWED_KINDS:
        return None
    if kind == "tg" and not str(data.get("ref") or "").strip():
        return None
    if kind in ("github", "gitlab") and not str(data.get("repo") or "").strip():
        return None
    if kind == "site" and not data.get("source_id") and not str(data.get("url") or "").strip():
        return None
    data["kind"] = kind
    return data


def _get_redis_client(redis_url: str, timeout: float = 2.0) -> Any:
    raw = str(redis_url or "redis://redis:6379/0").strip()
    if "://" not in raw:
        raw = "redis://" + raw
    key = f"{raw}|{timeout}"
    with _CLIENT_LOCK:
        client = _REDIS_CLIENTS.get(key)
        if client is not None:
            return client
        import redis

        client = redis.Redis.from_url(
            raw,
            socket_connect_timeout=min(1.5, float(timeout)),
            socket_timeout=float(timeout),
            health_check_interval=30,
            decode_responses=True,
            protocol=2,
            driver_info=None,
        )
        _REDIS_CLIENTS[key] = client
        return client


def redis_lpop(redis_url: str, key: str = QUEUE_KEY, *, timeout: float = 2.0) -> str | None:
    """Один `LPOP` через официальный SDK `redis`. Ошибка сети/Redis → None."""
    try:
        client = _get_redis_client(redis_url, timeout=timeout)
        value = client.lpop(key)
    except Exception:  # noqa: BLE001 — планировщик не должен падать из-за Redis
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value if isinstance(value, str) else None


def pop_sync_requests(redis_url: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Достаёт до `limit` задач из Redis-списка (невалидные пропускает)."""
    jobs: list[dict[str, Any]] = []
    for _ in range(max(1, int(limit))):
        raw = redis_lpop(redis_url)
        if raw is None:
            break
        job = parse_sync_job(raw)
        if job:
            jobs.append(job)
    return jobs


__all__ = [
    "QUEUE_KEY",
    "parse_redis_auth",
    "parse_redis_url",
    "parse_sync_job",
    "pop_sync_requests",
    "redis_lpop",
]
