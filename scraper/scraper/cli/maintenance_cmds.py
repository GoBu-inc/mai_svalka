"""CLI-команды самохила, автохила, очереди и dHash (сплит F.3)."""
from __future__ import annotations

import argparse
import json
import re

from ..settings import get_settings

_QUEUE_NOISE_RE = re.compile(
    r"(?:титульн\w+\s+лист|отзыв\s+консультант|заключени\w+\s+рецензент|реценз\w*|"
    r"об\s+утверждении\s+требований|гост\s*\d|раздаточн\w+\s+материал\s+к\s+д[рк])",
    re.IGNORECASE,
)
_QUEUE_GENERIC_TITLE_RE = re.compile(
    r"^учебн\w*\s+материал\w*(?:\s*\d{1,3})?$", re.IGNORECASE
)


def _queue_is_noise(item: dict) -> tuple[bool, str]:
    title = str(item.get("title") or "")
    filename = str(item.get("filename") or "")
    if _QUEUE_NOISE_RE.search(title) or _QUEUE_NOISE_RE.search(filename):
        return True, "noise: служебный документ (титульник/отзыв/ГОСТ)"
    source_type = str(item.get("source_type") or "")
    if _QUEUE_GENERIC_TITLE_RE.match(title.strip()) and source_type == "edu_archive":
        return True, "noise: безликое имя из студенческого архива"
    return False, ""


def cmd_queue_pending(args: argparse.Namespace) -> int:
    """`queue-pending` — просмотр и пакетный разбор `pending` вне Telegram (M-1)."""
    from .. import repository

    items = repository.pending_queue_items(limit=int(getattr(args, "limit", 100) or 100))
    if getattr(args, "json", False):
        payload = [
            {
                "id": int(item["id"]),
                "source_type": item.get("source_type"),
                "title": item.get("title"),
                "filename": item.get("filename"),
                "url": item.get("url"),
                "ai_confidence": (
                    float(item["ai_confidence"])
                    if item.get("ai_confidence") is not None
                    else None
                ),
                "noise": _queue_is_noise(item),
            }
            for item in items
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"pending (кроме telegram): {len(items)}")
        for item in items:
            noisy, _reason = _queue_is_noise(item)
            mark = "!" if noisy else " "
            print(
                f"{mark}{int(item['id']):>5} | {str(item.get('source_type') or '-'):<10} | "
                f"{str(item.get('title') or '-')[:44]:<44} | "
                f"{str(item.get('filename') or '-')[:26]:<26} | {str(item.get('url') or '')[:46]}"
            )

    def _ids(raw: str | None) -> list[int]:
        return [int(part) for part in re.split(r"[,\s]+", str(raw or "")) if part.isdigit()]

    approve_ids = _ids(getattr(args, "approve", None))
    reject_ids = _ids(getattr(args, "reject", None))

    if getattr(args, "reject_noise", False):
        for item in items:
            noisy, _reason = _queue_is_noise(item)
            if noisy and int(item["id"]) not in reject_ids:
                reject_ids.append(int(item["id"]))
    if getattr(args, "approve_valid", False):
        for item in items:
            item_id = int(item["id"])
            noisy, _reason = _queue_is_noise(item)
            if not noisy and item_id not in approve_ids and item_id not in reject_ids:
                approve_ids.append(item_id)

    approved = rejected = 0
    for item_id in approve_ids:
        repository.set_moderation_status(item_id, "approved", "queue-pending: approved")
        approved += 1
    for item_id in reject_ids:
        repository.set_moderation_status(item_id, "rejected", "queue-pending: rejected (noise)")
        rejected += 1
    if approve_ids or reject_ids:
        print(f"approved={approved}, rejected={rejected}")
    return 0


