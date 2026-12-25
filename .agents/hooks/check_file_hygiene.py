#!/usr/bin/env python3
"""PostToolUse проверка гигиены текстовых файлов после write_file / edit_file.

Проверяет для текстовых файлов проекта:
- отсутствие UTF-8/UTF-16 BOM;
- отсутствие символов возврата каретки CR/CRLF (CR=0, строго LF);
- синтаксис Python через ast.parse() (без создания .pyc);
- синтаксис JSON через json.loads().

Контракт Antigravity PostToolUse:
- при успехе: {} на stdout и exit 0;
- при нарушении: {"overwriteResult": "..."} на stdout и exit 0, чтобы агент
  немедленно увидел сообщение об ошибке в результате write_file/edit_file и исправил файл.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys

_IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        ".vite",
        ".pytest_cache",
    }
)

_IGNORED_EXTENSIONS = frozenset(
    {
        ".png",
        ".webp",
        ".pdf",
        ".ico",
        ".woff2",
        ".woff",
        ".ttf",
        ".eot",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".svgz",
        ".zip",
        ".gz",
        ".tar",
        ".7z",
        ".lock",
        ".pyc",
        ".pyo",
        ".pyd",
        ".so",
        ".dll",
        ".exe",
        ".sqlite",
        ".db",
        ".dump",
        ".bin",
    }
)

_TEXT_EXTENSIONS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".json",
        ".yml",
        ".yaml",
        ".md",
        ".sh",
        ".ini",
        ".toml",
        ".cfg",
        ".css",
        ".html",
        ".sql",
    }
)

_EXACT_TEXT_NAMES = frozenset(
    {
        "Caddyfile",
        "Makefile",
        ".gitignore",
        ".dockerignore",
        ".env.example",
        ".env.prod.example",
    }
)


def extract_file_path(payload: object) -> str:
    """Извлекает путь файла из stdin JSON-payload для write_file / edit_file."""
    if not isinstance(payload, dict):
        return ""

    path_keys = ("Path", "path", "file_path", "filePath", "TargetFile", "target_file")

    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        args = tool_call.get("args")
        if isinstance(args, dict):
            for key in path_keys:
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

    for container_key in ("tool_input", "toolInput"):
        ti = payload.get(container_key)
        if isinstance(ti, dict):
            for key in path_keys:
                val = ti.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

    for key in path_keys:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    return ""


def resolve_target_path(raw_path: str, payload: dict[str, object]) -> Path:
    p = Path(raw_path)
    if p.is_absolute():
        return p

    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd) / p

    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str):
        return Path(workspaces[0]) / p

    return Path.cwd() / p


def should_check_file(path: Path) -> bool:
    """Возвращает True, если файл относится к проверяемым текстовым файлам проекта."""
    parts = {part.lower() for part in path.parts}
    if parts & {d.lower() for d in _IGNORED_DIRS}:
        return False

    name = path.name
    suffix_low = path.suffix.lower()

    if name in _EXACT_TEXT_NAMES or name.startswith("Dockerfile") or name.startswith("Caddyfile"):
        return True

    if name.endswith(".env.example") or name.endswith(".prod.example"):
        return True

    if suffix_low in _IGNORED_EXTENSIONS:
        return False

    return suffix_low in _TEXT_EXTENSIONS


def check_file(path: str | os.PathLike[str]) -> list[str]:
    """Проверяет один файл. Возвращает список найденных проблем (пустой, если файл чист)."""
    target = Path(path)
    if not target.is_file():
        return []
    if not should_check_file(target):
        return []

    try:
        raw = target.read_bytes()
    except OSError as exc:
        return [f"не удалось прочитать файл: {exc}"]

    issues: list[str] = []

    has_utf8_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_utf8_bom:
        issues.append("обнаружен UTF-8 BOM (b'\\xef\\xbb\\xbf'); требуется строго UTF-8 без BOM")
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        issues.append("обнаружен UTF-16 BOM; требуется строго UTF-8 без BOM")
        return issues

    cr_count = raw.count(b"\r")
    if cr_count > 0:
        crlf_count = raw.count(b"\r\n")
        issues.append(
            f"обнаружены символы возврата каретки (CR={cr_count}, CRLF={crlf_count}); "
            "требуется строго LF (CR=0)"
        )

    body_bytes = raw[3:] if has_utf8_bom else raw
    try:
        source_text = body_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        issues.append(f"ошибка декодирования UTF-8: {exc}")
        return issues

    suffix_low = target.suffix.lower()
    if suffix_low == ".py":
        try:
            ast.parse(source_text, filename=str(target))
        except SyntaxError as exc:
            loc = f"строка {exc.lineno}" + (f", кол. {exc.offset}" if exc.offset else "")
            issues.append(f"Python SyntaxError ({loc}): {exc.msg}")
    elif suffix_low == ".json":
        try:
            json.loads(source_text)
        except json.JSONDecodeError as exc:
            issues.append(f"JSONDecodeError (строка {exc.lineno}, кол. {exc.colno}): {exc.msg}")

    return issues


def _write_json_stdout(obj: dict[str, object]) -> None:
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    # Опциональный прямой CLI-режим: python check_file_hygiene.py <file1> [file2 ...]
    if args:
        failed = False
        for raw_arg in args:
            problems = check_file(raw_arg)
            if problems:
                failed = True
                msg = f"[check_file_hygiene] {raw_arg}: " + "; ".join(problems)
                sys.stderr.buffer.write((msg + "\n").encode("utf-8"))
        return 1 if failed else 0

    raw_stdin = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    if not raw_stdin:
        _write_json_stdout({})
        return 0

    try:
        payload = json.loads(raw_stdin)
    except json.JSONDecodeError:
        _write_json_stdout({})
        return 0

    if not isinstance(payload, dict):
        _write_json_stdout({})
        return 0

    # Если сам инструмент write_file / edit_file завершился ошибкой — не скрываем её.
    tool_error = payload.get("error")
    if isinstance(tool_error, str) and tool_error.strip():
        _write_json_stdout({})
        return 0

    raw_path = extract_file_path(payload)
    if not raw_path:
        _write_json_stdout({})
        return 0

    target_path = resolve_target_path(raw_path, payload)
    issues = check_file(target_path)
    if not issues:
        _write_json_stdout({})
        return 0

    report = (
        f"[check_file_hygiene] ОШИБКА ГИГИЕНЫ ФАЙЛА '{raw_path}': "
        + "; ".join(issues)
        + ". Немедленно исправь файл (строго UTF-8 без BOM, окончания строк LF, валидный синтаксис)."
    )
    _write_json_stdout({"overwriteResult": report})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
