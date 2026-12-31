"""Генерация Markdown-отчётов `soak_<ts>_summary.md` и `docs/audits/soak_run_report.md`."""
from __future__ import annotations

from typing import Any

from .rescrape_checks import RescrapeBudgetTracker, evaluate_rescrape_kpis
from .shell_clients import SERVICES, parse_iso


def _dget(data, *path):
    cur = data
    for key in path:
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _dget0(data, *path):
    value = _dget(data, *path)
    return 0 if value is None else value


def _as_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _delta_str(before, after):
    b, a = _as_int(before), _as_int(after)
    if b is None or a is None:
        return "-"
    diff = a - b
    return ("+%d" % diff) if diff > 0 else str(diff)


def _fmt_value(value):
    if value is None:
        return "-"
    if isinstance(value, float):
        return ("%.2f" % value).rstrip("0").rstrip(".")
    return str(value)


def _discovered_count(snapshot, status):
    groups = _dget(snapshot, "db", "discovered_by_type_status") or []
    total = 0
    for item in groups:
        if isinstance(item, dict) and item.get("status") == status:
            total += int(item.get("n") or 0)
    return total


def _metric_rows(before, after):
    """Строки таблицы «Было на старте → Стало → Дельта»."""

    def m(label, getter):
        b = getter(before) if before else None
        a = getter(after) if after else None
        return (label, b, a, _delta_str(b, a))

    return [
        m("materials всего", lambda s: _dget(s, "db", "materials_total")),
        m("materials approved", lambda s: _dget0(s, "db", "materials_by_moderation", "approved")),
        m("materials pending", lambda s: _dget0(s, "db", "materials_by_moderation", "pending")),
        m("materials rejected", lambda s: _dget0(s, "db", "materials_by_moderation", "rejected")),
        m("materials ready (status)", lambda s: _dget0(s, "db", "materials_by_status", "ready")),
        m("materials processing", lambda s: _dget0(s, "db", "materials_by_status", "processing")),
        m("materials failed", lambda s: _dget0(s, "db", "materials_by_status", "failed")),
        m("materials approved chunk_count=0", lambda s: _dget(s, "db", "materials_approved_zero_chunks")),
        m("materials subject_id NULL", lambda s: _dget(s, "db", "materials_subject_null")),
        m("materials subject_id NULL (approved)", lambda s: _dget(s, "db", "materials_approved_subject_null")),
        m("materials subject_id=24 (Другое)", lambda s: _dget(s, "db", "materials_subject_24")),
        m("materials origin_institute_id NULL", lambda s: _dget(s, "db", "materials_origin_inst_null")),
        m("materials origin_institute_id NULL (approved)", lambda s: _dget(s, "db", "materials_approved_origin_inst_null")),
        m("materials semester SET (approved)", lambda s: _dget(s, "db", "materials_approved_semester_set")),
        m("subjects (различных у материалов)", lambda s: _dget(s, "db", "materials_subjects_distinct")),
        m("materials [photo-material]", lambda s: _dget(s, "db", "materials_photo")),
        m("materials [scan-material]", lambda s: _dget(s, "db", "materials_scan")),
        m("document_chunks", lambda s: _dget(s, "db", "document_chunks")),
        m("material_files", lambda s: _dget(s, "db", "material_files")),
        m("outbox pending", lambda s: _dget0(s, "db", "outbox_by_status", "pending")),
        m("outbox claimed", lambda s: _dget0(s, "db", "outbox_by_status", "claimed")),
        m("outbox dead", lambda s: _dget0(s, "db", "outbox_by_status", "dead")),
        m("teachers", lambda s: _dget(s, "db", "teachers")),
        m("teacher_reviews", lambda s: _dget(s, "db", "teacher_reviews")),
        m("discovered_sources всего", lambda s: _dget(s, "db", "discovered_total")),
        m("discovered candidate", lambda s: _dget(s, "db", "discovered_candidates")),
        m("discovered approved", lambda s: _discovered_count(s, "approved")),
        m("discovered rejected", lambda s: _discovered_count(s, "rejected")),
        m("scraped_items_queue всего", lambda s: _dget(s, "db", "queue_total")),
        m("queue pending", lambda s: _dget0(s, "db", "queue_by_moderation", "pending")),
        m("queue approved", lambda s: _dget0(s, "db", "queue_by_moderation", "approved")),
        m("queue rejected", lambda s: _dget0(s, "db", "queue_by_moderation", "rejected")),
        m("web_sources active", lambda s: _dget(s, "db", "web_sources_active")),
        m("web_sources frozen (NXDOMAIN)", lambda s: _dget(s, "db", "web_sources_frozen")),
        m("web_sources всего", lambda s: _dget(s, "db", "web_sources_total")),
        m("unmapped_subject_candidates pending", lambda s: _dget(s, "db", "unmapped_subject_candidates", "pending")),
        m("tg_media_retries pending", lambda s: _dget(s, "db", "tg_media_retries", "pending")),
        m("tg_media_retries dead", lambda s: _dget(s, "db", "tg_media_retries", "dead")),
        m("MinIO objects", lambda s: _dget(s, "minio", "objects")),
        m("MinIO orphans", lambda s: _dget(s, "minio", "orphans")),
        m("MinIO missing", lambda s: _dget(s, "minio", "missing")),
        m("Redis celery queue", lambda s: _dget(s, "redis", "queues", "celery")),
        m("Redis high queue", lambda s: _dget(s, "redis", "queues", "high")),
        m("Redis bulk-fast queue", lambda s: _dget(s, "redis", "queues", "bulk-fast")),
        m("Redis bulk queue", lambda s: _dget(s, "redis", "queues", "bulk")),
        m("Redis llm_budget text_calls", lambda s: _dget(s, "redis", "quotas", "text_calls")),
        m("Redis llm_budget vision_calls", lambda s: _dget(s, "redis", "quotas", "vision_calls")),
        m("Redis llm_budget yuan", lambda s: _dget(s, "redis", "quotas", "yuan")),
        m("Redis rl:* ключей", lambda s: _dget(s, "redis", "rl_keys")),
    ]


