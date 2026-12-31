"""Публичные облачные ссылки из текстов постов: Яндекс.Диск, Google Диск, GitHub.

Единая точка входа для сборщика:

* `resolve(client, link, gh_token=...)` — публичная ссылка → прямые ссылки на файлы;
* `download(client, cloud_file, dest_dir, ...)` — потоковое скачивание с лимитом;
* `download_link(...)` — resolve + download за один вызов (для pipeline).
"""
from __future__ import annotations

from pathlib import Path

import httpx

from ...logging_setup import get_logger
from . import gdrive, github, stream, yandex
from .base import CloudFile, DownloadedCloud
from .detect import HOST_GDRIVE, HOST_GITHUB, HOST_YANDEX, CloudLink, classify_cloud_url, detect_cloud_links

logger = get_logger("tg.cloud")

MAX_FILES_PER_LINK = 3


def resolve(
    client: httpx.Client,
    link: CloudLink,
    *,
    gh_token: str = "",
    limit: int = MAX_FILES_PER_LINK,
    max_depth: int = yandex.MAX_DEPTH,
    max_files: int = yandex.MAX_TOTAL_FILES,
    max_file_bytes: int = 0,
    allowed_ext: tuple[str, ...] | list[str] | None = None,
) -> list[CloudFile]:
    """Публичная ссылка → список прямых ссылок (файл или несколько файлов папки).

    Для публичных папок Яндекс.Диска — рекурсивный обход (`yandex.resolve_folder`)
    с предохранителями глубины/числа файлов/размера.
    """
    if link.host == HOST_YANDEX:
        return yandex.resolve(
            client,
            link,
            limit=limit,
            max_depth=max_depth,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            allowed_ext=allowed_ext,
        )
    if link.host == HOST_GDRIVE:
        return gdrive.resolve(
            client,
            link,
            limit=max(limit, gdrive.MAX_FOLDER_FILES),
            max_depth=min(max_depth, gdrive.MAX_DEPTH),
            max_files=min(max_files, gdrive.MAX_FOLDER_FILES),
            allowed_ext=allowed_ext,
        )
    if link.host == HOST_GITHUB:
        return github.resolve(client, link, token=gh_token)
    return []


def download(
    client: httpx.Client,
    cloud_file: CloudFile,
    dest_dir: Path,
    *,
    max_bytes: int,
    allowed_ext: tuple[str, ...] | list[str],
) -> DownloadedCloud:
    if cloud_file.host == HOST_GDRIVE:
        return gdrive.download(
            client, cloud_file, dest_dir, max_bytes=max_bytes, allowed_ext=allowed_ext
        )
    return stream.download(
        client,
        cloud_file.url,
        dest_dir,
        max_bytes=max_bytes,
        allowed_ext=allowed_ext,
        headers=cloud_file.headers or None,
        filename_hint=cloud_file.filename_hint,
    )


__all__ = [
    "CloudFile",
    "CloudLink",
    "DownloadedCloud",
    "classify_cloud_url",
    "detect_cloud_links",
    "download",
    "resolve",
    "stream",
    "yandex",
]
