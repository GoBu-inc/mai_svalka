"""CLI-команды Telegram-сборщика (сплит F.3)."""
from __future__ import annotations

import argparse
import asyncio
import json
import re

from ..settings import get_settings

DIALOG_TYPE_ORDER = {"channel": 0, "megagroup": 1, "group": 2}
_TG_AUTH_ERROR_MARKERS = (
    "TelegramAuthError", "AuthKeyUnregistered", "Unauthorized",
    "не авторизована", "сессия не авторизована", "нет авторизованной сессии",
)


def _render_dialog_table(rows: list) -> str:
    """Таблица `Название | Тип | ID | @username` (без личных переписок и телефонов)."""
    if not rows:
        return "(нет групп/каналов — аккаунт не состоит в группах и не администрирует каналы)"
    name_width = max(24, min(48, max(len(row.title) for row in rows)))
    header = f"{'Название':<{name_width}} | {'Тип':<9} | {'ID':>15} | @username"
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            f"{row.title[:name_width]:<{name_width}} | {row.kind:<9} | {row.chat_id:>15} | {row.handle or '—'}"
        )
    return "\n".join(lines)


async def _collect_dialogs(settings, *, limit: int):
    from ..tg.telethon import TelegramGateway

    async with TelegramGateway(settings) as gateway:
        return await gateway.list_dialogs(limit=limit)


def _split_channels(raw: str | None) -> list[str]:
    return [item.strip() for item in re.split(r"[,\s]+", str(raw or "")) if item.strip()]


