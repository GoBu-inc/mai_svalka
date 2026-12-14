"""Точечные задачи `sync_single_source` из Redis без новых зависимостей.

Backend (`services/source_commands.enqueue_sync_request`) кладёт JSON-задачу в
Redis-список `scraper:sync_requests` (`RPUSH`), а scraper на каждом тике
забирает её (`LPOP`) и сразу выкачивает добавленный источник, не дожидаясь
следующего тика планировщика. Redis-клиент реализован минимальным RESP2 поверх
стандартного `socket` — образ scraper остаётся лёгким (без `redis`/`celery`).
"""
from __future__ import annotations

import json
import socket
from typing import Any
from urllib.parse import urlsplit

QUEUE_KEY = "scraper:sync_requests"
_ALLOWED_KINDS = {"tg", "github", "site"}


def parse_redis_url(url: str) -> tuple[str, int]:
    """`redis://redis:6379/0` → (`redis`, 6379)."""
    raw = str(url or "redis://redis:6379/0").strip()
    if "://" not in raw:
        raw = "redis://" + raw
    parts = urlsplit(raw)
    host = parts.hostname or "redis"
    port = int(parts.port or 6379)
    return host, port


def parse_sync_job(raw: str | bytes | None) -> dict[str, Any] | None:
    """JSON из Redis → валидная задача (`kind`: tg|github|site) или None."""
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
    if kind == "github" and not str(data.get("repo") or "").strip():
        return None
    if kind == "site" and not data.get("source_id") and not str(data.get("url") or "").strip():
        return None
    data["kind"] = kind
    return data


def _encode_command(*args: str) -> bytes:
    parts = [f"*{len(args)}\r\n".encode("ascii")]
    for arg in args:
        payload = str(arg).encode("utf-8")
        parts.append(f"${len(payload)}\r\n".encode("ascii"))
        parts.append(payload + b"\r\n")
    return b"".join(parts)


def _read_reply(stream: Any) -> Any:
    line = stream.readline()
    if not line:
        return None
    prefix, _, rest = line.partition(b"\r\n")
    if prefix.startswith(b"-"):
        raise RuntimeError(prefix[1:].decode("utf-8", "replace"))
    if prefix.startswith(b"+") or prefix.startswith(b":"):
        return prefix[1:].decode("utf-8", "replace")
    if prefix.startswith(b"$"):
        length = int(prefix[1:])
        if length < 0:
            return None
        data = stream.read(length)
        stream.read(2)  # CRLF
        return data.decode("utf-8", "replace")
    if prefix.startswith(b"*"):
        count = int(prefix[1:])
        if count < 0:
            return None
        return [_read_reply(stream) for _ in range(count)]
    return None


def redis_lpop(redis_url: str, key: str = QUEUE_KEY, *, timeout: float = 2.0) -> str | None:
    """Один `LPOP` по RESP2. Ошибка сети/Redis → None (планировщик не падает)."""
    host, port = parse_redis_url(redis_url)
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(_encode_command("LPOP", key))
            stream = sock.makefile("rb")
            try:
                value = _read_reply(stream)
            finally:
                stream.close()
    except (OSError, RuntimeError, ValueError):
        return None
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
    "parse_redis_url",
    "parse_sync_job",
    "pop_sync_requests",
    "redis_lpop",
]
