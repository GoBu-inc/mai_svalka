"""Общие типы облачных загрузчиков."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class CloudFile:
    """Прямая ссылка на файл, полученная после resolve публичной ссылки."""

    host: str
    url: str
    filename_hint: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "file"
    # Идентификатор на площадке (file_id у Google Диска) — нужен для confirm-флоу.
    ref: str = ""
    # Пакет D: метаданные Я.Диска для дедупа ДО скачивания и контекста папки.
    md5: str = ""
    sha256: str = ""
    size: int = 0
    mime: str = ""
    folder_path: str = ""


@dataclass(slots=True)
class DownloadedCloud:
    """Результат потокового скачивания."""

    url: str
    filename: str
    path: str
    size: int
    sha256: str
    md5: str
    mime: str