def _anomaly_rows(before, after):
    def m(label, key):
        b = _dget(before, "db", "anomalies", key)
        a = _dget(after, "db", "anomalies", key)
        return (label, b, a, _delta_str(b, a))

    return [
        m("дубли document_chunks (группы material_id+md5)", "dup_chunk_groups"),
        m("approved без файлов", "approved_without_files"),
        m("rejected с файлами", "rejected_with_files"),
        m("processing > 15 минут", "processing_over_15m"),
        m("кривые/короткие заголовки (needs-rename ≈)", "needs_rename"),
    ]


def _stats_table(baseline, ticks):
    """Таблица RAM/CPU/PIDs/Restarts/OOM по контейнерам."""
    series: dict[str, dict[str, Any]] = {}
    for snap in [baseline] + list(ticks or []):
        stats = (snap or {}).get("stats") or {}
        if not isinstance(stats, dict) or "error" in stats:
            continue
        for svc, item in stats.items():
            if not isinstance(item, dict):
                continue
            entry = series.setdefault(
                svc, {"ram": [], "cpu": [], "pids": [], "restarts": 0, "oom": False}
            )
            if item.get("ram_mib") is not None:
                entry["ram"].append(float(item["ram_mib"]))
            if item.get("cpu_pct") is not None:
                entry["cpu"].append(float(item["cpu_pct"]))
            if item.get("pids") is not None:
                entry["pids"].append(int(item["pids"]))
            if item.get("restart_count") is not None:
                entry["restarts"] = max(entry["restarts"], int(item["restart_count"]))
            if item.get("oom_killed"):
                entry["oom"] = True
    rows = []
    for svc in sorted(series.keys(), key=lambda n: (SERVICES.index(n) if n in SERVICES else 99, n)):
        data = series[svc]
        rams = [r for r in data["ram"] if r is not None]
        cpus = data["cpu"]
        pids = data["pids"]
        first = data["ram"][0] if data["ram"] else None
        last = data["ram"][-1] if data["ram"] else None
        delta = round(last - first, 1) if first is not None and last is not None else None
        rows.append((
            svc, first, min(rams) if rams else None, max(rams) if rams else None,
            last, delta,
            round(sum(cpus) / len(cpus), 1) if cpus else None,
            round(max(cpus), 1) if cpus else None,
            max(pids) if pids else None,
            data["restarts"],
            data["oom"],
        ))
    return rows


