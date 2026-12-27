"""Обход одного источника: frontier, лимиты, дедупликация и обработка файлов."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from . import censorship, material_naming, photo_marking, privacy, repository
from .adapters import create_adapter
from .ai.classifier import SubjectMatcher, classify_material
from .ai.client import DeepSeekJSON
from .crawler_links import (
    ADMIN_DOCUMENT_MARKERS,
    ADMIN_FILTER_DOMAINS,
    WEB_PHOTO_PAGE_NOISE_RE,
    _call_yandex_adapter,
    _enqueue_links,
    _file_allowed,
    enqueue_frontier,
    is_admin_document,
)
from .crawler_media import _handle_file, _handle_page_images, ingest_approved
from .extract.attachments import download_attachment
from .extract.html_to_markdown import content_hash, extract_text
from .extract.image_dedup import PerceptualIndex
from .extract.image_filters import collect_image_links, has_edu_marker
from .extract.image_utils import image_problem
from .extract.urls import canonicalize_url
from .fetching import RobotsCache, fetch_page, fetch_sitemap_urls, make_client
from .logging_setup import get_logger
from .pipeline import censor_gate
from .pipeline.articles import save_article
from .pipeline.reviews import save_reviews, save_teachers
from .ratelimit import RateLimiter
from .settings import Settings
from .site_filter import url_denied
from .tg.merge import photos_to_pdf
from .tg.signals import looks_like_edu_text

logger = get_logger("crawler")

MAX_INGEST_FAILURES = 3
POLITE_DELAY_MIN = 2.0
POLITE_DELAY_MAX = 2.5


@dataclass(slots=True)
class RunStats:
    pages_scanned: int = 0
    pages_changed: int = 0
    items_created: int = 0
    items_skipped: int = 0
    ingest_failures: int = 0
    budget_yield: bool = False

    def as_dict(self) -> dict[str, int]:
        return {
            "pages_scanned": self.pages_scanned,
            "pages_changed": self.pages_changed,
            "items_created": self.items_created,
            "items_skipped": self.items_skipped,
        }


class CrawlContext:
    """Разделяемые зависимости одного прогона (один httpx.Client на весь обход)."""

    def __init__(
        self,
        settings: Settings,
        source: dict[str, Any],
        run_id: int,
        robots: Any = None,
        deadline: float | None = None,
    ) -> None:
        self.settings = settings
        self.source = source
        self.run_id = run_id
        self.source_id = int(source["id"])
        self.deadline = deadline
        self.stats = RunStats()
        subjects = repository.list_subjects()
        self.matcher = SubjectMatcher(subjects)
        self.ai = DeepSeekJSON(settings)
        self.department_map = repository.department_ids_by_code()
        self.institute_map = repository.institute_ids_by_number()
        self.subject_institute_map = repository.subject_institute_ids()
        self.subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
        self.limiter = RateLimiter(settings.delay_min, settings.delay_max)
        cfg = self.source.get("config_json") or {}
        self.respect_robots = bool(cfg.get("respect_robots", True))
        self.anonymize_student = privacy.is_anonymous_source(self.source)
        self.skip_admin_documents = bool(cfg.get("skip_admin_documents", True))
        self.default_institute_id = _default_institute_id(self.source)
        self.robots = robots
        self.ignored_robot_paths = [str(p) for p in cfg.get("robots_ignore_paths") or []]
        self.ingested = 0
        self.image_phash: PerceptualIndex | None = None

    def resolve_institute_id(self, classification: dict[str, Any]) -> int | None:
        institute_id = self.institute_map.get(classification.get("institute_number") or 0)
        if institute_id:
            return institute_id
        fallback = self.subject_institute_map.get(str(classification.get("canonical_subject") or ""))
        return fallback or self.default_institute_id


def _default_institute_id(source: dict[str, Any]) -> int | None:
    config = source.get("config_json") or {}
    by_number = repository.institute_ids_by_number()
    raw_pk = source.get("default_institute_id")
    if raw_pk not in (None, ""):
        try:
            pk = int(raw_pk)
        except (TypeError, ValueError):
            return None
        return pk if pk in set(by_number.values()) else None
    raw_num = config.get("default_institute")
    if raw_num in (None, ""):
        return None
    try:
        return by_number.get(int(raw_num))
    except (TypeError, ValueError):
        return None


def _resolve_verify_ssl(adapter: Any, settings: Settings, source: dict[str, Any]) -> bool:
    requested = adapter.config.get("verify_ssl", settings.verify_ssl)
    if requested is False:
        if bool(getattr(settings, "allow_insecure_tls", False)):
            logger.warning("Источник %s: TLS-проверка отключена", source.get("name"))
            return False
        logger.warning("Источник %s: verify_ssl=false проигнорирован", source.get("name"))
        return bool(settings.verify_ssl)
    return bool(requested)


def run_source(
    settings: Settings,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    deadline: float | None = None,
) -> RunStats:
    """Полный обход одного источника с записью в crawl_runs/crawled_pages."""
    if str(source.get("source_type") or "") == "telegram":
        logger.warning("Источник %s — telegram: HTTP-обход запрещён", source.get("id"))
        return RunStats()

    adapter_name = str(source.get("adapter_name") or "").strip().lower()
    if adapter_name == "github_mai":
        from .adapters.github_mai import run_github_source

        return run_github_source(settings, source, trigger=trigger, deadline=deadline)
    if adapter_name in {"gitlab_mai", "gitlab"}:
        from .adapters.gitlab_mai import run_gitlab_source

        return run_gitlab_source(settings, source, trigger=trigger, deadline=deadline)
    if adapter_name == "yandex_disk":
        from .adapters.yandex_disk import run_yandex_source

        return _call_yandex_adapter(
            run_yandex_source, settings, source, trigger=trigger, deadline=deadline
        )

    source_id = int(source["id"])
    run_id = repository.create_run(source_id, trigger)
    ctx = CrawlContext(settings, source, run_id, deadline=deadline)
    adapter = create_adapter(source, settings)
    if not ctx.respect_robots:
        ctx.limiter = RateLimiter(
            max(settings.delay_min, POLITE_DELAY_MIN), max(settings.delay_max, POLITE_DELAY_MAX)
        )
        logger.info("Источник %s: respect_robots=false, пауза %.1f–%.1f c", source_id, ctx.limiter.min_delay, ctx.limiter.max_delay)

    max_pages = max(1, min(int(source.get("max_pages") or settings.max_pages_default), 5000))
    max_depth = int(adapter.config.get("max_depth", settings.max_depth_default))
    status, error_summary = "ok", None
    seen_urls: set[str] = set()
    try:
        ctx.image_phash = PerceptualIndex(settings.image_hash_path, max_distance=settings.image_phash_distance)
    except Exception as exc:  # noqa: BLE001
        logger.warning("dHash-индекс недоступен: %s", exc)
        ctx.image_phash = None

    logger.info("Старт обхода #%s '%s' (adapter=%s, max_pages=%s)", run_id, source.get("name"), adapter.name, max_pages)
    try:
        verify_ssl = _resolve_verify_ssl(adapter, settings, source)
        with make_client(settings, verify=verify_ssl) as client:
            robots = (
                RobotsCache(client, settings.user_agent, allow_local=bool(getattr(settings, "allow_local_domains", False)))
                if ctx.respect_robots else None
            )
            ctx.robots = robots
            frontier: deque[tuple[str, int]] = deque()
            keep_slash = bool(adapter.config.get("keep_trailing_slash"))
            for seed in adapter.seed_urls():
                canonical = canonicalize_url(seed, source["base_url"], keep_trailing_slash=keep_slash)
                if canonical and canonical not in seen_urls and not url_denied(canonical):
                    seen_urls.add(canonical)
                    enqueue_frontier(frontier, canonical, 0)

            if bool(adapter.config.get("use_sitemap", True)) and max_depth >= 1:
                try:
                    sitemap_urls = fetch_sitemap_urls(client, str(source.get("base_url") or ""), settings, limit=min(max_pages, 200))
                except Exception:  # noqa: BLE001
                    sitemap_urls = []
                for link in sitemap_urls:
                    canonical = canonicalize_url(link, source["base_url"])
                    if canonical and canonical not in seen_urls and not url_denied(canonical) and adapter.should_follow(canonical):
                        seen_urls.add(canonical)
                        enqueue_frontier(frontier, canonical, 1)

            while frontier and ctx.stats.pages_scanned < max_pages:
                if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
                    ctx.stats.budget_yield = True
                    break
                url, depth = frontier.popleft()
                ctx.stats.pages_scanned += 1
                ctx.limiter.wait(url)
                if robots is not None and not robots.allowed(url):
                    ctx.stats.items_skipped += 1
                    continue
                previous = repository.get_page(url)
                page = fetch_page(client, url, settings, etag=(previous or {}).get("etag"), last_modified=(previous or {}).get("last_modified"))
                if page is None:
                    continue
                if page.status == 304:
                    ctx.stats.items_skipped += 1
                    repository.upsert_page(
                        source_id=source_id, url=url, title=(previous or {}).get("title"),
                        content_hash=(previous or {}).get("content_hash"), etag=(previous or {}).get("etag"),
                        last_modified=(previous or {}).get("last_modified"), http_status=304,
                    )
                    continue
                if page.status in (404, 410):
                    repository.upsert_page(
                        source_id=source_id, url=url, title=None, content_hash=None,
                        etag=None, last_modified=None, http_status=page.status,
                    )
                    continue

                title, markdown = extract_text(page.html)
                digest = content_hash(markdown)
                if previous and previous.get("content_hash") == digest:
                    ctx.stats.items_skipped += 1
                    _handle_page_images(ctx, client, page, markdown, adapter.config, adapter=adapter)
                    _enqueue_links(adapter, page, frontier, seen_urls, depth, max_depth)
                    repository.upsert_page(
                        source_id=source_id, url=url, title=title, content_hash=digest,
                        etag=(page.headers or {}).get("etag"), last_modified=(page.headers or {}).get("last-modified"),
                        http_status=page.status,
                    )
                    continue

                ctx.stats.pages_changed += 1
                parsed = adapter.parse(page, markdown)
                save_teachers(parsed.teachers, department_map=ctx.department_map)
                save_reviews(parsed.reviews, source_id=source_id, department_map=ctx.department_map)
                if parsed.article is not None:
                    save_article(parsed.article, source_id)
                for candidate in parsed.files:
                    if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
                        ctx.stats.budget_yield = True
                        break
                    _handle_file(ctx, client, candidate, page, markdown)
                if not ctx.stats.budget_yield:
                    _handle_page_images(ctx, client, page, markdown, adapter.config, adapter=adapter)
                for link, _index in parsed.links:
                    canonical = canonicalize_url(link, page.final_url)
                    if not canonical or canonical in seen_urls or depth + 1 > max_depth:
                        continue
                    if not adapter.should_follow(canonical) or url_denied(canonical):
                        continue
                    seen_urls.add(canonical)
                    enqueue_frontier(frontier, canonical, depth + 1)
                if bool(adapter.config.get("discover_external_links", True)):
                    try:
                        from . import discovery

                        discovery.propose_external_links(page.html or "", discovered_from=f"site:{source_id}", max_candidates=3)
                    except Exception:  # noqa: BLE001
                        pass
                repository.upsert_page(
                    source_id=source_id, url=url, title=title, content_hash=digest,
                    etag=(page.headers or {}).get("etag"), last_modified=(page.headers or {}).get("last-modified"),
                    http_status=page.status,
                )
            if not ctx.stats.budget_yield:
                ingest_approved(ctx, client)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Обход источника '%s' завершился ошибкой", source.get("name"))
        status, error_summary = "failed", f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and ctx.stats.ingest_failures:
        status, error_summary = "partial", f"ingest failures: {ctx.stats.ingest_failures}"
    if ctx.image_phash is not None:
        try:
            ctx.image_phash.save()
        except Exception:  # noqa: BLE001
            pass
    repository.finish_run(run_id, status=status, **ctx.stats.as_dict(), error_summary=error_summary)
    repository.update_source_state(
        source_id, status=status, error=error_summary,
        clear_request=(trigger == "manual"), new_items=int(ctx.stats.items_created or 0),
        budget_yield=bool(ctx.stats.budget_yield),
    )
    return ctx.stats


__all__ = [
    "ADMIN_DOCUMENT_MARKERS", "ADMIN_FILTER_DOMAINS", "CrawlContext", "MAX_INGEST_FAILURES",
    "POLITE_DELAY_MAX", "POLITE_DELAY_MIN", "RunStats", "WEB_PHOTO_PAGE_NOISE_RE",
    "_default_institute_id", "_enqueue_links", "_file_allowed", "_handle_file",
    "_handle_page_images", "enqueue_frontier", "ingest_approved", "is_admin_document", "run_source",
]
