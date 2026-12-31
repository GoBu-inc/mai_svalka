"""10 авто-аномалий X-Ray монитора с точными ID материалов/файлов/источников."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from .shell_clients import parse_iso

MIN_RATIO_SAMPLE_SIZE = 20
LOOP_STALE_THRESHOLD_SECONDS = 960.0
_LOOP_STEP_BUDGETS: dict[str, float] = {"tg": 300.0, "github": 600.0, "web": 600.0}


@dataclass(frozen=True)
class XrayAnomaly:
    code: str
    severity: str
    message: str
    count: int
    ids: tuple[Any, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ids"] = list(self.ids)
        return data


def _to_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _id_preview(ids: list[Any], limit: int = 12) -> str:
    shown = [str(x) for x in ids[:limit]]
    suffix = f" (+{len(ids) - limit})" if len(ids) > limit else ""
    return ", ".join(shown) + suffix


def _pending_work_exists(runtime: dict[str, Any], db_snap: dict[str, Any]) -> bool:
    queues = ((runtime.get("redis_xray") or {}).get("queues") or {})
    q_sum = sum(_to_int(queues.get(q)) for q in ("high", "celery", "bulk-fast", "bulk"))
    outbox = (db_snap or {}).get("outbox_by_status") or {}
    ob_active = _to_int(outbox.get("pending")) + _to_int(outbox.get("claimed"))
    return (q_sum + ob_active) > 0


def evaluate_xray_anomalies(
    *,
    xray_db: dict[str, Any] | None = None,
    xray_runtime: dict[str, Any] | None = None,
    health: dict[str, Any] | None = None,
    db_snap: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
    known_frozen_source_ids: set[int] | None = None,
) -> list[XrayAnomaly]:
    """Проверяет все 10 флагов аномалий качества и возвращает список с точными ID."""
    anomalies: list[XrayAnomaly] = []
    xdb = xray_db if isinstance(xray_db, dict) and "error" not in xray_db else {}
    rt = xray_runtime if isinstance(xray_runtime, dict) else {}
    adata = xdb.get("anomalies_data") or {}
    db = db_snap if isinstance(db_snap, dict) and "error" not in db_snap else {}
    now = now_utc or datetime.now(timezone.utc)

    # 1. APPROVED_ZERO_CHUNKS > 0
    zero_ids = list(adata.get("approved_zero_chunks_ids") or [])
    zero_cnt = max(len(zero_ids), _to_int(db.get("materials_approved_zero_chunks")))
    if zero_cnt > 0:
        anomalies.append(XrayAnomaly(
            code="APPROVED_ZERO_CHUNKS",
            severity="critical",
            message=f"Одобренные материалы с chunk_count=0: {zero_cnt} (ids: {_id_preview(zero_ids) or 'n/a'})",
            count=zero_cnt,
            ids=tuple(zero_ids[:25]),
        ))

    # 2. RAW_TITLE_STUCK (title_source IN ('raw','filename') on approved > 15m)
    raw_stuck_ids = list(adata.get("raw_title_stuck_ids") or [])
    if raw_stuck_ids:
        anomalies.append(XrayAnomaly(
            code="RAW_TITLE_STUCK",
            severity="warning",
            message=f"Застрявшие raw/filename заголовки (>15м): {len(raw_stuck_ids)} (ids: {_id_preview(raw_stuck_ids)})",
            count=len(raw_stuck_ids),
            ids=tuple(raw_stuck_ids[:25]),
        ))

    # 3. BRACKET_LEAK_IN_TITLE ([скрыто] или несбалансированные скобки)
    bracket_ids = list(adata.get("bracket_leak_ids") or [])
    if bracket_ids:
        anomalies.append(XrayAnomaly(
            code="BRACKET_LEAK_IN_TITLE",
            severity="warning",
            message=f"Утечка '[скрыто]' или битые скобки в title: {len(bracket_ids)} (ids: {_id_preview(bracket_ids)})",
            count=len(bracket_ids),
            ids=tuple(bracket_ids[:25]),
        ))

    # 4. OFFICIAL_SKIPPED_LLM (skipped_official с title_source='raw')
    off_ids = list(adata.get("official_skipped_llm_ids") or [])
    if off_ids:
        anomalies.append(XrayAnomaly(
            code="OFFICIAL_SKIPPED_LLM",
            severity="critical",
            message=f"Официальные skipped_official с title_source='raw': {len(off_ids)} (ids: {_id_preview(off_ids)})",
            count=len(off_ids),
            ids=tuple(off_ids[:25]),
        ))

    # 5. DRAWING_FALSE_POSITIVE_SPIKE (>25% PDFs при N >= 20 или redactions=0 на студенческих отчётах)
    pdf_total = _to_int(adata.get("drawing_pdf_total"))
    draw_cnt = _to_int(adata.get("drawing_stamp_count"))
    draw_ids = list(adata.get("drawing_stamp_ids") or [])
    zero_red_ids = list(adata.get("student_zero_redactions_ids") or [])
    draw_ratio = (draw_cnt / pdf_total) if pdf_total > 0 else 0.0
    draw_spike = pdf_total >= MIN_RATIO_SAMPLE_SIZE and draw_ratio > 0.25
    if draw_spike or zero_red_ids:
        parts = []
        if draw_spike:
            parts.append(f"drawing_gost_stamp={draw_cnt}/{pdf_total} ({draw_ratio * 100:.1f}%)")
        if zero_red_ids:
            parts.append(f"student_reports_redactions_0={len(zero_red_ids)}")
        combined_ids = draw_ids[:15] + [x for x in zero_red_ids[:15] if x not in draw_ids[:15]]
        anomalies.append(XrayAnomaly(
            code="DRAWING_FALSE_POSITIVE_SPIKE",
            severity="warning",
            message=f"Аномалия чертежей/редакций: {'; '.join(parts)} (ids: {_id_preview(combined_ids)})",
            count=max(draw_cnt if draw_spike else 0, len(zero_red_ids)),
            ids=tuple(combined_ids[:25]),
        ))

    # 6. SERIES_UNMERGED_COLLISION (2+ approved с одним series_key > 10m)
    collisions = list(adata.get("series_unmerged_collisions") or [])
    if collisions:
        c_ids = [mid for row in collisions for mid in (row.get("material_ids") or [])]
        sk_sample = ", ".join(str(row.get("series_key")) for row in collisions[:5])
        anomalies.append(XrayAnomaly(
            code="SERIES_UNMERGED_COLLISION",
            severity="warning",
            message=f"Несклеенные series_key коллизии (>10м): {len(collisions)} ({sk_sample}; ids: {_id_preview(c_ids)})",
            count=len(collisions),
            ids=tuple(c_ids[:25]),
        ))

    # 7. RAW_STORAGE_ORPHAN (ready с raw_storage_key > 10m или quarantine-raw/ > 1h без задач)
    raw_orphan_ids = list(adata.get("raw_storage_orphan_ids") or [])
    minio_p = rt.get("minio_prefixes") or {}
    q_old_cnt = _to_int(minio_p.get("quarantine_old_1h_count"))
    q_old_keys = list(minio_p.get("quarantine_old_1h_keys") or [])
    no_pending = not _pending_work_exists(rt, db)
    if raw_orphan_ids or (q_old_cnt > 0 and no_pending):
        msg_parts = []
        if raw_orphan_ids:
            msg_parts.append(f"ready_raw_key={len(raw_orphan_ids)} (ids: {_id_preview(raw_orphan_ids)})")
        if q_old_cnt > 0 and no_pending:
            msg_parts.append(f"quarantine_1h_no_task={q_old_cnt} ({_id_preview(q_old_keys, 5)})")
        anomalies.append(XrayAnomaly(
            code="RAW_STORAGE_ORPHAN",
            severity="warning",
            message="Сироты raw_storage: " + "; ".join(msg_parts),
            count=len(raw_orphan_ids) + (q_old_cnt if no_pending else 0),
            ids=tuple((raw_orphan_ids[:20] + q_old_keys[:5])),
        ))

    # 8. LOOP_DEAD_OR_STALLED (alive=False, зависший шаг или last_tick_age >= 960s)
    scr = (health or {}).get("scraper") or {}
    has_loop_fields = any(
        k in scr for k in ("tg_loop_alive", "github_loop_alive", "web_loop_alive", "loops_started")
    )
    if has_loop_fields:
        bad_loops: list[str] = []
        for lname, alive_k, tick_k in (
            ("tg", "tg_loop_alive", "tg_last_tick"),
            ("github", "github_loop_alive", "github_last_tick"),
            ("web", "web_loop_alive", "web_last_tick"),
        ):
            alive_val = scr.get(alive_k)
            if alive_val is False:
                bad_loops.append(f"{lname}:alive=False")
                continue
            busy_val = bool(scr.get(f"{lname}_busy"))
            step_dt = parse_iso(scr.get(f"{lname}_step_started_at"))
            next_dt = parse_iso(scr.get(f"{lname}_next_expected_at"))
            if busy_val and step_dt is not None:
                step_age = (now - step_dt).total_seconds()
                max_step = max(LOOP_STALE_THRESHOLD_SECONDS, _LOOP_STEP_BUDGETS.get(lname, 600.0) + 180.0)
                if step_age >= max_step:
                    bad_loops.append(f"{lname}:busy_stale={int(step_age)}s")
                continue
            if not busy_val and next_dt is not None:
                overdue = (now - next_dt).total_seconds()
                if overdue > 180.0:
                    bad_loops.append(f"{lname}:missed_wake={int(overdue)}s")
                continue
            lt_dt = parse_iso(scr.get(tick_k))
            age_s = (now - lt_dt).total_seconds() if lt_dt is not None else None
            if age_s is not None and age_s >= LOOP_STALE_THRESHOLD_SECONDS:
                bad_loops.append(f"{lname}:stale={int(age_s)}s")
        if scr.get("loops_ok") is False and not bad_loops:
            bad_loops.append(str(scr.get("loops_error") or "loops_ok=False"))
        if bad_loops:
            anomalies.append(XrayAnomaly(
                code="LOOP_DEAD_OR_STALLED",
                severity="critical",
                message="Сбой циклов scraper: " + ", ".join(bad_loops),
                count=len(bad_loops),
                ids=tuple(bad_loops),
            ))

    # 9. SOURCE_FROZEN_OR_DNS_FAIL (новый nxdomain_auto_frozen или consecutive_dns_failures >= 2)
    frozen_rows = list(adata.get("frozen_or_dns_sources") or [])
    flagged_sources: list[dict[str, Any]] = []
    for row in frozen_rows:
        if not isinstance(row, dict):
            continue
        sid = _to_int(row.get("id"))
        dns_fail = _to_int(row.get("consecutive_dns_failures"))
        reason = str(row.get("frozen_reason") or "")
        is_new_freeze = (
            reason == "nxdomain_auto_frozen"
            and (known_frozen_source_ids is None or sid not in known_frozen_source_ids)
        )
        if is_new_freeze or dns_fail >= 2:
            flagged_sources.append(row)
    if flagged_sources:
        src_ids = [_to_int(r.get("id")) for r in flagged_sources]
        anomalies.append(XrayAnomaly(
            code="SOURCE_FROZEN_OR_DNS_FAIL",
            severity="warning",
            message=f"Источники с NXDOMAIN/DNS сбоями: {len(flagged_sources)} (source_ids: {_id_preview(src_ids)})",
            count=len(flagged_sources),
            ids=tuple(src_ids[:25]),
        ))

    # 10. DEEPSEEK_CB_OPEN или QUARANTINE_SPIKE (quarantined_pii > 20% за тик)
    cb = (rt.get("redis_xray") or {}).get("deepseek_cb") or {}
    if cb.get("open"):
        anomalies.append(XrayAnomaly(
            code="DEEPSEEK_CB_OPEN",
            severity="critical",
            message=f"Circuit breaker DeepSeek ОТКРЫТ (осталось {cb.get('remaining_s', 0)}с)",
            count=1,
            ids=(cb.get("until") or "open",),
        ))

    tick_total = _to_int(adata.get("tick_files_total"))
    tick_quar = _to_int(adata.get("tick_quarantined_pii_count"))
    tick_q_ids = list(adata.get("tick_quarantined_pii_ids") or [])
    if tick_total >= MIN_RATIO_SAMPLE_SIZE and (tick_quar / tick_total) > 0.20:
        anomalies.append(XrayAnomaly(
            code="QUARANTINE_SPIKE",
            severity="warning",
            message=(
                f"Всплеск карантина ПДн за тик: {tick_quar}/{tick_total} "
                f"({tick_quar * 100.0 / tick_total:.1f}% > 20%, ids: {_id_preview(tick_q_ids)})"
            ),
            count=tick_quar,
            ids=tuple(tick_q_ids[:25]),
        ))

    return anomalies
