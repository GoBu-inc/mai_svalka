"""Автопоиск новых источников («снежный ком») и единая очередь находок (Пакет D / F.3)."""
from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from . import repository
from .censorship import ACTION_REJECT, check_text
from .discovery_github import (
    MAX_REPOS_PER_AUTHOR,
    _GROUP_CODE_RE,
    _qualify_repo,
    _repo_is_educational,
    _repo_markers,
    author_public_repos,
    propose_github_candidates,
    run_github_discovery,
    strict_github_filter,
)
from .extract.urls import canonicalize_url
from .logging_setup import get_logger

logger = get_logger("discovery")

SOURCE_TYPES = ("telegram", "github", "gitlab", "website", "cloud_folder")

_MARKER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("маи", re.compile(r"(?<![a-zа-яё])маи(?![a-zа-яё])", re.IGNORECASE)),
    ("mai", re.compile(r"(?<![a-z])mai(?![a-z])", re.IGNORECASE)),
    ("м8о", re.compile(r"м8о|m8o", re.IGNORECASE)),
    ("м3о", re.compile(r"м3о|m3o", re.IGNORECASE)),
    ("м4о", re.compile(r"м4о|m4o", re.IGNORECASE)),
    ("м6о", re.compile(r"м6о|m6o", re.IGNORECASE)),
    ("московский авиационный", re.compile(r"московск\w*\s+авиационн", re.IGNORECASE)),
    ("лабораторная", re.compile(r"лабораторн|лаб\s*работа|\bлаб[аы]?\b", re.IGNORECASE)),
    ("курсовая", re.compile(r"курсов(ая|ой|ую|ые)", re.IGNORECASE)),
    ("конспект", re.compile(r"конспект", re.IGNORECASE)),
    ("методичка", re.compile(r"методичк", re.IGNORECASE)),
    ("лекции", re.compile(r"лекци[ияй]|\bлекции\b|\bлк\b", re.IGNORECASE)),
    ("билеты", re.compile(r"билет[ыов]?", re.IGNORECASE)),
    ("экзамен", re.compile(r"экзамен|сесси[яиюей]", re.IGNORECASE)),
    ("кафедра", re.compile(r"кафедр", re.IGNORECASE)),
    ("учебный", re.compile(r"учебн|учёб|учеб", re.IGNORECASE)),
)

EXTERNAL_SITE_HOSTS = ("telegra.ph", "sites.google.com", "notion.site", "notion.so", "www.notion.so")
_CLOUD_FOLDER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"https?://(?:www\.)?drive\.google\.com/drive/folders/[A-Za-z0-9_-]+", re.I),
    re.compile(r"https?://(?:disk\.yandex\.(?:ru|com)|yadi\.sk)/d/[A-Za-z0-9_-]+", re.I),
)
_URL_RE = re.compile(r"https?://[^\s<>\"'`()\[\]]+", re.IGNORECASE)
_SPAM_WORDS = (
    "казино", "ставки", "крипт", "заработок", "порно", "18+", "нарко",
    "взлом", "чит", "обход блокировок", "знакомств",
)


def normalize_identifier(source_type: str, value: str) -> str:
    """Нормализованный ключ дедупа для `discovered_sources.identifier`."""
    kind = str(source_type or "").strip().lower()
    raw = str(value or "").strip()
    if not raw:
        return ""
    if kind == "telegram":
        if re.fullmatch(r"-?\d{5,}", raw):
            return raw
        from .tg.discover import normalize_handle

        handle = normalize_handle(raw)
        return f"@{handle}" if handle else ""
    if kind == "github":
        from .adapters.github_mai import repo_full_name

        repo = repo_full_name(raw)
        return repo.lower() if "/" in repo else ""
    if kind == "gitlab":
        from .adapters.gitlab_mai import gitlab_repo_path

        repo = gitlab_repo_path(raw)
        return repo.lower() if "/" in repo else ""
    canonical = canonicalize_url(raw)
    return canonical.lower() if canonical else ""


