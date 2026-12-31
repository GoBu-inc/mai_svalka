"""Staging-каталог Telegram-файлов (общий том `tg_staging`).

Зачем нужен: файл, скачанный юзерботом **один раз**, дальше используется и ботом
(отправить карточку админу), и `scraper`-ом (финальный ingest). Это убирает
повторные запросы к Telegram (антибан) и работает, даже если сообщение удалили.

Раскладка:
    <root>/incoming/<sha[:2]>/<sha>-<имя файла>   — готовые файлы
    <root>/tmp/                                   — временные загрузки облаков
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from ..settings import Settings

INCOMING_DIR = "incoming"
TMP_DIR = "tmp"


def root(settings: Settings | None = None) -> Path:
    raw = str(getattr(settings, "tg_staging_dir", "") or "").strip()
    if not raw:
        raw = str(os.getenv("TG_STAGING_DIR") or "").strip() or "/staging"
    return Path(raw)


def spool_dir(settings: Settings | None = None) -> Path:
    """Рабочий tmp-каталог для временных файлов до 100 МБ внутри `/staging` (`TG_STAGING_DIR`).

    При недоступности `/staging` на чтение/запись (например, локальный запуск
    без Docker-тома) аккуратно откатывается к системному `gettempdir()`.
    """
    candidate = root(settings) / TMP_DIR
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        if os.access(candidate, os.W_OK | os.X_OK):
            return candidate
    except OSError:
        pass
    fallback = Path(tempfile.gettempdir()) / "mai_scraper_tmp"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def ensure_dirs(base: Path | None = None, settings: Settings | None = None) -> tuple[Path, Path]:
    """Создаёт `incoming/` и `tmp/`, возвращает их пути."""
    base_path = base if base is not None else root(settings)
    incoming = base_path / INCOMING_DIR
    tmp = base_path / TMP_DIR
    incoming.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    return incoming, tmp


def is_safe_relative(relative: str) -> bool:
    """Защита от path traversal: только относительный путь без `..`."""
    if not relative:
        return False
    candidate = Path(relative)
    if candidate.is_absolute():
        return False
    return all(part not in ("..", "", ".") for part in candidate.parts)


def safe_join(base: Path, relative: str) -> Path | None:
    """Безопасно склеивает базовый каталог и относительный путь."""
    if not is_safe_relative(relative):
        return None
    resolved_base = base.resolve()
    target = (resolved_base / relative).resolve()
    try:
        target.relative_to(resolved_base)
    except ValueError:
        return None
    return target


def staged_relative(sha256: str, filename: str) -> str:
    """Относительный путь для файла в staging (по sha256, первые 2 символа — шард)."""
    digest = (sha256 or "0" * 64)[:64]
    return f"{INCOMING_DIR}/{digest[:2]}/{digest[:16]}-{filename}"


def store_file(base: Path | None, sha256: str, filename: str, source: Path) -> tuple[Path, str]:
    """Переносит готовый файл в staging. Возвращает (абсолютный путь, относительный)."""
    base_path = base if base is not None else Path(".")
    incoming, _tmp = ensure_dirs(base_path)
    relative = staged_relative(sha256, filename)
    target = incoming / relative.split("/", 1)[1]
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != target.resolve():
        shutil.move(str(source), str(target))
    return target, relative


def resolve_file(base: Path | None, relative: str) -> Path | None:
    """Абсолютный путь существующего файла staging (None — нет файла/путь небезопасен)."""
    if base is None:
        return None
    path = safe_join(base, relative)
    if path is None or not path.is_file():
        return None
    return path


def remove_file(base: Path | None, relative: str) -> bool:
    path = resolve_file(base, relative)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


def total_size(base: Path) -> int:
    incoming = base / INCOMING_DIR
    if not incoming.is_dir():
        return 0
    total = 0
    for item in incoming.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def cleanup(base: Path, max_bytes: int) -> int:
    """LRU-очистка staging: удаляет самые старые файлы, пока размер > лимита."""
    if max_bytes <= 0:
        return 0
    incoming = base / INCOMING_DIR
    if not incoming.is_dir():
        return 0
    files: list[tuple[float, int, Path]] = []
    for item in incoming.rglob("*"):
        if not item.is_file():
            continue
        try:
            stat = item.stat()
        except OSError:
            continue
        files.append((stat.st_mtime, stat.st_size, item))

    total = sum(size for _mtime, size, _path in files)
    if total <= max_bytes:
        return 0

    removed = 0
    for _mtime, size, path in sorted(files, key=lambda row: row[0]):
        if total <= max_bytes:
            break
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        removed += 1
    return removed


__all__ = [
    "INCOMING_DIR",
    "TMP_DIR",
    "cleanup",
    "ensure_dirs",
    "is_safe_relative",
    "remove_file",
    "resolve_file",
    "root",
    "safe_join",
    "spool_dir",
    "staged_relative",
    "store_file",
    "total_size",
]
