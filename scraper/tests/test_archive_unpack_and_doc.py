"""Тесты безопасной распаковки `.zip` (`archive_unpack`) и допуска legacy `.doc` в `github_scoring`."""
from __future__ import annotations

import io
import struct
import tracemalloc
import zipfile
from pathlib import Path

from scraper.adapters.github_scoring import legacy_doc_text, read_source_text
from scraper.extract.archive_unpack import (
    MAX_ZIP_FILES,
    unpack_zip,
    unpack_zip_to_dir,
)


def _zip_bytes(items: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for name, data in items.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_legacy_doc_does_not_raise_on_binary_ole() -> None:
    ole_stub = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00\x00\x20\x00\x31\x00\x32\x00" * 100
    assert legacy_doc_text(ole_stub) == ""
    assert read_source_text(ole_stub, ".doc") == ""

    readable = "Лабораторная работа по физике и математике МАИ".encode("utf-16-le")
    assert "Лабораторная работа" in legacy_doc_text(readable)


def test_archive_unpack_extracts_supported_and_ignores_junk(tmp_path: Path) -> None:
    raw = _zip_bytes(
        {
            "lab1/main.py": b"def solve(x):\n    return x * 2\n",
            "lab1/report.pdf": b"%PDF-1.4\nhello",
            "lab1/__pycache__/main.cpython-312.pyc": b"\x00\x01",
            "lab1/tool.exe": b"MZ\x90\x00",
            "notes.txt": "Конспект лекций".encode("utf-8"),
        }
    )
    res = unpack_zip(raw)
    assert res.ok is True
    paths = [e.rel_path for e in res.entries]
    assert paths == ["lab1/main.py", "lab1/report.pdf", "notes.txt"]
    assert res.entries[0].is_code is True
    assert res.entries[1].is_code is False
    assert "lab1/tool.exe" in res.skipped_files

    out_dir = tmp_path / "out"
    res2 = unpack_zip_to_dir(raw, out_dir)
    assert res2.ok is True
    assert (out_dir / "lab1" / "main.py").is_file()
    assert not (out_dir / "lab1" / "tool.exe").exists()


def test_archive_unpack_blocks_path_traversal() -> None:
    for bad_name in ("../../evil.py", "/etc/passwd", "C:\\Windows\\evil.txt", "a/../b.py"):
        raw = _zip_bytes({bad_name: b"print(1)\n"})
        res = unpack_zip(raw)
        assert res.ok is False
        assert res.reason == "path_traversal"


def test_archive_unpack_blocks_too_many_files() -> None:
    items = {f"f_{i:02d}.txt": b"ok" for i in range(MAX_ZIP_FILES + 1)}
    res = unpack_zip(_zip_bytes(items))
    assert res.ok is False
    assert res.reason == "zip_bomb_too_many_files"


def test_archive_unpack_blocks_compression_ratio_and_spoofed_size() -> None:
    # Высокий коэффициент сжатия (> 50)
    bomb = _zip_bytes({"bomb.txt": b"A" * (1024 * 1024)})
    res = unpack_zip(bomb)
    assert res.ok is False
    assert res.reason == "zip_bomb_ratio"

    # Подменённый заголовок file_size (20 МБ -> заявлено 500 Б): память ограничена и отказ.
    big = bytearray(_zip_bytes({"spoof.txt": b"B" * (20 * 1024 * 1024)}))
    struct.pack_into("<I", big, big.find(b"PK\x03\x04") + 22, 500)
    struct.pack_into("<I", big, big.rfind(b"PK\x01\x02") + 24, 500)
    tracemalloc.start()
    try:
        res_spoof = unpack_zip(bytes(big))
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert res_spoof.ok is False
    assert res_spoof.reason in {"zip_bomb_ratio", "zip_bomb_too_large", "bad_zip_entry"}
    assert peak < 5 * 1024 * 1024