def cmd_tg(args: argparse.Namespace) -> int:
    """Telegram-сборщик: login | sync | listen | probe (Фаза 3)."""
    settings = get_settings()
    action = getattr(args, "tg_command", "")

    if action == "login":
        from ..tg.telethon import interactive_login, interactive_login_to_file

        try:
            if bool(getattr(args, "print_string", False)):
                asyncio.run(interactive_login(settings))
                return 0
            print(f"Готово: {asyncio.run(interactive_login_to_file(settings))}")
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"Авторизация не удалась: {type(exc).__name__}: {exc}")
            print("Проверьте TG_API_ID/TG_API_HASH и (при необходимости) TG_PROXY.")
            return 1

    if action == "probe":
        from ..tg.collector import probe

        source_id = int(args.source) if getattr(args, "source", None) else None
        try:
            report = asyncio.run(probe(settings, source_id=source_id))
        except Exception as exc:  # noqa: BLE001
            report = {"ready": settings.tg_ready, "problems": settings.tg_config_problems(), "sources": [], "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        if not report.get("ready"):
            print("\nРежим ожидания: сборщик не запустится, пока не заполнены ключи.")
        return 0

    if not settings.tg_ready:
        print("Telegram-сборщик не настроен:")
        for problem in settings.tg_config_problems():
            print(f"  - {problem}")
        if action == "listen":
            from ..tg.collector import wait_mode

            return wait_mode(settings)
        return 0

    if action == "listen":
        from ..tg.collector import listen

        asyncio.run(listen(settings))
        return 0
    if action == "sync":
        from ..tg.collector import sync_all

        results = asyncio.run(
            sync_all(
                settings,
                limit=int(args.limit) if getattr(args, "limit", 0) else None,
                source_id=int(args.source) if getattr(args, "source", None) else None,
            )
        )
        if not results:
            print("Нечего синхронизировать: нет активных Telegram-источников")
            return 0
        for item in results:
            print(json.dumps(item, ensure_ascii=False))
        return 0

    print("Неизвестная команда tg. Доступно: login | sync | listen | probe")
    return 2


def cmd_tg_login(args: argparse.Namespace) -> int:
    from ..tg.telethon import interactive_login_to_file

    settings = get_settings()
    if not settings.tg_keys_ready:
        print("Нужны TG_API_ID и TG_API_HASH в .env (значения не выводятся).")
        return 1
    try:
        path = asyncio.run(interactive_login_to_file(settings, getattr(args, "session", None)))
    except Exception as exc:  # noqa: BLE001
        print(f"Авторизация не удалась: {type(exc).__name__}: {exc}")
        return 1
    print(f"Готово: {path}")
    return 0


def cmd_tg_list_chats(args: argparse.Namespace) -> int:
    settings = get_settings()
    problems = settings.tg_auth_problems()
    if problems:
        print("Сессия не готова:")
        for problem in problems:
            print(f"  - {problem}")
        return 0
    try:
        rows = asyncio.run(_collect_dialogs(settings, limit=int(getattr(args, "limit", 0) or 0)))
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось получить список чатов: {type(exc).__name__}: {exc}")
        return 1

    rows.sort(key=lambda row: (DIALOG_TYPE_ORDER.get(row.kind, 9), -row.participants, row.title))
    if bool(getattr(args, "json", False)):
        payload = [
            {"title": r.title, "kind": r.kind, "chat_id": r.chat_id, "username": r.username, "participants": r.participants}
            for r in rows
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(_render_dialog_table(rows))
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.kind] = counts.get(row.kind, 0) + 1
    summary = ", ".join(f"{kind}={counts[kind]}" for kind in DIALOG_TYPE_ORDER if kind in counts)
    print(f"\nВсего групп/каналов: {len(rows)} ({summary or '—'}); личные переписки не выводятся.")
    return 0


def cmd_tg_discover(args: argparse.Namespace) -> int:
    from ..tg.discover import run_discover

    report = asyncio.run(
        run_discover(
            get_settings(),
            dry_run=bool(getattr(args, "dry_run", False)),
            limit_queries=int(getattr(args, "limit_queries", 0) or 0),
            depth=int(getattr(args, "depth", 1) or 0),
            max_channels=int(getattr(args, "max_channels", 0) or 0),
            channels=_split_channels(getattr(args, "channels", None)),
            config_path=getattr(args, "config", None),
            candidates_path=getattr(args, "candidates", None),
            fresh=bool(getattr(args, "fresh", False)),
        )
    )
    if not report.get("ready"):
        print("Разведка не запущена — не хватает настроек:")
        for problem in report.get("problems") or []:
            print(f"  - {problem}")
        return 0
    print(report.get("table") or "")
    print(f"\nЗапросов: {len(report.get('queries') or [])}; проверено каналов: {report.get('channels_checked')}")
    print(f"Итог: {json.dumps(report.get('summary') or {}, ensure_ascii=False)}")
    if report.get("error"):
        print(f"{'Остановлено по FloodWait' if report.get('stopped') else 'Ошибка'}: {report.get('error')}")
    if report.get("saved_to"):
        print(f"Кандидаты: {report['saved_to']}")
    return 0


def cmd_sync_tg_mai(args: argparse.Namespace) -> int:
    from ..tg.harvester import sync_tg_channels

    settings = get_settings()
    report = asyncio.run(
        sync_tg_channels(
            settings,
            channels=_split_channels(getattr(args, "channels", None)),
            dry_run=bool(getattr(args, "dry_run", False)),
            max_messages=int(getattr(args, "max_messages", 0) or settings.tg_sync_max_messages),
            max_files=int(getattr(args, "max_files", 0) or 0),
            max_per_channel=int(getattr(args, "max_per_channel", 0) or 0),
            resume=not bool(getattr(args, "fresh", False)),
            config_path=getattr(args, "config", None),
            checkpoint_path=getattr(args, "checkpoint", None),
            chats_path=getattr(args, "chats_file", None),
        )
    )
    if not report.get("ready"):
        print("Сбор не запущен:")
        for problem in report.get("problems") or []:
            print(f"  - {problem}")
        if report.get("error"):
            print(f"  - {report['error']}")
        return 0
    print(json.dumps({k: report.get(k) for k in ("dry_run", "channels", "checkpoint")}, ensure_ascii=False, indent=2))
    print(json.dumps(report.get("stats") or {}, ensure_ascii=False, indent=2))
    error_text = str(report.get("error") or "")
    if error_text:
        print(f"Ошибка: {error_text}")
    if any(marker in error_text for marker in _TG_AUTH_ERROR_MARKERS):
        return 2
    return 0 if not (report.get("stats") or {}).get("ingest_failures") else 1


def cmd_tg_probe_chat(args: argparse.Namespace) -> int:
    from ..tg.collector import entity_title, normalized_chat_id
    from ..tg.telethon import TelegramGateway

    settings = get_settings()
    problems = settings.tg_auth_problems()
    if problems:
        for problem in problems:
            print(f"  - {problem}")
        return 0
    chat_ref = str(getattr(args, "chat", "") or "").strip()
    limit = max(1, int(getattr(args, "limit", 300) or 300))

    async def run() -> dict:
        async with TelegramGateway(settings) as gateway:
            entity = await gateway.resolve_chat(chat_ref)
            is_forum = bool(getattr(entity, "forum", False))
            topics = list(await gateway.fetch_topics(entity)) if is_forum else []
            titles = {int(item.topic_id): str(item.title) for item in topics}
            messages = await gateway.fetch_history(entity, limit=limit)
            topic_counts: dict[str, int] = {}
            photos = documents = texts = 0
            for msg in messages:
                if str(getattr(msg, "kind", "") or "") in ("photo", "album"):
                    photos += 1
                if getattr(msg, "document", None) is not None:
                    documents += 1
                if str(getattr(msg, "text", "") or "").strip():
                    texts += 1
                tid = getattr(msg, "topic_id", None) or (1 if is_forum else None)
                key = f"{tid}:{titles.get(int(tid), '')}" if tid else "no-topic"
                topic_counts[key] = topic_counts.get(key, 0) + 1
            ids = [int(m.message_id) for m in messages]
            return {
                "chat": chat_ref, "title": entity_title(entity), "chat_id": normalized_chat_id(entity),
                "forum": is_forum, "topics_count": len(topics),
                "topics": [{"id": t.topic_id, "title": t.title} for t in topics[:40]],
                "limit": limit, "messages_scanned": len(messages),
                "photos": photos, "documents": documents, "texts": texts,
                "id_min": min(ids) if ids else None, "id_max": max(ids) if ids else None,
                "topic_messages": dict(sorted(topic_counts.items(), key=lambda pair: -pair[1])),
            }

    try:
        print(json.dumps(asyncio.run(run()), ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Probe не удался: {type(exc).__name__}: {exc}")
        return 1


def cmd_backfill_tg_originals(args: argparse.Namespace) -> int:
    from ..tg.backfill_originals import run_tg_backfill

    report = run_tg_backfill(
        get_settings(),
        apply=bool(getattr(args, "apply", False)),
        stage=str(getattr(args, "stage", "all") or "all"),
        limit=int(getattr(args, "limit", 0) or 0),
        reindex_mode=str(getattr(args, "reindex_mode", "smart") or "smart"),
        checkpoint_path=str(getattr(args, "checkpoint", "/app/.state/w2_02b_tg_checkpoint.json")),
        delay_min=float(getattr(args, "delay_min", 2.0) or 2.0),
        delay_max=float(getattr(args, "delay_max", 4.0) or 4.0),
        report_path=str(getattr(args, "report", "/tmp/w2_02b_tg_report.json")),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def register_tg_commands(sub: argparse._SubParsersAction) -> None:
    p_tg = sub.add_parser("tg", help="Telegram-сборщик (Telethon, read-only)")
    tg_sub = p_tg.add_subparsers(dest="tg_command", required=True)
    p_ll = tg_sub.add_parser("login", help="авторизация → /app/.state/tg_user.session")
    p_ll.add_argument("--print-string", action="store_true")
    p_ll.set_defaults(func=cmd_tg)
    p_sync = tg_sub.add_parser("sync", help="разовый проход по истории чата")
    p_sync.add_argument("--source", default=None)
    p_sync.add_argument("--limit", type=int, default=0)
    p_sync.set_defaults(func=cmd_tg)
    tg_sub.add_parser("listen", help="слушать новые сообщения (tg_collector)").set_defaults(func=cmd_tg)
    p_probe = tg_sub.add_parser("probe", help="проверка настроек и резолв чатов")
    p_probe.add_argument("--source", default=None)
    p_probe.set_defaults(func=cmd_tg)

    p_tl = sub.add_parser("tg-login", help="авторизация Telethon → /app/.state/tg_user.session")
    p_tl.add_argument("--session", default=None)
    p_tl.set_defaults(func=cmd_tg_login)

    p_lc = sub.add_parser("tg-list-chats", help="группы/каналы аккаунта с chat_id")
    p_lc.add_argument("--limit", type=int, default=0)
    p_lc.add_argument("--json", action="store_true")
    p_lc.set_defaults(func=cmd_tg_list_chats)

    p_disc = sub.add_parser("tg-discover", help="разведка каналов МАИ (read-only)")
    for arg, kw in (
        ("--dry-run", {"action": "store_true"}), ("--limit-queries", {"type": int, "default": 0}),
        ("--depth", {"type": int, "default": 1}), ("--max-channels", {"type": int, "default": 0}),
        ("--channels", {"default": None}), ("--config", {"default": None}),
        ("--candidates", {"default": None}), ("--fresh", {"action": "store_true"}),
    ):
        p_disc.add_argument(arg, **kw)
    p_disc.set_defaults(func=cmd_tg_discover)

    p_mai = sub.add_parser("sync-tg-mai", help="сбор из approved-каналов и tg_chats.txt")
    for arg, kw in (
        ("--channels", {"default": None}), ("--chats-file", {"default": None}),
        ("--dry-run", {"action": "store_true"}), ("--max-messages", {"type": int, "default": 0}),
        ("--max-files", {"type": int, "default": 0}), ("--max-per-channel", {"type": int, "default": 0}),
        ("--resume", {"action": "store_true"}), ("--fresh", {"action": "store_true"}),
        ("--checkpoint", {"default": None}), ("--config", {"default": None}),
    ):
        p_mai.add_argument(arg, **kw)
    p_mai.set_defaults(func=cmd_sync_tg_mai)

    p_pc = sub.add_parser("tg-probe-chat", help="read-only probe чата/форума")
    p_pc.add_argument("--chat", required=True)
    p_pc.add_argument("--limit", type=int, default=300)
    p_pc.set_defaults(func=cmd_tg_probe_chat)

    p_bf = sub.add_parser("backfill-tg-originals", help="добор оригиналов из Telegram")
    mode = p_bf.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    p_bf.add_argument("--stage", choices=["all", "false-pdf", "courseworks", "labs", "rest"], default="all")
    p_bf.add_argument("--limit", type=int, default=0)
    p_bf.add_argument("--reindex-mode", choices=["always", "smart", "never"], default="smart")
    p_bf.add_argument("--checkpoint", default="/app/.state/w2_02b_tg_checkpoint.json")
    p_bf.add_argument("--delay-min", type=float, default=2.0)
    p_bf.add_argument("--delay-max", type=float, default=4.0)
    p_bf.add_argument("--report", default="/tmp/w2_02b_tg_report.json")
    p_bf.set_defaults(func=cmd_backfill_tg_originals)
