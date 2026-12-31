"""Публичные файлы и папки Google Диска без API-ключей.

Поддерживает:
* одиночные файлы (`drive.google.com/file/d/<id>`, `open?id=<id>`) с обработкой
  HTML-формы подтверждения скачивания (`drive.usercontent.google.com/download`);
* публичные папки (`drive.google.com/drive/folders/<id>`) через рекурсивный обход
  `embeddedfolderview?id=<id>` с fallback на `AF_initDataCallback` в HTML папки.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from ...logging_setup import get_logger
from ..filters import file_ext
from . import stream
from .base import CloudFile, DownloadedCloud
from .detect import HOST_GDRIVE, CloudLink

logger = get_logger("tg.cloud.gdrive")

DOWNLOAD_URL = "https://drive.usercontent.google.com/download"
EMBEDDED_FOLDER_URL = "https://drive.google.com/embeddedfolderview?id={folder_id}#list"
FOLDER_URL = "https://drive.google.com/drive/folders/{folder_id}"
MAX_RETRY_BODY = 4000
MAX_DEPTH = 3
MAX_FOLDER_FILES = 40
FOLDER_MIME = "application/vnd.google-apps.folder"

EDU_EXTENSIONS: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
    ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
    ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sql", ".m", ".sh",
)

_UUID_RE = re.compile(r'name="uuid"\s+value="([^"]+)"', re.IGNORECASE)
_CONFIRM_RE = re.compile(r'name="confirm"\s+value="([^"]+)"', re.IGNORECASE)
_ID_RE = re.compile(r'name="id"\s+value="([^"]+)"', re.IGNORECASE)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
_AF_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")

_ENTRY_BLOCK_RE = re.compile(
    r'<div[^>]+class="[^"]*flip-entry[^"]*"[^>]*>(.*?)</div>\s*</div>',
    re.IGNORECASE | re.DOTALL,
)
_FOLDER_HREF_RE = re.compile(
    r'href="https?://drive\.google\.com/(?:drive/folders/|folderview\?id=)([A-Za-z0-9_-]+)',
    re.IGNORECASE,
)
_FILE_HREF_RE = re.compile(
    r'href="https?://drive\.google\.com/(?:file/d/|open\?id=)([A-Za-z0-9_-]+)',
    re.IGNORECASE,
)
_ENTRY_TITLE_RE = re.compile(
    r'<div[^>]+class="[^"]*flip-entry-title[^"]*"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_ANCHOR_RE = re.compile(
    r'<a[^>]+href="(https?://drive\.google\.com/[^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_AF_CALLBACK_START_RE = re.compile(r"AF_initDataCallback\s*\(\s*\{", re.IGNORECASE)
_AF_DATA_KEY_RE = re.compile(r"\bdata\s*:\s*\[")


def build_url(file_id: str, *, confirm: str = "t", uuid: str = "") -> str:
    url = f"{DOWNLOAD_URL}?id={file_id}&export=download&confirm={confirm}"
    if uuid:
        url += f"&uuid={uuid}"
    return url


def _ext_allowed(name: str, allowed_ext: tuple[str, ...] | list[str] | None) -> bool:
    ext = file_ext(name)
    allowed = tuple(item.lower() for item in (allowed_ext or EDU_EXTENSIONS))
    return bool(ext) and ext in allowed


def _strip_tags(raw: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", str(raw or ""))
    return re.sub(r"\s+", " ", html_lib.unescape(cleaned)).strip()


def parse_embedded_folder_html(
    body: str,
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """Разбирает HTML ответа `embeddedfolderview?id=<id>`.

    Возвращает `(subfolders[(folder_id, title)], files[(file_id, title, mime)])`.
    """
    text = str(body or "")
    subfolders: list[tuple[str, str]] = []
    files: list[tuple[str, str, str]] = []
    seen_folders: set[str] = set()
    seen_files: set[str] = set()

    for block_match in _ENTRY_BLOCK_RE.finditer(text):
        block = block_match.group(0)
        title_match = _ENTRY_TITLE_RE.search(block)
        title = _strip_tags(title_match.group(1)) if title_match else ""
        if f_m := _FOLDER_HREF_RE.search(block):
            fid = f_m.group(1)
            if fid not in seen_folders:
                seen_folders.add(fid)
                subfolders.append((fid, title or fid))
            continue
        if file_m := _FILE_HREF_RE.search(block):
            fid = file_m.group(1)
            if fid not in seen_files:
                seen_files.add(fid)
                files.append((fid, title or f"{fid}.bin", ""))

    if subfolders or files:
        return subfolders, files

    for href, inner in _ANCHOR_RE.findall(text):
        title = _strip_tags(inner)
        if f_m := _FOLDER_HREF_RE.search(f'href="{href}'):
            fid = f_m.group(1)
            if fid not in seen_folders:
                seen_folders.add(fid)
                subfolders.append((fid, title or fid))
        elif file_m := _FILE_HREF_RE.search(f'href="{href}'):
            fid = file_m.group(1)
            if fid not in seen_files:
                seen_files.add(fid)
                files.append((fid, title or f"{fid}.bin", ""))
    return subfolders, files


def _extract_balanced_json_array(text: str, open_bracket_pos: int) -> Any | None:
    depth = 0
    in_string = False
    escaped = False
    for idx in range(open_bracket_pos, min(len(text), open_bracket_pos + 1_500_000)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[open_bracket_pos : idx + 1])
                except ValueError:
                    return None
    return None


def _walk_af_nodes(
    node: Any,
    subfolders: list[tuple[str, str]],
    files: list[tuple[str, str, str]],
    seen_ids: set[str],
    *,
    root_id: str = "",
) -> None:
    if not isinstance(node, list):
        return
    if (
        len(node) >= 4
        and isinstance(node[0], str)
        and _AF_ID_RE.match(node[0])
        and node[0] != root_id
        and isinstance(node[2], str)
        and isinstance(node[3], str)
        and "/" in node[3]
    ):
        item_id = node[0]
        title = node[2].strip()
        mime = node[3].strip().lower()
        if item_id not in seen_ids and title:
            seen_ids.add(item_id)
            if mime == FOLDER_MIME:
                subfolders.append((item_id, title))
            else:
                files.append((item_id, title, mime))
        return
    for child in node:
        if isinstance(child, list):
            _walk_af_nodes(child, subfolders, files, seen_ids, root_id=root_id)


def parse_af_init_data(
    body: str, *, root_id: str = ""
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """Fallback-разбор `AF_initDataCallback({..., data: [...]})` со страницы папки."""
    text = str(body or "")
    subfolders: list[tuple[str, str]] = []
    files: list[tuple[str, str, str]] = []
    seen_ids: set[str] = set()

    for cb_match in _AF_CALLBACK_START_RE.finditer(text):
        window = text[cb_match.start() : cb_match.start() + 300]
        data_m = _AF_DATA_KEY_RE.search(window)
        if not data_m:
            continue
        arr_start = cb_match.start() + data_m.end() - 1
        parsed = _extract_balanced_json_array(text, arr_start)
        if parsed is not None:
            _walk_af_nodes(parsed, subfolders, files, seen_ids, root_id=root_id)
    return subfolders, files


def _fetch_folder_entries(
    client: httpx.Client, folder_id: str
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    if not _SAFE_ID_RE.match(folder_id):
        return [], []
    try:
        resp = client.get(EMBEDDED_FOLDER_URL.format(folder_id=folder_id))
        if resp.status_code == 200 and resp.text:
            subfolders, files = parse_embedded_folder_html(resp.text)
            if subfolders or files:
                return subfolders, files
    except httpx.HTTPError as exc:
        logger.debug("Google Диск embeddedfolderview ошибка (%s): %s", folder_id, exc)

    try:
        resp = client.get(FOLDER_URL.format(folder_id=folder_id))
        if resp.status_code == 200 and resp.text:
            return parse_af_init_data(resp.text, root_id=folder_id)
    except httpx.HTTPError as exc:
        logger.debug("Google Диск folder page ошибка (%s): %s", folder_id, exc)
    return [], []


def resolve_folder(
    client: httpx.Client,
    folder_id: str,
    *,
    limit: int = MAX_FOLDER_FILES,
    max_depth: int = MAX_DEPTH,
    max_files: int = MAX_FOLDER_FILES,
    allowed_ext: tuple[str, ...] | list[str] | None = None,
    deadline: float | None = None,
) -> tuple[list[CloudFile], dict[str, Any]]:
    """Рекурсивный обход публичной папки Google Диска (`MAX_DEPTH=3`, `MAX_FOLDER_FILES=40`)."""
    clean_id = str(folder_id or "").strip()
    if not _SAFE_ID_RE.match(clean_id):
        return [], {"total_files": 0, "folders": 0}
    depth_limit = max(0, min(int(max_depth), MAX_DEPTH))
    cap = max(1, min(int(limit or MAX_FOLDER_FILES), int(max_files or MAX_FOLDER_FILES), MAX_FOLDER_FILES))

    files_out: list[CloudFile] = []
    meta: dict[str, Any] = {
        "total_files": 0,
        "folders": 0,
        "folders_scanned": 0,
        "sample_names": [],
        "folder_paths": [],
        "skipped_ext": 0,
    }
    queue: list[tuple[str, str, int]] = [(clean_id, "", 0)]
    seen_folders: set[str] = set()
    seen_files: set[str] = set()

    while queue and len(files_out) < cap:
        if deadline is not None and time.monotonic() >= deadline:
            break
        cur_id, folder_path, depth = queue.pop(0)
        if cur_id in seen_folders:
            continue
        seen_folders.add(cur_id)
        meta["folders_scanned"] += 1
        subfolders, entries = _fetch_folder_entries(client, cur_id)

        for sub_id, sub_name in subfolders:
            meta["folders"] += 1
            if depth < depth_limit and sub_id not in seen_folders:
                next_path = f"{folder_path}/{sub_name}".strip("/") if folder_path else sub_name
                queue.append((sub_id, next_path, depth + 1))

        for file_id, name, mime in entries:
            if len(files_out) >= cap:
                break
            if file_id in seen_files:
                continue
            seen_files.add(file_id)
            meta["total_files"] += 1
            if not _ext_allowed(name, allowed_ext):
                meta["skipped_ext"] += 1
                continue
            files_out.append(
                CloudFile(
                    host=HOST_GDRIVE,
                    url=build_url(file_id),
                    filename_hint=name[:200],
                    kind="file",
                    ref=file_id,
                    mime=mime or "application/octet-stream",
                    folder_path=f"/{folder_path}" if folder_path else "",
                )
            )
            if len(meta["sample_names"]) < 10:
                meta["sample_names"].append(name[:120])
            if folder_path:
                fp = f"/{folder_path}"
                if fp not in meta["folder_paths"]:
                    meta["folder_paths"].append(fp)

    return files_out, meta


def resolve(
    client: httpx.Client,
    link: CloudLink,
    *,
    timeout: float = 20.0,
    limit: int = MAX_FOLDER_FILES,
    max_depth: int = MAX_DEPTH,
    max_files: int = MAX_FOLDER_FILES,
    allowed_ext: tuple[str, ...] | list[str] | None = None,
    deadline: float | None = None,
) -> list[CloudFile]:
    """Прямая ссылка на файл или рекурсивный листинг публичной папки Google Диска."""
    if not link.ref:
        return []
    if link.kind == "folder":
        files, _meta = resolve_folder(
            client,
            link.ref,
            limit=limit,
            max_depth=max_depth,
            max_files=max_files,
            allowed_ext=allowed_ext,
            deadline=deadline,
        )
        return files
    return [
        CloudFile(
            host="gdrive",
            url=build_url(link.ref),
            filename_hint=f"{link.ref}.bin",
            kind="file",
            ref=link.ref,
        )
    ]


def _group(pattern: re.Pattern[str], text: str, default: str = "") -> str:
    match = pattern.search(text or "")
    return match.group(1) if match else default


def download(
    client: httpx.Client,
    cloud_file: CloudFile,
    dest_dir: Path,
    *,
    max_bytes: int,
    allowed_ext: tuple[str, ...] | list[str],
) -> DownloadedCloud:
    """Скачивание с обработкой формы «Google Drive can't scan this file for viruses»."""
    try:
        return stream.download(
            client,
            cloud_file.url,
            dest_dir,
            max_bytes=max_bytes,
            allowed_ext=allowed_ext,
            filename_hint=cloud_file.filename_hint,
        )
    except stream.HtmlInsteadOfFile as exc:
        body = (exc.body or "")[:MAX_RETRY_BODY]
        uuid = _group(_UUID_RE, body)
        confirm = _group(_CONFIRM_RE, body, "t") or "t"
        file_id = _group(_ID_RE, body, cloud_file.ref)
        if not file_id:
            raise
        logger.info("Google Диск: подтверждение скачивания (uuid=%s)", bool(uuid))
        retry_url = build_url(file_id, confirm=confirm, uuid=uuid)
        return stream.download(
            client,
            retry_url,
            dest_dir,
            max_bytes=max_bytes,
            allowed_ext=allowed_ext,
            filename_hint=cloud_file.filename_hint,
        )


__all__ = [
    "DOWNLOAD_URL",
    "EDU_EXTENSIONS",
    "EMBEDDED_FOLDER_URL",
    "FOLDER_URL",
    "MAX_DEPTH",
    "MAX_FOLDER_FILES",
    "build_url",
    "download",
    "parse_af_init_data",
    "parse_embedded_folder_html",
    "resolve",
    "resolve_folder",
]
