"""Пакет F1: прогон автопилота источников по `discovered_sources` (CLI).

По умолчанию — **dry-run** (без изменений в БД и без вызовов DeepSeek):
`python -m app.seeds.auto_decide_discovered`
Применить решения: `python -m app.seeds.auto_decide_discovered --apply`
(не более `--ai-calls` коротких AI-проверок пограничных кандидатов за проход).
"""
from __future__ import annotations

import argparse
import asyncio
import json

from app.db import SessionLocal
from app.services import discovery_autopilot


async def run(*, apply: bool, ai_calls: int, limit: int) -> dict:
    async with SessionLocal() as db:
        report = await discovery_autopilot.run_auto_decide(
            db,
            dry_run=not apply,
            limit=limit,
            allow_ai=apply,
            ai_calls_limit=ai_calls,
        )
        post_check = await discovery_autopilot.post_check_auto_sources(db, dry_run=not apply)
    return {"auto_decide": report, "post_check": post_check}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Автопилот кандидатов discovered_sources")
    parser.add_argument("--apply", action="store_true", help="применить решения в БД")
    parser.add_argument("--ai-calls", type=int, default=discovery_autopilot.AI_MAX_CALLS_PER_RUN)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--json", action="store_true", help="печатать полный JSON-отчёт")
    args = parser.parse_args(argv)

    report = asyncio.run(run(apply=args.apply, ai_calls=max(0, args.ai_calls), limit=args.limit))
    decide = report["auto_decide"]
    post_check = report["post_check"]
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(
        f"[{mode}] кандидатов={decide['scanned']} approve={decide['approved']} "
        f"reject={decide['rejected']} waiting={decide['waiting']} ai_calls={decide['ai_calls']}"
    )
    print(
        f"[{mode}] post-check: проверено={post_check['checked']} "
        f"отключено={post_check['disabled']}"
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in decide["items"]:
            print(
                f"  #{item['id']:>3} {item['source_type']:<12} score={item['score']:>3} "
                f"{item['decision']:<8} {item.get('decided_by') or '-':<28} "
                f"{item['identifier'][:60]} :: {str(item.get('reason') or '')[:90]}"
            )
        for item in post_check["items"]:
            if item.get("verdict") != "ok":
                print(
                    f"  [post-check] #{item['id']:>3} {item['identifier'][:60]} "
                    f"verdict={item['verdict']} :: {item['reason']}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