def cmd_autonomous_maintenance(args: argparse.Namespace) -> int:
    """Фаза 14: ежедневный «самохил» — дерево, ПДн, досье, гигиена хранилища."""
    from ..maintenance import MODULES, run_maintenance

    if args.only and args.only not in MODULES:
        print(f"ОШИБКА: неизвестный модуль {args.only} (доступно: {', '.join(MODULES)})")
        return 2
    try:
        summary = run_maintenance(
            get_settings(),
            limit=int(args.limit or 0),
            dossier_limit=args.dossier_limit,
            only=args.only,
            dry_run=bool(args.dry_run),
            log_path=args.log,
        )
    except ValueError as exc:
        print(f"ОШИБКА: {exc}")
        return 2
    if summary.get("skipped"):
        print(f"Пропущено: {summary['skipped']} (см. {summary.get('log')})")
        return 0
    errors = 0
    for module, stats in (summary.get("modules") or {}).items():
        print(f"{module}: {json.dumps(stats, ensure_ascii=False, default=str)}")
        if isinstance(stats, dict):
            errors += int(stats.get("errors") or 0)
    print(f"Лог: {summary.get('log')} (dry-run={summary.get('dry_run')})")
    return 1 if errors else 0


def cmd_backfill_dhash(args: argparse.Namespace) -> int:
    """Фаза 18: идемпотентный backfill dHash для исторических фото-материалов."""
    from ..backfill_dhash import run_backfill_dhash

    summary = run_backfill_dhash(
        get_settings(),
        limit=int(getattr(args, "limit", 0) or 0),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 1 if summary.get("errors") else 0


def cmd_autoheal(args: argparse.Namespace) -> int:
    """Фаза 18: двухуровневый автохил (`--mode fast|deep|recheck-all`)."""
    from ..autoheal import run_autoheal_deep, run_autoheal_fast, run_recheck_all

    settings = get_settings()
    mode = str(getattr(args, "mode", "fast") or "fast").lower()
    if mode == "deep":
        summary = run_autoheal_deep(
            settings,
            dry_run=bool(getattr(args, "dry_run", False)),
            limit=int(getattr(args, "limit", 0) or 0),
        )
    elif mode == "recheck-all":
        summary = run_recheck_all(
            settings,
            dry_run=bool(getattr(args, "dry_run", False)),
            limit=int(getattr(args, "limit", 0) or 0),
        )
    else:
        summary = run_autoheal_fast(
            settings,
            limit=int(getattr(args, "limit", 0) or 25),
            dry_run=bool(getattr(args, "dry_run", False)),
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 1 if summary.get("errors") else 0


def register_maintenance_commands(sub: argparse._SubParsersAction) -> None:
    p_queue = sub.add_parser(
        "queue-pending",
        help="pending вне Telegram: просмотр/пакетное одобрение и отклонение шума",
    )
    p_queue.add_argument("--limit", type=int, default=100)
    p_queue.add_argument("--json", action="store_true")
    p_queue.add_argument("--approve", default="")
    p_queue.add_argument("--reject", default="")
    p_queue.add_argument("--approve-valid", action="store_true")
    p_queue.add_argument("--reject-noise", action="store_true")
    p_queue.set_defaults(func=cmd_queue_pending)

    p_maint = sub.add_parser(
        "autonomous_maintenance",
        help="самохил: дерево навигации, ПДн, досье преподавателей, гигиена хранилища",
    )
    p_maint.add_argument("--limit", type=int, default=0)
    p_maint.add_argument("--dossier-limit", type=int, default=None)
    p_maint.add_argument(
        "--only",
        default=None,
        choices=["tree", "pii", "dossiers", "storage", "reports"],
    )
    p_maint.add_argument("--dry-run", action="store_true")
    p_maint.add_argument("--log", default=None)
    p_maint.set_defaults(func=cmd_autonomous_maintenance)

    p_dhash = sub.add_parser(
        "backfill-dhash",
        help="идемпотентно посчитать dHash старым фото-материалам (material_phashes)",
    )
    p_dhash.add_argument("--limit", type=int, default=0)
    p_dhash.add_argument("--dry-run", action="store_true")
    p_dhash.set_defaults(func=cmd_backfill_dhash)

    p_autoheal = sub.add_parser(
        "autoheal",
        help="автохил: быстрый санитар (fast) или глубокая ревизия (deep)",
    )
    p_autoheal.add_argument(
        "--mode",
        choices=["fast", "deep", "recheck-all"],
        default="fast",
    )
    p_autoheal.add_argument("--limit", type=int, default=0)
    p_autoheal.add_argument("--dry-run", action="store_true")
    p_autoheal.set_defaults(func=cmd_autoheal)
