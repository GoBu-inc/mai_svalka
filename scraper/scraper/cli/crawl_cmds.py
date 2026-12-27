"""CLI-команды обхода сайтов, планировщика, сидов и selftest (сплит F.3)."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sqlalchemy import text

from .. import repository
from ..crawler import run_source
from ..db import session
from ..settings import get_settings

SOURCE_FIELDS = (
    "name", "base_url", "source_type", "adapter_name", "crawl_interval_hours",
    "max_pages", "allowed_domains", "config_json", "is_active",
    "chat_ref", "tg_chat_id", "default_institute_id", "default_subject_id",
    "last_message_id", "history_limit",
)


def _load_sources(path: str) -> list[dict]:
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return data.get("sources") or []


def cmd_scheduler(_args: argparse.Namespace) -> int:
    from ..scheduler import run_forever

    run_forever()
    return 0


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


def _serve_fixtures(directory: Path, port: int) -> ThreadingHTTPServer:
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _cleanup_demo_material(demo_sha: str) -> int:
    """Удаляет тестовый материал selftest из БД и из MinIO (идемпотентно)."""
    from .. import storage

    removed = 0
    with session() as db:
        rows = db.execute(
            text("SELECT mf.material_id, mf.storage_key FROM material_files mf WHERE mf.file_hash = :h"),
            {"h": demo_sha},
        ).all()
        entries = [(int(row[0]), str(row[1])) for row in rows]
        material_ids = sorted({material_id for material_id, _key in entries})
        if material_ids:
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
                        "moderation_note = 'selftest cleanup', updated_at = now() WHERE id = ANY(:qids)"
                    ),
                    {"qids": queue_ids},
                )
            db.execute(text("DELETE FROM materials WHERE id = ANY(:ids)"), {"ids": material_ids})
            removed = len(material_ids)

    for _material_id, key in entries:
        storage.delete_object(key)
    return removed


def _reset_selftest_source(source_id: int, *tables: str) -> None:
    with session() as db:
        for table in tables:
            db.execute(text(f"DELETE FROM {table} WHERE source_id = :sid"), {"sid": source_id})


def cmd_selftest(args: argparse.Namespace) -> int:
    """Офлайн E2E: локальная фикстура + стаб LLM. Интернет не требуется."""
    fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "demo_site"
    if not fixtures.exists():
        print(f"Нет фикстур: {fixtures}")
        return 1

    port = int(args.port or 8123)
    server = _serve_fixtures(fixtures, port)
    base_url = f"http://127.0.0.1:{port}/"

    source_id = repository.upsert_source({
        "name": "SELFTEST demo site", "base_url": base_url, "source_type": "edu_archive",
        "adapter_name": "universal", "crawl_interval_hours": 8760, "max_pages": 5,
        "allowed_domains": ["127.0.0.1"],
        "config_json": {"seed_urls": [base_url], "max_depth": 2, "save_articles": True},
        "is_active": False,
    })
    settings = dataclasses.replace(
        get_settings(), llm_provider="stub", allow_local_domains=True,
        delay_min=0.0, delay_max=0.05, max_ingest_per_run=1,
    )
    _reset_selftest_source(source_id, "scraped_items_queue", "crawled_pages", "crawl_runs")
    stats = run_source(settings, repository.get_source(source_id), trigger="manual")
    with session() as db:
        run_row = db.execute(
            text("SELECT status, pages_scanned, pages_changed, items_created FROM crawl_runs WHERE source_id = :sid ORDER BY id DESC LIMIT 1"),
            {"sid": source_id},
        ).first()
        queue_row = db.execute(text("SELECT count(*) FROM scraped_items_queue WHERE source_id = :sid"), {"sid": source_id}).scalar_one()
        page_row = db.execute(text("SELECT count(*) FROM crawled_pages WHERE source_id = :sid"), {"sid": source_id}).scalar_one()

    reviews_sid = repository.upsert_source({
        "name": "SELFTEST reviews", "base_url": base_url, "source_type": "teacher_reviews",
        "adapter_name": "teacher_reviews", "crawl_interval_hours": 8760, "max_pages": 3,
        "allowed_domains": ["127.0.0.1"], "is_active": False,
        "config_json": {
            "list_urls": [f"{base_url}teachers.html"], "save_articles": False, "max_depth": 1,
            "selectors": {
                "review_container": ".review-item", "teacher_name": ".teacher-name",
                "rating": ".rating", "date": "time[datetime]", "text": ".review-text",
                "subject": ".subject", "department": ".department",
            },
        },
    })
    _reset_selftest_source(reviews_sid, "scraped_items_queue", "crawl_runs")
    with session() as db:
        db.execute(text("DELETE FROM crawled_pages WHERE url LIKE :pat"), {"pat": f"{base_url}%"})

    run_source(settings, repository.get_source(reviews_sid), trigger="manual")
    with session() as db:
        teachers_count = db.execute(text("SELECT count(*) FROM teachers")).scalar_one()
        reviews_count = db.execute(text("SELECT count(*) FROM teacher_reviews")).scalar_one()
    server.shutdown()
    server.server_close()

    demo_sha = hashlib.sha256((fixtures / "demo-material.txt").read_bytes()).hexdigest()
    with session() as db:
        material_row = db.execute(text("SELECT count(*) FROM material_files WHERE file_hash = :h"), {"h": demo_sha}).scalar_one()

    print("=== SELFTEST ===")
    print(f"страниц обойдено: {stats.pages_scanned}, изменено: {stats.pages_changed}")
    print(f"crawl_runs: status={run_row[0]}, scanned={run_row[1]}, changed={run_row[2]}, created={run_row[3]}")
    print(f"crawled_pages: {page_row}; scraped_items_queue: {queue_row}")
    print(f"teachers: {teachers_count}; teacher_reviews: {reviews_count}; material_files: {material_row}")

    ok = (
        run_row[0] in ("ok", "partial") and page_row > 0
        and (queue_row > 0 or material_row > 0) and teachers_count >= 2 and reviews_count >= 3
    )
    print("РЕЗУЛЬТАТ:", "OK" if ok else "FAIL")
    try:
        print(f"демо-материал удалён из библиотеки и MinIO: {_cleanup_demo_material(demo_sha)}")
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: демо-материал не подчищен: {type(exc).__name__}: {exc}")
    return 0 if ok else 2


def cmd_overnight(args: argparse.Namespace) -> int:
    from ..overnight import run_overnight

    return run_overnight(
        get_settings(),
        max_pages=int(getattr(args, "max_pages", 0) or 0),
        profile_batch=int(getattr(args, "profile_batch", 25) or 25),
        min_reviews=int(getattr(args, "min_reviews", 1) or 0),
        skip_crawl=bool(getattr(args, "skip_crawl", False)),
        skip_profile=bool(getattr(args, "skip_profile", False)),
    )


def cmd_harvest_materials(args: argparse.Namespace) -> int:
    from ..harvest import run_harvest

    return run_harvest(
        get_settings(),
        max_pages=int(getattr(args, "max_pages", 0) or 0),
        ingest_budget=int(getattr(args, "ingest_budget", 25) or 25),
        skip_github=bool(getattr(args, "skip_github", False)),
    )


def cmd_crawl_preview(args: argparse.Namespace) -> int:
    """Пакет D: dry-run универсального краулера (без записи в БД/MinIO)."""
    import json
    from collections import deque
    from urllib.parse import urlsplit

    from ..extract.html_to_markdown import extract_text
    from ..extract.links import collect_links
    from ..extract.urls import canonicalize_url
    from ..fetching import fetch_page, fetch_sitemap_urls, make_client
    from ..site_filter import url_denied, url_priority

    settings = get_settings()
    start = canonicalize_url(str(args.url or ""))
    if not start:
        print("Некорректный URL")
        return 1
    host = (urlsplit(start).hostname or "").lower()
    max_pages = max(1, int(getattr(args, "max_pages", 5) or 5))
    max_depth = max(0, int(getattr(args, "max_depth", 2) or 0))
    report: dict[str, object] = {
        "url": start, "host": host, "max_pages": max_pages, "max_depth": max_depth,
        "sitemap_urls": 0, "pages": [], "filtered_denied": [], "errors": [],
    }
    seen: set[str] = {start}
    frontier: deque[tuple[str, int]] = deque([(start, 0)])

    def _enqueue(raw_link: str, depth: int) -> None:
        canonical = canonicalize_url(raw_link, start)
        if not canonical or canonical in seen:
            return
        link_host = (urlsplit(canonical).hostname or "").lower()
        if link_host != host and not link_host.endswith("." + host):
            return
        seen.add(canonical)
        if url_denied(canonical):
            report["filtered_denied"].append(canonical)  # type: ignore[union-attr]
            return
        (frontier.appendleft if url_priority(canonical) > 0 else frontier.append)((canonical, depth))

    with make_client(settings, verify=not bool(getattr(args, "insecure", False))) as client:
        smap = fetch_sitemap_urls(client, start, settings, limit=max_pages * 4)
        report["sitemap_urls"] = len(smap)
        for link in smap:
            _enqueue(link, 1)
        scanned = 0
        while frontier and scanned < max_pages:
            url, depth = frontier.popleft()
            if url_denied(url):
                report["filtered_denied"].append(url)  # type: ignore[union-attr]
                continue
            scanned += 1
            page = fetch_page(client, url, settings, retries=1)
            if page is None:
                report["errors"].append({"url": url, "error": "fetch_failed_or_ssrf"})  # type: ignore[union-attr]
                continue
            title, markdown = extract_text(page.html or "")
            links = collect_links(page.soup, page.final_url)
            docs = [lnk for lnk, _ in links if lnk.lower().rsplit(".", 1)[-1] in {"pdf", "docx", "pptx", "djvu", "zip"}][:10]
            report["pages"].append({"url": url, "status": page.status, "title": title[:120], "markdown_chars": len(markdown), "docs": docs})  # type: ignore[union-attr]
            if depth + 1 <= max_depth:
                for link, _ in links:
                    _enqueue(link, depth + 1)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def register_crawl_commands(sub: argparse._SubParsersAction) -> None:
    sub.add_parser("scheduler", help="фоновый планировщик").set_defaults(func=cmd_scheduler)
    p_seed = sub.add_parser("seed", help="загрузить источники из YAML")
    p_seed.add_argument("--file", default=None)
    p_seed.set_defaults(func=cmd_seed)

    p_run = sub.add_parser("run", help="ручной обход источника")
    p_run.add_argument("--source", default=None)
    p_run.add_argument("--all", action="store_true")
    p_run.add_argument("--max-pages", type=int, default=0)
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--once", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_night = sub.add_parser("overnight", help="ночной автономный прогон")
    p_night.add_argument("--max-pages", type=int, default=0)
    p_night.add_argument("--profile-batch", type=int, default=25)
    p_night.add_argument("--min-reviews", type=int, default=1)
    p_night.add_argument("--skip-crawl", action="store_true")
    p_night.add_argument("--skip-profile", action="store_true")
    p_night.set_defaults(func=cmd_overnight)

    p_harvest = sub.add_parser("harvest-materials", help="массовый сбор учебных материалов")
    p_harvest.add_argument("--max-pages", type=int, default=0)
    p_harvest.add_argument("--ingest-budget", type=int, default=80)
    p_harvest.add_argument("--skip-github", action="store_true")
    p_harvest.set_defaults(func=cmd_harvest_materials)

    p_preview = sub.add_parser("crawl-preview", help="dry-run краулера сайта")
    p_preview.add_argument("--url", required=True)
    p_preview.add_argument("--max-pages", type=int, default=5)
    p_preview.add_argument("--max-depth", type=int, default=2)
    p_preview.add_argument("--insecure", action="store_true")
    p_preview.set_defaults(func=cmd_crawl_preview)

    p_self = sub.add_parser("selftest", help="офлайн E2E на фикстурах")
    p_self.add_argument("--port", type=int, default=8123)
    p_self.set_defaults(func=cmd_selftest)
