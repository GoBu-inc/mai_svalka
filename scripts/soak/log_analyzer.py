"""Анализатор логов 12 контейнеров + извлечение телеметрии `redactions=` (Трек C / F.6)."""
from __future__ import annotations

import re
from typing import Any

from .shell_clients import compose_cmd

ERROR_PATTERNS = (
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"\bCRITICAL\b"),
    re.compile(r"\bERROR\b"),
    re.compile(r"PermissionError"),
    re.compile(r"AuthKeyDuplicated"),
    re.compile(r"HTTP 500\b|\bstatus[=: ]?500\b|\b500 Internal Server Error\b"),
    re.compile(r"TimeoutError|ReadTimeout|ConnectTimeout|Timed out|timed out"),
    re.compile(r"SSLError|CERTIFICATE_VERIFY_FAILED|certificate verify failed|\bSSL: "),
)
WARN_PATTERNS = (
    re.compile(r"\bWARNING\b"),
    re.compile(r"FloodWait"),
    re.compile(r"\b429\b"),
    re.compile(r"\bSSL\b"),
    re.compile(r"\b[Tt]imeout\b"),
)

LOG_LINE_RE = re.compile(r"^(?P<svc>[A-Za-z0-9_.-]+)\s+\|\s?(?P<rest>.*)$")
TS_PREFIX_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\s?(?P<msg>.*)$"
)
REDACTIONS_RE = re.compile(r"\bredactions=([1-9]\d*)")
AUTH_KEY_DUP_RE = re.compile(r"AuthKeyDuplicated")


def log_signature(message: str) -> str:
    """Нормализованная сигнатура строки лога (без id/чисел/таймстампов)."""
    text = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\s]*", "<ts>", message)
    text = re.sub(r"\b[0-9a-fA-F]{8,}\b", "<hex>", text)
    text = re.sub(r"\d+(?:\.\d+)?", "N", text)
    text = re.sub(r"\s+", " ", text).strip()
    return (text or message.strip())[:140]


def classify_log_line(message: str) -> str:
    """`error` | `warn` | `''` по словарю паттернов.

    Явные уровни (`Traceback/CRITICAL/ERROR/PermissionError/AuthKeyDuplicated`)
    приоритетнее всего; строка с явным `WARNING` (даже с `ReadTimeout`/`429`)
    считается предупреждением, а не ошибкой.
    """
    for pattern in ERROR_PATTERNS[:5]:
        if pattern.search(message):
            return "error"
    if WARN_PATTERNS[0].search(message):
        return "warn"
    for pattern in ERROR_PATTERNS[5:]:
        if pattern.search(message):
            return "error"
    for pattern in WARN_PATTERNS[1:]:
        if pattern.search(message):
            return "warn"
    return ""


class LogClassifier:
    """Разбор потока логов compose-сервисов с дедупом, группировкой и счётчиком редакций."""

    def analyze_output(
        self,
        raw_out: str,
        seen: set[tuple[str, str, str]],
        groups: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        counts = {"errors": 0, "warnings": 0}
        samples: list[dict[str, str]] = []
        redactions_events = 0
        redactions_sum = 0
        auth_key_duplicated = False

        for line in (raw_out or "").splitlines():
            match = LOG_LINE_RE.match(line)
            if not match:
                continue
            svc = re.sub(r"-\d+$", "", match.group("svc").strip())
            rest = match.group("rest")
            ts_match = TS_PREFIX_RE.match(rest)
            ts = ts_match.group("ts") if ts_match else ""
            msg = ts_match.group("msg") if ts_match else rest
            if not msg.strip():
                continue

            if svc in ("worker", "worker-bulk"):
                red_match = REDACTIONS_RE.search(msg)
                if red_match:
                    red_key = ("red", svc, ts, msg[:160])
                    if red_key not in seen:
                        seen.add(red_key)
                        redactions_events += 1
                        redactions_sum += int(red_match.group(1))

            if AUTH_KEY_DUP_RE.search(msg):
                auth_key_duplicated = True

            severity = classify_log_line(msg)
            if not severity:
                continue
            seen_key = (svc, ts, msg[:200])
            if seen_key in seen:
                continue
            seen.add(seen_key)
            if len(seen) > 80000:
                seen.clear()
                seen.add(seen_key)
            counts["errors" if severity == "error" else "warnings"] += 1
            sig = log_signature(msg)
            key = "%s|%s|%s" % (svc, severity, sig)
            group = groups.get(key)
            if group is None:
                group = {
                    "service": svc, "severity": severity, "signature": sig,
                    "count": 0, "first_ts": ts, "last_ts": ts,
                    "sample": msg.strip()[:300],
                }
                groups[key] = group
            if ts and (not group.get("first_ts") or ts < group["first_ts"]):
                group["first_ts"] = ts
            if ts and (not group.get("last_ts") or ts > group["last_ts"]):
                group["last_ts"] = ts
            group["count"] = int(group.get("count") or 0) + 1
            if len(samples) < 8:
                samples.append({
                    "service": svc, "severity": severity, "signature": sig,
                    "sample": msg.strip()[:200],
                })

        redactions_avg = round(redactions_sum / redactions_events, 2) if redactions_events else 0.0
        return {
            "errors": counts["errors"],
            "warnings": counts["warnings"],
            "samples": samples,
            "groups_total": len(groups),
            "redactions_events": redactions_events,
            "redactions_sum": redactions_sum,
            "redactions_avg": redactions_avg,
            "auth_key_duplicated": auth_key_duplicated,
        }


def collect_logs(
    compose_dir,
    since_minutes: int,
    seen: set[tuple[str, str, str]],
    groups: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Дельта логов всех сервисов; обновляет `groups` и возвращает счётчики окна."""
    since_arg = "%dm" % max(1, int(since_minutes))
    rc, out, err = compose_cmd(
        compose_dir, "logs", "--since", since_arg, "--no-color", "--timestamps", timeout=180
    )
    if rc != 0 and not out:
        return {
            "error": (err or "docker compose logs failed")[:300],
            "errors": 0,
            "warnings": 0,
            "samples": [],
            "groups_total": len(groups),
            "redactions_events": 0,
            "redactions_sum": 0,
            "redactions_avg": 0.0,
            "auth_key_duplicated": False,
        }
    return LogClassifier().analyze_output(out, seen, groups)