def _scheduler_section(ticks, interval_minutes):
    stale_ticks = 0
    max_gap_sec = 0.0
    last_seen = None
    for snap in ticks or []:
        scr = _dget(snap, "health", "scraper") or {}
        lt = parse_iso(scr.get("last_tick"))
        if lt is None:
            stale_ticks += 1
            continue
        if last_seen is None:
            last_seen = lt
            continue
        if lt > last_seen:
            gap = (lt - last_seen).total_seconds()
            max_gap_sec = max(max_gap_sec, gap)
            last_seen = lt
        else:
            stale_ticks += 1

    def longest_held(key):
        current = 0
        longest = 0
        for snap in ticks or []:
            held = bool(_dget(snap, "health", "scraper", key))
            current = current + 1 if held else 0
            longest = max(longest, current)
        return longest

    p_ticks = longest_held("pipeline_held")
    t_ticks = longest_held("telegram_held")
    last_snap = (list(ticks or []) or [None])[-1] or {}
    scr = _dget(last_snap, "health", "scraper") or {}
    return {
        "stale_ticks": stale_ticks,
        "max_last_tick_gap_sec": round(max_gap_sec, 1),
        "pipeline_held_longest_ticks": p_ticks,
        "pipeline_held_longest_min": p_ticks * int(interval_minutes),
        "telegram_held_longest_ticks": t_ticks,
        "telegram_held_longest_min": t_ticks * int(interval_minutes),
        "last_tick": scr.get("last_tick"),
        "last_error": scr.get("last_error"),
    }


def _build_errors_section(groups):
    lines = ["## 4. Ошибки и предупреждения (сводный каталог)", ""]
    items = list((groups or {}).values())
    if not items:
        lines.append("Ошибок и предупреждений в логах за прогон не найдено.")
        lines.append("")
        return lines
    errors = sorted([g for g in items if g.get("severity") == "error"], key=lambda g: -int(g.get("count") or 0))
    warns = sorted([g for g in items if g.get("severity") != "error"], key=lambda g: -int(g.get("count") or 0))
    lines.append(
        "Итого: error-групп **%d** (строк %d), warn-групп **%d** (строк %d)."
        % (
            len(errors), sum(int(g.get("count") or 0) for g in errors),
            len(warns), sum(int(g.get("count") or 0) for g in warns),
        )
    )
    lines.append("")
    for title, group_list in (
        ("### Ошибки (ERROR/CRITICAL/Traceback/500/Timeout/SSL/PermissionError/AuthKeyDuplicated)", errors),
        ("### Предупреждения (WARNING/FloodWait/429/SSL/timeout)", warns),
    ):
        lines.append(title)
        lines.append("")
        if not group_list:
            lines.append("_нет_")
            lines.append("")
            continue
        lines.append("| Сервис | Строк | Первый | Последний | Сигнатура / пример |")
        lines.append("|---|---:|---|---|---|")
        for group in group_list[:80]:
            sample = str(group.get("sample") or group.get("signature") or "").replace("|", "\\|").replace("\n", " ")[:160]
            lines.append(
                "| %s | %s | %s | %s | `%s` |"
                % (group.get("service"), group.get("count"), group.get("first_ts") or "-", group.get("last_ts") or "-", sample)
            )
        lines.append("")
    return lines


