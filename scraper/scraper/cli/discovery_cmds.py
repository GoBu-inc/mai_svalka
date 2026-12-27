"""CLI-команды discovery, GitHub-сбора и full-sync (сплит F.3)."""
from __future__ import annotations

import argparse
import json
import re

from .. import repository
from ..settings import get_settings


def _split_queries(raw: object) -> list[str] | None:
    value = str(raw or "").strip()
    if not value:
        return None
    return [item.strip() for item in value.split("|") if item.strip()]


def cmd_sync_github_mai(args: argparse.Namespace) -> int:
    """Фаза 8: массовый сбор учебных материалов МАИ с GitHub (антишум + БД)."""
    from ..adapters.github_mai import CHECKPOINT_PATH, run_github_source

    settings = get_settings()
    github_sources = [
        source
        for source in repository.list_sources()
        if str(source.get("adapter_name") or "").strip().lower() == "github_mai"
    ]
    source = None
    wanted = getattr(args, "source", None)
    if wanted:
        source = repository.get_source(int(wanted))
        if source and str(source.get("adapter_name") or "").strip().lower() != "github_mai":
            source = None
    elif github_sources:
        source = github_sources[0]

    dry_run = bool(getattr(args, "dry_run", False))
    if source is None and not dry_run:
        print("Источник с adapter_name=github_mai не найден. Выполните: python -m scraper seed")
        return 1
    if source is None:
        source = {"id": 0, "name": "github_mai dry-run", "config_json": {}}

    institutes: set[int] | None = None
    raw_institutes = getattr(args, "institutes", None)
    if raw_institutes:
        institutes = {
            int(item) for item in re.split(r"[,\s]+", str(raw_institutes).strip()) if item
        }

    stats = run_github_source(
        settings,
        source,
        trigger="manual",
        max_repos=int(getattr(args, "max_repos", 0) or 0),
        max_files=int(getattr(args, "max_files", 0) or 0),
        max_per_repo=int(getattr(args, "max_per_repo", 0) or 0),
        institutes=institutes,
        dry_run=dry_run,
        checkpoint=getattr(args, "checkpoint", None) or str(CHECKPOINT_PATH),
        resume=bool(getattr(args, "resume", False)) and not bool(getattr(args, "fresh", False)),
        images_only=bool(getattr(args, "images_only", False)),
    )
    print(json.dumps(stats.report(), ensure_ascii=False, indent=2))
    return 0 if not stats.ingest_failures else 1


