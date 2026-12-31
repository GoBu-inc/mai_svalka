"""Публичные файлы и папки Яндекс.Диска (Пакет D: рекурсивный обход).

Публичный REST API: `https://cloud-api.yandex.net/v1/disk/public/resources`.
Токен не нужен — работаем только с публичными ссылками (`/d/<id>`, `/i/<id>`, `?public_key=`).

Рекурсивный разбор папок с жёсткими предохранителями:
* глубина ≤ `MAX_DEPTH` (4);
* не более `MAX_TOTAL_FILES` файлов за один проход;
* фильтр размера (`max_file_bytes`) и учебных расширений;
* метаданные `md5`/`sha256`/`size` сохраняются в `CloudFile` — дедуп ДО
  скачивания;
* путь подпапок (`/2 курс/Матан/Билеты`) сохраняется в `folder_path` и служит
  подсказкой предмета/названия материала.
"""
from __future__ import annotations

import time
from urllib.parse import quote

import httpx

from ...logging_setup import get_logger
from ..filters import file_ext
from .base import CloudFile
from .detect import CloudLink

logger = get_logger("tg.cloud.yandex")

API_RESOURCES = "https://cloud-api.yandex.net/v1/disk/public/resources"
API_DOWNLOAD = API_RESOURCES + "/download"
MAX_FOLDER_FILES = 5
#: Пакет D: предохранители рекурсивного обхода.
MAX_DEPTH = 4
MAX_TOTAL_FILES = 40
LIST_PAGE_LIMIT = 200
MAX_PAGINATION_OFFSET = 10_000

EDU_EXTENSIONS: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".md", ".tex", ".txt", ".djvu", ".ipynb", ".zip",
    ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
    ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sql", ".m", ".sh",
)


def _download_href(client: httpx.Client, public_key: str, path: str = "") -> str:
    params = {"public_key": public_key}
    if path:
        params["path"] = path
    response = client.get(API_DOWNLOAD, params=params)
    if response.status_code != 200:
        return ""
    payload = response.json() or {}
    return str(payload.get("href") or "")


def _list_resource(
    client: httpx.Client, public_key: str, path: str = "", *, offset: int = 0
) -> dict:
    """Листинг ресурса (файл или папка) через публичный REST API."""
    params: dict[str, str | int] = {
        "public_key": public_key,
        "limit": LIST_PAGE_LIMIT,
        "sort": "name",
        "preview_size": "S",
        "preview_crop": "false",
    }
    if offset > 0:
        params["offset"] = int(offset)
    if path:
        params["path"] = path
    response = client.get(API_RESOURCES, params=params)
    if response.status_code != 200:
        logger.info(
            "Яндекс.Диск: листинг недоступен (%s)%s",
            response.status_code,
            f" path={path}" if path else "",
        )
        return {}
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def _ext_allowed(name: str, allowed_ext: tuple[str, ...] | list[str] | None) -> bool:
    ext = file_ext(name)
    allowed = tuple(item.lower() for item in (allowed_ext or EDU_EXTENSIONS))
    return bool(ext) and ext in allowed


def _cloud_file_from_item(
    client: httpx.Client,
    public_key: str,
    item: dict,
    folder_path: str,
) -> CloudFile | None:
    name = str(item.get("name") or "")
    path = str(item.get("path") or "")
    href = _download_href(client, public_key, path)
    if not href:
        return None
    return CloudFile(
        host="yandex",
        url=href,
        filename_hint=name,
        kind="file",
        ref=path,
        md5=str(item.get("md5") or ""),
        sha256=str(item.get("sha256") or ""),
        size=int(item.get("size") or 0),
        mime=str(item.get("mime_type") or item.get("media_type") or "application/octet-stream"),
        folder_path=folder_path,
    )


def _join_path(base: str, name: str) -> str:
    base = str(base or "").rstrip("/")
    name = str(name or "").strip("/")
    return f"{base}/{name}" if base else f"/{name}"


def _folder_of_path(path: str) -> str:
    """`disk:/2 курс/Матан/Билеты/билет 1.pdf` → `/2 курс/Матан/Билеты`."""
    value = str(path or "")
    if value.startswith("disk:"):
        value = value[len("disk:") :]
    if "/" not in value:
        return ""
    return value.rsplit("/", 1)[0] or ""


def _iter_embedded_items(
    client: httpx.Client,
    public_key: str,
    path: str,
    *,
    first_listing: dict | None = None,
    deadline: float | None = None,
) -> list[dict]:
    """Читает все страницы `_embedded.items` папки (пагинация по `offset`)."""
    items_all: list[dict] = []
    offset = 0
    while offset <= MAX_PAGINATION_OFFSET:
        if deadline is not None and time.monotonic() >= deadline:
            break
        listing = (
            first_listing
            if (offset == 0 and first_listing is not None)
            else _list_resource(client, public_key, path, offset=offset)
        )
        page_items = (listing.get("_embedded") or {}).get("items") or []
        if not isinstance(page_items, list) or not page_items:
            break
        items_all.extend(page_items)
        if len(page_items) < LIST_PAGE_LIMIT:
            break
        offset += LIST_PAGE_LIMIT
    return items_all


