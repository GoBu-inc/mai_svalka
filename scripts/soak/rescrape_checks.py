"""Проверки режима `--rescrape-soak`: 48h бюджет LLM, триггеры алертов и TG-уведомления."""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .shell_clients import parse_iso
from .xray_anomalies import MIN_RATIO_SAMPLE_SIZE, evaluate_xray_anomalies


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


class RescrapeBudgetTracker:
    """Многодневный учёт `llm_budget:{YYYY-MM-DD}:*` через границу 00:00 МСК."""

    def __init__(self, yuan_to_rub: float = 12.0) -> None:
        self.yuan_to_rub = float(yuan_to_rub) if yuan_to_rub > 0 else 12.0
        self.days: dict[str, dict[str, Any]] = {}
        self.last_day: str = ""

    def record_redis_snapshot(self, redis_snap: dict[str, Any] | None) -> None:
        if not isinstance(redis_snap, dict) or redis_snap.get("error"):
            return
        day = str(redis_snap.get("day_msk") or "").strip()
        if not day:
            return
        quotas = redis_snap.get("quotas") or {}
        if not isinstance(quotas, dict):
            return
        entry = self.days.setdefault(
            day,
            {"yuan": 0.0, "live_yuan": 0.0, "text_calls": 0, "vision_calls": 0, "live_calls": 0},
        )
        entry["yuan"] = max(entry["yuan"], _to_float(quotas.get("yuan")))
        entry["live_yuan"] = max(entry["live_yuan"], _to_float(quotas.get("live_yuan")))
        entry["text_calls"] = max(entry["text_calls"], _to_int(quotas.get("text_calls")))
        entry["vision_calls"] = max(entry["vision_calls"], _to_int(quotas.get("vision_calls")))
        entry["live_calls"] = max(entry["live_calls"], _to_int(quotas.get("live_calls")))
        self.last_day = day

    @classmethod
    def from_snapshots(
        cls,
        baseline: dict[str, Any] | None,
        ticks: list[dict[str, Any]] | None,
        *,
        yuan_to_rub: float = 12.0,
    ) -> "RescrapeBudgetTracker":
        tracker = cls(yuan_to_rub=yuan_to_rub)
        for snap in [baseline] + list(ticks or []):
            if isinstance(snap, dict):
                tracker.record_redis_snapshot(snap.get("redis"))
        return tracker

    def summary(self) -> dict[str, Any]:
        by_day: dict[str, dict[str, Any]] = {}
        total_yuan = 0.0
        total_live_yuan = 0.0
        total_text = 0
        total_vision = 0
        total_live_calls = 0
        for day in sorted(self.days.keys()):
            d = self.days[day]
            day_yuan = round(d["yuan"], 6)
            day_live = round(d["live_yuan"], 6)
            by_day[day] = {
                "yuan": day_yuan,
                "live_yuan": day_live,
                "rub": round((day_yuan + day_live) * self.yuan_to_rub, 2),
                "text_calls": d["text_calls"],
                "vision_calls": d["vision_calls"],
                "live_calls": d["live_calls"],
            }
            total_yuan += d["yuan"]
            total_live_yuan += d["live_yuan"]
            total_text += d["text_calls"]
            total_vision += d["vision_calls"]
            total_live_calls += d["live_calls"]

        total_yuan = round(total_yuan, 6)
        total_live_yuan = round(total_live_yuan, 6)
        total_all = round(total_yuan + total_live_yuan, 6)
        cur = self.days.get(self.last_day, {})
        return {
            "yuan_to_rub": self.yuan_to_rub,
            "days_count": len(by_day),
            "by_day": by_day,
            "current_day_msk": self.last_day,
            "current_day_yuan": round(float(cur.get("yuan") or 0.0), 6),
            "total_yuan": total_yuan,
            "total_live_yuan": total_live_yuan,
            "total_all_yuan": total_all,
            "total_rub": round(total_yuan * self.yuan_to_rub, 2),
            "total_all_rub": round(total_all * self.yuan_to_rub, 2),
            "total_text_calls": total_text,
            "total_vision_calls": total_vision,
            "total_live_calls": total_live_calls,
        }