def _build_rescrape_sections(state: dict[str, Any], last: dict[str, Any]) -> list[str]:
    args = state.get("args") or {}
    yuan_to_rub = float(args.get("yuan_to_rub") or 12.0)
    tracker = RescrapeBudgetTracker.from_snapshots(
        state.get("baseline"), state.get("ticks"), yuan_to_rub=yuan_to_rub
    )
    b_sum = tracker.summary()
    db = (last or {}).get("db") or {}
    san = db.get("sanitization_telemetry") or {}
    san_status = db.get("sanitization_by_status") or {}
    queue_adapter = db.get("queue_by_adapter") or {}

    red_events = sum(int(((t.get("logs") or {}).get("redactions_events") or 0)) for t in (state.get("ticks") or []))
    red_sum = sum(int(((t.get("logs") or {}).get("redactions_sum") or 0)) for t in (state.get("ticks") or []))
    red_avg = round(red_sum / red_events, 2) if red_events else 0.0

    lines = ["## 6. Телеметрия BinarySanitizer, воронка адаптеров и 48h бюджет LLM", ""]
    lines.append("### 6a. BinarySanitizer")
    lines.append(f"- Статусы `material_files`: `{san_status}`")
    lines.append(
        "- `total_files=%s`, `clean_or_skipped=%s`, `legacy=%s (%.2f%%)`, "
        "`redacted=%s (%.2f%%)`, лог `worker` `redactions_events=%d`, `avg=%.2f`"
        % (
            san.get("total_files", 0),
            san.get("clean_or_skipped", 0),
            san.get("legacy_count", 0),
            float(san.get("legacy_ratio") or 0.0) * 100.0,
            san.get("redacted_count", 0),
            float(san.get("redacted_ratio") or 0.0) * 100.0,
            red_events,
            red_avg,
        )
    )
    lines.append("")
    lines.append("### 6b. Воронка `scraped_items_queue` по адаптерам")
    lines.append(f"- Распределение: `{queue_adapter}`")
    lines.append("")
    lines.append("### 6c. Многодневный расход LLM (`llm_budget:*` через 00:00 МСК)")
    lines.append(
        f"- Итого за прогон ({b_sum['days_count']} дн. МСК): "
        f"фон `{b_sum['total_yuan']:.4f}¥` (`{b_sum['total_rub']:.2f}₽`), "
        f"live `{b_sum['total_live_yuan']:.4f}¥`, "
        f"всего `{b_sum['total_all_yuan']:.4f}¥` (`{b_sum['total_all_rub']:.2f}₽` при курсе `{yuan_to_rub:.1f} ₽/¥`); "
        f"`text_calls={b_sum['total_text_calls']}`, `vision_calls={b_sum['total_vision_calls']}`."
    )
    if b_sum["by_day"]:
        lines.append("")
        lines.append("| День (МСК) | text_calls | vision_calls | Фон ¥ | Live ¥ | Итого ₽ |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for day, d in b_sum["by_day"].items():
            lines.append(
                f"| {day} | {d['text_calls']} | {d['vision_calls']} | "
                f"{d['yuan']:.4f} | {d['live_yuan']:.4f} | {d['rub']:.2f} |"
            )
    lines.append("")
    alerts = state.get("alerts_history") or []
    if alerts:
        lines.append(f"### 6d. Сработавшие алерты ({len(alerts)})")
        for item in alerts[-20:]:
            lines.append(f"- `[{item.get('time_utc')}]` `{item.get('severity')}` `{item.get('signature')}`: {item.get('message')}")
        lines.append("")
    lines.append("")
    kpi = evaluate_rescrape_kpis(last or {})
    if kpi.get("available"):
        lines.append("### 6e. Целевые KPI и счётчики M3")
        for name, item in (kpi.get("checks") or {}).items():
            val = item.get("value")
            status_lbl = "PASS" if item.get("passed") is True else ("FAIL" if item.get("passed") is False else "N/A")
            lines.append(f"- `{name}`: value=`{val}`, target=`{item.get('target')}`, status=`{status_lbl}`")
        info = kpi.get("info") or {}
        lines.append(
            f"- `unmapped_subject_candidates`: `{info.get('unmapped_subject_candidates')}` | "
            f"`tg_media_retries`: `{info.get('tg_media_retries')}` | "
            f"`web_sources_frozen`: `{info.get('web_sources_frozen', 0)}`"
        )
        lines.append("")
    return lines


def _build_activity_section(last_db):
    db = last_db or {}
    lines = ["## 5. Активность за прогон: новые/отключённые источники и материалы", ""]
    new_disc = db.get("new_discovered_since") or []
    lines.append("### discovered_sources (новые за прогон): %d" % len(new_disc))
    lines.append("")
    for item in new_disc[:20]:
        ident = str(item.get("identifier") or "").replace("|", "\\|")[:100]
        lines.append("- #%s [%s/%s] `%s`" % (item.get("id"), item.get("source_type"), item.get("status"), ident))
    if new_disc:
        lines.append("")
    new_mat = db.get("new_materials_since") or []
    lines.append("### Новые материалы за прогон: %d (до 30)" % len(new_mat))
    lines.append("")
    for item in new_mat[:30]:
        title = str(item.get("title") or "").replace("\n", " ")[:90]
        lines.append("- #%s [%s/%s] %s" % (item.get("id"), item.get("status"), item.get("moderation_status"), title))
    if new_mat:
        lines.append("")
    crawl_errors = db.get("crawl_runs_errors_since") or []
    lines.append("### crawl_runs с ошибками/partial за прогон: %d" % len(crawl_errors))
    lines.append("")
    for item in crawl_errors[:15]:
        err = str(item.get("error_summary") or "").replace("\n", " ")[:120]
        lines.append("- run #%s source=%s status=%s: %s" % (item.get("id"), item.get("source_id"), item.get("status"), err))
    if crawl_errors:
        lines.append("")
    return lines


def build_summary_markdown(state: dict[str, Any]) -> str:
    args = state.get("args") or {}
    baseline = state.get("baseline") or {}
    ticks = state.get("ticks") or []
    groups = state.get("groups") or {}
    last = ticks[-1] if ticks else baseline
    interval = int(args.get("interval_minutes") or 5)
    duration = int(args.get("duration_minutes") or 0)
    started = state.get("started_at_utc") or baseline.get("time_utc")
    finished = state.get("finished_at_utc") or (last or {}).get("time_utc")
    lines = [
        "# Soak-тест: сводка наблюдателя (`%s`)" % state.get("run_id"),
        "",
        "- Старт (UTC): %s; окончание: %s" % (started, finished),
        "- Режим: `%s`; план: %s мин, интервал %s мин; тиков: %s из %s"
        % (
            "rescrape-soak" if args.get("rescrape_soak") else "standard",
            duration, interval, len(ticks), state.get("total_ticks"),
        ),
        "- Хост: %s; Python %s; compose-dir: `%s`" % (state.get("host"), state.get("python"), args.get("compose_dir")),
    ]
    xray_info = state.get("xray_summary")
    if isinstance(xray_info, dict):
        xray_path = xray_info.get("report_path") or "docs/audits/soak_xray_report.md"
        an_cnt = int(xray_info.get("anomalies_count") or 0)
        an_codes = ", ".join(xray_info.get("anomaly_codes") or []) or "нет"
        lines.append(
            "- X-Ray отчёт: [%s](%s) | аномалии: **%d** (`%s`)"
            % (xray_path, xray_path, an_cnt, an_codes)
        )
    else:
        lines.append("- X-Ray отчёт: [docs/audits/soak_xray_report.md](docs/audits/soak_xray_report.md)")
    if state.get("finalized_early"):
        lines.append("- **Внимание:** прогон прерван досрочно (Ctrl+C) — отчёт содержит данные на момент остановки.")
    lines.extend(["", "## 1. Счётчики: Было на старте → Стало через %s → Дельта" % state.get("elapsed_human", "-"), ""])
    lines.append("| Счётчик | Было на старте | Стало | Дельта |")
    lines.append("|---|---:|---:|---:|")
    for label, before, after, delta in _metric_rows(baseline, last):
        lines.append("| %s | %s | %s | %s |" % (label, _fmt_value(before), _fmt_value(after), delta))
    lines.extend(["", "### 1b. Аномалии целостности", "", "| Аномалия | Было | Стало | Дельта |", "|---|---:|---:|---:|"])
    for label, before, after, delta in _anomaly_rows(baseline, last):
        lines.append("| %s | %s | %s | %s |" % (label, _fmt_value(before), _fmt_value(after), delta))
    lines.extend(["", "## 2. RAM / CPU / Restarts / OOM по контейнерам", ""])
    lines.append("| Контейнер | RAM start | RAM min | RAM max | RAM end | Δ RAM | CPU avg % | CPU max % | PIDs max | Restarts | OOM |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for svc, first, low, high, end, delta, cpu_avg, cpu_max, pids_max, restarts, oom in _stats_table(baseline, ticks):
        delta_str = ("%+0.1f" % delta) if isinstance(delta, (int, float)) else "-"
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (svc, _fmt_value(first), _fmt_value(low), _fmt_value(high), _fmt_value(end),
               delta_str, _fmt_value(cpu_avg), _fmt_value(cpu_max), _fmt_value(pids_max), restarts, oom)
        )
    sched = _scheduler_section(ticks, interval)
    last_scr = _dget(last, "health", "scraper") or {}
    lines.extend([
        "",
        "## 3. Проверка зависаний планировщика",
        "",
        "- Сэмплов, где `last_tick` не двигался: **%s** из %s" % (sched["stale_ticks"], len(ticks)),
        "- Максимальная пауза `last_tick`: **%s c**; `pipeline.lock` max ~**%s мин**; `telegram.lock` max ~**%s мин**"
        % (sched["max_last_tick_gap_sec"], sched["pipeline_held_longest_min"], sched["telegram_held_longest_min"]),
        "- Последний `last_tick`: %s; `last_error`: %s" % (last_scr.get("last_tick"), last_scr.get("last_error")),
        "",
    ])
    lines.extend(_build_errors_section(groups))
    lines.extend(_build_activity_section(_dget(last, "db")))
    lines.extend(_build_rescrape_sections(state, last))
    return "\n".join(lines).replace("\r", "") + "\n"


class SoakMarkdownReporter:
    """Обёртка генерации и записи Markdown-отчёта soak-прогона (UTF-8 без BOM, LF)."""

    def render(self, state: dict[str, Any]) -> str:
        return build_summary_markdown(state)

    def write(self, path, state: dict[str, Any]) -> None:
        from pathlib import Path

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = self.render(state)
        target.write_bytes(content.encode("utf-8"))