def marker_hits(text: str) -> list[str]:
    """Совпавшие маркеры МАИ/учёбы в тексте."""
    body = str(text or "")
    if not body.strip():
        return []
    return [label for label, pattern in _MARKER_PATTERNS if pattern.search(body)]


def has_mai_markers(text: str) -> bool:
    return bool(marker_hits(text))


def looks_like_spam(text: str) -> bool:
    """Спам/запрещёнка (через `censorship.check_text` + стоп-слова)."""
    body = str(text or "").strip()
    if not body:
        return False
    lowered = body.lower()
    if any(word in lowered for word in _SPAM_WORDS):
        return True
    try:
        return check_text(body).action == ACTION_REJECT
    except Exception:  # noqa: BLE001
        return False


def score_candidate(
    source_type: str,
    *,
    title: str = "",
    description: str = "",
    files_count: int = 0,
    markers: Iterable[str] | None = None,
) -> int:
    """Релевантность 0..100: база по типу + маркеры МАИ/учёбы + объём файлов."""
    kind = str(source_type or "").strip().lower()
    base = {"telegram": 35, "github": 40, "gitlab": 40, "website": 30, "cloud_folder": 35}.get(kind, 25)
    hits = list(markers or []) or marker_hits(f"{title} {description}")
    score = base + min(30, len(set(hits)) * 7)
    if any(item in hits for item in ("маи", "mai", "московский авиационный")):
        score += 10
    if any(str(item).startswith(("м8о", "м3о", "м4о", "м6о")) for item in hits):
        score += 5
    if int(files_count or 0) > 0:
        score += min(15, 3 + int(files_count))
    return max(0, min(100, int(score)))


