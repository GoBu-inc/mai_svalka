"""Рендерер live-отчёта `docs/audits/soak_xray_report.md` и JSONL-журнала тиков."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .shell_clients import MSK, parse_iso


def _esc(value: Any, limit: int = 80) -> str:
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    text = " ".join(text.split())
    return text[:limit]


def _age_str(iso_ts: Any, now_dt: datetime) -> str:
    dt = parse_iso(iso_ts)
    if dt is None:
        return "-"
    sec = max(0, int((now_dt - dt).total_seconds()))
    return f"{sec}s"


def _source_label(item: dict[str, Any]) -> str:
    adapter = str(item.get("adapter_name") or "").strip()
    tg_user = str(item.get("tg_username") or "").strip().lstrip("@")
    tg_msg = str(item.get("tg_msg_id") or "").strip()
    if tg_user and tg_msg:
        return f"tg:@{tg_user}/{tg_msg}"
    src = str(item.get("source_name") or "").strip()
    if adapter and src:
        return f"{adapter}:{_esc(src, 28)}"
    url = str(item.get("source_url") or "").strip()
    if url:
        host = url.split("://", 1)[-1].split("/", 1)[0]
        return f"{adapter or 'web'}:{host[:28]}"
    return adapter or src or "-"


def _subject_cell(item: dict[str, Any]) -> str:
    sid = item.get("subject_id")
    sname = _esc(item.get("subject_name") or "", 36)
    mode = str(item.get("resolve_mode") or "")
    if sid is not None:
        return f"#{sid} {sname} (`{mode}`)"
    unmapped = item.get("unmapped")
    if isinstance(unmapped, dict):
        raw_n = _esc(unmapped.get("raw_name") or "", 28)
        sug = unmapped.get("suggested_subject_id")
        occ = unmapped.get("occurrences", 1)
        return f"NULL (`{raw_n}` → #{sug}, n={occ})"
    return "NULL (`unmapped`)"


def _folder_cell(item: dict[str, Any]) -> str:
    is_f = bool(item.get("is_folder"))
    fcnt = int(item.get("files_count") or 0)
    sk = _esc(item.get("series_key") or "", 28)
    files = item.get("files") or []
    vlabels = [str(f.get("variant_label") or "").strip() for f in files if isinstance(f, dict) and f.get("variant_label")]
    v_str = ", ".join(_esc(v, 18) for v in vlabels[:3])
    if len(vlabels) > 3:
        v_str += f" (+{len(vlabels) - 3})"
    if not is_f and not sk and not v_str:
        return f"1f"
    parts = [f"{'dir' if is_f else '1f'}({fcnt})"]
    if sk:
        parts.append(f"`{sk}`")
    if v_str:
        parts.append(f"[{v_str}]")
    return " ".join(parts)


def _sanitizer_cell(item: dict[str, Any]) -> str:
    files = item.get("files") or []
    if not files:
        return "-"
    chunks: list[str] = []
    for f in files[:2]:
        if not isinstance(f, dict):
            continue
        mode = _esc(f.get("mode") or f.get("sanitization_status") or "-", 20)
        red = int(f.get("redactions_count") or 0)
        ext = _esc(f.get("source_ext") or "", 8)
        st = _esc(f.get("sanitization_status") or "", 16)
        cats = f.get("categories") or []
        cat_s = ",".join(_esc(c, 12) for c in cats[:3]) if isinstance(cats, list) and cats else ""
        s = f"{mode}/{st} red={red}"
        if ext:
            s += f" .{ext}"
        if cat_s:
            s += f" ({cat_s})"
        chunks.append(s)
    if len(files) > 2:
        chunks.append(f"+{len(files) - 2}f")
    return "; ".join(chunks)


def _render_anomalies(anomalies: list[dict[str, Any]]) -> list[str]:
    lines = ["## 1. Авто-аномалии качества (10 флагов X-Ray)", ""]
    if not anomalies:
        lines.append("**OK:** активных аномалий не обнаружено (`0 / 10`).")
        lines.append("")
        return lines
    lines.append("| Код | Уровень | Кол-во | Детали и ID |")
    lines.append("|---|---|---:|---|")
    for item in anomalies:
        code = _esc(item.get("code"), 36)
        sev = _esc(item.get("severity"), 12)
        cnt = int(item.get("count") or 0)
        msg = _esc(item.get("message"), 180)
        lines.append(f"| `{code}` | `{sev}` | {cnt} | {msg} |")
    lines.append("")
    return lines


def _render_materials(tick_materials: list[dict[str, Any]]) -> list[str]:
    lines = [f"## 2. Поштучный журнал материалов тика (показано {len(tick_materials)})", ""]
    if not tick_materials:
        lines.append("_Новых или обновлённых материалов за интервал тика нет._")
        lines.append("")
        return lines
    lines.append("| ID | Источник | raw_title → title (src) | Предмет (режим) | Сем/Инст | Папка / Варианты | Чанки / Статус | BinarySanitizer |")
    lines.append("|---:|---|---|---|---|---|---|---|")
    for item in tick_materials[:60]:
        if not isinstance(item, dict):
            continue
        mid = item.get("id")
        src = _esc(_source_label(item), 34)
        rt = _esc(item.get("raw_title") or "-", 36)
        tt = _esc(item.get("title") or "-", 40)
        tsrc = _esc(item.get("title_source") or "-", 12)
        title_cell = f"`{rt}` → **{tt}** (`{tsrc}`)"
        subj = _subject_cell(item)
        sem_inst = f"с{item.get('semester') or '-'} / {_esc(item.get('origin_institute') or '-', 12)}"
        folder = _folder_cell(item)
        st = f"{item.get('chunk_count', 0)} ch · {item.get('status')}/{item.get('moderation_status')}"
        mnote = _esc(item.get("moderation_note") or "", 36)
        if mnote:
            st += f" ({mnote})"
        san = _sanitizer_cell(item)
        lines.append(f"| {mid} | {src} | {title_cell} | {subj} | {sem_inst} | {folder} | {st} | {san} |")
    lines.append("")
    return lines


def _render_sanitizer(xray_db: dict[str, Any], logs: dict[str, Any]) -> list[str]:
    san = xray_db.get("sanitizer_summary") or {}
    by_status = san.get("by_status") or {}
    by_mode = san.get("by_mode") or []
    doc_conv = san.get("doc_conversion") or {}
    x_logs = (logs or {}).get("xray_events") or {}
    lines = ["## 3. BinarySanitizer и конвертация `.doc → .pdf`", ""]
    lines.append(f"- Статусы `material_files`: `{by_status}`")
    lines.append(
        f"- `.doc → .pdf` (БД): total=`{doc_conv.get('total_doc', 0)}`, "
        f"converted_ok=`{doc_conv.get('converted_ok', 0)}`, "
        f"legacy/failed=`{doc_conv.get('doc_legacy_or_failed', 0)}` | "
        f"логи: `{x_logs.get('doc_convert', {})}`"
    )
    lines.append(
        f"- Логи X-Ray: `drawing_stamp={x_logs.get('drawing_stamp', {})}`, "
        f"`llm_meta_cache={x_logs.get('llm_meta_cache', {})}`, "
        f"`subject_resolve={x_logs.get('subject_resolve', {})}`"
    )
    lines.append("")
    if by_mode:
        lines.append("| Режим (`mode`) | Файлов | С редакциями | Сумма боксов |")
        lines.append("|---|---:|---:|---:|")
        for row in by_mode[:20]:
            if isinstance(row, dict):
                lines.append(
                    f"| `{_esc(row.get('mode'), 32)}` | {row.get('files_count', 0)} | "
                    f"{row.get('redacted_files', 0)} | {row.get('redactions_sum', 0)} |"
                )
        lines.append("")
    return lines


def _render_loops_and_sources(
    health: dict[str, Any], xray_db: dict[str, Any], logs: dict[str, Any], now_dt: datetime
) -> list[str]:
    scr = (health or {}).get("scraper") or {}
    x_logs = (logs or {}).get("xray_events") or {}
    lines = ["## 4. 3 цикла скрапера и матрица сайтов (`web_sources`)", ""]
    lines.append(
        f"- `ok={scr.get('ok')}`, `loops_ok={scr.get('loops_ok')}`, "
        f"`backpressure_active={scr.get('backpressure_active')}`, "
        f"`backpressure_log_pauses={x_logs.get('scraper_backpressure', 0)}`, "
        f"`maintenance_held={scr.get('maintenance_held')}`, `last_error={_esc(scr.get('last_error') or '-', 100)}`"
    )
    lines.append("")
    lines.append("| Цикл | Alive | Возраст тика | Busy | Лок held | Дополнительно |")
    lines.append("|---|---|---:|---|---|---|")
    for lname, ak, tk, bk, hk, extra in (
        ("tg_loop", "tg_loop_alive", "tg_last_tick", "tg_busy", "telegram_held", f"has_more={scr.get('tg_has_more')}, streak={scr.get('tg_error_streak')}"),
        ("github_loop", "github_loop_alive", "github_last_tick", "github_busy", "github_held", f"last_gh={scr.get('last_github_sync_at') or '-'}"),
        ("web_discovery_loop", "web_loop_alive", "web_last_tick", "web_busy", "web_held", f"last_web={scr.get('last_web_harvest_at') or '-'}"),
    ):
        lines.append(
            f"| `{lname}` | `{scr.get(ak)}` | {_age_str(scr.get(tk), now_dt)} | "
            f"`{scr.get(bk)}` | `{scr.get(hk)}` | {_esc(extra, 60)} |"
        )
    lines.append("")

    matrix = xray_db.get("sources_matrix") or []
    if matrix:
        lines.append("| ID | Источник | Инст | Активен | Статус | 2xx/3xx/4xx/5xx | Last run (scan/new/skip) | Empty | DNS fail | Frozen |")
        lines.append("|---:|---|---|---|---|---|---:|---:|---:|---|")
        for row in matrix[:60]:
            if not isinstance(row, dict):
                continue
            http_s = f"{row.get('pages_2xx', 0)}/{row.get('pages_3xx', 0)}/{row.get('pages_4xx', 0)}/{row.get('pages_5xx', 0)}"
            run_s = f"{row.get('last_run_status') or '-'} ({row.get('last_run_scanned', 0)}/{row.get('last_run_created', 0)}/{row.get('last_run_skipped', 0)})"
            lines.append(
                f"| {row.get('source_id')} | {_esc(row.get('name'), 32)} (`{_esc(row.get('adapter_name'), 16)}`) | "
                f"{_esc(row.get('default_institute') or '-', 10)} | `{row.get('is_active')}` | "
                f"`{_esc(row.get('last_status') or '-', 14)}` | {http_s} | {run_s} | "
                f"{row.get('empty_runs_count', 0)} | {row.get('consecutive_dns_failures', 0)} | "
                f"`{_esc(row.get('frozen_reason') or '-', 24)}` |"
            )
        lines.append("")
    return lines


def _render_queues_and_storage(xray_db: dict[str, Any], rt: dict[str, Any]) -> list[str]:
    rx = rt.get("redis_xray") or {}
    rc = rx.get("redis_cache") or {}
    bm = rt.get("backend_metrics") or {}
    minio_p = rt.get("minio_prefixes") or {}
    outbox = xray_db.get("outbox_events") or {}
    retries = xray_db.get("tg_media_retries") or {}
    cb = rx.get("deepseek_cb") or {}

    lines = ["## 5. Очереди, ретраи, MinIO и кэш", ""]
    lines.append(f"- Redis queues (`LLEN`): `{rx.get('queues', {})}` | `/metrics` depths: `{bm.get('queue_depths', {})}`")
    lines.append(
        f"- `outbox_events`: `{outbox.get('breakdown', [])}` | `pending_max_age_s={outbox.get('pending_max_age_s', 0)}`"
    )
    lines.append(f"- `scraped_items_queue`: `{xray_db.get('scraped_items_queue', [])}`")
    lines.append(
        f"- `tg_media_retries`: `{retries.get('by_status', {})}` | top_errors: `{retries.get('top_errors', [])}`"
    )
    lines.append(f"- `tracked_repositories`: `{xray_db.get('tracked_repositories', [])}`")
    lines.append(f"- `discovered_sources` (top): `{xray_db.get('discovered_sources', [])[:15]}`")
    if isinstance(minio_p, dict) and "prefixes" in minio_p:
        lines.append(
            f"- MinIO (`total={minio_p.get('total_objects')} obj / {minio_p.get('total_mb')} MiB`, "
            f"`quarantine_old_1h={minio_p.get('quarantine_old_1h_count', 0)}`): `{minio_p.get('prefixes')}`"
        )
    lines.append(
        f"- Redis `mem={rx.get('redis_memory_human')}`, `locks={rx.get('locks_count', 0)}`, "
        f"`leases={rx.get('leases_count', 0)}`, `doc_conv_attempts={rx.get('doc_conv_attempts_count', 0)}`, "
        f"`admin_alerts={rx.get('admin_alerts_len', 0)}`"
    )
    lines.append(
        f"- `redis-cache`: mem=`{rc.get('used_memory_human')}`, dbsize=`{rc.get('dbsize')}`, "
        f"`llm_meta:v1:*`=`{rc.get('llm_meta_keys')}`, hit_rate=`{rc.get('hit_rate')}`, "
        f"evicted=`{rc.get('evicted_keys', 0)}`"
    )
    lines.append(
        f"- DeepSeek CB: `open={cb.get('open')}` (`rem={cb.get('remaining_s', 0)}s`) | "
        f"Бюджет `{rx.get('day_msk')}`: `{rx.get('quotas', {})}` | `/metrics` cost: `{bm.get('llm_cost_yuan', {})}`"
    )
    lines.append("")
    return lines


def render_xray_markdown(payload: dict[str, Any]) -> str:
    """Рендерит полный live Markdown-отчёт `soak_xray_report.md` (UTF-8, LF)."""
    now_dt = parse_iso(payload.get("time_utc")) or datetime.now(timezone.utc)
    msk_str = now_dt.astimezone(MSK).strftime("%Y-%m-%d %H:%M:%S МСК")
    run_id = _esc(payload.get("run_id") or "-", 40)
    tick_idx = payload.get("tick_index", 0)
    xray_db = payload.get("xray_db") if isinstance(payload.get("xray_db"), dict) else {}
    rt = payload.get("xray_runtime") if isinstance(payload.get("xray_runtime"), dict) else {}
    health = payload.get("health") if isinstance(payload.get("health"), dict) else {}
    logs = payload.get("logs") if isinstance(payload.get("logs"), dict) else {}
    anomalies = payload.get("anomalies") or []

    ready = rt.get("backend_ready") or health.get("backend") or {}
    lines = [
        f"# X-Ray монитор прогона (`{run_id}`, тик #{tick_idx})",
        "",
        f"- Время: `{now_dt.isoformat()}` (`{msk_str}`)",
        f"- Backend `/health/ready`: HTTP `{ready.get('http_status', ready.get('status', '-'))}` "
        f"(`{ready.get('latency_ms', '-')} ms`, checks=`{ready.get('checks', {})}`)",
        "",
    ]
    if xray_db.get("error"):
        lines.append(f"> **DB X-Ray error:** `{_esc(xray_db.get('error'), 200)}`")
        lines.append("")

    lines.extend(_render_anomalies(anomalies))
    lines.extend(_render_materials(list(xray_db.get("tick_materials") or [])))
    lines.extend(_render_sanitizer(xray_db, logs))
    lines.extend(_render_loops_and_sources(health, xray_db, logs, now_dt))
    lines.extend(_render_queues_and_storage(xray_db, rt))
    return "\n".join(lines).replace("\r", "") + "\n"


def write_xray_report(path: str | Path, payload: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = render_xray_markdown(payload)
    target.write_bytes(content.encode("utf-8"))


def compact_tick_materials(tick_materials: list[Any]) -> list[dict[str, Any]]:
    """Формирует компактный поштучный список материалов тика для `soak_xray_ticks.jsonl`."""
    compact: list[dict[str, Any]] = []
    for item in tick_materials or []:
        if not isinstance(item, dict):
            continue
        sid = item.get("subject_id")
        sname = _esc(item.get("subject_name") or "", 60)
        if sid is not None:
            subj_val: str | None = f"#{sid} {sname}".strip()
        elif isinstance(item.get("unmapped"), dict):
            raw_n = _esc(item["unmapped"].get("raw_name") or "", 40)
            subj_val = f"unmapped:{raw_n}" if raw_n else None
        else:
            subj_val = None
        compact.append({
            "id": item.get("id"),
            "source": _source_label(item),
            "raw_title": _esc(item.get("raw_title") or "", 120),
            "title": _esc(item.get("title") or "", 140),
            "title_source": str(item.get("title_source") or ""),
            "subject": subj_val,
            "semester": item.get("semester"),
            "institute": str(item.get("origin_institute") or ""),
            "is_folder": bool(item.get("is_folder")),
            "files_count": int(item.get("files_count") or 0),
            "series_key": str(item.get("series_key") or ""),
            "chunk_count": int(item.get("chunk_count") or 0),
            "status": str(item.get("status") or ""),
            "moderation_status": str(item.get("moderation_status") or ""),
            "sanitizer": _sanitizer_cell(item),
        })
    return compact


def append_xray_tick_jsonl(path: str | Path, record: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str).replace("\r", "") + "\n"
    with target.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
