"""Объединённый CA-бандл: `certifi` + сертификаты Минцифры РФ (Пакет E).

Зеркало `scraper/scraper/tls_ca.py`: собирает и кеширует PEM-бандл
(`certifi.where()` + официальные `Russian Trusted Root CA` / `Russian Trusted Sub CA`
из `backend/certs/`) и прописывает `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`, чтобы
внешние HTTPS-запросы backend/worker к российским сайтам с цепочкой Минцифры
проходили с включённой проверкой сертификата (без `verify=False`).

Только stdlib + `certifi` (без ML-зависимостей).
"""
from __future__ import annotations

import os
import ssl
import tempfile
import threading
from pathlib import Path

import certifi

CERT_DIR = Path(__file__).resolve().parents[2] / "certs"
REPO_CERT_DIR = Path(__file__).resolve().parents[3] / "deploy" / "certs"
SYSTEM_CERT_DIR = Path("/usr/local/share/ca-certificates")

RUSSIAN_CERT_NAMES = (
    "russian_trusted_root_ca.pem",
    "russian_trusted_sub_ca.pem",
)
SYSTEM_CERT_NAMES = (
    "russian_trusted_root_ca.crt",
    "russian_trusted_sub_ca.crt",
)
ENV_OVERRIDE = "RUSSIAN_CA_BUNDLE"

_BEGIN = "-----BEGIN CERTIFICATE-----"
_END = "-----END CERTIFICATE-----"

_LOCK = threading.Lock()
_BUNDLE_PATH: str | None = None
_BUNDLE_STAMP: tuple[tuple[str, float], ...] | None = None
_CONTEXT: ssl.SSLContext | None = None
_CONTEXT_BUNDLE: str | None = None


def russian_ca_files() -> list[Path]:
    override = (os.getenv(ENV_OVERRIDE) or "").strip()
    if override:
        path = Path(override)
        return [path] if path.is_file() else []
    candidates: list[Path] = []
    for directory, names in (
        (CERT_DIR, RUSSIAN_CERT_NAMES),
        (REPO_CERT_DIR, RUSSIAN_CERT_NAMES),
        (SYSTEM_CERT_DIR, SYSTEM_CERT_NAMES),
    ):
        for name in names:
            path = directory / name
            if path.is_file() and path not in candidates:
                candidates.append(path)
    return candidates


def _pem_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    cursor = 0
    while True:
        start = text.find(_BEGIN, cursor)
        if start < 0:
            break
        end = text.find(_END, start)
        if end < 0:
            break
        end += len(_END)
        block = text[start:end].strip()
        if len(block) > len(_BEGIN) + len(_END):
            blocks.append(block)
        cursor = end
    return blocks


def russian_ca_pem() -> str:
    blocks: list[str] = []
    for path in russian_ca_files():
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for block in _pem_blocks(text):
            if block not in blocks:
                blocks.append(block)
    return "\n".join(blocks) + ("\n" if blocks else "")


def combined_ca_bundle() -> str:
    """Путь к объединённому PEM (certifi + Минцифры); иначе — просто `certifi`."""
    global _BUNDLE_PATH, _BUNDLE_STAMP
    russian = russian_ca_pem()
    if not russian:
        return certifi.where()
    stamp = _stamp()
    with _LOCK:
        if _BUNDLE_PATH and _BUNDLE_STAMP == stamp and Path(_BUNDLE_PATH).is_file():
            return _BUNDLE_PATH
    try:
        base = Path(certifi.where()).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        base = ""
    payload = base.rstrip() + "\n" + russian
    target = Path(tempfile.gettempdir()) / f"mai_svalka_backend_ca_bundle_{os.getpid()}.pem"
    temp = target.with_suffix(".tmp")
    try:
        temp.write_text(payload, encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, target)
    except OSError:
        return certifi.where()
    with _LOCK:
        _BUNDLE_PATH = str(target)
        _BUNDLE_STAMP = stamp
    return _BUNDLE_PATH


def _stamp() -> tuple[tuple[str, float], ...]:
    items: list[tuple[str, float]] = []
    for path in [Path(certifi.where()), *russian_ca_files()]:
        try:
            items.append((str(path), path.stat().st_mtime))
        except OSError:
            continue
    return tuple(items)


def ssl_context() -> ssl.SSLContext:
    """`SSLContext` с объединённым бандлом (certifi + Минцифры), кешируется."""
    global _CONTEXT, _CONTEXT_BUNDLE
    bundle = combined_ca_bundle()
    with _LOCK:
        if _CONTEXT is None or _CONTEXT_BUNDLE != bundle:
            _CONTEXT = ssl.create_default_context(cafile=bundle)
            _CONTEXT_BUNDLE = bundle
        return _CONTEXT


def verify_value(verify: bool | None, *, settings_verify: bool = True) -> bool | ssl.SSLContext:
    """Значение для `httpx(verify=...)`: False — только при явном отключении."""
    enabled = settings_verify if verify is None else bool(verify)
    if not enabled:
        return False
    return ssl_context()


def configure_ca_env() -> str:
    """Прописать объединённый бандл в `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`."""
    bundle = combined_ca_bundle()
    os.environ["SSL_CERT_FILE"] = bundle
    os.environ["REQUESTS_CA_BUNDLE"] = bundle
    return bundle


__all__ = [
    "CERT_DIR",
    "ENV_OVERRIDE",
    "REPO_CERT_DIR",
    "SYSTEM_CERT_DIR",
    "combined_ca_bundle",
    "configure_ca_env",
    "russian_ca_files",
    "russian_ca_pem",
    "ssl_context",
    "verify_value",
]