@dataclass(frozen=True)
class AlertEvent:
    signature: str
    severity: str
    message: str


def _current_lock_minutes(ticks: list[dict[str, Any]], key: str, interval_minutes: int) -> int:
    """Текущая непрерывная длительность удержания лока на конце серии тиков (без залипания)."""
    current = 0
    for snap in reversed(ticks):
        held = bool(((snap.get("health") or {}).get("scraper") or {}).get(key))
        if not held:
            break
        current += 1
    return current * max(1, int(interval_minutes))


def evaluate_alerts(
    snapshot: dict[str, Any],
    *,
    prev_snapshot: dict[str, Any] | None = None,
    ticks: list[dict[str, Any]] | None = None,
    interval_minutes: int = 10,
    max_daily_yuan: float = 4.0,
    xray_db: dict[str, Any] | None = None,
    xray_runtime: dict[str, Any] | None = None,
    known_frozen_source_ids: set[int] | None = None,
) -> list[AlertEvent]:
    """Оценка критических/предупредительных триггеров на текущем тике."""
    alerts: list[AlertEvent] = []
    stats = snapshot.get("stats") or {}
    prev_stats = (prev_snapshot or {}).get("stats") or {}
    if isinstance(stats, dict) and "error" not in stats:
        for svc, info in sorted(stats.items()):
            if not isinstance(info, dict):
                continue
            if info.get("oom_killed"):
                alerts.append(AlertEvent(
                    signature=f"oom:{svc}",
                    severity="critical",
                    message=f"OOMKilled в контейнере {svc}",
                ))
            cur_r = _to_int(info.get("restart_count"))
            prev_r = _to_int((prev_stats.get(svc) or {}).get("restart_count")) if isinstance(prev_stats, dict) else 0
            if prev_snapshot is not None and cur_r > prev_r:
                alerts.append(AlertEvent(
                    signature=f"restart:{svc}",
                    severity="warning",
                    message=f"Рестарт контейнера {svc}: RestartCount {prev_r} -> {cur_r}",
                ))

    health = snapshot.get("health") or {}
    backend_h = health.get("backend") or {}
    if backend_h and _to_int(backend_h.get("status")) != 200:
        alerts.append(AlertEvent(
            signature="backend_unhealthy",
            severity="critical",
            message=f"backend /health/ready вернул {backend_h.get('status')} ({backend_h.get('error') or 'err'})",
        ))

    scraper_h = health.get("scraper") or {}
    now_dt = parse_iso(snapshot.get("time_utc")) or datetime.now(timezone.utc)
    lt_dt = parse_iso(scraper_h.get("last_tick"))
    if lt_dt is not None:
        gap_sec = (now_dt - lt_dt).total_seconds()
        if gap_sec >= 900:
            alerts.append(AlertEvent(
                signature="scraper_tick_stale",
                severity="critical",
                message=f"scraper last_tick не двигался {int(gap_sec // 60)} мин (>= 15 мин)",
            ))

    tick_list = list(ticks or [snapshot])
    for lock_key, label in (
        ("pipeline_held", "pipeline.lock"),
        ("telegram_held", "telegram.lock"),
        ("github_held", "github.lock"),
        ("web_held", "web.lock"),
        ("maintenance_held", "maintenance.lock"),
    ):
        held_min = _current_lock_minutes(tick_list, lock_key, interval_minutes)
        if held_min > 45:
            alerts.append(AlertEvent(
                signature=f"lock_held:{label}",
                severity="critical",
                message=f"{label} удерживается > 45 мин (~{held_min} мин)",
            ))

    db = snapshot.get("db") or {}
    if isinstance(db, dict) and "error" not in db:
        outbox = db.get("outbox_by_status") or {}
        dead_outbox = _to_int(outbox.get("dead"))
        if dead_outbox > 0:
            alerts.append(AlertEvent(
                signature="outbox_dead",
                severity="critical",
                message=f"outbox_events dead={dead_outbox} (> 0)",
            ))
        mat_status = db.get("materials_by_status") or {}
        failed_mat = _to_int(mat_status.get("failed"))
        if failed_mat > 10:
            alerts.append(AlertEvent(
                signature="materials_failed_high",
                severity="warning",
                message=f"materials status=failed: {failed_mat} (> 10)",
            ))
        san = db.get("sanitization_telemetry") or {}
        if isinstance(san, dict):
            total_f = _to_int(san.get("total_files"))
            clean_f = _to_int(san.get("clean_or_skipped"))
            legacy_ratio = _to_float(san.get("legacy_ratio"))
            redacted_ratio = _to_float(san.get("redacted_ratio"))
            if total_f >= MIN_RATIO_SAMPLE_SIZE and legacy_ratio > 0.10:
                alerts.append(AlertEvent(
                    signature="sanitizer_legacy_high",
                    severity="warning",
                    message=f"Доля sanitization_status='legacy' = {legacy_ratio * 100:.1f}% (> 10%)",
                ))
            if clean_f >= MIN_RATIO_SAMPLE_SIZE and redacted_ratio > 0.25:
                alerts.append(AlertEvent(
                    signature="sanitizer_redacted_high",
                    severity="warning",
                    message=f"Доля redacted в clean-файлах = {redacted_ratio * 100:.1f}% (> 25%, цель < 20%)",
                ))

        approved_zero_raw = db.get("materials_approved_zero_chunks")
        if approved_zero_raw is not None and _to_int(approved_zero_raw) > 0:
            alerts.append(AlertEvent(
                signature="approved_zero_chunks",
                severity="critical",
                message=f"materials approved с chunk_count=0: {_to_int(approved_zero_raw)} (цель == 0)",
            ))

        approved_count = _to_int((db.get("materials_by_moderation") or {}).get("approved"))
        if approved_count >= MIN_RATIO_SAMPLE_SIZE:
            subj_null_raw = db.get("materials_approved_subject_null")
            if subj_null_raw is not None:
                subj_null_ratio = _to_int(subj_null_raw) / approved_count
                if subj_null_ratio >= 0.05:
                    alerts.append(AlertEvent(
                        signature="approved_subject_null_high",
                        severity="warning",
                        message=f"Доля subject_id IS NULL (approved) = {subj_null_ratio * 100:.1f}% (>= 5%)",
                    ))
            inst_null_raw = db.get("materials_approved_origin_inst_null")
            if inst_null_raw is not None:
                inst_null_ratio = _to_int(inst_null_raw) / approved_count
                if inst_null_ratio >= 0.10:
                    alerts.append(AlertEvent(
                        signature="approved_origin_inst_null_high",
                        severity="warning",
                        message=f"Доля origin_institute_id IS NULL (approved) = {inst_null_ratio * 100:.1f}% (>= 10%)",
                    ))
            sem_set_raw = db.get("materials_approved_semester_set")
            if sem_set_raw is not None:
                sem_set_ratio = _to_int(sem_set_raw) / approved_count
                if sem_set_ratio < 0.40:
                    alerts.append(AlertEvent(
                        signature="approved_semester_low",
                        severity="warning",
                        message=f"Доля semester IS NOT NULL (approved) = {sem_set_ratio * 100:.1f}% (< 40%)",
                    ))

        anomalies = db.get("anomalies") or {}
        if isinstance(anomalies, dict) and anomalies.get("needs_rename") is not None:
            needs_rename = _to_int(anomalies.get("needs_rename"))
            if needs_rename > 0:
                alerts.append(AlertEvent(
                    signature="needs_rename_nonzero",
                    severity="warning",
                    message=f"Обнаружены материалы с needs_rename={needs_rename} (цель == 0)",
                ))

        tg_retries = db.get("tg_media_retries") or {}
        if isinstance(tg_retries, dict):
            dead_retries = _to_int(tg_retries.get("dead"))
            if dead_retries > 0:
                alerts.append(AlertEvent(
                    signature="tg_media_retries_dead",
                    severity="warning",
                    message=f"tg_media_retries status=dead: {dead_retries} (> 0)",
                ))

    redis = snapshot.get("redis") or {}
    if isinstance(redis, dict) and "error" not in redis and max_daily_yuan > 0:
        day_msk = str(redis.get("day_msk") or "")
        yuan = _to_float((redis.get("quotas") or {}).get("yuan"))
        ratio = yuan / max_daily_yuan
        if ratio >= 1.0:
            alerts.append(AlertEvent(
                signature=f"llm_budget_100pct:{day_msk}",
                severity="critical",
                message=f"Суточная квота DeepSeek исчерпана ({yuan:.3f}¥ / {max_daily_yuan:.2f}¥)",
            ))
        elif ratio >= 0.85:
            alerts.append(AlertEvent(
                signature=f"llm_budget_85pct:{day_msk}",
                severity="warning",
                message=f"Суточная квота DeepSeek >= 85% ({yuan:.3f}¥ / {max_daily_yuan:.2f}¥)",
            ))

    logs = snapshot.get("logs") or {}
    if isinstance(logs, dict) and logs.get("auth_key_duplicated"):
        alerts.append(AlertEvent(
            signature="auth_key_duplicated",
            severity="critical",
            message="Обнаружен AuthKeyDuplicated в логах scraper — требуется проверка TG-сессии!",
        ))

    eff_xdb = xray_db if xray_db is not None else snapshot.get("xray_db")
    eff_xrt = xray_runtime if xray_runtime is not None else snapshot.get("xray_runtime")
    has_loop_fields = any(
        k in scraper_h for k in ("tg_loop_alive", "github_loop_alive", "web_loop_alive", "loops_started")
    )
    if eff_xdb is not None or eff_xrt is not None or has_loop_fields:
        seen_sigs = {a.signature for a in alerts}
        for an in evaluate_xray_anomalies(
            xray_db=eff_xdb,
            xray_runtime=eff_xrt,
            health=health,
            db_snap=db if isinstance(db, dict) else None,
            now_utc=now_dt,
            known_frozen_source_ids=known_frozen_source_ids,
        ):
            sig = f"xray:{an.code.lower()}"
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                alerts.append(AlertEvent(signature=sig, severity=an.severity, message=an.message))
    return alerts