def preview_payload(
    *,
    files: int = 0,
    samples: Iterable[str] | None = None,
    markers: Iterable[str] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Компактный `preview_meta` для карточки `/discover`."""
    payload: dict[str, Any] = {
        "files": int(files or 0),
        "sample_files": [str(item)[:120] for item in list(samples or [])[:20]],
        "matched_markers": [str(item) for item in list(markers or [])[:8]],
    }
    payload.update({key: value for key, value in extra.items() if value not in (None, "", [], {})})
    return payload


def propose_candidate(
    source_type: str,
    identifier: str,
    *,
    title: str = "",
    url: str = "",
    discovered_from: str = "",
    preview_meta: dict[str, Any] | None = None,
    score: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Складывает кандидата в `discovered_sources` с дедупом и чёрным списком."""
    kind = str(source_type or "").strip().lower()
    normalized = normalize_identifier(kind, identifier)
    if kind not in SOURCE_TYPES or not normalized:
        return {"status": "invalid", "id": 0, "identifier": ""}
    preview = dict(preview_meta or {})
    computed = (
        int(score) if score is not None else score_candidate(
            kind, title=title or normalized, description=discovered_from,
            files_count=int(preview.get("files") or 0), markers=preview.get("matched_markers"),
        )
    )
    if dry_run:
        return {
            "status": "dry_run", "id": 0, "identifier": normalized,
            "score": computed, "preview_meta": preview,
        }
    default_url = (
        normalized if kind in {"website", "cloud_folder"}
        else f"https://gitlab.com/{normalized}" if kind == "gitlab"
        else ""
    )
    try:
        existing = repository.get_discovered_source(normalized)
        if existing and str(existing.get("status")) == "rejected":
            return {"status": "blacklisted", "id": int(existing["id"]), "identifier": normalized}
        if existing and str(existing.get("status")) == "approved":
            return {"status": "approved", "id": int(existing["id"]), "identifier": normalized}
        item_id, created = repository.insert_discovered_source({
            "source_type": kind,
            "identifier": normalized,
            "title": (title or normalized)[:300],
            "url": (url or default_url)[:1000],
            "discovered_from": str(discovered_from or "")[:1000] or None,
            "preview_meta": preview,
            "score": computed,
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось записать кандидата %s: %s", normalized, exc)
        return {"status": "error", "id": 0, "identifier": normalized}
    if not item_id:
        return {"status": "invalid", "id": 0, "identifier": normalized}
    return {
        "status": "created" if created else "updated",
        "id": item_id, "identifier": normalized, "score": computed,
    }


def _tg_skip_sets(
    *, known: Iterable[str] | None = None, blacklisted: Iterable[str] | None = None,
) -> tuple[set[str], set[str]]:
    known_set = {str(item).strip().lower() for item in (known or ()) if str(item).strip()}
    if not known_set:
        try:
            known_set = {str(i).strip().lower() for i in repository.known_source_identifiers() if str(i).strip()}
        except Exception:  # noqa: BLE001
            known_set = set()
    blocked_set = {str(item).strip().lower() for item in (blacklisted or ()) if str(item).strip()}
    if not blocked_set:
        try:
            blocked_set = {str(i).strip().lower() for i in repository.discovered_identifiers_by_status("rejected") if str(i).strip()}
        except Exception:  # noqa: BLE001
            blocked_set = set()
    return known_set, blocked_set


def scan_text_for_channels(
    text: str,
    *,
    title: str = "",
    about: str = "",
    discovered_from: str = "",
    known: Iterable[str] | None = None,
    blacklisted: Iterable[str] | None = None,
    min_markers: int = 1,
    dry_run: bool = False,
    max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """«Снежный ком»: `@username`, `t.me/...` и `fwd_from` -> кандидаты-каналы."""
    from .tg.discover import DEFAULT_BLOCKED_KEYWORDS, channel_evidence, extract_mentions, is_noise_channel

    body = str(text or "")
    hits = marker_hits(f"{title} {about} {body}")
    if len(hits) < max(1, int(min_markers)) or looks_like_spam(f"{title} {about}"):
        return []
    handles = extract_mentions(body, title, about)
    if not handles:
        return []
    known_set, blocked_set = _tg_skip_sets(known=known, blacklisted=blacklisted)
    results: list[dict[str, Any]] = []
    for handle in handles:
        identifier = f"@{handle}"
        if identifier in known_set or identifier in blocked_set:
            continue
        if is_noise_channel(title or handle, handle, about, keywords=DEFAULT_BLOCKED_KEYWORDS):
            continue
        evidence = channel_evidence(title or handle, handle, about, body[:500])
        if evidence == "none":
            continue
        results.append(
            propose_candidate(
                "telegram", identifier, title=title or f"@{handle}",
                url=f"https://t.me/{handle}", discovered_from=discovered_from or "tg-snowball",
                preview_meta=preview_payload(files=0, markers=hits, evidence=evidence), dry_run=dry_run,
            )
        )
        if len(results) >= max(1, int(max_candidates)):
            break
    return results


def scan_tg_posts(
    posts: Iterable[Any],
    *,
    source_handle: str = "",
    known: Iterable[str] | None = None,
    blacklisted: Iterable[str] | None = None,
    dry_run: bool = False,
    max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """Сканирует сообщения канала (`TgPost`/`TgMessage`) на новые каналы-источники."""
    texts: list[str] = []
    for post in posts or []:
        text_value = str(getattr(post, "text", "") or "")
        if text_value:
            texts.append(text_value)
        fwd = str(getattr(post, "fwd_from_username", "") or getattr(post, "fwd_from", "") or "")
        if fwd:
            texts.append(f"переслано из @{fwd.lstrip('@')} — {text_value[:200]}")
    if not texts:
        return []
    return scan_text_for_channels(
        "\n".join(texts[:40])[:8000],
        title=f"@{source_handle.lstrip('@')}" if source_handle else "",
        discovered_from=f"tg:snowball:{source_handle.lstrip('@')}" if source_handle else "tg-snowball",
        known=known, blacklisted=blacklisted, dry_run=dry_run, max_candidates=max_candidates,
    )


_TG_LINK_HOSTS = frozenset({"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog", "www.telegram.dog"})
_GITHUB_LINK_HOSTS = frozenset({"github.com", "www.github.com"})
_GITLAB_LINK_HOSTS = frozenset({"gitlab.com", "www.gitlab.com"})
_TG_PATH_SKIP = frozenset({"s", "joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage"})
_HANDLE_PATH_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_GITLAB_RESERVED_ROOTS = frozenset({"explore", "users", "help", "api", "public", "snippets", "groups", "dashboard", "-", "oauth"})


def classify_external_url(url: str) -> tuple[str, str]:
    """URL -> (`website`|`cloud_folder`|`telegram`|`github`|`gitlab`|`""`, identifier)."""
    value = str(url or "").strip().rstrip(".,;:!?)»\"'")
    if not value.lower().startswith(("http://", "https://")):
        return "", ""
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "", ""
    if not host:
        return "", ""
    if host in _TG_LINK_HOSTS:
        segments = [item for item in (parts.path or "").split("/") if item]
        if not segments:
            return "", ""
        first = segments[1] if segments[0].lower() == "s" and len(segments) >= 2 else segments[0]
        if first.startswith("+") or first.lower() in _TG_PATH_SKIP or not _HANDLE_PATH_RE.match(first):
            return "", ""
        identifier = normalize_identifier("telegram", f"@{first}")
        return ("telegram", identifier) if identifier else ("", "")
    if host in _GITHUB_LINK_HOSTS:
        segments = [item for item in (parts.path or "").split("/") if item]
        if len(segments) < 2:
            return "", ""
        repo = normalize_identifier("github", f"{segments[0]}/{segments[1]}")
        return ("github", repo) if repo else ("", "")
    if host in _GITLAB_LINK_HOSTS:
        segments = [item for item in (parts.path or "").split("/") if item]
        if len(segments) < 2 or segments[0].lower() in _GITLAB_RESERVED_ROOTS or segments[1].startswith("-"):
            return "", ""
        repo = normalize_identifier("gitlab", value)
        return ("gitlab", repo) if repo else ("", "")
    if host in EXTERNAL_SITE_HOSTS:
        return "website", normalize_identifier("website", value)
    for pattern in _CLOUD_FOLDER_PATTERNS:
        if pattern.search(value):
            return "cloud_folder", normalize_identifier("cloud_folder", value)
    if host == "drive.google.com" and "/folders/" in value:
        return "cloud_folder", normalize_identifier("cloud_folder", value)
    return "", ""


def classify_discovery_url(url: str) -> tuple[str, str]:
    """URL -> (`telegram`|`github`|`gitlab`|`website`|`cloud_folder`, identifier)."""
    kind, identifier = classify_external_url(url)
    if kind:
        return kind, identifier
    value = str(url or "").strip().rstrip(".,;:!?)»\"'")
    if not value.lower().startswith(("http://", "https://")):
        return "", ""
    try:
        host = (urlsplit(value).hostname or "").lower()
    except ValueError:
        return "", ""
    if host in _TG_LINK_HOSTS or host in _GITHUB_LINK_HOSTS or host in _GITLAB_LINK_HOSTS:
        return "", ""
    normalized = normalize_identifier("website", value)
    return ("website", normalized) if normalized else ("", "")


def propose_external_links(
    text: str, *, discovered_from: str = "", dry_run: bool = False, max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """Ссылки на telegra.ph / sites.google.com / Notion / папки облаков -> очередь."""
    body = str(text or "")
    if not body:
        return []
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(body):
        raw_url = match.group(0)
        kind, identifier = classify_external_url(raw_url)
        if kind not in ("website", "cloud_folder") or not identifier or identifier in seen:
            continue
        seen.add(identifier)
        context = body[max(0, match.start() - 150) : match.end() + 150]
        hits = marker_hits(context)
        if not hits or looks_like_spam(context):
            continue
        results.append(
            propose_candidate(
                kind, raw_url, title=raw_url[:200], url=raw_url,
                discovered_from=discovered_from or "tg:external-link",
                preview_meta=preview_payload(files=0, markers=hits), dry_run=dry_run,
            )
        )
        if len(results) >= max(1, int(max_candidates)):
            break
    return results


def propose_yandex_folder(
    link_url: str, *, stats: dict[str, Any] | None = None, discovered_from: str = "", dry_run: bool = False,
) -> dict[str, Any]:
    """Крупная публичная папка Я.Диска -> `discovered_sources(cloud_folder)`."""
    info = dict(stats or {})
    total = int(info.get("total_files") or 0)
    if total < 2:
        return {"status": "skipped", "id": 0}
    samples = list(info.get("sample_names") or [])
    folder_paths = list(info.get("folder_paths") or [])
    markers = marker_hits(" ".join([*folder_paths, *samples, str(link_url)]))
    title = (folder_paths[0] if folder_paths else "") or "Публичная папка Яндекс.Диска"
    return propose_candidate(
        "cloud_folder", link_url, title=str(title)[:200], url=link_url,
        discovered_from=discovered_from or "yandex-folder",
        preview_meta=preview_payload(
            files=total, samples=samples, markers=markers,
            folders=int(info.get("folders") or 0), folder_paths=folder_paths[:5],
        ),
        dry_run=dry_run,
    )


def _backend_base_url(settings: Any) -> str:
    raw = str(getattr(settings, "ingest_url", "") or "").strip().rstrip("/")
    return raw.split("/internal/", 1)[0] if "/internal/" in raw else raw


def apply_auto_decide(settings: Any, *, timeout: float = 120.0) -> dict[str, Any]:
    """Пакет F1: просит backend-автопилот разобрать `discovered_sources`."""
    if not bool(getattr(settings, "auto_discovery_decide", True)):
        return {"ok": False, "skipped": True, "reason": "autopilot_disabled"}
    base = _backend_base_url(settings)
    if not base:
        return {"ok": False, "skipped": True, "reason": "no_backend_url"}
    url = f"{base}/internal/discovery/auto_decide"
    try:
        import httpx

        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                url, headers={"X-Ingest-Token": str(getattr(settings, "ingest_token", "") or "")}
            )
        if response.status_code >= 400:
            return {"ok": False, "error": f"HTTP {response.status_code}: {response.text[:200]}"}
        result = dict((response.json() if response.content else {}) or {})
        result["ok"] = True
        return result
    except Exception as exc:  # noqa: BLE001
        logger.warning("Автопилот источников недоступен: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_discovery_tick(
    settings: Any, *, dry_run: bool = False, include_tg: bool = False, include_web: bool = False,
) -> dict[str, Any]:
    """Точка входа планировщика: GitHub-поиск + опционально Web/TG + автопилот."""
    if not bool(getattr(settings, "discovery_enabled", True)):
        return {"skipped": True, "reason": "discovery_disabled"}
    report: dict[str, Any] = run_github_discovery(settings, dry_run=dry_run)
    report["skipped"] = False
    if "proposed_count" not in report:
        report["proposed_count"] = sum(
            1 for p in (report.get("proposed") or []) if isinstance(p, dict) and p.get("status") == "created"
        )
    if include_web:
        try:
            from .web_discovery import run_web_discovery

            report["web_discovery"] = run_web_discovery(settings, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            report["web_discovery"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    if include_tg:
        try:
            from .tg_discovery import run_tg_discovery

            report["tg_discovery"] = run_tg_discovery(settings, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            report["tg_discovery"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    if not dry_run:
        report["auto_decide"] = apply_auto_decide(settings)
    return report


__all__ = [
    "EXTERNAL_SITE_HOSTS", "MAX_REPOS_PER_AUTHOR", "SOURCE_TYPES",
    "_GROUP_CODE_RE", "_qualify_repo", "_repo_is_educational", "_repo_markers",
    "apply_auto_decide", "author_public_repos", "classify_discovery_url",
    "classify_external_url", "has_mai_markers", "looks_like_spam", "marker_hits",
    "normalize_identifier", "preview_payload", "propose_candidate",
    "propose_external_links", "propose_github_candidates", "propose_yandex_folder",
    "run_discovery_tick", "run_github_discovery", "scan_text_for_channels",
    "scan_tg_posts", "score_candidate", "strict_github_filter",
]