def cmd_discover(args: argparse.Namespace) -> int:
    """Пакет D: автопоиск источников (`discover --dry-run` / реальный прогон)."""
    from ..discovery import run_github_discovery

    report = run_github_discovery(
        get_settings(),
        dry_run=bool(getattr(args, "dry_run", False)),
        max_repos=int(getattr(args, "max_repos", 0) or 0) or None,
        queries=_split_queries(getattr(args, "queries", "")),
        expand_authors=not bool(getattr(args, "no_authors", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if not report.get("error") else 1


def cmd_retro_discover(args: argparse.Namespace) -> int:
    """Пакет H: ретро-проход по БД и README (`--dry-run` по умолчанию / `--apply`)."""
    from ..retro_discover import run_retro_discover

    report = run_retro_discover(
        get_settings(),
        apply=bool(getattr(args, "apply", False)),
        max_repos=int(getattr(args, "max_repos", 0) or 0) or 10,
        max_rows=int(getattr(args, "max_rows", 0) or 0) or 20000,
        max_candidates=int(getattr(args, "max_candidates", 0) or 0) or 40,
        scan_github=not bool(getattr(args, "no_github", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") == "ok" else 1


def cmd_web_discovery(args: argparse.Namespace) -> int:
    """Пакет H: активный веб-поиск (DuckDuckGo + GitLab + Я.Диск + `t.me`)."""
    from ..web_discovery import run_web_discovery

    report = run_web_discovery(
        get_settings(),
        dry_run=bool(getattr(args, "dry_run", False)),
        max_queries=int(getattr(args, "max_queries", 0) or 0) or None,
        queries=_split_queries(getattr(args, "queries", "")),
        verify=not bool(getattr(args, "no_verify", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") in {"ok", "rate_limited"} else 1


def cmd_tg_discovery(args: argparse.Namespace) -> int:
    """Пакет H: глобальный поиск публичных Telegram-каналов МАИ."""
    from ..tg_discovery import run_tg_discovery

    report = run_tg_discovery(
        get_settings(),
        dry_run=bool(getattr(args, "dry_run", False)),
        max_queries=int(getattr(args, "max_queries", 0) or 0) or None,
        queries=_split_queries(getattr(args, "queries", "")),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") in {"ok", "skipped"} else 1


def cmd_full_sync(_args: argparse.Namespace) -> int:
    """Полный автоматический цикл под межпроцессным lock."""
    from ..full_sync import run_full_sync

    summary = run_full_sync(get_settings())
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0 if summary.get("ok") else 1


def register_discovery_commands(sub: argparse._SubParsersAction) -> None:
    p_gh = sub.add_parser(
        "sync-github-mai",
        help="массовый сбор учебных материалов МАИ с GitHub (антишум + привязка к БД)",
    )
    p_gh.add_argument("--source", default=None)
    p_gh.add_argument("--dry-run", action="store_true")
    p_gh.add_argument("--max-repos", type=int, default=60)
    p_gh.add_argument("--max-files", type=int, default=0)
    p_gh.add_argument("--max-per-repo", type=int, default=12)
    p_gh.add_argument("--institutes", default=None)
    p_gh.add_argument("--checkpoint", default=None)
    p_gh.add_argument("--resume", action="store_true")
    p_gh.add_argument("--fresh", action="store_true")
    p_gh.add_argument("--images-only", action="store_true")
    p_gh.set_defaults(func=cmd_sync_github_mai)

    p_disc = sub.add_parser(
        "discover",
        help="автопоиск новых источников МАИ (GitHub Search + репо автора) → discovered_sources",
    )
    p_disc.add_argument("--dry-run", action="store_true")
    p_disc.add_argument("--max-repos", type=int, default=0)
    p_disc.add_argument("--queries", default="")
    p_disc.add_argument("--no-authors", action="store_true")
    p_disc.set_defaults(func=cmd_discover)

    p_web_disc = sub.add_parser(
        "web-discovery",
        help="веб-поиск учебных сайтов, папок Я.Диска и t.me (DuckDuckGo + GitLab)",
    )
    p_web_disc.add_argument("--dry-run", action="store_true")
    p_web_disc.add_argument("--max-queries", type=int, default=0)
    p_web_disc.add_argument("--queries", default="")
    p_web_disc.add_argument("--no-verify", action="store_true")
    p_web_disc.set_defaults(func=cmd_web_discovery)

    p_tg_disc = sub.add_parser(
        "tg-discovery",
        help="глобальный поиск публичных Telegram-каналов МАИ (под telegram.lock)",
    )
    p_tg_disc.add_argument("--dry-run", action="store_true")
    p_tg_disc.add_argument("--max-queries", type=int, default=0)
    p_tg_disc.add_argument("--queries", default="")
    p_tg_disc.set_defaults(func=cmd_tg_discovery)

    p_retro = sub.add_parser(
        "retro-discover",
        help="ретро-проход: ссылки из материалов/очереди/чанков и README → discovered_sources",
    )
    p_retro.add_argument("--apply", action="store_true")
    p_retro.add_argument("--dry-run", action="store_true")
    p_retro.add_argument("--max-repos", type=int, default=0)
    p_retro.add_argument("--max-rows", type=int, default=0)
    p_retro.add_argument("--max-candidates", type=int, default=0)
    p_retro.add_argument("--no-github", action="store_true")
    p_retro.set_defaults(func=cmd_retro_discover)

    sub.add_parser(
        "full-sync",
        help="полный цикл под lock: TG → GitHub → сайты МАИ → overnight → автохил",
    ).set_defaults(func=cmd_full_sync)
