"""Пакет H: одноразовый ретро-проход по уже собранной базе.

Сканирует только на чтение:
* `materials` (title/description), `scraped_items_queue` (url/file_url/title),
  первые чанки `document_chunks` — батчами, без блокировки;
* README (+ до 2 корневых `.md`) активных GitHub-репозиториев из `seed_repos`
  (с `GITHUB_TOKEN`, ETag-кэшем и лимитом запросов).

Все найденные ссылки проходят те же строгие фильтры, что web/tg-discovery
(`strict_web_filter`, `strict_github_filter`, `strict_tg_channel_filter`,
SSRF, чёрный список доменов/мемных каналов) и регистрируются через
`propose_candidate` (идемпотентно: дубли/approved/blacklisted не создаются).

CLI: `python -m scraper retro-discover --dry-run` | `--apply`.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .logging_setup import get_logger

logger = get_logger("retro_discover")

URL_RE = re.compile(r"https?://[^\s<>\"'`()\[\]{}]+", re.IGNORECASE)
MAX_URL_LENGTH = 500
ETAG_CACHE_FILE = "retro_discover_etags.json"


def extract_urls_from_text(
    text: str, *, max_urls: int = 30, context_chars: int = 160
) -> list[tuple[str, str]]:
    """URL + контекст (±160 символов) из произвольного текста."""
    body = str(text or "")
    if not body.strip():
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for match in URL_RE.finditer(body):
        raw = match.group(0).rstrip(".,;:!?)»\"'")
        if not raw or len(raw) > MAX_URL_LENGTH or raw in seen:
            continue
        seen.add(raw)
        context = body[max(0, match.start() - context_chars) : match.end() + context_chars]
        found.append((raw, " ".join(context.split())))
        if len(found) >= max(1, int(max_urls)):
            break
    return found


def collect_links(
    texts: Iterable[tuple[str, str]], *, max_urls: int = 30
) -> dict[str, dict[str, Any]]:
    """Тексты `(источник, текст)` → уникальные ссылки с агрегированным контекстом."""
    from .discovery import classify_discovery_url

    findings: dict[str, dict[str, Any]] = {}
    for source, text in texts or []:
        for url, context in extract_urls_from_text(text, max_urls=max_urls):
            kind, identifier = classify_discovery_url(url)
            if not identifier:
                continue
            bucket = findings.get(identifier)
            if bucket is None:
                findings[identifier] = {
                    "kind": kind,
                    "identifier": identifier,
                    "url": url,
                    "context": context[:400],
                    "sources": [str(source)],
                }
                continue
            if str(source) not in bucket["sources"] and len(bucket["sources"]) < 5:
                bucket["sources"].append(str(source))
            if len(bucket["context"]) < 400:
                merged = f"{bucket['context']} {context}"[:400]
                bucket["context"] = merged
    return findings


def _accept_finding(finding: dict[str, Any]) -> tuple[bool, str]:
    """Строгий фильтр находки: домен/SSRF/маркеры МАИ + учебные признаки."""
    from . import discovery
    from .tg_discovery import blacklist_hit, strict_tg_channel_filter
    from .web_discovery import _MAI_MARKER_LABELS, _WEB_EDU_RE, strict_web_filter

    kind = str(finding.get("kind") or "")
    identifier = str(finding.get("identifier") or "")
    url = str(finding.get("url") or "")
    context = str(finding.get("context") or "")
    ok, reason = strict_web_filter(url)
    if not ok:
        return False, reason
    markers = discovery.marker_hits(context)
    has_mai = any(item in _MAI_MARKER_LABELS for item in markers)
    if kind == "telegram":
        handle = identifier.lstrip("@")
        allowed, why = strict_tg_channel_filter(
            title=context[:100] or handle, username=handle, about=context
        )
        if not allowed and why != "no_edu_markers":
            return False, why
        if blacklist_hit(context):
            return False, "blacklist"
        if not (has_mai or "mai" in handle or "маи" in handle):
            return False, "no_mai_markers"
        return True, "ok"
    if kind == "cloud_folder":
        if not has_mai:
            return False, "no_mai_markers"
        return True, "ok"
    if kind == "github":
        allowed, why = discovery.strict_github_filter(
            {"full_name": identifier, "description": context}
        )
        return (True, "ok") if allowed else (False, why)
    if kind == "website":
        if not has_mai:
            return False, "no_mai_markers"
        if not _WEB_EDU_RE.search(context):
            return False, "no_edu_markers"
        return True, "ok"
    return False, "unknown_kind"


def scan_database(
    *, batch_size: int = 500, max_rows: int = 20000
) -> dict[str, Any]:
    """Чтение `materials`/`scraped_items_queue`/первых `document_chunks` батчами."""
    from sqlalchemy import text

    from .db import session

    report: dict[str, Any] = {
        "materials": 0,
        "queue": 0,
        "chunks": 0,
        "texts": 0,
        "error": "",
    }
    texts: list[tuple[str, str]] = []
    batch = max(50, int(batch_size))
    cap = max(batch, int(max_rows))
    try:
        with session() as db:
            last_id = 0
            scanned = 0
            while scanned < cap:
                rows = (
                    db.execute(
                        text(
                            "SELECT id, coalesce(title, '') AS title, "
                            "coalesce(description, '') AS description FROM materials "
                            "WHERE id > :last AND "
                            "(coalesce(title, '') || ' ' || coalesce(description, '')) "
                            "~* 'https?://' ORDER BY id ASC LIMIT :lim"
                        ),
                        {"last": last_id, "lim": batch},
                    )
                    .mappings()
                    .all()
                )
                if not rows:
                    break
                for row in rows:
                    last_id = int(row["id"])
                    report["materials"] += 1
                    scanned += 1
                    texts.append(
                        (f"material:{row['id']}", f"{row['title']} {row['description']}")
                    )
                if len(rows) < batch:
                    break
            last_id = 0
            scanned = 0
            while scanned < cap:
                rows = (
                    db.execute(
                        text(
                            "SELECT id, coalesce(title, '') AS title, "
                            "coalesce(url, '') AS url, coalesce(file_url, '') AS file_url, "
                            "left(coalesce(payload_json::text, ''), 4000) AS payload "
                            "FROM scraped_items_queue WHERE id > :last AND "
                            "(coalesce(url, '') ~* 'https?://' OR "
                            " coalesce(file_url, '') ~* 'https?://' OR "
                            " coalesce(payload_json::text, '') ~* 'https?://') "
                            "ORDER BY id ASC LIMIT :lim"
                        ),
                        {"last": last_id, "lim": batch},
                    )
                    .mappings()
                    .all()
                )
                if not rows:
                    break
                for row in rows:
                    last_id = int(row["id"])
                    report["queue"] += 1
                    scanned += 1
                    texts.append(
                        (
                            f"queue:{row['id']}",
                            " ".join(
                                str(row.get(key) or "")
                                for key in ("title", "url", "file_url", "payload")
                            ),
                        )
                    )
                if len(rows) < batch:
                    break
            last_material = 0
            scanned = 0
            while scanned < cap:
                rows = (
                    db.execute(
                        text(
                            "SELECT DISTINCT ON (material_id) material_id, content "
                            "FROM document_chunks WHERE material_id > :last "
                            "AND content ~* 'https?://' "
                            "ORDER BY material_id, id LIMIT :lim"
                        ),
                        {"last": last_material, "lim": batch},
                    )
                    .mappings()
                    .all()
                )
                if not rows:
                    break
                for row in rows:
                    last_material = int(row["material_id"])
                    report["chunks"] += 1
                    scanned += 1
                    texts.append(
                        (f"chunk:{row['material_id']}", str(row["content"] or ""))
                    )
                if len(rows) < batch:
                    break
    except Exception as exc:  # noqa: BLE001 — ретро-проход не должен падать без БД
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Ретро-скан БД недоступен: %s", report["error"])
    report["texts"] = len(texts)
    return {"report": report, "texts": texts}


def _etag_path(settings: Any, state_path: str | Path | None = None) -> Path:
    if state_path:
        candidate = Path(state_path)
        return candidate if candidate.suffix else candidate / ETAG_CACHE_FILE
    configured = str(getattr(settings, "scheduler_state", "") or "").strip()
    if configured:
        return Path(configured).parent / ETAG_CACHE_FILE
    from . import locks

    return locks.state_dir() / ETAG_CACHE_FILE


def _load_etags(path: Path) -> dict[str, str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): str(value) for key, value in payload.items() if value}


def _save_etags(path: Path, data: dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:  # noqa: BLE001 — кэш ETag не критичен
        logger.debug("Не удалось сохранить ETag-кэш %s: %s", path, exc)


def _seed_repos(limit: int = 0) -> list[str]:
    """`seed_repos` активного источника `github_mai` (уникальные, без дублей)."""
    from . import repository

    repos: list[str] = []
    seen: set[str] = set()
    try:
        sources = repository.list_sources()
    except Exception as exc:  # noqa: BLE001 — без БД GitHub-скан просто пуст
        logger.debug("Список источников недоступен: %s", exc)
        return []
    for source in sources:
        if str(source.get("adapter_name") or "").strip().lower() != "github_mai":
            continue
        config = source.get("config_json") or {}
        for repo in config.get("seed_repos") or []:
            value = str(repo).strip().strip("/")
            if "/" not in value or value.lower() in seen:
                continue
            seen.add(value.lower())
            repos.append(value)
    return repos[: int(limit)] if limit and int(limit) > 0 else repos


def scan_github_readmes(
    settings: Any,
    *,
    max_repos: int = 10,
    state_path: str | Path | None = None,
    client: Any = None,
    timeout: float = 15.0,
    max_md_files: int = 2,
) -> dict[str, Any]:
    """README (+ корневые `.md`) из `seed_repos` с ETag-кэшем и лимитом запросов."""
    report: dict[str, Any] = {
        "repos": 0,
        "requests": 0,
        "rate_limited": False,
        "not_modified": 0,
        "texts": 0,
        "error": "",
    }
    texts: list[tuple[str, str]] = []
    repos = _seed_repos(max_repos)
    if not repos:
        return {"report": report, "texts": texts}
    own_client = False
    if client is None:
        from .fetching import make_client

        client = make_client(settings)
        own_client = True
    etag_path = _etag_path(settings, state_path)
    etags = _load_etags(etag_path)
    token = str(getattr(settings, "tg_github_token", "") or "")
    raw_headers = {
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    json_headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        raw_headers["Authorization"] = f"Bearer {token}"
        json_headers["Authorization"] = f"Bearer {token}"
    try:
        for repo in repos:
            report["repos"] += 1
            readme_key = f"readme:{repo.lower()}"
            headers = dict(raw_headers)
            if etags.get(readme_key):
                headers["If-None-Match"] = etags[readme_key]
            try:
                response = client.get(
                    f"https://api.github.com/repos/{repo}/readme",
                    headers=headers,
                    timeout=timeout,
                )
                report["requests"] += 1
            except Exception as exc:  # noqa: BLE001 — один репо не рвёт скан
                logger.info("README %s недоступен: %s", repo, exc)
                continue
            status = int(getattr(response, "status_code", 0) or 0)
            if status in (403, 429):
                report["rate_limited"] = True
                logger.warning("GitHub API ограничил запросы (HTTP %s) — скан остановлен", status)
                break
            if status == 304:
                report["not_modified"] += 1
            elif status == 200:
                new_etag = str(getattr(response, "headers", {}).get("etag") or "")
                if new_etag:
                    etags[readme_key] = new_etag
                texts.append(
                    (f"github-readme:{repo}", str(getattr(response, "text", "") or "")[:200000])
                )
            texts.extend(
                _scan_root_md(
                    client,
                    repo,
                    json_headers=json_headers,
                    etags=etags,
                    report=report,
                    timeout=timeout,
                    max_md_files=max_md_files,
                )
            )
            if report.get("rate_limited"):
                break
    except Exception as exc:  # noqa: BLE001 — скан README не должен ронять ретро-проход
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Скан README завершился ошибкой: %s", report["error"])
    finally:
        if own_client:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        _save_etags(etag_path, etags)
    report["texts"] = len(texts)
    return {"report": report, "texts": texts}


def _scan_root_md(
    client: Any,
    repo: str,
    *,
    json_headers: dict[str, str],
    etags: dict[str, str],
    report: dict[str, Any],
    timeout: float,
    max_md_files: int,
) -> list[tuple[str, str]]:
    """Корневые `.md` репозитория (листинг через API, контент — raw URL)."""
    texts: list[tuple[str, str]] = []
    contents_key = f"contents:{repo.lower()}"
    headers = dict(json_headers)
    if etags.get(contents_key):
        headers["If-None-Match"] = etags[contents_key]
    try:
        listing = client.get(
            f"https://api.github.com/repos/{repo}/contents/",
            headers=headers,
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001
        return texts
    report["requests"] += 1
    status = int(getattr(listing, "status_code", 0) or 0)
    if status in (403, 429):
        report["rate_limited"] = True
        return texts
    if status != 200:
        return texts
    new_etag = str(getattr(listing, "headers", {}).get("etag") or "")
    if new_etag:
        etags[contents_key] = new_etag
    try:
        entries = listing.json()
    except Exception:  # noqa: BLE001
        return texts
    if not isinstance(entries, list):
        return texts
    md_files = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and str(entry.get("type") or "") == "file"
        and str(entry.get("name") or "").lower().endswith(".md")
        and not str(entry.get("name") or "").lower().startswith("readme")
        and int(entry.get("size") or 0) <= 150000
    ][: max(0, int(max_md_files))]
    for entry in md_files:
        name = str(entry.get("name") or "")
        if not name:
            continue
        raw_url = str(
            entry.get("download_url")
            or f"https://raw.githubusercontent.com/{repo}/HEAD/{name}"
        )
        try:
            raw = client.get(raw_url, timeout=timeout)
            report["requests"] += 1
        except Exception:  # noqa: BLE001
            continue
        if int(getattr(raw, "status_code", 0) or 0) == 200:
            texts.append(
                (f"github-md:{repo}/{name}", str(getattr(raw, "text", "") or "")[:150000])
            )
    return texts


#: Порядок обработки находок: сначала самые ценные типы источников.
KIND_PRIORITY: tuple[str, ...] = ("cloud_folder", "telegram", "website", "github")


def run_retro_discover(
    settings: Any,
    *,
    apply: bool = False,
    dry_run: bool | None = None,
    max_repos: int = 10,
    max_rows: int = 20000,
    max_per_text: int = 20,
    max_candidates: int = 40,
    scan_github: bool = True,
    scan_db: bool = True,
    state_path: str | Path | None = None,
    client: Any = None,
    verify: bool | None = None,
) -> dict[str, Any]:
    """Ретро-проход: БД + README → строгие фильтры → `discovered_sources`.

    `apply=True` — реальная запись кандидатов и живая проверка ссылок
    (SSRF + GET через TLS Минцифры). `dry_run` по умолчанию = `not apply`.
    """
    from . import discovery, repository, web_discovery

    run_dry = (not bool(apply)) if dry_run is None else bool(dry_run)
    live_verify = bool(apply) if verify is None else bool(verify)
    report: dict[str, Any] = {
        "mode": "dry-run" if run_dry else "apply",
        "dry_run": run_dry,
        "tables": {},
        "github": {},
        "texts": 0,
        "urls_found": 0,
        "by_kind": {},
        "proposed": [],
        "proposed_count": 0,
        "skipped": {},
        "status": "ok",
        "error": "",
    }
    texts: list[tuple[str, str]] = []
    if scan_db:
        db_result = scan_database(max_rows=max_rows)
        report["tables"] = db_result["report"]
        texts.extend(db_result["texts"])
    if scan_github:
        gh_result = scan_github_readmes(settings, max_repos=max_repos, state_path=state_path)
        report["github"] = gh_result["report"]
        texts.extend(gh_result["texts"])
    report["texts"] = len(texts)
    findings = collect_links(texts, max_urls=max_per_text)
    report["urls_found"] = len(findings)
    by_kind: dict[str, int] = {}
    for item in findings.values():
        by_kind[str(item["kind"])] = by_kind.get(str(item["kind"]), 0) + 1
    report["by_kind"] = by_kind
    skip: set[str] = set()
    for getter in (
        repository.known_source_identifiers,
        lambda: repository.discovered_identifiers_by_status("approved"),
        lambda: repository.discovered_identifiers_by_status("rejected"),
    ):
        try:
            skip.update(str(item).strip().lower() for item in getter() if str(item).strip())
        except Exception as exc:  # noqa: BLE001 — дедуп всё равно сделает propose_candidate
            logger.debug("skip-сет ретро-прохода недоступен: %s", exc)
    own_client = False
    if live_verify and client is None:
        from .fetching import make_client

        client = make_client(settings)
        own_client = True
    skipped: dict[str, int] = report["skipped"]

    def bump(key: str) -> None:
        skipped[key] = skipped.get(key, 0) + 1

    known_hosts = web_discovery.known_source_hosts()

    try:
        ordered = sorted(
            findings.values(),
            key=lambda item: KIND_PRIORITY.index(item["kind"])
            if item["kind"] in KIND_PRIORITY
            else len(KIND_PRIORITY),
        )
        for finding in ordered:
            if report["proposed_count"] >= max_candidates:
                break
            kind = str(finding["kind"])
            identifier = str(finding["identifier"])
            url = str(finding["url"])
            context = str(finding["context"])
            if identifier in skip:
                bump("known")
                continue
            if kind == "website" and web_discovery.is_known_source_host(
                url, known_hosts
            ):
                bump("known_domain")
                continue
            allowed, reason = _accept_finding(finding)
            if not allowed:
                bump(str(reason).split(":", 1)[0])
                continue
            preview: dict[str, Any] = {}
            if live_verify and client is not None:
                if kind == "telegram":
                    good, why, preview = web_discovery.verify_telegram_web(
                        client, settings, identifier.lstrip("@")
                    )
                elif kind == "cloud_folder":
                    good, why, preview = web_discovery.verify_yandex_folder(
                        client, settings, url
                    )
                elif kind == "website":
                    good, why, preview = web_discovery.verify_website(client, settings, url)
                else:
                    good, why = True, "ok"
                if not good:
                    bump(f"verify:{why.split(':', 1)[0]}")
                    continue
            if not preview:
                preview = discovery.preview_payload(
                    files=0,
                    markers=discovery.marker_hits(context),
                    description=context[:300],
                    title=(context[:100] or url)[:200],
                )
            title = str(
                preview.get("title")
                or (f"@{identifier.lstrip('@')}" if kind == "telegram" else identifier)
            )[:200]
            sources = list(finding.get("sources") or ["retro"])
            proposed = discovery.propose_candidate(
                kind,
                url if kind in {"website", "cloud_folder"} else identifier,
                title=title,
                url=url,
                discovered_from=f"retro:{sources[0]}"[:200],
                preview_meta=preview,
                dry_run=run_dry,
            )
            report["proposed"].append(proposed)
            report["proposed_count"] = len(report["proposed"])
            skip.add(identifier)
    except Exception as exc:  # noqa: BLE001 — ретро-проход не должен падать
        report["status"] = "error"
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.exception("Ретро-проход упал")
    finally:
        if own_client:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    report["proposed_count"] = len(report["proposed"])
    logger.info(
        "Ретро-проход (%s): texts=%s, ссылок=%s %s, кандидатов=%s, пропущено=%s",
        report["mode"],
        report["texts"],
        report["urls_found"],
        report["by_kind"],
        report["proposed_count"],
        report["skipped"],
    )
    return report


__all__ = [
    "ETAG_CACHE_FILE",
    "KIND_PRIORITY",
    "URL_RE",
    "collect_links",
    "extract_urls_from_text",
    "run_retro_discover",
    "scan_database",
    "scan_github_readmes",
]





