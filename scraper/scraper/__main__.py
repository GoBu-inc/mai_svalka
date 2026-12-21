"""CLI scraper: scheduler | run | seed | profile | reprofile | selftest | tg | tg-discover | sync-tg-mai | full-sync | tg-probe-chat | tg-login | tg-list-chats | autonomous_maintenance."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import re
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sqlalchemy import text

from . import repository
from .crawler import run_source
from .db import session
from .logging_setup import get_logger, setup_logging
from .settings import get_settings

logger = get_logger("cli")

SOURCE_FIELDS = (
    "name", "base_url", "source_type", "adapter_name", "crawl_interval_hours",
    "max_pages", "allowed_domains", "config_json", "is_active",
    # Фаза 3: поля Telegram-источника (для seed/telegram_sources.yaml).
    "chat_ref", "tg_chat_id", "default_institute_id", "default_subject_id",
    "last_message_id", "history_limit",
)


def _load_sources(path: str) -> list[dict]:
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return data.get("sources") or []


def cmd_seed(args: argparse.Namespace) -> int:
    path = args.file or "seed/sources.yaml"
    sources = _load_sources(path)
    if not sources:
        print(f"Файл {path} не содержит источников")
        return 1
    for item in sources:
        payload = {key: item[key] for key in SOURCE_FIELDS if key in item}
        payload.setdefault("allowed_domains", [])
        payload.setdefault("config_json", {})
        payload.setdefault("is_active", True)
        source_id = repository.upsert_source(payload)
        print(f"OK  {item.get('name')} -> id={source_id}")
    print(f"Источников обработано: {len(sources)}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.source:
        source = repository.get_source(int(args.source))
        if not source:
            print(f"Источник {args.source} не найден")
            return 1
        sources = [source]
    elif args.all:
        # Telegram-источники обслуживает tg_collector (Telethon), а не HTTP-краулер.
        sources = repository.list_crawlable_sources()
    else:
        print("Укажите --source ID или --all")
        return 1

    if args.max_pages:
        for source in sources:
            source["max_pages"] = int(args.max_pages)

    trigger = "manual" if args.force else "schedule"
    for source in sources:
        stats = run_source(settings, source, trigger=trigger)
        print(
            f"Источник {source['id']} '{source['name']}': страниц={stats.pages_scanned}, "
            f"изменено={stats.pages_changed}, создано={stats.items_created}, "
            f"пропущено={stats.items_skipped}"
        )
        if getattr(args, "once", False):
            break
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    from .scheduler import profile_teacher

    profile = profile_teacher(get_settings(), int(args.teacher))
    if not profile:
        print("Профиль не сформирован (мало данных или LLM недоступен)")
        return 1
    print(json.dumps(profile, ensure_ascii=False, indent=2))
    return 0


def cmd_reprofile(args: argparse.Namespace) -> int:
    from .scheduler import profile_pending

    base = get_settings()
    min_reviews = (
        int(args.min_reviews)
        if getattr(args, "min_reviews", None) is not None
        else base.min_reviews_for_profile
    )
    settings = dataclasses.replace(
        base, profile_batch=int(args.limit or 2), min_reviews_for_profile=min_reviews
    )
    force = bool(getattr(args, "force", False))
    only_missing = bool(getattr(args, "only_missing_subjects", False))
    print(
        f"Профилирую преподавателей с отзывами >= {min_reviews} (лимит {settings.profile_batch}"
        f"{', force' if force else ''}{', только без предметов' if only_missing else ''})"
    )
    done = profile_pending(
        settings, force=force, only_missing_subjects=only_missing, min_reviews=min_reviews
    )
    print(f"Досье обновлено: {done}")
    return 0


def _serve_fixtures(directory: Path, port: int) -> ThreadingHTTPServer:
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _cleanup_demo_material(demo_sha: str) -> int:
    """Удаляет тестовый материал selftest из БД и из MinIO (идемпотентно).

    `document_chunks`/`material_files` уходят каскадом (`ON DELETE CASCADE`), объект
    в bucket `materials` — через подписанный DELETE (`scraper.storage`). Элемент очереди
    помечается `rejected`, чтобы карточка модерации не висела в боте.
    """
    from . import storage

    removed = 0
    with session() as db:
        rows = db.execute(
            text(
                "SELECT mf.material_id, mf.storage_key FROM material_files mf "
                "WHERE mf.file_hash = :h"
            ),
            {"h": demo_sha},
        ).all()
        entries = [(int(row[0]), str(row[1])) for row in rows]
        material_ids = sorted({material_id for material_id, _key in entries})
        if material_ids:
            # Очередь модерации помечаем ДО удаления материала: FK обнуляет
            # `scraped_items_queue.material_id` (ON DELETE SET NULL) и строка иначе
            # осталась бы `approved` без привязки.
            queue_ids = [
                int(row[0])
                for row in db.execute(
                    text("SELECT id FROM scraped_items_queue WHERE material_id = ANY(:ids)"),
                    {"ids": material_ids},
                ).all()
            ]
            if queue_ids:
                db.execute(
                    text(
                        "UPDATE scraped_items_queue SET moderation_status = 'rejected', "
                        "moderation_note = 'selftest cleanup', updated_at = now() "
                        "WHERE id = ANY(:qids)"
                    ),
                    {"qids": queue_ids},
                )
            db.execute(
                text("DELETE FROM materials WHERE id = ANY(:ids)"),
                {"ids": material_ids},
            )
            removed = len(material_ids)

    for _material_id, key in entries:
        storage.delete_object(key)
    return removed


def cmd_selftest(args: argparse.Namespace) -> int:
    """Офлайн E2E: локальная фикстура + стаб LLM. Интернет не требуется."""
    fixtures = Path(__file__).resolve().parent.parent / "fixtures" / "demo_site"
    if not fixtures.exists():
        print(f"Нет фикстур: {fixtures}")
        return 1

    port = int(args.port or 8123)
    server = _serve_fixtures(fixtures, port)
    base_url = f"http://127.0.0.1:{port}/"

    source_id = repository.upsert_source(
        {
            "name": "SELFTEST demo site",
            "base_url": base_url,
            "source_type": "edu_archive",
            "adapter_name": "universal",
            "crawl_interval_hours": 8760,
            "max_pages": 5,
            "allowed_domains": ["127.0.0.1"],
            "config_json": {"seed_urls": [base_url], "max_depth": 2, "save_articles": True},
            "is_active": False,
        }
    )

    settings = dataclasses.replace(
        get_settings(),
        llm_provider="stub",
        allow_local_domains=True,
        delay_min=0.0,
        delay_max=0.05,
        max_ingest_per_run=1,
    )
    source = repository.get_source(source_id)

    # Детерминированный selftest: чистим состояние демо-источника от прошлых прогонов.
    with session() as db:
        for table in ("scraped_items_queue", "crawled_pages", "crawl_runs"):
            db.execute(text(f"DELETE FROM {table} WHERE source_id = :sid"), {"sid": source_id})

    stats = run_source(settings, source, trigger="manual")

    with session() as db:
        run_row = db.execute(
            text(
                "SELECT status, pages_scanned, pages_changed, items_created FROM crawl_runs "
                "WHERE source_id = :sid ORDER BY id DESC LIMIT 1"
            ),
            {"sid": source_id},
        ).first()
        queue_row = db.execute(
            text("SELECT count(*) FROM scraped_items_queue WHERE source_id = :sid"),
            {"sid": source_id},
        ).scalar_one()
        page_row = db.execute(
            text("SELECT count(*) FROM crawled_pages WHERE source_id = :sid"), {"sid": source_id}
        ).scalar_one()

    # --- Фаза 2: отзывы (адаптер teacher_reviews + entity resolution + дедуп) ---
    reviews_sid = repository.upsert_source(
        {
            "name": "SELFTEST reviews",
            "base_url": base_url,
            "source_type": "teacher_reviews",
            "adapter_name": "teacher_reviews",
            "crawl_interval_hours": 8760,
            "max_pages": 3,
            "allowed_domains": ["127.0.0.1"],
            "config_json": {
                "list_urls": [f"{base_url}teachers.html"],
                "save_articles": False,
                "max_depth": 1,
                "selectors": {
                    "review_container": ".review-item",
                    "teacher_name": ".teacher-name",
                    "rating": ".rating",
                    "date": "time[datetime]",
                    "text": ".review-text",
                    "subject": ".subject",
                    "department": ".department",
                },
            },
            "is_active": False,
        }
    )
    with session() as db:
        for table in ("scraped_items_queue", "crawl_runs"):
            db.execute(text(f"DELETE FROM {table} WHERE source_id = :sid"), {"sid": reviews_sid})
        # crawled_pages.url уникален глобально — чистим по префиксу демо-URL,
        # иначе страница отзывов считается уже обойдённой (фаза 1).
        db.execute(text("DELETE FROM crawled_pages WHERE url LIKE :pat"), {"pat": f"{base_url}%"})

    # сервер фикстур уже запущен выше и продолжает отдавать файлы
    run_source(settings, repository.get_source(reviews_sid), trigger="manual")
    with session() as db:
        teachers_count = db.execute(text("SELECT count(*) FROM teachers")).scalar_one()
        reviews_count = db.execute(text("SELECT count(*) FROM teacher_reviews")).scalar_one()
    server.shutdown()
    server.server_close()

    print("=== SELFTEST ===")
    print(f"страниц обойдено: {stats.pages_scanned}, изменено: {stats.pages_changed}")
    print(
        f"crawl_runs: status={run_row[0]}, scanned={run_row[1]}, changed={run_row[2]}, "
        f"created={run_row[3]}"
    )
    print(f"crawled_pages: {page_row}; scraped_items_queue: {queue_row}")
    print(f"teachers: {teachers_count}; teacher_reviews: {reviews_count}")

    import hashlib

    demo_sha = hashlib.sha256((fixtures / "demo-material.txt").read_bytes()).hexdigest()
    with session() as db:
        material_row = db.execute(
            text("SELECT count(*) FROM material_files WHERE file_hash = :h"), {"h": demo_sha}
        ).scalar_one()
    print(f"демо-файл в библиотеке (material_files): {material_row}")

    ok = (
        run_row[0] in ("ok", "partial")
        and page_row > 0
        and (queue_row > 0 or material_row > 0)
        and teachers_count >= 2
        and reviews_count >= 3
    )
    print("РЕЗУЛЬТАТ:", "OK" if ok else "FAIL")
    try:
        cleaned = _cleanup_demo_material(demo_sha)
        print(f"демо-материал удалён из библиотеки и MinIO: {cleaned}")
    except Exception as exc:  # noqa: BLE001 — уборка не должна влиять на вердикт
        print(f"WARN: демо-материал не подчищен: {type(exc).__name__}: {exc}")
    return 0 if ok else 2


def cmd_overnight(args: argparse.Namespace) -> int:
    """Ночной автономный прогон: институты → отзывы → материалы → досье."""
    from .overnight import run_overnight

    settings = get_settings()
    return run_overnight(
        settings,
        max_pages=int(getattr(args, "max_pages", 0) or 0),
        profile_batch=int(getattr(args, "profile_batch", 25) or 25),
        min_reviews=int(getattr(args, "min_reviews", 1) or 0),
        skip_crawl=bool(getattr(args, "skip_crawl", False)),
        skip_profile=bool(getattr(args, "skip_profile", False)),
    )


def cmd_harvest_materials(args: argparse.Namespace) -> int:
    """Массовый сбор учебных материалов: кафедры МАИ, mai904, strela, GitHub."""
    from .harvest import run_harvest

    return run_harvest(
        get_settings(),
        max_pages=int(getattr(args, "max_pages", 0) or 0),
        ingest_budget=int(getattr(args, "ingest_budget", 25) or 25),
        skip_github=bool(getattr(args, "skip_github", False)),
    )


def cmd_sync_github_mai(args: argparse.Namespace) -> int:
    """Фаза 8: массовый сбор учебных материалов МАИ с GitHub (антишум + БД)."""
    from .adapters.github_mai import CHECKPOINT_PATH, run_github_source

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


def cmd_crawl_preview(args: argparse.Namespace) -> int:
    """Пакет D: dry-run универсального краулера (без записи в БД/MinIO).

    Проходит sitemap.xml + BFS по учебному разделу сайта: SSRF-защита,
    deny/boost URL-фильтр, ETag/Last-Modified, очистка HTML. Ничего не
    скачивает в библиотеку и не пишет `crawled_pages`.
    """
    from collections import deque
    from urllib.parse import urlsplit

    from .extract.html_to_markdown import extract_text
    from .extract.links import collect_links
    from .extract.urls import canonicalize_url
    from .fetching import fetch_page, fetch_sitemap_urls, make_client
    from .site_filter import url_denied, url_priority

    settings = get_settings()
    start = canonicalize_url(str(args.url or ""))
    if not start:
        print("Некорректный URL")
        return 1
    host = (urlsplit(start).hostname or "").lower()
    max_pages = max(1, int(getattr(args, "max_pages", 5) or 5))
    max_depth = max(0, int(getattr(args, "max_depth", 2) or 0))
    report: dict[str, object] = {
        "url": start,
        "host": host,
        "max_pages": max_pages,
        "max_depth": max_depth,
        "sitemap_urls": 0,
        "pages": [],
        "filtered_denied": [],
        "errors": [],
    }
    seen: set[str] = {start}
    frontier: deque[tuple[str, int]] = deque([(start, 0)])
    verify_ssl = not bool(getattr(args, "insecure", False))
    with make_client(settings, verify=verify_ssl) as client:
        sitemap_urls = fetch_sitemap_urls(client, start, settings, limit=max_pages * 4)
        report["sitemap_urls"] = len(sitemap_urls)
        for link in sitemap_urls:
            canonical = canonicalize_url(link, start)
            if not canonical or canonical in seen:
                continue
            link_host = (urlsplit(canonical).hostname or "").lower()
            if link_host != host and not link_host.endswith("." + host):
                continue
            seen.add(canonical)
            if url_priority(canonical) > 0:
                frontier.appendleft((canonical, 1))
            else:
                frontier.append((canonical, 1))
        scanned = 0
        while frontier and scanned < max_pages:
            url, depth = frontier.popleft()
            if url_denied(url):
                report["filtered_denied"].append(url)
                continue
            scanned += 1
            page = fetch_page(client, url, settings, retries=1)
            if page is None:
                report["errors"].append({"url": url, "error": "fetch_failed_or_ssrf"})
                continue
            title, markdown = extract_text(page.html or "")
            report["pages"].append(
                {
                    "url": url,
                    "status": page.status,
                    "title": title[:120],
                    "markdown_chars": len(markdown),
                    "docs": [
                        link
                        for link, _text in collect_links(page.soup, page.final_url)
                        if link.lower().rsplit(".", 1)[-1] in {"pdf", "docx", "pptx", "djvu", "zip"}
                    ][:10],
                }
            )
            if depth + 1 <= max_depth:
                for link, _text in collect_links(page.soup, page.final_url):
                    canonical = canonicalize_url(link, page.final_url)
                    if not canonical or canonical in seen:
                        continue
                    link_host = (urlsplit(canonical).hostname or "").lower()
                    if link_host != host and not link_host.endswith("." + host):
                        continue
                    seen.add(canonical)
                    if url_denied(canonical):
                        report["filtered_denied"].append(canonical)
                        continue
                    if url_priority(canonical) > 0:
                        frontier.appendleft((canonical, depth + 1))
                    else:
                        frontier.append((canonical, depth + 1))
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    """Пакет D: автопоиск источников (`discover --dry-run` / реальный прогон).

    Сейчас это GitHub Search API по МАИ/шифрам групп + обход остальных
    публичных репо найденного автора; результаты идут в `discovered_sources`
    (`candidate`), approve/reject — в админ-боте (`/discover`) или API.
    """
    from .discovery import run_github_discovery

    settings = get_settings()
    dry_run = bool(getattr(args, "dry_run", False))
    queries = None
    raw_queries = str(getattr(args, "queries", "") or "").strip()
    if raw_queries:
        queries = [item.strip() for item in raw_queries.split("|") if item.strip()]
    report = run_github_discovery(
        settings,
        dry_run=dry_run,
        max_repos=int(getattr(args, "max_repos", 0) or 0) or None,
        queries=queries,
        expand_authors=not bool(getattr(args, "no_authors", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if not report.get("error") else 1


def _split_queries(raw: object) -> list[str] | None:
    value = str(raw or "").strip()
    if not value:
        return None
    return [item.strip() for item in value.split("|") if item.strip()]


def cmd_retro_discover(args: argparse.Namespace) -> int:
    """Пакет H: ретро-проход по БД и README (`--dry-run` по умолчанию / `--apply`)."""
    from .retro_discover import run_retro_discover

    settings = get_settings()
    apply = bool(getattr(args, "apply", False))
    report = run_retro_discover(
        settings,
        apply=apply,
        max_repos=int(getattr(args, "max_repos", 0) or 0) or 10,
        max_rows=int(getattr(args, "max_rows", 0) or 0) or 20000,
        max_candidates=int(getattr(args, "max_candidates", 0) or 0) or 40,
        scan_github=not bool(getattr(args, "no_github", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") == "ok" else 1


def cmd_web_discovery(args: argparse.Namespace) -> int:
    """Пакет H: активный веб-поиск (DuckDuckGo + GitLab + Я.Диск + `t.me`)."""
    from .web_discovery import run_web_discovery

    settings = get_settings()
    report = run_web_discovery(
        settings,
        dry_run=bool(getattr(args, "dry_run", False)),
        max_queries=int(getattr(args, "max_queries", 0) or 0) or None,
        queries=_split_queries(getattr(args, "queries", "")),
        verify=not bool(getattr(args, "no_verify", False)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") in {"ok", "rate_limited"} else 1


def cmd_tg_discovery(args: argparse.Namespace) -> int:
    """Пакет H: глобальный поиск публичных Telegram-каналов МАИ."""
    from .tg_discovery import run_tg_discovery

    settings = get_settings()
    report = run_tg_discovery(
        settings,
        dry_run=bool(getattr(args, "dry_run", False)),
        max_queries=int(getattr(args, "max_queries", 0) or 0) or None,
        queries=_split_queries(getattr(args, "queries", "")),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report.get("status") in {"ok", "skipped"} else 1


def cmd_scheduler(_args: argparse.Namespace) -> int:
    from .scheduler import run_forever

    run_forever()
    return 0


def cmd_sync_schedule_structure(args: argparse.Namespace) -> int:
    """Фаза 7A: структура расписания МАИ → `study_groups` + связи.

    Фаза 7D-2: `--weeks 6,7` (или `--week 7`) — докачка недель по всем активным
    группам из `study_groups` с мёржем связей и JSON-чекпоинтом.
    Фаза 9: `--group-first --weeks 1-5,8-18` — полный обход всех недель по группам
    (1 прогрев на группу, чекпоинт в `scraper/.state/`).
    """
    from pathlib import Path

    from .adapters.mai_schedule_structure import (
        DEFAULT_GROUP_CHECKPOINT,
        DEFAULT_GROUP_LOG,
        DEFAULT_WEEK_CHECKPOINT,
        parse_weeks_spec,
        sync_schedule_group_first,
        sync_schedule_structure,
        sync_schedule_weeks,
    )

    institutes: set[int] | None = None
    raw_institutes = getattr(args, "institutes", None)
    if raw_institutes:
        institutes = {int(item) for item in re.split(r"[,\s]+", raw_institutes.strip()) if item}

    raw_weeks = getattr(args, "weeks", None)
    exclude_weeks = getattr(args, "exclude_weeks", None)
    try:
        weeks = parse_weeks_spec(raw_weeks, exclude=exclude_weeks)
    except ValueError as exc:
        print(f"Ошибка --weeks/--exclude-weeks: {exc}")
        return 2
    single_week = getattr(args, "week", None)
    if single_week:
        weeks = sorted(set(weeks) | {int(single_week)})

    codes = {
        item.strip()
        for item in re.split(r"[,\s]+", str(getattr(args, "groups", None) or "").strip())
        if item.strip()
    }

    delay = (
        float(getattr(args, "delay_min", 0.6) or 0.6),
        float(getattr(args, "delay_max", 1.0) or 1.0),
    )
    dry_run = bool(getattr(args, "dry_run", False))

    if bool(getattr(args, "group_first", False)):
        if not weeks:
            weeks = parse_weeks_spec("1-18", exclude="6,7")
        stats = sync_schedule_group_first(
            get_settings(),
            weeks=weeks,
            groups=codes or None,
            institutes=institutes,
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            delay=delay,
            dry_run=dry_run,
            checkpoint=Path(
                getattr(args, "checkpoint", None) or str(DEFAULT_GROUP_CHECKPOINT)
            ),
            log_path=Path(getattr(args, "log", None) or str(DEFAULT_GROUP_LOG)),
            fresh=bool(getattr(args, "fresh", False)),
        )
    elif weeks:
        stats = sync_schedule_weeks(
            get_settings(),
            weeks=weeks,
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            institutes=institutes,
            delay=delay,
            dry_run=dry_run,
            checkpoint=Path(
                getattr(args, "checkpoint", None) or str(DEFAULT_WEEK_CHECKPOINT)
            ),
            fresh=bool(getattr(args, "fresh", False)),
        )
    else:
        stats = sync_schedule_structure(
            get_settings(),
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            institutes=institutes,
            delay=delay,
            dry_run=dry_run,
            skip_synced=bool(getattr(args, "skip_synced", False)),
        )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_mai_ppc(args: argparse.Namespace) -> int:
    """Фаза 7D-2: `ppc.php?guid=` → кафедра, учёная степень, должности в bio_raw."""
    from pathlib import Path

    from .adapters.mai_ppc import DEFAULT_CHECKPOINT, sync_mai_ppc

    stats = sync_mai_ppc(
        get_settings(),
        limit=int(getattr(args, "limit", 0) or 0),
        delay=(
            float(getattr(args, "delay_min", 1.2) or 1.2),
            float(getattr(args, "delay_max", 1.8) or 1.8),
        ),
        dry_run=bool(getattr(args, "dry_run", False)),
        checkpoint=Path(getattr(args, "checkpoint", None) or str(DEFAULT_CHECKPOINT)),
        fresh=bool(getattr(args, "fresh", False)),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_schedule_session(args: argparse.Namespace) -> int:
    """Фаза 7D-2 (заготовка): парсинг `session/index.php` без записи в БД."""
    from .adapters.mai_schedule_session import sync_schedule_session

    raw_groups = getattr(args, "groups", None)
    groups = (
        [item.strip() for item in re.split(r"[,\s]+", str(raw_groups)) if item.strip()]
        if raw_groups
        else None
    )
    stats = sync_schedule_session(
        get_settings(),
        groups=groups,
        limit=int(getattr(args, "limit", 0) or 0),
        delay=(
            float(getattr(args, "delay_min", 1.2) or 1.2),
            float(getattr(args, "delay_max", 1.8) or 1.8),
        ),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1

def cmd_sync_mai_staff(args: argparse.Namespace) -> int:
    """Фаза 7D-1: 70 staff-страниц → кафедры преподавателей и названия кафедр."""
    from .adapters.mai_sveden import sync_mai_staff

    stats = sync_mai_staff(
        get_settings(),
        delay=(
            float(getattr(args, "delay_min", 0.3) or 0.3),
            float(getattr(args, "delay_max", 0.5) or 0.5),
        ),
        dry_run=bool(getattr(args, "dry_run", False)),
        limit_pages=int(getattr(args, "limit_pages", 0) or 0),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_sveden_employees(args: argparse.Namespace) -> int:
    """Фаза 7D-1: `sveden/employees` → `teachers.subjects_json` и `bio_raw`."""
    from .adapters.mai_sveden import sync_sveden_employees

    stats = sync_sveden_employees(get_settings(), dry_run=bool(getattr(args, "dry_run", False)))
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def cmd_sync_sveden_programs(args: argparse.Namespace) -> int:
    """Фаза 7D-1: `obrazovanie_5` → таблица `study_programs` (без скачивания PDF)."""
    from .adapters.mai_sveden import sync_sveden_programs

    stats = sync_sveden_programs(get_settings(), dry_run=bool(getattr(args, "dry_run", False)))
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def cmd_tg(args: argparse.Namespace) -> int:
    """Telegram-сборщик: login | sync | listen | probe (Фаза 3)."""
    settings = get_settings()
    action = getattr(args, "tg_command", "")

    if action == "login":
        from .tg.telethon import interactive_login, interactive_login_to_file

        if bool(getattr(args, "print_string", False)):
            # Явный запрос строки для `.env` (печатает секрет в stdout — только по флагу).
            try:
                asyncio.run(interactive_login(settings))
            except Exception as exc:  # noqa: BLE001 — подсказка важнее трейсбека
                print(f"Авторизация не удалась: {type(exc).__name__}: {exc}")
                print("Проверьте TG_API_ID/TG_API_HASH и (при необходимости) TG_PROXY.")
                return 1
            return 0
        try:
            path = asyncio.run(interactive_login_to_file(settings))
        except Exception as exc:  # noqa: BLE001 — подсказка важнее трейсбека
            print(f"Авторизация не удалась: {type(exc).__name__}: {exc}")
            print("Проверьте TG_API_ID/TG_API_HASH и (при необходимости) TG_PROXY.")
            return 1
        # Фаза 12: `tg login` теперь СОХРАНЯЕТ сессию в файл (раньше только печатал
        # строку, и `sync-tg-mai` продолжал брать старый/отозванный файл).
        print(f"Готово: {path}")
        return 0

    if action == "probe":
        from .tg.collector import probe

        source_id = int(args.source) if getattr(args, "source", None) else None
        try:
            report = asyncio.run(probe(settings, source_id=source_id))
        except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
            report = {
                "ready": settings.tg_ready,
                "problems": settings.tg_config_problems(),
                "sources": [],
                "error": f"{type(exc).__name__}: {exc}",
            }
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        if not report.get("ready"):
            print()
            print("Режим ожидания: сборщик не запустится, пока не заполнены ключи.")
            print("Инструкция — docs/04_SCRAPER_SPEC.md, шаблон — .env.example.")
        return 0

    if not settings.tg_ready:
        problems = settings.tg_config_problems()
        print("Telegram-сборщик не настроен:")
        for problem in problems:
            print(f"  - {problem}")
        if action == "listen":
            # Сервис не должен падать: ждём настройки (перезапуск подхватит их).
            from .tg.collector import wait_mode

            return wait_mode(settings)
        return 0

    if action == "listen":
        from .tg.collector import listen

        asyncio.run(listen(settings))
        return 0

    if action == "sync":
        from .tg.collector import sync_all

        limit = int(args.limit) if getattr(args, "limit", 0) else None
        source_id = int(args.source) if getattr(args, "source", None) else None
        results = asyncio.run(sync_all(settings, limit=limit, source_id=source_id))
        if not results:
            print("Нечего синхронизировать: нет активных Telegram-источников")
            return 0
        for item in results:
            print(json.dumps(item, ensure_ascii=False))
        return 0

    print("Неизвестная команда tg. Доступно: login | sync | listen | probe")
    return 2


def cmd_tg_login(args: argparse.Namespace) -> int:
    """Фаза 9A: интерактивная авторизация Telethon → `/app/.state/tg_user.session`."""
    from .tg.telethon import interactive_login_to_file

    settings = get_settings()
    if not settings.tg_keys_ready:
        print("Нужны TG_API_ID и TG_API_HASH в .env (значения не выводятся).")
        return 1
    try:
        path = asyncio.run(
            interactive_login_to_file(settings, getattr(args, "session", None))
        )
    except Exception as exc:  # noqa: BLE001 — подсказка пользователю важнее трейсбека
        print(f"Авторизация не удалась: {type(exc).__name__}: {exc}")
        print(
            "Запускайте интерактивно: "
            "docker compose exec -it scraper python -m scraper tg-login"
        )
        return 1
    print(f"Готово: {path}")
    return 0


DIALOG_TYPE_ORDER = {"channel": 0, "megagroup": 1, "group": 2}


def _render_dialog_table(rows: list) -> str:
    """Таблица `Название | Тип | ID | @username` (без личных переписок и телефонов)."""
    if not rows:
        return "(нет групп/каналов — аккаунт не состоит в группах и не администрирует каналы)"
    name_width = max(24, min(48, max(len(row.title) for row in rows)))
    header = f"{'Название':<{name_width}} | {'Тип':<9} | {'ID':>15} | @username"
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            f"{row.title[:name_width]:<{name_width}} | {row.kind:<9} | {row.chat_id:>15} | "
            f"{row.handle or '—'}"
        )
    return "\n".join(lines)


async def _collect_dialogs(settings, *, limit: int):
    """Открывает gateway и читает диалоги (read-only, без скачивания сообщений)."""
    from .tg.telethon import TelegramGateway

    async with TelegramGateway(settings) as gateway:
        return await gateway.list_dialogs(limit=limit)


def cmd_tg_list_chats(args: argparse.Namespace) -> int:
    """Фаза 9B: группы/каналы аккаунта с `chat_id` (личные переписки не выводятся)."""
    settings = get_settings()
    problems = settings.tg_auth_problems()
    if problems:
        print("Сессия не готова:")
        for problem in problems:
            print(f"  - {problem}")
        print("Авторизация: docker compose exec -it scraper python -m scraper tg-login")
        return 0

    limit = int(getattr(args, "limit", 0) or 0)
    try:
        rows = asyncio.run(_collect_dialogs(settings, limit=limit))
    except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
        print(f"Не удалось получить список чатов: {type(exc).__name__}: {exc}")
        return 1

    rows.sort(key=lambda row: (DIALOG_TYPE_ORDER.get(row.kind, 9), -row.participants, row.title))
    if bool(getattr(args, "json", False)):
        print(
            json.dumps(
                [
                    {
                        "title": row.title,
                        "kind": row.kind,
                        "chat_id": row.chat_id,
                        "username": row.username,
                        "participants": row.participants,
                    }
                    for row in rows
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(_render_dialog_table(rows))
    print()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.kind] = counts.get(row.kind, 0) + 1
    summary = ", ".join(f"{kind}={counts[kind]}" for kind in DIALOG_TYPE_ORDER if kind in counts)
    print(f"Всего групп/каналов: {len(rows)} ({summary or '—'}); личные переписки не выводятся.")
    print(
        "Для сбора: @username (рекомендуется) в `approved` файла scraper/seed/tg_channels.yaml "
        "или `sync-tg-mai --channels @handle`."
    )
    return 0


def _split_channels(raw: str | None) -> list[str]:
    """`@a,@b` / `@a @b` → список ссылок (нормализация — в tg.discover)."""
    return [item.strip() for item in re.split(r"[,\s]+", str(raw or "")) if item.strip()]


def cmd_tg_discover(args: argparse.Namespace) -> int:
    """Фаза 9A: разведка каналов МАИ (read-only) + таблица кандидатов."""
    from .tg.discover import run_discover

    settings = get_settings()
    report = asyncio.run(
        run_discover(
            settings,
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
    print()
    print(
        f"Запросов: {len(report.get('queries') or [])}; "
        f"проверено каналов: {report.get('channels_checked')}"
    )
    print(f"Итог: {json.dumps(report.get('summary') or {}, ensure_ascii=False)}")
    if report.get("stopped"):
        print(f"Остановлено по FloodWait: {report.get('error')}")
    elif report.get("error"):
        print(f"Ошибка: {report.get('error')}")
    if report.get("saved_to"):
        print(f"Кандидаты: {report['saved_to']}")
    print(
        "Утверждение — руками: добавьте @handle в `approved` файла "
        "scraper/seed/tg_channels.yaml (или запустите sync-tg-mai --channels @handle)"
    )
    return 0


#: Признаки того, что сбор не запустился из-за авторизации/сети Telegram
#: (Фаза 12: явный код возврата, чтобы раннеры не считали это успехом).
_TG_AUTH_ERROR_MARKERS = (
    "TelegramAuthError",
    "AuthKeyUnregistered",
    "Unauthorized",
    "не авторизована",
    "сессия не авторизована",
    "нет авторизованной сессии",
)


def cmd_sync_tg_mai(args: argparse.Namespace) -> int:
    """Фаза 9A: сбор материалов из утверждённых каналов МАИ (антишум + БД).

    Без `--channels` читаются оба источника: `approved` из seed/tg_channels.yaml
    и числовые id приватных чатов/форумов из `.state/tg_chats.txt`.
    """
    from .tg.harvester import sync_tg_channels

    settings = get_settings()
    report = asyncio.run(
        sync_tg_channels(
            settings,
            channels=_split_channels(getattr(args, "channels", None)),
            dry_run=bool(getattr(args, "dry_run", False)),
            max_messages=int(
                getattr(args, "max_messages", 0) or settings.tg_sync_max_messages
            ),
            max_files=int(getattr(args, "max_files", 0) or 0),
            max_per_channel=int(getattr(args, "max_per_channel", 0) or 0),
            # Инкрементальный режим по умолчанию; `--fresh` начинает историю с 0.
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
    print(
        json.dumps(
            {key: report.get(key) for key in ("dry_run", "channels", "checkpoint")},
            ensure_ascii=False,
            indent=2,
        )
    )
    print(json.dumps(report.get("stats") or {}, ensure_ascii=False, indent=2))
    if report.get("error"):
        print(f"Ошибка: {report['error']}")
    stats = report.get("stats") or {}
    error_text = str(report.get("error") or "")
    if any(marker in error_text for marker in _TG_AUTH_ERROR_MARKERS):
        # Фаза 12: авторизация/сеть Telegram — отдельный код возврата (2).
        return 2
    return 0 if not stats.get("ingest_failures") else 1


def cmd_tg_probe_chat(args: argparse.Namespace) -> int:
    """Read-only probe одного чата/форума: топики, сообщения, фото/документы.

    Ничего не скачивает и не пишет в БД — безопасная проверка, что Telethon
    видит историю мегагруппы-форума, а не 0/12 сообщений.
    """
    from .tg.collector import entity_title, normalized_chat_id
    from .tg.telethon import TelegramGateway

    settings = get_settings()
    problems = settings.tg_auth_problems()
    if problems:
        print("Сессия не готова:")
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
            for message in messages:
                kind = str(getattr(message, "kind", "") or "")
                if kind in ("photo", "album"):
                    photos += 1
                if getattr(message, "document", None) is not None:
                    documents += 1
                if str(getattr(message, "text", "") or "").strip():
                    texts += 1
                topic_id = getattr(message, "topic_id", None)
                if is_forum and not topic_id:
                    topic_id = 1
                label = titles.get(int(topic_id), "") if topic_id else ""
                key = f"{topic_id}:{label}" if topic_id else "no-topic"
                topic_counts[key] = topic_counts.get(key, 0) + 1
            ids = [int(message.message_id) for message in messages]
            return {
                "chat": chat_ref,
                "title": entity_title(entity),
                "chat_id": normalized_chat_id(entity),
                "forum": is_forum,
                "topics_count": len(topics),
                "topics": [
                    {"id": item.topic_id, "title": item.title} for item in topics[:40]
                ],
                "limit": limit,
                "messages_scanned": len(messages),
                "photos": photos,
                "documents": documents,
                "texts": texts,
                "id_min": min(ids) if ids else None,
                "id_max": max(ids) if ids else None,
                "topic_messages": dict(
                    sorted(topic_counts.items(), key=lambda pair: -pair[1])
                ),
            }

    try:
        report = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
        print(f"Probe не удался: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_full_sync(args: argparse.Namespace) -> int:
    """Полный автоматический цикл под межпроцессным lock:
    sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance.
    """
    from .full_sync import run_full_sync

    summary = run_full_sync(get_settings())
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0 if summary.get("ok") else 1


#: M-1: служебные документы, которые не являются учебными материалами.
_QUEUE_NOISE_RE = re.compile(
    r"(?:титульн\w+\s+лист|отзыв\s+консультант|заключени\w+\s+рецензент|реценз\w*|"
    r"об\s+утверждении\s+требований|гост\s*\d|раздаточн\w+\s+материал\s+к\s+д[рк])",
    re.IGNORECASE,
)
#: Безликие имена («Учебный материал», «Учебный материал 6»).
_QUEUE_GENERIC_TITLE_RE = re.compile(r"^учебн\w*\s+материал\w*(?:\s*\d{1,3})?$", re.IGNORECASE)


def _queue_is_noise(item: dict) -> tuple[bool, str]:
    """Детерминированные правила «мусор ли это» для `queue-pending` (M-1)."""
    title = str(item.get("title") or "")
    filename = str(item.get("filename") or "")
    if _QUEUE_NOISE_RE.search(title) or _QUEUE_NOISE_RE.search(filename):
        return True, "noise: служебный документ (титульник/отзыв/ГОСТ)"
    source_type = str(item.get("source_type") or "")
    if _QUEUE_GENERIC_TITLE_RE.match(title.strip()) and source_type == "edu_archive":
        return True, "noise: безликое имя из студенческого архива"
    return False, ""


def cmd_queue_pending(args: argparse.Namespace) -> int:
    """`queue-pending` — просмотр и пакетный разбор `pending` вне Telegram (M-1).

    Примеры:
      python -m scraper queue-pending --list
      python -m scraper queue-pending --reject-noise
      python -m scraper queue-pending --approve 35,56,68
      python -m scraper queue-pending --approve-valid --reject-noise
    """
    from . import repository

    items = repository.pending_queue_items(limit=int(getattr(args, "limit", 100) or 100))

    if getattr(args, "json", False):
        payload = [
            {
                "id": int(item["id"]),
                "source_type": item.get("source_type"),
                "title": item.get("title"),
                "filename": item.get("filename"),
                "url": item.get("url"),
                "ai_confidence": float(item["ai_confidence"]) if item.get("ai_confidence") is not None else None,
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
    from .maintenance import MODULES, run_maintenance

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
    from .backfill_dhash import run_backfill_dhash

    summary = run_backfill_dhash(
        get_settings(),
        limit=int(getattr(args, "limit", 0) or 0),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 1 if summary.get("errors") else 0


def cmd_backfill_tg_originals(args: argparse.Namespace) -> int:
    """W2-02b: read-only добор оригинальных PDF/DOCX/PPTX из Telegram под telegram.lock."""
    from .tg.backfill_originals import run_tg_backfill

    settings = get_settings()
    report = run_tg_backfill(
        settings,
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


def cmd_autoheal(args: argparse.Namespace) -> int:
    """Фаза 18: двухуровневый автохил (`--mode fast|deep`); Пакет I: `recheck-all`."""
    from .autoheal import run_autoheal_deep, run_autoheal_fast, run_recheck_all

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


def build_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(prog="scraper", description="Сбор знаний МАИ")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scheduler", help="фоновый планировщик").set_defaults(func=cmd_scheduler)

    p_sched = sub.add_parser(
        "sync-schedule-structure",
        help="структура расписания МАИ: группы + связи «предмет ↔ преподаватель»",
    )
    p_sched.add_argument(
        "--limit-groups", type=int, default=0, help="тестовый прогон: первые N групп"
    )
    p_sched.add_argument("--institutes", default=None, help="точечно: 8,3,14")
    p_sched.add_argument(
        "--delay-min", type=float, default=0.6, help="минимальная пауза между запросами, с"
    )
    p_sched.add_argument(
        "--delay-max", type=float, default=1.0, help="максимальная пауза между запросами, с"
    )
    p_sched.add_argument("--dry-run", action="store_true", help="не писать в БД")
    p_sched.add_argument(
        "--skip-synced",
        action="store_true",
        help="пропустить группы, у которых уже есть связи (докачка)",
    )
    p_sched.add_argument(
        "--weeks",
        default=None,
        help="недели с диапазонами: 6,7 | 1-5,8-18 (Фаза 7D-2/9)",
    )
    p_sched.add_argument("--week", type=int, default=None, help="короткая форма --weeks N")
    p_sched.add_argument(
        "--exclude-weeks",
        default=None,
        help="исключить недели: 1-18 --exclude-weeks 6,7",
    )
    p_sched.add_argument(
        "--group-first",
        action="store_true",
        help="Фаза 9: обход по группам (1 прогрев + все недели), чекпоинт и лог в .state/",
    )
    p_sched.add_argument(
        "--groups",
        default=None,
        help="точечно по шифрам: М3О-211БВ-25,М8О-202БВ-25 (для --group-first)",
    )
    p_sched.add_argument(
        "--log",
        default=None,
        help="лог прогресса (по умолчанию scraper/.state/schedule_18w.log)",
    )
    p_sched.add_argument(
        "--checkpoint",
        default=None,
        help=(
            "путь JSON-чекпоинта (по умолчанию /tmp/schedule_weeks_progress.json, "
            "для --group-first — scraper/.state/schedule_18w_checkpoint.json)"
        ),
    )
    p_sched.add_argument(
        "--fresh", action="store_true", help="игнорировать чекпоинт и начать заново"
    )
    p_sched.set_defaults(func=cmd_sync_schedule_structure)

    p_ppc = sub.add_parser(
        "sync-mai-ppc",
        help="ppc.php?guid=: кафедра, учёная степень и должности преподавателей",
    )
    p_ppc.add_argument("--limit", type=int, default=0, help="тестовый прогон: первые N страниц")
    p_ppc.add_argument("--delay-min", type=float, default=1.2, help="пауза между запросами, с")
    p_ppc.add_argument("--delay-max", type=float, default=1.8)
    p_ppc.add_argument("--dry-run", action="store_true", help="посчитать без записи в БД")
    p_ppc.add_argument("--checkpoint", default=None, help="файл-чекпоинт (по умолчанию /tmp/mai_ppc_done.txt)")
    p_ppc.add_argument("--fresh", action="store_true", help="игнорировать чекпоинт")
    p_ppc.set_defaults(func=cmd_sync_mai_ppc)

    p_session = sub.add_parser(
        "sync-schedule-session",
        help="заготовка парсера сессии (session/index.php), без записи в БД",
    )
    p_session.add_argument("--groups", default=None, help="шифры групп через запятую (по умолчанию все)")
    p_session.add_argument("--limit", type=int, default=0, help="первые N групп")
    p_session.add_argument("--delay-min", type=float, default=1.2)
    p_session.add_argument("--delay-max", type=float, default=1.8)
    p_session.set_defaults(func=cmd_sync_schedule_session)

    # --- Фаза 7D-1: быстрые открытые справочники МАИ (HTML, без PDF) -----------
    p_staff = sub.add_parser(
        "sync-mai-staff",
        help="70 staff-страниц institutes.mai.ru: кафедры преподавателей и названия кафедр",
    )
    p_staff.add_argument("--delay-min", type=float, default=0.3, help="пауза между запросами, с")
    p_staff.add_argument("--delay-max", type=float, default=0.5)
    p_staff.add_argument("--limit-pages", type=int, default=0, help="тестовый прогон: первые N страниц")
    p_staff.add_argument("--dry-run", action="store_true", help="посчитать без записи в БД")
    p_staff.set_defaults(func=cmd_sync_mai_staff)

    p_emp = sub.add_parser(
        "sync-sveden-employees",
        help="sveden/employees: дисциплины в subjects_json и должность в bio_raw",
    )
    p_emp.add_argument("--dry-run", action="store_true", help="посчитать без записи в БД")
    p_emp.set_defaults(func=cmd_sync_sveden_employees)

    p_prog = sub.add_parser(
        "sync-sveden-programs",
        help="obrazovanie_5: программы и ссылки на PDF в таблицу study_programs",
    )
    p_prog.add_argument("--dry-run", action="store_true", help="только распарсить страницу")
    p_prog.set_defaults(func=cmd_sync_sveden_programs)

    p_seed = sub.add_parser("seed", help="загрузить источники из YAML")
    p_seed.add_argument("--file", default=None)
    p_seed.set_defaults(func=cmd_seed)

    p_run = sub.add_parser("run", help="ручной обход источника")
    p_run.add_argument("--source", default=None, help="id источника")
    p_run.add_argument("--all", action="store_true")
    p_run.add_argument("--max-pages", type=int, default=0)
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--once", action="store_true", help="только первый источник")
    p_run.set_defaults(func=cmd_run)

    p_profile = sub.add_parser("profile", help="профилировать преподавателя")
    p_profile.add_argument("--teacher", required=True)
    p_profile.set_defaults(func=cmd_profile)

    p_re = sub.add_parser("reprofile", help="обновить устаревшие досье")
    p_re.add_argument("--limit", type=int, default=2)
    p_re.add_argument(
        "--min-reviews",
        type=int,
        default=None,
        help="минимум отзывов для досье (по умолчанию SCRAPER_MIN_REVIEWS)",
    )
    p_re.add_argument(
        "--force",
        action="store_true",
        help="пересчитать даже свежие досье (игнорировать reviews_hash)",
    )
    p_re.add_argument(
        "--only-missing-subjects",
        action="store_true",
        help="только досье с пустым subjects_json (заполнить предметы)",
    )
    p_re.set_defaults(func=cmd_reprofile)

    p_night = sub.add_parser(
        "overnight", help="ночной автономный прогон: институты → отзывы → материалы → досье"
    )
    p_night.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="переопределить max_pages всех источников (0 — как в seed)",
    )
    p_night.add_argument(
        "--profile-batch", type=int, default=25, help="размер батча досье (по умолчанию 25)"
    )
    p_night.add_argument(
        "--min-reviews", type=int, default=1, help="минимум отзывов для досье (по умолчанию 1)"
    )
    p_night.add_argument(
        "--skip-crawl", action="store_true", help="только профилирование (без обхода сайтов)"
    )
    p_night.add_argument(
        "--skip-profile", action="store_true", help="только обход сайтов (без досье)"
    )
    p_night.set_defaults(func=cmd_overnight)

    p_harvest = sub.add_parser(
        "harvest-materials",
        help="массовый сбор учебных материалов (кафедры МАИ, mai904, strela, GitHub)",
    )
    p_harvest.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="переопределить max_pages источников (0 — как в seed)",
    )
    p_harvest.add_argument(
        "--ingest-budget",
        type=int,
        default=80,
        help="сколько файлов заливать за прогон одного источника (по умолчанию 80)",
    )
    p_harvest.add_argument(
        "--skip-github",
        action="store_true",
        help="не трогать студенческие GitHub-архивы",
    )
    p_harvest.set_defaults(func=cmd_harvest_materials)

    # --- Фаза 8: массовый сбор учебных материалов МАИ с GitHub -----------------
    p_gh = sub.add_parser(
        "sync-github-mai",
        help="массовый сбор учебных материалов МАИ с GitHub (антишум + привязка к БД)",
    )
    p_gh.add_argument("--source", default=None, help="id источника web_sources (по умолчанию первый github_mai)")
    p_gh.add_argument(
        "--dry-run",
        action="store_true",
        help="только поиск/скоринг/отбор файлов и отчёт, без записи в БД/MinIO",
    )
    p_gh.add_argument(
        "--max-repos", type=int, default=60, help="сколько репозиториев обработать (0 — как в конфиге)"
    )
    p_gh.add_argument(
        "--max-files", type=int, default=0, help="бюджет залитых файлов (0 — SCRAPER_MAX_INGEST_PER_RUN)"
    )
    p_gh.add_argument(
        "--max-per-repo", type=int, default=12, help="файлов с одного репозитория (по умолчанию 12)"
    )
    p_gh.add_argument("--institutes", default=None, help="фильтр по институтам: 1,2,4,6,7,9,10")
    p_gh.add_argument(
        "--checkpoint",
        default=None,
        help="файл чекпоинта (по умолчанию /tmp/github_mai_sync_checkpoint.json)",
    )
    p_gh.add_argument("--resume", action="store_true", help="продолжить по чекпоинту")
    p_gh.add_argument("--fresh", action="store_true", help="игнорировать чекпоинт")
    p_gh.add_argument(
        "--images-only",
        action="store_true",
        help="добирать только фото/сканы (текстовые материалы повторно не качаются)",
    )
    p_gh.set_defaults(func=cmd_sync_github_mai)

    # --- Пакет D: автопоиск новых источников (GitHub Search + авторы) ---------
    p_disc = sub.add_parser(
        "discover",
        help="автопоиск новых источников МАИ (GitHub Search + репо автора) → discovered_sources",
    )
    p_disc.add_argument(
        "--dry-run",
        action="store_true",
        help="только поиск/фильтр и отчёт, без записи в discovered_sources",
    )
    p_disc.add_argument(
        "--max-repos", type=int, default=0, help="сколько репозиториев-кандидатов собрать (0 — из env)"
    )
    p_disc.add_argument(
        "--queries",
        default="",
        help="свои поисковые запросы через `|` (по умолчанию DEFAULT_SEARCH_QUERIES)",
    )
    p_disc.add_argument(
        "--no-authors", action="store_true", help="не обходить остальные репо найденного автора"
    )
    p_disc.set_defaults(func=cmd_discover)

    # --- Пакет H: глобальный поиск (веб/Я.Диск/t.me) и ретро-проход по базе ---
    p_web_disc = sub.add_parser(
        "web-discovery",
        help="веб-поиск учебных сайтов, папок Я.Диска и t.me (DuckDuckGo + GitLab)",
    )
    p_web_disc.add_argument("--dry-run", action="store_true", help="без записи в discovered_sources")
    p_web_disc.add_argument(
        "--max-queries", type=int, default=0, help="сколько поисковых запросов за прогон (0 — из env)"
    )
    p_web_disc.add_argument("--queries", default="", help="свои запросы через `|`")
    p_web_disc.add_argument(
        "--no-verify", action="store_true", help="не делать живой GET-проверки найденных ссылок"
    )
    p_web_disc.set_defaults(func=cmd_web_discovery)

    p_tg_disc = sub.add_parser(
        "tg-discovery",
        help="глобальный поиск публичных Telegram-каналов МАИ (под telegram.lock)",
    )
    p_tg_disc.add_argument("--dry-run", action="store_true", help="без записи в discovered_sources")
    p_tg_disc.add_argument(
        "--max-queries", type=int, default=0, help="сколько поисковых запросов за прогон (0 — из env)"
    )
    p_tg_disc.add_argument("--queries", default="", help="свои запросы через `|`")
    p_tg_disc.set_defaults(func=cmd_tg_discovery)

    p_retro = sub.add_parser(
        "retro-discover",
        help="ретро-проход: ссылки из материалов/очереди/чанков и README → discovered_sources",
    )
    p_retro.add_argument(
        "--apply", action="store_true", help="записать кандидатов и сделать живую проверку ссылок"
    )
    p_retro.add_argument(
        "--dry-run", action="store_true", help="только анализ (режим по умолчанию без --apply)"
    )
    p_retro.add_argument(
        "--max-repos", type=int, default=0, help="сколько README из seed_repos просканировать"
    )
    p_retro.add_argument("--max-rows", type=int, default=0, help="лимит строк на таблицу")
    p_retro.add_argument("--max-candidates", type=int, default=0, help="лимит кандидатов за проход")
    p_retro.add_argument("--no-github", action="store_true", help="не сканировать README")
    p_retro.set_defaults(func=cmd_retro_discover)

    # --- Пакет D: dry-run универсального краулера по учебному разделу ---
    p_preview = sub.add_parser(
        "crawl-preview",
        help="dry-run краулера сайта: sitemap/BFS, SSRF, URL-фильтр, очистка HTML (без БД)",
    )
    p_preview.add_argument("--url", required=True, help="стартовый URL учебного раздела")
    p_preview.add_argument("--max-pages", type=int, default=5, help="сколько страниц проверить")
    p_preview.add_argument("--max-depth", type=int, default=2, help="глубина BFS")
    p_preview.add_argument(
        "--insecure",
        action="store_true",
        help="не проверять TLS-сертификат (доверенные гос-домены МАИ с цепочкой Минцифры)",
    )
    p_preview.set_defaults(func=cmd_crawl_preview)

    p_self = sub.add_parser("selftest", help="офлайн E2E на фикстурах")
    p_self.add_argument("--port", type=int, default=8123)
    p_self.set_defaults(func=cmd_selftest)

    # --- Фаза 3: Telegram-сборщик ---------------------------------------
    p_tg = sub.add_parser("tg", help="Telegram-сборщик (Telethon, read-only)")
    tg_sub = p_tg.add_subparsers(dest="tg_command", required=True)

    p_tg_login_legacy = tg_sub.add_parser(
        "login", help="интерактивная авторизация → файл /app/.state/tg_user.session"
    )
    p_tg_login_legacy.add_argument(
        "--print-string",
        action="store_true",
        help="вместо файла напечатать TG_SESSION_STRING для локального .env (секрет!)",
    )
    p_tg_login_legacy.set_defaults(func=cmd_tg)

    p_tg_sync = tg_sub.add_parser("sync", help="разовый проход по истории чата")
    p_tg_sync.add_argument("--source", default=None, help="id источника (web_sources.id)")
    p_tg_sync.add_argument(
        "--limit", type=int, default=0, help="сколько последних сообщений взять"
    )
    p_tg_sync.set_defaults(func=cmd_tg)

    tg_sub.add_parser("listen", help="слушать новые сообщения (сервис tg_collector)").set_defaults(
        func=cmd_tg
    )

    p_tg_probe = tg_sub.add_parser("probe", help="проверка настроек и резолв чатов")
    p_tg_probe.add_argument("--source", default=None, help="id источника (опционально)")
    p_tg_probe.set_defaults(func=cmd_tg)

    # --- Фаза 9A: Telegram — безопасный движок (login / discover / harvest) -----
    p_tg_login = sub.add_parser(
        "tg-login",
        help="интерактивная авторизация Telethon → /app/.state/tg_user.session",
    )
    p_tg_login.add_argument(
        "--session", default=None, help="файл сессии (по умолчанию TG_SESSION_FILE)"
    )
    p_tg_login.set_defaults(func=cmd_tg_login)

    p_tg_list = sub.add_parser(
        "tg-list-chats",
        help="только группы/каналы аккаунта с chat_id (без личных переписок)",
    )
    p_tg_list.add_argument("--limit", type=int, default=0, help="первые N диалогов (0 — все)")
    p_tg_list.add_argument("--json", action="store_true", help="машиночитаемый JSON для отчёта")
    p_tg_list.set_defaults(func=cmd_tg_list_chats)

    # --- M-1: разбор «зависших» pending вне Telegram ---------------------------
    p_queue = sub.add_parser(
        "queue-pending",
        help="pending вне Telegram: просмотр/пакетное одобрение и отклонение шума",
    )
    p_queue.add_argument("--limit", type=int, default=100, help="сколько записей показать")
    p_queue.add_argument("--json", action="store_true", help="машиночитаемый JSON")
    p_queue.add_argument("--approve", default="", help="id через запятую (одобрить)")
    p_queue.add_argument("--reject", default="", help="id через запятую (отклонить)")
    p_queue.add_argument(
        "--approve-valid", action="store_true", help="одобрить всё, что не сочли шумом"
    )
    p_queue.add_argument(
        "--reject-noise", action="store_true", help="отклонить служебные и безликие записи"
    )
    p_queue.set_defaults(func=cmd_queue_pending)

    p_discover = sub.add_parser(
        "tg-discover",
        help="разведка каналов МАИ: поиск, рекомендации, упоминания (read-only)",
    )
    p_discover.add_argument(
        "--dry-run", action="store_true", help="не писать tg_candidates.json (короткая проверка)"
    )
    p_discover.add_argument(
        "--limit-queries", type=int, default=0, help="первые N запросов глобального поиска"
    )
    p_discover.add_argument(
        "--depth", type=int, default=1, help="глубина «снежного кома» (0–2)"
    )
    p_discover.add_argument(
        "--max-channels", type=int, default=0, help="сколько каналов проверить (0 — все)"
    )
    p_discover.add_argument(
        "--channels",
        default=None,
        help="стартовые каналы @a,@b (по умолчанию seeds + approved)",
    )
    p_discover.add_argument("--config", default=None, help="путь к tg_channels.yaml")
    p_discover.add_argument("--candidates", default=None, help="путь к tg_candidates.json")
    p_discover.add_argument(
        "--fresh", action="store_true", help="игнорировать прошлых кандидатов"
    )
    p_discover.set_defaults(func=cmd_tg_discover)

    p_tg_mai = sub.add_parser(
        "sync-tg-mai",
        help="сбор материалов из approved-каналов и приватных чатов из tg_chats.txt",
    )
    p_tg_mai.add_argument(
        "--channels",
        default=None,
        help="@каналы/числовые id через запятую (по умолчанию approved + .state/tg_chats.txt)",
    )
    p_tg_mai.add_argument(
        "--chats-file",
        default=None,
        help="файл с id приватных чатов (по умолчанию .state/tg_chats.txt / TG_CHATS_FILE)",
    )
    p_tg_mai.add_argument(
        "--dry-run", action="store_true", help="только фильтры и счётчики, без скачивания"
    )
    p_tg_mai.add_argument(
        "--max-messages",
        type=int,
        default=0,
        help="сообщений на канал за проход (0 — TG_SYNC_MAX_MESSAGES, по умолчанию 1500)",
    )
    p_tg_mai.add_argument(
        "--max-files", type=int, default=0, help="бюджет залитых файлов (0 — без лимита)"
    )
    p_tg_mai.add_argument(
        "--max-per-channel", type=int, default=0, help="файлов с канала (0 — без лимита)"
    )
    p_tg_mai.add_argument(
        "--resume",
        action="store_true",
        help="продолжить с last_msg_id чекпоинта (включено по умолчанию)",
    )
    p_tg_mai.add_argument(
        "--fresh", action="store_true", help="начать историю с min_id=0 (игнорировать позицию)"
    )
    p_tg_mai.add_argument(
        "--checkpoint",
        default=None,
        help="путь чекпоинта (scraper/.state/tg_sync_checkpoint.json)",
    )
    p_tg_mai.add_argument("--config", default=None, help="путь к tg_channels.yaml")
    p_tg_mai.set_defaults(func=cmd_sync_tg_mai)

    p_full = sub.add_parser(
        "full-sync",
        help="полный цикл под lock: TG → GitHub → сайты МАИ → overnight → автохил",
    )
    p_full.set_defaults(func=cmd_full_sync)

    p_probe_chat = sub.add_parser(
        "tg-probe-chat",
        help="read-only probe чата/форума: топики, сообщения, фото/документы (без скачивания)",
    )
    p_probe_chat.add_argument("--chat", required=True, help="числовой id или @username")
    p_probe_chat.add_argument(
        "--limit", type=int, default=300, help="сколько последних сообщений посмотреть"
    )
    p_probe_chat.set_defaults(func=cmd_tg_probe_chat)

    # --- Фаза 14: ежедневное автоструктурирование («самохил») ------------------
    p_maint = sub.add_parser(
        "autonomous_maintenance",
        help="самохил: дерево навигации, ПДн, досье преподавателей, гигиена хранилища",
    )
    p_maint.add_argument(
        "--limit", type=int, default=0, help="материалов за прогон (0 — вся база)"
    )
    p_maint.add_argument(
        "--dossier-limit",
        type=int,
        default=None,
        help="сколько досье обновить (по умолчанию SCRAPER_MAINTENANCE_DOSSIER_LIMIT=25)",
    )
    p_maint.add_argument(
        "--only",
        default=None,
        choices=["tree", "pii", "dossiers", "storage", "reports"],  # = maintenance.MODULES
        help="прогнать один модуль",
    )
    p_maint.add_argument(
        "--dry-run", action="store_true", help="только расчёт и лог, без записи в БД/MinIO"
    )
    p_maint.add_argument(
        "--log", default=None, help="лог прогресса (по умолчанию /app/.state/maintenance.log)"
    )
    p_maint.set_defaults(func=cmd_autonomous_maintenance)

    # --- Фаза 18: backfill dHash и двухуровневый автохил ------------------------
    p_dhash = sub.add_parser(
        "backfill-dhash",
        help="идемпотентно посчитать dHash старым фото-материалам (material_phashes)",
    )
    p_dhash.add_argument("--limit", type=int, default=0, help="сколько материалов обработать (0 — все)")
    p_dhash.add_argument("--dry-run", action="store_true", help="только посчитать, без записи в БД")
    p_dhash.set_defaults(func=cmd_backfill_dhash)

    p_tg_backfill = sub.add_parser(
        "backfill-tg-originals",
        help="W2-02b: read-only добор оригинальных PDF/DOCX/PPTX из Telegram под telegram.lock",
    )
    tg_bf_mode = p_tg_backfill.add_mutually_exclusive_group()
    tg_bf_mode.add_argument("--dry-run", action="store_true", help="только план без подключения к Telegram")
    tg_bf_mode.add_argument("--apply", action="store_true", help="скачать и отправить оригиналы в backend")
    p_tg_backfill.add_argument(
        "--stage",
        choices=["all", "false-pdf", "courseworks", "labs", "rest"],
        default="all",
    )
    p_tg_backfill.add_argument("--limit", type=int, default=0)
    p_tg_backfill.add_argument(
        "--reindex-mode",
        choices=["always", "smart", "never"],
        default="smart",
        help="стратегия переиндексации bulk (по умолчанию smart)",
    )
    p_tg_backfill.add_argument("--checkpoint", default="/app/.state/w2_02b_tg_checkpoint.json")
    p_tg_backfill.add_argument("--delay-min", type=float, default=2.0)
    p_tg_backfill.add_argument("--delay-max", type=float, default=4.0)
    p_tg_backfill.add_argument("--report", default="/tmp/w2_02b_tg_report.json")
    p_tg_backfill.set_defaults(func=cmd_backfill_tg_originals)

    p_autoheal = sub.add_parser(
        "autoheal",
        help="автохил: быстрый санитар (fast) или глубокая ревизия (deep)",
    )
    p_autoheal.add_argument(
        "--mode",
        choices=["fast", "deep", "recheck-all"],
        default="fast",
        help="уровень автохила (recheck-all — полная детерминированная ревизия базы + LLM/Vision в остатке квоты)",
    )
    p_autoheal.add_argument("--limit", type=int, default=0, help="лимит материалов (0 — по умолчанию)")
    p_autoheal.add_argument("--dry-run", action="store_true", help="без записи в БД/MinIO")
    p_autoheal.set_defaults(func=cmd_autoheal)

    return parser



def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())

