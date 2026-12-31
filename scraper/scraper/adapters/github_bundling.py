"""Инспекция архивов (.zip/.7z) и умный бандлинг исходников кода по директориям."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..privacy import sanitize_code_text, sanitize_text
from ..ssrf import SsrfError, assert_public_url
from .github_consts import (
    CODE_EXTS,
    GITHUB_ALLOWED_HOSTS,
    GITHUB_MAX_REDIRECTS,
    GITHUB_REDIRECT_STATUSES,
    MIN_TEXT_CHARS,
    _CYRILLIC_RE,
    _EDU_MARKER_RE,
    _GROUP_CODE_RE,
)
from .github_readme import context_for_file

ARCHIVE_IGNORE_DIRS = frozenset(
    {
        "__pycache__", "node_modules", ".git", ".venv", "venv", "target", "build",
        "dist", ".idea", ".vscode", "cmake-build-debug", "cmake-build-release", "site-packages",
    }
)
ARCHIVE_IGNORE_EXTS = frozenset(
    {
        ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
        ".class", ".pyc", ".pyo", ".jar", ".msi", ".deb", ".rpm", ".dmg", ".iso",
    }
)
ARCHIVE_TEXT_EXTS = frozenset(
    {
        ".md", ".txt", ".tex", ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
        ".sql", ".m", ".ipynb", ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sh",
    }
)
MAX_ARCHIVE_ENTRIES = 1000
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_ENTRY_READ_BYTES = 128 * 1024
MAX_ARCHIVE_TOTAL_TEXT_BYTES = 256 * 1024
MAX_BUNDLE_FILES = 80
MAX_BUNDLE_TOTAL_BYTES = 15 * 1024 * 1024
MIN_CODE_FILE_BYTES = 80
_SEVEN_Z_MAGIC = b"7z\xbc\xaf'\x1c"
_CODE_STOP_NAMES = frozenset({"setup.py", "conftest.py", "manage.py", "__init__.py"})

CODE_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".c": "c",
    ".h": "c",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".sql": "sql",
    ".m": "matlab",
    ".sh": "bash",
}


def code_language_for_ext(ext: str) -> str:
    return CODE_LANGUAGE_MAP.get(str(ext or "").lower(), "other")


def code_series_key(repo_full_name: str, directory: str) -> str:
    owner_repo = str(repo_full_name or "").strip().lower()
    rel_dir = str(directory or ".").strip().strip("/").lower() or "."
    raw = f"{owner_repo}:{rel_dir}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"code:{digest}"


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _safe_archive_member(name: str) -> tuple[bool, bool, str]:
    """`(safe, ignored, clean_name)`: проверка path traversal и мусора/бинарников."""
    clean = str(name or "").replace("\\", "/").strip()
    if not clean or clean.startswith("/") or ".." in clean.split("/"):
        return False, True, clean
    lower = clean.lower()
    parts = [p for p in lower.split("/") if p]
    if any(part in ARCHIVE_IGNORE_DIRS for part in parts[:-1]):
        return True, True, clean
    ext = f".{lower.rsplit('.', 1)[-1]}" if "." in parts[-1] else ""
    if ext in ARCHIVE_IGNORE_EXTS:
        return True, True, clean
    return True, False, clean


def _inspect_zip(data: bytes) -> dict[str, Any]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return {"ok": False, "reason": "bad_zip"}
    with zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            return {"ok": False, "reason": "zip_bomb_too_many_entries"}
        total_uncompressed = sum(max(0, int(info.file_size or 0)) for info in infos)
        if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            return {"ok": False, "reason": "zip_bomb_too_large"}

        useful_files: list[str] = []
        text_chunks: list[str] = []
        text_budget = MAX_ARCHIVE_TOTAL_TEXT_BYTES
        has_readme = False

        for info in infos:
            safe, ignored, clean = _safe_archive_member(info.filename)
            if not safe or ignored:
                continue
            useful_files.append(clean)
            lower_name = clean.lower()
            ext = f".{lower_name.rsplit('.', 1)[-1]}" if "." in lower_name.rsplit("/", 1)[-1] else ""
            is_readme = lower_name.rsplit("/", 1)[-1] in {"readme.md", "readme.txt"}
            if is_readme:
                has_readme = True
            if (is_readme or ext in ARCHIVE_TEXT_EXTS) and text_budget > 0:
                if int(info.file_size or 0) <= MAX_ARCHIVE_ENTRY_READ_BYTES:
                    try:
                        with zf.open(info.filename, "r") as member:
                            raw = member.read(MAX_ARCHIVE_ENTRY_READ_BYTES + 1)
                        if len(raw) > MAX_ARCHIVE_ENTRY_READ_BYTES:
                            raw = raw[:MAX_ARCHIVE_ENTRY_READ_BYTES]
                    except Exception:  # noqa: BLE001
                        continue
                    text_budget -= len(raw)
                    decoded = _decode_bytes(raw).strip()
                    if decoded:
                        text_chunks.append(f"--- {clean} ---\n{decoded[:8000]}")
        if not useful_files:
            return {"ok": False, "reason": "empty_or_binary_archive"}
        listing = "\n".join(useful_files[:60])
        body = "\n\n".join(text_chunks)
        summary = f"Файлы архива ({len(useful_files)}):\n{listing}\n\n{body}".strip()
        return {
            "ok": True,
            "files": useful_files[:200],
            "text": summary,
            "has_readme": has_readme,
        }


def _inspect_7z(data: bytes) -> dict[str, Any]:
    if not data.startswith(_SEVEN_Z_MAGIC):
        return {"ok": False, "reason": "bad_7z"}
    try:
        import py7zr  # type: ignore[import-not-found]
    except ImportError:
        return {"ok": True, "files": [], "text": "", "has_readme": False, "opaque_archive": True}
    try:
        with py7zr.SevenZipFile(io.BytesIO(data), mode="r") as archive:
            entries = archive.list()
            if len(entries) > MAX_ARCHIVE_ENTRIES:
                return {"ok": False, "reason": "7z_bomb_too_many_entries"}
            total = sum(max(0, int(getattr(e, "uncompressed", 0) or 0)) for e in entries)
            if total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                return {"ok": False, "reason": "7z_bomb_too_large"}
            useful = []
            for entry in entries:
                if getattr(entry, "is_directory", False):
                    continue
                safe, ignored, clean = _safe_archive_member(str(getattr(entry, "filename", "")))
                if safe and not ignored:
                    useful.append(clean)
            if not useful:
                return {"ok": False, "reason": "empty_or_binary_archive"}
            listing = "\n".join(useful[:60])
            return {
                "ok": True,
                "files": useful[:200],
                "text": f"Файлы архива 7z ({len(useful)}):\n{listing}",
                "has_readme": any(f.lower().endswith(("readme.md", "readme.txt")) for f in useful),
            }
    except Exception:  # noqa: BLE001
        return {"ok": False, "reason": "bad_7z"}


def inspect_archive(data: bytes, extension: str) -> dict[str, Any]:
    """Безопасная инспекция `.zip` / `.7z`: защита от zip-bomb и бинарного мусора."""
    ext = str(extension or "").lower()
    if ext == ".zip":
        return _inspect_zip(data)
    if ext == ".7z":
        return _inspect_7z(data)
    return {"ok": False, "reason": f"unsupported_archive:{ext}"}


def _has_code_edu_marker(text: str) -> bool:
    return bool(
        _EDU_MARKER_RE.search(text)
        or _GROUP_CODE_RE.search(text)
        or _CYRILLIC_RE.search(text)
        or re.search(
            r"(?:lab\w*\d*|hw\d*|homework|task\w*\d*|sem\d+|coursework|practice|practise"
            r"|colloquium|kursov|vkr|oop|ads|varkt|pioa|alg|struct|graphics|ksp)",
            text,
            re.I,
        )
    )


def select_code_files(
    tree: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    repo_name: str = "",
    readme_contexts: dict[str, str] | None = None,
    skip_fn: Any = None,
) -> list[dict[str, Any]]:
    """Отбирает отдельные файлы кода (`CODE_EXTS`) и связывает папки через `series_key`."""
    if not bool(config.get("bundle_code", True)):
        return []
    max_file = int(float(config.get("max_file_mb", 100)) * 1024 * 1024)
    by_dir: dict[str, list[dict[str, Any]]] = {}

    for item in tree or []:
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        lower = path.lower()
        name = lower.rsplit("/", 1)[-1]
        if name in _CODE_STOP_NAMES:
            continue
        ext = f".{name.rsplit('.', 1)[-1]}" if "." in name else ""
        if ext not in CODE_EXTS:
            continue
        if skip_fn and skip_fn(lower, allow_readme=False, allow_images=False):
            continue
        size = int(item.get("size") or 0)
        if size < MIN_CODE_FILE_BYTES or size > max_file:
            continue
        directory = path.rsplit("/", 1)[0] if "/" in path else "."
        by_dir.setdefault(directory, []).append(
            {
                "path": path,
                "dir": directory,
                "ext": ext,
                "size": size,
                "sha": str(item.get("sha") or ""),
            }
        )

    selected: list[dict[str, Any]] = []
    for directory, entries in sorted(by_dir.items()):
        total_size = sum(int(e["size"]) for e in entries)
        if total_size > MAX_BUNDLE_TOTAL_BYTES:
            continue
        readme_ctx = context_for_file(readme_contexts, directory) if directory != "." else ""
        sample_names = " ".join(str(e["path"]) for e in entries[:5])
        marker_haystack = f"{repo_name} {directory} {sample_names} {readme_ctx}"
        if not _has_code_edu_marker(marker_haystack):
            continue
        s_key = code_series_key(repo_name, directory)
        for entry in entries[:MAX_BUNDLE_FILES]:
            selected.append(
                {
                    "path": entry["path"],
                    "dir": directory,
                    "size": entry["size"],
                    "sha": entry["sha"],
                    "kind": "code_file",
                    "series_key": s_key,
                    "variant_label": entry["path"],
                    "code_language": code_language_for_ext(entry["ext"]),
                }
            )
    return selected


def select_code_bundles(
    tree: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    repo_name: str = "",
    readme_contexts: dict[str, str] | None = None,
    skip_fn: Any = None,
) -> list[dict[str, Any]]:
    """Совместимый фасад: возвращает индивидуальные `code_file` вместо `code_bundle.zip`."""
    return select_code_files(
        tree,
        config,
        repo_name=repo_name,
        readme_contexts=readme_contexts,
        skip_fn=skip_fn,
    )


def download_raw_bytes(
    client: httpx.Client,
    url: str,
    *,
    max_bytes: int,
    allow_local: bool = False,
    allowed_hosts: frozenset[str] = GITHUB_ALLOWED_HOSTS,
) -> bytes:
    """Потоковое скачивание raw-файла с SSRF-проверкой редиректов и лимитом `max_bytes`."""
    current = str(url or "").strip()
    for hop in range(GITHUB_MAX_REDIRECTS + 1):
        assert_public_url(current, allow_local=allow_local)
        parts = urlsplit(current)
        host = (parts.hostname or "").lower()
        if (parts.scheme or "").lower() != "https" or (allowed_hosts and host not in allowed_hosts):
            raise SsrfError(f"host not allowed: {host or current[:120]}")
        request = client.build_request("GET", current)
        response = client.send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code in GITHUB_REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location or hop >= GITHUB_MAX_REDIRECTS:
                    raise SsrfError(f"bad redirect for {current[:120]}")
                current = urljoin(current, str(location))
                continue
            if response.status_code >= 400:
                raise ValueError(f"HTTP {response.status_code}")
            buf = io.BytesIO()
            total = 0
            for chunk in response.iter_bytes(64 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"file exceeds {max_bytes} bytes")
                buf.write(chunk)
            return buf.getvalue()
        finally:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
    raise SsrfError("too many redirects")


def build_zip_bundle(
    file_payloads: list[tuple[str, bytes]],
    *,
    readme_note: str = "",
) -> bytes:
    """Собирает ZIP-архив из очищенных исходников кода."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if readme_note.strip():
            zf.writestr("README_CONTEXT.txt", readme_note.strip().encode("utf-8"))
        for rel_path, data in file_payloads:
            safe_rel = str(rel_path or "").replace("\\", "/").lstrip("/")
            if not safe_rel or ".." in safe_rel.split("/"):
                continue
            zf.writestr(safe_rel, data)
    return buf.getvalue()


