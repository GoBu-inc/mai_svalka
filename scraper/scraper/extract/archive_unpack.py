"""Безопасная распаковка `.zip`-архивов с защитой от zip-bomb и path-traversal."""
from __future__ import annotations

import io
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

MAX_ZIP_FILES = 50
MAX_ZIP_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 50
MAX_ZIP_SINGLE_FILE_BYTES = 100 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_RATIO_CHECK_MIN_BYTES = 4096

IGNORED_DIR_PARTS: frozenset[str] = frozenset(
    {
        "__pycache__",
        "node_modules",
        ".git",
        ".github",
        ".venv",
        "venv",
        "target",
        "build",
        "dist",
        ".idea",
        ".vscode",
        ".pytest_cache",
        ".mypy_cache",
        "cmake-build-debug",
        "cmake-build-release",
        "site-packages",
    }
)

IGNORED_EXTS: frozenset[str] = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".obj",
        ".o",
        ".a",
        ".lib",
        ".class",
        ".pyc",
        ".pyo",
        ".jar",
        ".msi",
        ".deb",
        ".rpm",
        ".dmg",
        ".iso",
    }
)

DOC_EXTS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".txt", ".md", ".tex", ".ipynb", ".djvu"}
)
IMAGE_EXTS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
)
CODE_EXTS: frozenset[str] = frozenset(
    {
        ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
        ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sql", ".m", ".sh",
    }
)
SUPPORTED_EDU_EXTS: frozenset[str] = DOC_EXTS | IMAGE_EXTS | CODE_EXTS


@dataclass(slots=True)
class UnpackedEntry:
    rel_path: str
    filename: str
    ext: str
    size: int
    data: bytes
    is_code: bool
    is_image: bool


@dataclass(slots=True)
class UnpackResult:
    ok: bool
    reason: str = ""
    entries: list[UnpackedEntry] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    total_uncompressed: int = 0
    total_files: int = 0


