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

DOC_CONVERT_OK_RE = re.compile(
    r"(?:\bdoc_convert\b.*?\bok\b|официальный \.doc сконвертирован|\.doc\s*(?:→|->)\s*\.pdf)",
    re.IGNORECASE,
)
DOC_CONVERT_ERR_RE = re.compile(
    r"(?:\bdoc_convert\b.*?(?:error|fail|oom|timeout)|DocConversion(?:OomOrTimeout|AttemptsExceeded|Error)|\.doc конвертация не удалась)",
    re.IGNORECASE,
)
DOC_RSS_RE = re.compile(r"\brss_mb=(\d+(?:\.\d+)?)")
DOC_DUR_RE = re.compile(r"\bduration_ms=(\d+)")
DRAWING_STAMP_RE = re.compile(r"\bdrawing_stamp\b|\bdrawing_gost_stamp\b", re.IGNORECASE)
DRAWING_BOXES_RE = re.compile(r"\bboxes=(\d+)")
LLM_META_HIT_RE = re.compile(r"\bllm_meta(?:_cache)?\b.*\bHIT\b", re.IGNORECASE)
LLM_META_MISS_RE = re.compile(r"\bllm_meta(?:_cache)?\b.*\bMISS\b", re.IGNORECASE)
SUBJECT_RESOLVE_RE = re.compile(
    r"\bsubject_resolve\b.*?\b(?:mode|resolve_mode)=([a-z_]+)", re.IGNORECASE
)
SCRAPER_BP_RE = re.compile(r"\bbackpressure\s*\(", re.IGNORECASE)


def _empty_xray_events() -> dict[str, Any]:
    return {
        "doc_convert": {"ok": 0, "failed": 0, "max_rss_mb": 0.0, "max_duration_ms": 0},
        "drawing_stamp": {"events": 0, "boxes_sum": 0},
        "llm_meta_cache": {"hit": 0, "miss": 0},
        "subject_resolve": {},
        "scraper_backpressure": 0,
    }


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
        xray_events = _empty_xray_events()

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
                self._collect_worker_xray(svc, ts, msg, seen, xray_events)
            elif svc == "scraper" and SCRAPER_BP_RE.search(msg):
                bp_key = ("bp", svc, ts, msg[:160])
                if bp_key not in seen:
                    seen.add(bp_key)
                    xray_events["scraper_backpressure"] += 1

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
            "xray_events": xray_events,
        }

    @staticmethod
    def _collect_worker_xray(
        svc: str,
        ts: str,
        msg: str,
        seen: set[tuple[str, str, str]],
        xray_events: dict[str, Any],
    ) -> None:
        doc_ok = DOC_CONVERT_OK_RE.search(msg)
        doc_err = DOC_CONVERT_ERR_RE.search(msg)
        if doc_ok or doc_err:
            dkey = ("doc", svc, ts, msg[:160])
            if dkey not in seen:
                seen.add(dkey)
                dc = xray_events["doc_convert"]
                if doc_err:
                    dc["failed"] += 1
                else:
                    dc["ok"] += 1
                rss_m = DOC_RSS_RE.search(msg)
                if rss_m:
                    dc["max_rss_mb"] = max(dc["max_rss_mb"], float(rss_m.group(1)))
                dur_m = DOC_DUR_RE.search(msg)
                if dur_m:
                    dc["max_duration_ms"] = max(dc["max_duration_ms"], int(dur_m.group(1)))

        if DRAWING_STAMP_RE.search(msg):
            ds_key = ("draw", svc, ts, msg[:160])
            if ds_key not in seen:
                seen.add(ds_key)
                xray_events["drawing_stamp"]["events"] += 1
                bm = DRAWING_BOXES_RE.search(msg)
                if bm:
                    xray_events["drawing_stamp"]["boxes_sum"] += int(bm.group(1))

        if LLM_META_HIT_RE.search(msg) or LLM_META_MISS_RE.search(msg):
            lm_key = ("llm_meta", svc, ts, msg[:160])
            if lm_key not in seen:
                seen.add(lm_key)
                if LLM_META_HIT_RE.search(msg):
                    xray_events["llm_meta_cache"]["hit"] += 1
                else:
                    xray_events["llm_meta_cache"]["miss"] += 1

        sr_m = SUBJECT_RESOLVE_RE.search(msg)
        if sr_m:
            sr_key = ("subj", svc, ts, msg[:160])
            if sr_key not in seen:
                seen.add(sr_key)
                mode = sr_m.group(1).lower()
                sr_map = xray_events["subject_resolve"]
                sr_map[mode] = int(sr_map.get(mode, 0)) + 1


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
            "xray_events": _empty_xray_events(),
        }
    return LogClassifier().analyze_output(out, seen, groups)