def fetch_bundle_files(
    client: httpx.Client,
    entries: list[dict[str, Any]],
    *,
    owner: str,
    name: str,
    branch: str,
    raw_url_fn: Any,
    sanitize_fn: Any = None,
    allow_local: bool = False,
    allowed_hosts: frozenset[str] = GITHUB_ALLOWED_HOSTS,
) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Скачивает и обезличивает исходники код-бандла."""
    file_payloads: list[tuple[str, bytes]] = []
    text_parts: list[str] = []
    effective_sanitize = (
        sanitize_code_text
        if (sanitize_fn is None or sanitize_fn is sanitize_text)
        else sanitize_fn
    )
    for sub in entries:
        sub_path = str(sub.get("path") or "")
        sub_url = str(sub.get("raw_url") or "") or raw_url_fn(owner, name, branch, sub_path)
        try:
            raw = download_raw_bytes(
                client, sub_url, max_bytes=2 * 1024 * 1024,
                allow_local=allow_local, allowed_hosts=allowed_hosts,
            )
        except Exception:  # noqa: BLE001
            continue
        sanitized = effective_sanitize(
            raw.decode("utf-8", errors="replace"),
            owner_login=owner,
            repo_name=name,
            strict=True,
        )
        rel_name = sub_path.rsplit("/", 1)[-1]
        file_payloads.append((rel_name, sanitized.encode("utf-8")))
        text_parts.append(f"// {rel_name}\n{sanitized[:4000]}")
    return file_payloads, text_parts


__all__ = [
    "ARCHIVE_IGNORE_DIRS",
    "ARCHIVE_IGNORE_EXTS",
    "ARCHIVE_TEXT_EXTS",
    "CODE_LANGUAGE_MAP",
    "MIN_CODE_FILE_BYTES",
    "build_zip_bundle",
    "code_language_for_ext",
    "code_series_key",
    "download_raw_bytes",
    "fetch_bundle_files",
    "inspect_archive",
    "select_code_bundles",
    "select_code_files",
]