def resolve_folder(
    client: httpx.Client,
    public_key: str,
    *,
    limit: int = MAX_FOLDER_FILES,
    max_depth: int = MAX_DEPTH,
    max_files: int = MAX_TOTAL_FILES,
    max_file_bytes: int = 0,
    allowed_ext: tuple[str, ...] | list[str] | None = None,
    deadline: float | None = None,
) -> tuple[list[CloudFile], dict]:
    """Рекурсивный обход публичной папки Я.Диска с пагинацией и deadline.

    Возвращает `(files, meta)`: `meta` — `{total_files, folders, folders_scanned,
    sample_names, folder_paths, skipped_large, skipped_ext}` для превью
    `discovered_sources`.
    """
    max_depth = max(0, min(int(max_depth), MAX_DEPTH))
    cap = max(1, min(int(limit or MAX_FOLDER_FILES), int(max_files or MAX_TOTAL_FILES)))
    if deadline is not None and time.monotonic() >= deadline:
        return [], {"total_files": 0, "folders": 0}
    root = _list_resource(client, public_key)
    if not root:
        return [], {"total_files": 0, "folders": 0}

    files: list[CloudFile] = []
    stats: dict = {
        "total_files": 0,
        "folders": 0,
        "folders_scanned": 0,
        "sample_names": [],
        "folder_paths": [],
        "skipped_large": 0,
        "skipped_ext": 0,
    }
    stack: list[tuple[str, int]] = [("", 0)]
    seen_paths: set[str] = set()
    while stack and len(files) < cap:
        if deadline is not None and time.monotonic() >= deadline:
            break
        path, depth = stack.pop(0)
        if path in seen_paths:
            continue
        seen_paths.add(path)
        if path:
            stats["folders_scanned"] += 1
        items = _iter_embedded_items(
            client,
            public_key,
            path,
            first_listing=root if not path else None,
            deadline=deadline,
        )
        for item in items:
            if len(files) >= cap:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            item_type = str(item.get("type") or "")
            item_path = str(item.get("path") or "")
            if item_type == "dir":
                stats["folders"] += 1
                if depth < max_depth:
                    sub_path = item_path or _join_path(path, str(item.get("name") or ""))
                    stack.append((sub_path, depth + 1))
                continue
            if item_type != "file":
                continue
            stats["total_files"] += 1
            name = str(item.get("name") or "")
            size = int(item.get("size") or 0)
            if max_file_bytes and size > int(max_file_bytes):
                stats["skipped_large"] += 1
                continue
            if not _ext_allowed(name, allowed_ext):
                stats["skipped_ext"] += 1
                continue
            folder_path = _folder_of_path(item_path or path)
            cloud_file = _cloud_file_from_item(client, public_key, item, folder_path)
            if cloud_file is None:
                continue
            files.append(cloud_file)
            if len(stats["sample_names"]) < 10:
                stats["sample_names"].append(name[:120])
            if folder_path and folder_path not in stats["folder_paths"]:
                stats["folder_paths"].append(folder_path)
    return files, stats


def resolve(
    client: httpx.Client,
    link: CloudLink,
    *,
    limit: int = MAX_FOLDER_FILES,
    max_depth: int = MAX_DEPTH,
    max_files: int = MAX_TOTAL_FILES,
    max_file_bytes: int = 0,
    allowed_ext: tuple[str, ...] | list[str] | None = None,
    deadline: float | None = None,
) -> list[CloudFile]:
    """Возвращает прямые ссылки: для файла — одну, для папки — рекурсивно файлы."""
    public_key = link.url
    root = _list_resource(client, public_key)
    res_type = str(root.get("type") or "").lower()
    if res_type == "dir":
        files, _meta = resolve_folder(
            client,
            public_key,
            limit=limit,
            max_depth=max_depth,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            allowed_ext=allowed_ext,
            deadline=deadline,
        )
        return files
    if res_type == "file":
        href = _download_href(client, public_key)
        if not href:
            return []
        return [
            CloudFile(
                host="yandex",
                url=href,
                filename_hint=str(root.get("name") or ""),
                kind="file",
                ref=str(root.get("path") or ""),
                md5=str(root.get("md5") or ""),
                sha256=str(root.get("sha256") or ""),
                size=int(root.get("size") or 0),
                mime=str(root.get("mime_type") or root.get("media_type") or "application/octet-stream"),
            )
        ]

    # Fallback если _list_resource недоступен или вернул нетипизированный ответ.
    href = _download_href(client, public_key)
    if href:
        return [CloudFile(host="yandex", url=href, kind="file")]
    files, _meta = resolve_folder(
        client,
        public_key,
        limit=limit,
        max_depth=max_depth,
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        allowed_ext=allowed_ext,
        deadline=deadline,
    )
    return files


def public_key_from(url: str) -> str:
    """Публичный ключ для API — это сам публичный URL (для логов/отладки)."""
    return quote(url, safe=":/?&=%")


__all__ = [
    "API_DOWNLOAD",
    "API_RESOURCES",
    "EDU_EXTENSIONS",
    "MAX_DEPTH",
    "MAX_FOLDER_FILES",
    "MAX_TOTAL_FILES",
    "public_key_from",
    "resolve",
    "resolve_folder",
]

