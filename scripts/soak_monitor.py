#!/usr/bin/env python3
"""Автономный наблюдатель soak-теста (stdlib, Windows-хост, тонкий CLI-фасад).

Запуск:
    python scripts/soak_monitor.py --duration-minutes 240 --interval-minutes 5
    python scripts/soak_monitor.py --rescrape-soak --duration-minutes 2880 --interval-minutes 10
    python scripts/soak_monitor.py --rescrape-soak --duration-minutes 0  # 1 пробный тик
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from soak.collectors import (  # noqa: E402
    collect_db, collect_health, collect_minio, collect_redis, collect_stats,
)
from soak.log_analyzer import collect_logs  # noqa: E402
from soak.report_md import SoakMarkdownReporter, build_summary_markdown  # noqa: E402
from soak.rescrape_checks import TelegramAlertSender, evaluate_alerts  # noqa: E402
from soak.shell_clients import (  # noqa: E402
    DEFAULT_BACKEND_URL, DEFAULT_SCRAPER_URL, MSK,
    discover_services, load_env_defaults, safe_print,
)


def _dget(data, *path):
    cur = data
    for key in path:
        cur = cur.get(key) if isinstance(cur, dict) else None
    return cur


def collect_snapshot(
    compose_dir, args, services_map, since_iso, *,
    do_minio, seen, groups, index=0, total=0, elapsed=0.0,
):
    """Полный снимок одного тика (`baseline` при `index == 0`)."""
    now = datetime.now(timezone.utc)
    snapshot = {
        "type": "tick" if index else "baseline",
        "index": index,
        "total": total,
        "time_utc": now.isoformat(),
        "time_msk": now.astimezone(MSK).isoformat(),
        "elapsed_sec": round(elapsed, 1),
        "stats": collect_stats(compose_dir, services_map),
        "health": collect_health(args.backend_url, args.scraper_url),
        "db": collect_db(compose_dir, since_iso, db_user=args.db_user, db_name=args.db_name),
        "redis": collect_redis(compose_dir),
        "minio": collect_minio(compose_dir) if do_minio else None,
    }
    if index or args.duration_minutes == 0:
        snapshot["logs"] = collect_logs(compose_dir, int(args.interval_minutes) + 1, seen, groups)
    else:
        snapshot["logs"] = {
            "errors": 0, "warnings": 0, "samples": [], "groups_total": 0,
            "redactions_events": 0, "redactions_sum": 0, "redactions_avg": 0.0,
            "auth_key_duplicated": False,
        }
    return snapshot


def format_progress(snapshot, index, total, elapsed_sec, prev_last_tick) -> str:
    db = snapshot.get("db") or {}
    mod = db.get("materials_by_moderation") or {}
    logs = snapshot.get("logs") or {}
    ram = _dget(snapshot.get("stats") or {}, "backend", "ram_mib")
    last_tick = _dget(snapshot, "health", "scraper", "last_tick")
    fresh = "fresh" if last_tick and last_tick != prev_last_tick else "stale"
    hours, mins = int(elapsed_sec // 3600), int((elapsed_sec % 3600) // 60)
    return (
        "[%d/%d %02d:%02d] mat: %s/%s/%s | disc: %s | errs: %s | warn: %s | "
        "ram_backend: %sM | tick: %s"
        % (
            index, total, hours, mins,
            mod.get("approved", "-"), mod.get("pending", "-"), mod.get("rejected", "-"),
            db.get("discovered_total", "-"),
            logs.get("errors", 0), logs.get("warnings", 0),
            "-" if ram is None else ram, fresh,
        )
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Автономный наблюдатель soak-теста (stdlib, Windows-хост)")
    parser.add_argument("--duration-minutes", type=int, default=240, help="длительность прогона (0 = 1 пробный тик)")
    parser.add_argument("--interval-minutes", type=int, default=5, help="интервал тика (по умолчанию 5)")
    parser.add_argument("--out-dir", default=str(ROOT_DIR / "docs" / "soak_logs"), help="каталог для JSONL/summary")
    parser.add_argument("--compose-dir", default=str(ROOT_DIR), help="каталог docker compose")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL, help="URL backend")
    parser.add_argument("--scraper-url", default=DEFAULT_SCRAPER_URL, help="URL health scraper")
    parser.add_argument("--rescrape-soak", action="store_true", help="режим 48h пересбора F6-4 + живой отчёт/TG-алерты")
    parser.add_argument("--yuan-to-rub", type=float, default=12.0, help="курс ¥ -> ₽ (по умолчанию 12.0)")
    parser.add_argument("--db-user", default=None, help="пользователь PostgreSQL (дефолт из .env)")
    parser.add_argument("--db-name", default=None, help="имя БД PostgreSQL (дефолт из .env)")
    parser.add_argument("--report-path", default=str(ROOT_DIR / "docs" / "audits" / "soak_run_report.md"), help="путь к отчёту --rescrape-soak")
    return parser


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    args = _build_parser().parse_args(argv)
    if args.duration_minutes < 0 or args.interval_minutes <= 0:
        safe_print("ERROR: --duration-minutes >= 0 и --interval-minutes > 0")
        return 2

    env_cfg = load_env_defaults(args.compose_dir)
    if not args.db_user:
        args.db_user = env_cfg.db_user
    if not args.db_name:
        args.db_name = env_cfg.db_name

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = out_dir / ("soak_%s.jsonl" % run_ts)
    summary_path = out_dir / ("soak_%s_summary.md" % run_ts)
    total_ticks = 0 if args.duration_minutes == 0 else max(1, int(round(args.duration_minutes / float(args.interval_minutes))))
    interval_seconds = float(args.interval_minutes) * 60.0
    since_iso = datetime.now(timezone.utc).isoformat()
    start_mono = time.monotonic()

    state = {
        "run_id": run_ts, "args": vars(args), "started_at_utc": since_iso,
        "total_ticks": total_ticks, "baseline": None, "ticks": [], "groups": {},
        "alerts_history": [], "host": platform.node(), "python": platform.python_version(),
        "elapsed_human": "0 мин",
    }
    seen: set = set()
    reporter = SoakMarkdownReporter()
    alerter = TelegramAlertSender(env_cfg.telegram_bot_token, env_cfg.tg_admin_chat_id)

    def append_jsonl(record):
        with jsonl_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def write_reports(finalized_early=False):
        state["finalized_early"] = finalized_early
        state["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        reporter.write(summary_path, state)
        if args.rescrape_soak and args.report_path:
            reporter.write(args.report_path, state)

    def process_alerts(snap, prev_snap):
        if not args.rescrape_soak:
            return
        events = evaluate_alerts(
            snap, prev_snapshot=prev_snap, ticks=state["ticks"] or [snap],
            interval_minutes=args.interval_minutes, max_daily_yuan=env_cfg.llm_max_daily_yuan,
        )
        if not events:
            return
        sent_sigs = set(alerter.send_alerts(events))
        for ev in events:
            state["alerts_history"].append({
                "time_utc": snap.get("time_utc"), "severity": ev.severity,
                "signature": ev.signature, "message": ev.message,
                "tg_sent": ev.signature in sent_sigs,
            })

    services_map = discover_services(args.compose_dir)
    safe_print("[soak] старт %s: mode=%s duration=%sмин interval=%sмин out=%s" % (
        since_iso, "rescrape" if args.rescrape_soak else "std", args.duration_minutes, args.interval_minutes, out_dir
    ))
    try:
        baseline = collect_snapshot(
            args.compose_dir, args, services_map, since_iso,
            do_minio=True, seen=seen, groups=state["groups"], index=0, total=total_ticks, elapsed=0.0,
        )
    except Exception as exc:  # noqa: BLE001
        baseline = {"type": "baseline", "time_utc": since_iso, "error": str(exc)}
    state["baseline"] = baseline
    append_jsonl(baseline)
    process_alerts(baseline, None)
    write_reports()

    if args.duration_minutes == 0:
        safe_print("[soak] одиночный пробный тик выполнен. JSONL: %s" % jsonl_path)
        return 0

    prev_snap = baseline
    prev_last_tick = _dget(baseline, "health", "scraper", "last_tick")
    every = max(1, int(60 / max(1, int(args.interval_minutes))))
    try:
        for index in range(1, total_ticks + 1):
            target = start_mono + index * interval_seconds
            while (rem := target - time.monotonic()) > 0:
                time.sleep(min(1.0, rem))
            elapsed = time.monotonic() - start_mono
            do_minio = (index == 1) or (index == total_ticks) or (index % every == 0)
            snapshot = collect_snapshot(
                args.compose_dir, args, services_map, since_iso,
                do_minio=do_minio, seen=seen, groups=state["groups"],
                index=index, total=total_ticks, elapsed=elapsed,
            )
            state["ticks"].append(snapshot)
            state["elapsed_human"] = "%.0f мин" % (elapsed / 60.0)
            append_jsonl(snapshot)
            process_alerts(snapshot, prev_snap)
            write_reports()
            safe_print(format_progress(snapshot, index, total_ticks, elapsed, prev_last_tick))
            prev_snap = snapshot
            prev_last_tick = _dget(snapshot, "health", "scraper", "last_tick")
    except KeyboardInterrupt:
        safe_print("[soak] Ctrl+C — сохраняю сводку и выхожу")
        write_reports(finalized_early=True)
        return 0
    write_reports()
    safe_print("[soak] готово. JSONL: %s | summary: %s" % (jsonl_path, summary_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
