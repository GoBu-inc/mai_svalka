"""SSRF-защита исходящих HTTP-запросов scraper (Пакет D, stdlib).

Единая проверка для краулера сайтов, скачивания вложений, облачных ссылок и
редиректов: запрещены localhost, приватные/link-local/reserved IP, служебные
docker-хосты (`db`, `redis`, `minio`, `backend`, …) и суффиксы `.local/.internal`.
Зеркалирует `backend/app/services/source_commands.is_forbidden_host`.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "host.docker.internal",
        "gateway.docker.internal",
        "db",
        "redis",
        "minio",
        "backend",
        "scraper",
        "worker",
        "worker-bulk",
        "bot",
        "frontend",
        "gateway",
        "proxy",
    }
)
FORBIDDEN_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home", ".docker")
#: Числовые хосты в нестандартной записи (`2130706433`, `0x7f.1`, `127.1`).
_NUMERIC_HOST_RE = re.compile(
    r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE
)


class SsrfError(ValueError):
    """URL ведёт на локальный/приватный/служебный адрес."""


def is_forbidden_host(host: str) -> bool:
    """True, если хост локальный/приватный/служебный (SSRF)."""
    value = str(host or "").strip().strip(".").lower()
    if not value:
        return True
    if value in FORBIDDEN_HOSTS:
        return True
    if any(
        value == suffix.lstrip(".") or value.endswith(suffix)
        for suffix in FORBIDDEN_HOST_SUFFIXES
    ):
        return True
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return bool(_NUMERIC_HOST_RE.match(value))
    return not address.is_global


def url_is_forbidden(url: str) -> bool:
    """True, если URL не http(s) или ведёт на запрещённый хост."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return True
    if (parts.scheme or "").lower() not in {"http", "https"}:
        return True
    host = (parts.hostname or "").lower()
    return is_forbidden_host(host)


def assert_public_url(url: str, *, allow_local: bool = False) -> None:
    """Бросает `SsrfError` при попытке уйти во внутреннюю сеть."""
    if allow_local:
        try:
            parts = urlsplit(str(url or "").strip())
        except ValueError as exc:
            raise SsrfError(f"invalid url: {str(url)[:120]}") from exc
        if (parts.scheme or "").lower() not in {"http", "https"}:
            raise SsrfError(f"invalid scheme: {str(url)[:120]}")
        return
    if url_is_forbidden(url):
        host = ""
        try:
            host = urlsplit(str(url or "")).hostname or ""
        except ValueError:
            pass
        raise SsrfError(f"forbidden host: {host or str(url)[:120]}")


__all__ = [
    "FORBIDDEN_HOSTS",
    "FORBIDDEN_HOST_SUFFIXES",
    "SsrfError",
    "assert_public_url",
    "is_forbidden_host",
    "url_is_forbidden",
]