def evaluate_rescrape_kpis(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Сводная оценка целевых KPI Фазы 5 и счётчиков M3 (`unmapped`/`tg_media_retries`/`frozen`)."""
    db = snapshot.get("db") or {}
    if not isinstance(db, dict) or "error" in db:
        return {"available": False, "checks": {}, "info": {}}

    approved_count = _to_int((db.get("materials_by_moderation") or {}).get("approved"))
    san = db.get("sanitization_telemetry") or {}
    clean_f = _to_int(san.get("clean_or_skipped")) if isinstance(san, dict) else 0
    redacted_ratio = _to_float(san.get("redacted_ratio")) if isinstance(san, dict) else 0.0

    zero_chunks_raw = db.get("materials_approved_zero_chunks")
    zero_chunks = _to_int(zero_chunks_raw) if zero_chunks_raw is not None else None

    subj_null_raw = db.get("materials_approved_subject_null")
    subj_null_ratio = (
        round(_to_int(subj_null_raw) / approved_count, 4)
        if approved_count > 0 and subj_null_raw is not None
        else None
    )

    inst_null_raw = db.get("materials_approved_origin_inst_null")
    inst_null_ratio = (
        round(_to_int(inst_null_raw) / approved_count, 4)
        if approved_count > 0 and inst_null_raw is not None
        else None
    )

    sem_set_raw = db.get("materials_approved_semester_set")
    sem_set_ratio = (
        round(_to_int(sem_set_raw) / approved_count, 4)
        if approved_count > 0 and sem_set_raw is not None
        else None
    )

    anomalies = db.get("anomalies") or {}
    needs_rename_raw = anomalies.get("needs_rename") if isinstance(anomalies, dict) else None
    needs_rename = _to_int(needs_rename_raw) if needs_rename_raw is not None else None

    unmapped = db.get("unmapped_subject_candidates") or {}
    tg_retries = db.get("tg_media_retries") or {}
    frozen_sources = db.get("web_sources_frozen")

    return {
        "available": True,
        "approved_count": approved_count,
        "checks": {
            "redacted_ratio": {
                "value": round(redacted_ratio, 4) if clean_f > 0 else None,
                "target": "< 0.20 (alert > 0.25)",
                "passed": (redacted_ratio < 0.20) if clean_f > 0 else None,
            },
            "approved_zero_chunks": {
                "value": zero_chunks,
                "target": "== 0",
                "passed": (zero_chunks == 0) if zero_chunks is not None else None,
            },
            "subject_null_ratio": {
                "value": subj_null_ratio,
                "target": "< 0.05",
                "passed": (subj_null_ratio < 0.05) if subj_null_ratio is not None else None,
            },
            "origin_inst_null_ratio": {
                "value": inst_null_ratio,
                "target": "< 0.10",
                "passed": (inst_null_ratio < 0.10) if inst_null_ratio is not None else None,
            },
            "semester_set_ratio": {
                "value": sem_set_ratio,
                "target": ">= 0.40",
                "passed": (sem_set_ratio >= 0.40) if sem_set_ratio is not None else None,
            },
            "needs_rename": {
                "value": needs_rename,
                "target": "== 0",
                "passed": (needs_rename == 0) if needs_rename is not None else None,
            },
        },
        "info": {
            "unmapped_subject_candidates": {
                "total": _to_int(unmapped.get("total")) if isinstance(unmapped, dict) else 0,
                "pending": _to_int(unmapped.get("pending")) if isinstance(unmapped, dict) else 0,
                "mapped": _to_int(unmapped.get("mapped")) if isinstance(unmapped, dict) else 0,
            },
            "tg_media_retries": {
                "total": _to_int(tg_retries.get("total")) if isinstance(tg_retries, dict) else 0,
                "pending": _to_int(tg_retries.get("pending")) if isinstance(tg_retries, dict) else 0,
                "done": _to_int(tg_retries.get("done")) if isinstance(tg_retries, dict) else 0,
                "dead": _to_int(tg_retries.get("dead")) if isinstance(tg_retries, dict) else 0,
            },
            "web_sources_frozen": _to_int(frozen_sources) if frozen_sources is not None else 0,
        },
    }


class TelegramAlertSender:
    """Анти-спам отправщик TG-алертов (дедуп-cooldown >= 30 мин на сигнатуру)."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        cooldown_minutes: float = 30.0,
        transport: Callable[[str, str], tuple[int, str]] | None = None,
    ) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self.cooldown_seconds = max(1800.0, float(cooldown_minutes) * 60.0)
        self._last_sent: dict[str, float] = {}
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id and self.chat_id != "0")

    def should_send(self, signature: str, now_mono: float | None = None) -> bool:
        now = time.monotonic() if now_mono is None else float(now_mono)
        prev = self._last_sent.get(signature)
        if prev is None:
            return True
        return (now - prev) >= self.cooldown_seconds

    def _post_tg(self, text: str) -> tuple[int, str]:
        if self._transport is not None:
            return self._transport(self.chat_id, text)
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = urllib.parse.urlencode({"chat_id": self.chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return int(getattr(resp, "status", 200)), resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 — не допускаем утечки токена из URL
            return 0, type(exc).__name__

    def send_alerts(self, alerts: list[AlertEvent], now_mono: float | None = None) -> list[str]:
        if not self.enabled or not alerts:
            return []
        now = time.monotonic() if now_mono is None else float(now_mono)
        sent: list[str] = []
        for alert in alerts:
            if not self.should_send(alert.signature, now):
                continue
            prefix = "[CRIT]" if alert.severity == "critical" else "[WARN]"
            text = f"{prefix} mai_svalka soak: {alert.message}"
            status, _body = self._post_tg(text)
            if 200 <= status < 300:
                self._last_sent[alert.signature] = now
                sent.append(alert.signature)
        return sent
