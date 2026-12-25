#!/usr/bin/env python3
"""PreToolUse предохранитель для run_command в режиме Antigravity Turbo.

Читает JSON-payload из stdin (поддерживает нативный формат Antigravity IDE
toolCall.args.CommandLine, а также tool_input.command / command / CommandLine).
При обнаружении опасной команды выводит в stdout UTF-8 JSON
{"decision": "deny", "reason": "..."} с кодом возврата 0 (контракт Antigravity
PreToolUse: ненулевой exit code трактуется как ошибка хука и fail-open).
При разрешении возвращает {} и exit 0.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from typing import Iterable

# Безопасные шаблоны окружения, которые всегда разрешены для чтения/проверки.
_SAFE_ENV_EXAMPLE_RE = re.compile(
    r"(?<![\w.-])(?:[\w./\\:~$-]*[\\/])?\.env(?:\.prod)?\.example(?![\w.-])",
    re.IGNORECASE,
)

# Прод-секреты (.env.prod, .env.prod.local и т.д., после маскировки .env.prod.example).
_ENV_PROD_RE = re.compile(
    r"(?<![\w-])\.env\.prod(?:\.[\w.-]+)?(?![\w-])",
    re.IGNORECASE,
)

# Файлы сессий Telethon (*.session, *.session-journal, *.session-*, *.session.sqlite).
_SESSION_FILE_RE = re.compile(
    r"(?:[\w./\\:*~$-]*[\\/][\w.*-]*|[\w*-]+)\.session"
    r"(?:-journal|-wal|-shm|\.sqlite|-[\w.-]+)?(?=$|[\s\"'`,;):\]])",
    re.IGNORECASE,
)

# Обращение к локальному .env / .env.local (после маскировки .env.example).
_DOTENV_TOKEN_RE = re.compile(
    r"(?<![\w-])\.env(?:\.local)?(?![\w.-])",
    re.IGNORECASE,
)

# Команды и конструкции чтения/печати/дампа/модификации секретного файла .env.
_DOTENV_ACCESS_CMD_RE = re.compile(
    r"(?:^|[\s(&\"'])"
    r"(?:cat|get-content|gc|type|more|less|head|tail|bat|nl|od|xxd|hexdump|strings|"
    r"base64|certutil|select-string|sls|grep|egrep|fgrep|rg|ripgrep|findstr|awk|sed|"
    r"cut|sort|uniq|cp|copy|copy-item|cpi|scp|curl|set-content|sc|add-content|ac|"
    r"out-file|tee|source)\b",
    re.IGNORECASE,
)

_DOTENV_INLINE_READ_RE = re.compile(
    r"(?:open|read_text|read_bytes|readfile|readfilesync|readalltext|readalllines|"
    r"readallbytes|dotenv_values|load_dotenv)\s*\("
    r"|[<>]\s*[\"']?(?:[\w./\\:~$-]*[\\/])?\.env(?:\.local)?(?![\w.-])"
    r"|\$\{\s*\.env\s*\}"
    r"|^\.\s+\S*\.env(?:\.local)?\b",
    re.IGNORECASE,
)

# Docker Compose down с удалением томов (-v / --volumes).
_COMPOSE_DOWN_VOLUMES_RE = re.compile(
    r"(?:^|[\s(&])docker(?:\.exe)?(?:\s+compose|-compose(?:\.exe)?)\b"
    r".*\bdown\b.*(?:(?<!\S)-(?!-)[a-z]*v[a-z]*(?=\s|$)|--volumes(?=\s|=|$))",
    re.IGNORECASE,
)

# Удаление Docker-томов напрямую.
_DOCKER_VOLUME_DESTROY_RE = re.compile(
    r"(?:^|[\s(&])docker(?:\.exe)?\b.*\bvolume\s+(?:rm|remove|prune)\b",
    re.IGNORECASE,
)

_DOCKER_SYSTEM_PRUNE_VOLUMES_RE = re.compile(
    r"(?:^|[\s(&])docker(?:\.exe)?\b.*\bsystem\s+prune\b.*--volumes(?=\s|=|$)",
    re.IGNORECASE,
)

# Глобальные опции git, принимающие отдельный следующий аргумент.
_GIT_OPTS_WITH_VALUE = frozenset(
    {
        "-c",
        "-C",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--exec-path",
        "--super-prefix",
        "--config-env",
    }
)

# Прозрачные префиксы команд в шелле.
_TRANSPARENT_WRAPPERS = frozenset(
    {"&", "(", "sudo", "env", "command", "nohup", "wsl", "wsl.exe"}
)

# Вложенные интерпретаторы шелла для распаковки строкового аргумента команды.
_SHELL_BINARIES = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
    }
)

_SHELL_CMD_FLAGS = frozenset(
    {"-c", "/c", "/k", "-command", "-cmd"}
)

# Имена критических директорий и named volumes проекта.
_PROTECTED_TARGET_NAMES = frozenset(
    {
        ".git",
        ".agents",
        "mai_svalka",
        "pgdata",
        "miniodata",
        "mai_svalka_hf_cache",
        "hf_cache",
        "tg_staging",
        "prod_pgdata",
        "prod_miniodata",
        "prod_hf_cache",
    }
)

_PROTECTED_EXACT_PATHS = frozenset(
    {
        "/",
        "/*",
        "~",
        "~/*",
        ".",
        "./*",
        "..",
        "../*",
        "*",
        "$home",
        "${home}",
        "$env:userprofile",
        "%userprofile%",
        "c:/dev",
        "c:/dev/mai_svalka",
        "c:/dev/mai_svalka/*",
        "/mnt/c/dev",
        "/mnt/c/dev/mai_svalka",
        "/mnt/c/dev/mai_svalka/*",
        "/var/lib/postgresql",
        "/var/lib/postgresql/data",
        "/root/.cache/huggingface",
        "/data",
        "/staging",
    }
)

_DRIVE_ROOT_RE = re.compile(
    r"^(?:[a-z]:(?:/\*?)?|/(?:mnt/)?[a-z](?:/\*?)?)$",
    re.IGNORECASE,
)


def extract_command(payload: object) -> str:
    """Извлекает строку команды из stdin JSON-payload разных форматов."""
    if not isinstance(payload, dict):
        return ""

    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        args = tool_call.get("args")
        if isinstance(args, dict):
            for key in ("CommandLine", "command", "cmd"):
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    return val

    for container_key in ("tool_input", "toolInput"):
        ti = payload.get(container_key)
        if isinstance(ti, dict):
            for key in ("CommandLine", "command", "cmd"):
                val = ti.get(key)
                if isinstance(val, str) and val.strip():
                    return val

    for key in ("CommandLine", "command", "cmd"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val

    return ""


def _strip_quotes(token: str) -> str:
    tok = token.strip()
    if len(tok) >= 2 and ((tok[0] == tok[-1] == '"') or (tok[0] == tok[-1] == "'")):
        return tok[1:-1]
    return tok


def _tokenize(segment: str) -> list[str]:
    try:
        raw_tokens = shlex.split(segment, posix=False)
    except ValueError:
        raw_tokens = segment.split()
    return [_strip_quotes(t) for t in raw_tokens if _strip_quotes(t)]


def _split_with_escape_policy(normalized: str, *, backslash_escapes_quote: bool) -> tuple[list[str], bool]:
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(normalized)

    while i < n:
        ch = normalized[i]
        if (
            backslash_escapes_quote
            and ch == "\\"
            and not in_single
            and i + 1 < n
            and normalized[i + 1] in ('"', "\\")
        ):
            buf.append(ch)
            buf.append(normalized[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue

        if not in_single and not in_double:
            if ch in (";", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 1
                continue
            if ch == "&" and i + 1 < n and normalized[i + 1] == "&":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 2
                continue
            if ch == "|":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf.clear()
                i += 2 if (i + 1 < n and normalized[i + 1] == "|") else 1
                continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    balanced = not in_single and not in_double
    return segments, balanced


def split_shell_chain(command: str) -> list[str]:
    """Делит команду на сегменты по ;, |, ||, && и переводам строк вне кавычек."""
    normalized = command.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[\\`]\n", " ", normalized)

    segments, balanced = _split_with_escape_policy(normalized, backslash_escapes_quote=True)
    if not balanced:
        # В PowerShell путь вида "C:\" заканчивается на \ перед закрывающей кавычкой.
        ps_segments, _ = _split_with_escape_policy(normalized, backslash_escapes_quote=False)
        for seg in ps_segments:
            if seg not in segments:
                segments.append(seg)
    return segments


def _iter_all_segments(command: str, depth: int = 0) -> Iterable[str]:
    """Итерирует все сегменты цепочки, раскрывая cmd /c, powershell -c, sh -c и $(...)."""
    if depth > 3:
        return
    for seg in split_shell_chain(command):
        yield seg
        # Распаковка подоболочек $(...)
        for sub in re.findall(r"\$\(([^()]+)\)", seg):
            yield from _iter_all_segments(sub, depth + 1)

        tokens = _tokenize(seg)
        idx = _skip_wrappers(tokens)
        if idx >= len(tokens):
            continue
        exe = os.path.basename(tokens[idx].replace("\\", "/")).lower()
        if exe in _SHELL_BINARIES:
            for j in range(idx + 1, len(tokens) - 1):
                if tokens[j].lower() in _SHELL_CMD_FLAGS:
                    nested_cmd = " ".join(tokens[j + 1 :])
                    yield from _iter_all_segments(nested_cmd, depth + 1)
                    break


def _skip_wrappers(tokens: list[str]) -> int:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        low = tok.lower()
        if low in _TRANSPARENT_WRAPPERS:
            idx += 1
            continue
        # Присваивание окружения KEY=VAL перед командой
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        break
    return idx


def _check_git_segment(tokens: list[str]) -> str | None:
    idx = _skip_wrappers(tokens)
    if idx >= len(tokens):
        return None
    exe = os.path.basename(tokens[idx].replace("\\", "/")).lower()
    if exe not in ("git", "git.exe"):
        return None

    idx += 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in _GIT_OPTS_WITH_VALUE:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        break

    if idx >= len(tokens):
        return None

    subcmd = tokens[idx].lower()
    rest = [t.lower() for t in tokens[idx + 1 :]]

    if subcmd == "commit":
        return "Git строго read-only: прямой вызов 'git commit' запрещён (коммиты делает только пользователь)."
    if subcmd == "push":
        return "Git строго read-only: прямой вызов 'git push' запрещён."
    if subcmd == "clean":
        return "Git строго read-only: прямой вызов 'git clean' запрещён."
    if subcmd == "reset" and any(t == "--hard" or t.startswith("--hard=") for t in rest):
        return "Git строго read-only: прямой вызов 'git reset --hard' запрещён."
    return None


def _is_dangerous_delete_target(raw_target: str) -> bool:
    t = _strip_quotes(raw_target).strip().replace("\\", "/")
    if not t:
        return False
    low = t.lower()
    if low in _PROTECTED_EXACT_PATHS:
        return True
    trimmed = low.rstrip("/") if low != "/" else "/"
    if trimmed in _PROTECTED_EXACT_PATHS:
        return True
    if _DRIVE_ROOT_RE.match(low) or _DRIVE_ROOT_RE.match(trimmed):
        return True

    # Домашняя папка пользователя Windows/Unix
    if re.match(r"^(?:c:/users/[^/]+|/home/[^/]+|/root)(?:/\*?)?$", low):
        return True

    base = os.path.basename(trimmed)
    if base in _PROTECTED_TARGET_NAMES:
        return True
    return False


def _check_destructive_delete(tokens: list[str]) -> str | None:
    idx = _skip_wrappers(tokens)
    if idx >= len(tokens):
        return None
    exe = os.path.basename(tokens[idx].replace("\\", "/")).lower()
    args = tokens[idx + 1 :]

    # 1. Unix rm
    if exe in ("rm", "rm.exe"):
        has_recursive = False
        targets: list[str] = []
        after_double_dash = False
        for arg in args:
            low = arg.lower()
            if not after_double_dash and arg == "--":
                after_double_dash = True
                continue
            if not after_double_dash and low == "--no-preserve-root":
                return "Запрещено разрушительное удаление ('rm --no-preserve-root')."
            if not after_double_dash and arg.startswith("-"):
                if low == "--recursive" or (not arg.startswith("--") and "r" in low[1:]):
                    has_recursive = True
                continue
            targets.append(arg)

        for target in targets:
            norm = target.strip().replace("\\", "/")
            if norm in ("/", "/*", "~", "~/", "~/*") or (has_recursive and _is_dangerous_delete_target(target)):
                return (
                    f"Запрещено разрушительное удаление критического пути '{target}' "
                    "(корень, домашняя директория, репозиторий или тома данных)."
                )

    # 2. PowerShell Remove-Item и алиасы / CMD rmdir
    if exe in ("remove-item", "ri", "rmdir", "rd", "del", "erase"):
        has_recurse = any(
            a.lower() in ("-recurse", "-rec", "-r", "/s")
            or a.lower().startswith("-recurse:")
            for a in args
        )
        targets = []
        skip_next = False
        path_next = False
        for arg in args:
            low = arg.lower()
            if skip_next:
                skip_next = False
                continue
            if path_next:
                path_next = False
                targets.extend(p for p in arg.split(",") if p.strip())
                continue
            if low in ("-path", "-literalpath"):
                path_next = True
                continue
            if low in ("-filter", "-include", "-exclude", "-stream"):
                skip_next = True
                continue
            if arg.startswith("-") or (exe in ("rmdir", "rd", "del", "erase") and arg.startswith("/")):
                continue
            targets.extend(p for p in arg.split(",") if p.strip())

        if has_recurse:
            for target in targets:
                if _is_dangerous_delete_target(target):
                    return (
                        f"Запрещено рекурсивное удаление критического пути '{target}' "
                        "(корень, домашняя директория, репозиторий или тома данных)."
                    )

    return None


def _check_secrets_access(seg_norm: str) -> str | None:
    # Сначала вырезаем разрешённые шаблоны .env.example и .env.prod.example.
    masked = _SAFE_ENV_EXAMPLE_RE.sub("__SAFE_ENV_EXAMPLE__", seg_norm)

    if _ENV_PROD_RE.search(masked):
        return "Доступ к прод-секретам (.env.prod) строго запрещён правилами проекта."

    for match in _SESSION_FILE_RE.finditer(masked):
        matched_text = match.group(0)
        # Не блокируем чистый Python-импорт вида 'from sqlalchemy.orm.session import ...'
        prefix = masked[: match.start()].rstrip()
        is_pure_dotted = bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$", matched_text))
        if is_pure_dotted and prefix.count(".") >= 0 and re.search(r"\b(?:from|import)$", prefix):
            if matched_text.count(".") >= 2:
                continue
        return "Доступ к файлам сессий Telegram (*.session / *.session-journal) строго запрещён."

    if _DOTENV_TOKEN_RE.search(masked):
        if _DOTENV_ACCESS_CMD_RE.search(masked) or _DOTENV_INLINE_READ_RE.search(masked):
            return (
                "Чтение, печать или модификация файла секретов .env запрещены "
                "(разрешены только .env.example и .env.prod.example)."
            )

    return None


def evaluate_command(command: str) -> str | None:
    """Проверяет команду. Возвращает причину отказа (str) или None, если команда безопасна."""
    if not command or not command.strip():
        return None

    for seg in _iter_all_segments(command):
        seg_norm = re.sub(r"\s+", " ", seg).strip()
        if not seg_norm:
            continue

        if _COMPOSE_DOWN_VOLUMES_RE.search(seg_norm):
            return (
                "Запрещена команда 'docker compose down -v / --volumes': "
                "удаление named volumes (mai_svalka_hf_cache, pgdata, miniodata) строго запрещено."
            )

        if _DOCKER_VOLUME_DESTROY_RE.search(seg_norm) or _DOCKER_SYSTEM_PRUNE_VOLUMES_RE.search(seg_norm):
            return (
                "Запрещено удаление или очистка Docker-томов "
                "('docker volume rm/prune', 'docker system prune --volumes')."
            )

        tokens = _tokenize(seg_norm)

        git_reason = _check_git_segment(tokens)
        if git_reason:
            return git_reason

        delete_reason = _check_destructive_delete(tokens)
        if delete_reason:
            return delete_reason

        secret_reason = _check_secrets_access(seg_norm)
        if secret_reason:
            return secret_reason

    return None


def _write_json_stdout(obj: dict[str, object]) -> None:
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main() -> int:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    if not raw:
        _write_json_stdout({})
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        _write_json_stdout({})
        return 0

    command = extract_command(payload)
    deny_reason = evaluate_command(command)
    if deny_reason:
        _write_json_stdout({"decision": "deny", "reason": deny_reason})
        return 0

    _write_json_stdout({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