def _is_symlink_info(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return bool(mode and stat.S_ISLNK(mode))


def _validate_rel_path(raw_name: str) -> tuple[bool, str]:
    """Проверяет отсутствие path-traversal (`..`), абсолютных путей, дисков и NUL."""
    if not raw_name or "\x00" in raw_name:
        return False, ""
    normalized = str(raw_name).replace("\\", "/").strip()
    if not normalized or normalized.startswith("/"):
        return False, ""
    # Windows drive prefix (e.g. C:/...)
    if len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha():
        return False, ""
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(part in {".", ".."} for part in parts):
        return False, ""
    return True, "/".join(parts)


def _should_ignore_entry(rel_path: str) -> tuple[bool, str]:
    parts = [p.lower() for p in rel_path.split("/") if p]
    if any(part in IGNORED_DIR_PARTS for part in parts[:-1]):
        return True, ""
    if any(part.startswith(".") for part in parts[:-1]):
        return True, ""
    name = parts[-1]
    ext = f".{name.rsplit('.', 1)[-1]}" if "." in name else ""
    if ext in IGNORED_EXTS:
        return True, ext
    return False, ext


def _ratio_exceeded(uncompressed: int, compressed: int, max_ratio: float) -> bool:
    if uncompressed < _RATIO_CHECK_MIN_BYTES:
        return False
    if compressed <= 0:
        return True
    return (uncompressed / compressed) > max_ratio


def _open_zip_stream(
    source: bytes | bytearray | BinaryIO | Path | str,
) -> tuple[zipfile.ZipFile, int]:
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
        return zipfile.ZipFile(io.BytesIO(raw), mode="r"), len(raw)
    if isinstance(source, (Path, str)):
        p = Path(source)
        return zipfile.ZipFile(p, mode="r"), p.stat().st_size
    pos = source.tell()
    source.seek(0, io.SEEK_END)
    size = source.tell()
    source.seek(pos)
    return zipfile.ZipFile(source, mode="r"), size


def unpack_zip(
    source: bytes | bytearray | BinaryIO | Path | str,
    *,
    max_files: int = MAX_ZIP_FILES,
    max_uncompressed_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_single_file_bytes: int = MAX_ZIP_SINGLE_FILE_BYTES,
    max_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    allowed_exts: frozenset[str] = SUPPORTED_EDU_EXTS,
) -> UnpackResult:
    """Безопасно извлекает поддерживаемые учебные файлы/код из `.zip` с защитой от zip-bomb."""
    try:
        zf, archive_size = _open_zip_stream(source)
    except (zipfile.BadZipFile, OSError, ValueError):
        return UnpackResult(ok=False, reason="bad_zip")

    with zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > max_files:
            return UnpackResult(
                ok=False,
                reason="zip_bomb_too_many_files",
                total_files=len(infos),
            )

        declared_total = sum(max(0, int(info.file_size or 0)) for info in infos)
        if declared_total > max_uncompressed_bytes:
            return UnpackResult(
                ok=False,
                reason="zip_bomb_too_large",
                total_uncompressed=declared_total,
                total_files=len(infos),
            )

        entries: list[UnpackedEntry] = []
        skipped: list[str] = []
        total_actual = 0

        for info in infos:
            if _is_symlink_info(info):
                return UnpackResult(ok=False, reason="path_traversal_symlink")
            safe, clean_rel = _validate_rel_path(info.filename)
            if not safe:
                return UnpackResult(ok=False, reason="path_traversal")

            comp_size = max(0, int(info.compress_size or 0))
            decl_size = max(0, int(info.file_size or 0))
            if decl_size > max_single_file_bytes:
                return UnpackResult(ok=False, reason="zip_bomb_single_file_too_large")
            if _ratio_exceeded(decl_size, comp_size, max_ratio):
                return UnpackResult(ok=False, reason="zip_bomb_ratio")

            ignored, ext = _should_ignore_entry(clean_rel)
            if ignored or ext not in allowed_exts:
                skipped.append(clean_rel)
                continue

            buf = io.BytesIO()
            entry_bytes = 0
            try:
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        entry_bytes += len(chunk)
                        total_actual += len(chunk)
                        if entry_bytes > max_single_file_bytes or total_actual > max_uncompressed_bytes:
                            return UnpackResult(
                                ok=False,
                                reason="zip_bomb_too_large",
                                total_uncompressed=total_actual,
                                total_files=len(infos),
                            )
                        if _ratio_exceeded(entry_bytes, comp_size, max_ratio):
                            return UnpackResult(
                                ok=False,
                                reason="zip_bomb_ratio",
                                total_uncompressed=total_actual,
                                total_files=len(infos),
                            )
                        if archive_size > 0 and _ratio_exceeded(total_actual, archive_size, max_ratio):
                            return UnpackResult(
                                ok=False,
                                reason="zip_bomb_ratio",
                                total_uncompressed=total_actual,
                                total_files=len(infos),
                            )
                        buf.write(chunk)
            except RuntimeError as exc:
                if "encrypted" in str(exc).lower() or "password" in str(exc).lower():
                    skipped.append(clean_rel)
                    continue
                return UnpackResult(ok=False, reason="bad_zip_entry")
            except (zipfile.BadZipFile, OSError, EOFError):
                return UnpackResult(ok=False, reason="bad_zip_entry")

            filename = clean_rel.rsplit("/", 1)[-1]
            entries.append(
                UnpackedEntry(
                    rel_path=clean_rel,
                    filename=filename,
                    ext=ext,
                    size=entry_bytes,
                    data=buf.getvalue(),
                    is_code=ext in CODE_EXTS,
                    is_image=ext in IMAGE_EXTS,
                )
            )

    if not entries:
        return UnpackResult(
            ok=False,
            reason="empty_or_unsupported_archive",
            skipped_files=skipped,
            total_uncompressed=total_actual,
            total_files=len(infos),
        )

    return UnpackResult(
        ok=True,
        entries=entries,
        skipped_files=skipped,
        total_uncompressed=total_actual,
        total_files=len(infos),
    )


def unpack_zip_to_dir(
    source: bytes | bytearray | BinaryIO | Path | str,
    dest_dir: Path | str,
    **kwargs: object,
) -> UnpackResult:
    """Распаковывает проверенные файлы из `.zip` в `dest_dir` с проверкой `relative_to`."""
    res = unpack_zip(source, **kwargs)  # type: ignore[arg-type]
    if not res.ok:
        return res
    root = Path(dest_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for entry in res.entries:
        target = (root / entry.rel_path).resolve()
        target.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    return res


__all__ = [
    "CODE_EXTS",
    "DOC_EXTS",
    "IGNORED_DIR_PARTS",
    "IGNORED_EXTS",
    "IMAGE_EXTS",
    "MAX_ZIP_COMPRESSION_RATIO",
    "MAX_ZIP_FILES",
    "MAX_ZIP_SINGLE_FILE_BYTES",
    "MAX_ZIP_UNCOMPRESSED_BYTES",
    "SUPPORTED_EDU_EXTS",
    "UnpackResult",
    "UnpackedEntry",
    "unpack_zip",
    "unpack_zip_to_dir",
]
