"""Автопоиск новых источников («снежный ком») и единая очередь находок (Пакет D).

Модуль не тянет Telethon/ML и работает на stdlib + уже существующих адаптерах:
* `propose_candidate` — дедуп по `identifier`, чёрный список (`rejected`) и
  approve никогда не предлагаются повторно;
* `scan_tg_posts` — упоминания `@username`, ссылки `t.me/...`, каналы-источники
  пересылок (`fwd_from`) + маркеры МАИ/учёбы → `discovered_sources(telegram)`;
* `propose_external_links` — `telegra.ph`, `sites.google.com`, публичные Notion,
  публичные папки Я.Диска/Google Drive → `website`/`cloud_folder`;
* `run_github_discovery` — GitHub Search API по МАИ/шифрам групп + обход всех
  публичных репо найденного автора (`/users/{owner}/repos`);
* `run_discovery_tick` — точка входа для планировщика (`maybe_run_discovery`).
"""
from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from . import repository
from .censorship import ACTION_REJECT, check_text
from .extract.urls import canonicalize_url
from .logging_setup import get_logger

logger = get_logger("discovery")

SOURCE_TYPES = ("telegram", "github", "website", "cloud_folder")

#: Учебные/МАИ маркеры (регэкспы): «МАИ» отдельным словом, шифры групп, тематика.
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

#: Внешние учебные площадки: не качаем, но складываем в очередь находок.
EXTERNAL_SITE_HOSTS = (
    "telegra.ph",
    "sites.google.com",
    "notion.site",
    "notion.so",
    "www.notion.so",
)
_CLOUD_FOLDER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"https?://(?:www\.)?drive\.google\.com/drive/folders/[A-Za-z0-9_-]+", re.I),
    re.compile(r"https?://(?:disk\.yandex\.(?:ru|com)|yadi\.sk)/d/[A-Za-z0-9_-]+", re.I),
)
_URL_RE = re.compile(r"https?://[^\s<>\"'`()\[\]]+", re.IGNORECASE)
#: Спам-паттерны в названии/описании кандидата.
_SPAM_WORDS = (
    "казино", "ставки", "крипт", "заработок", "порно", "18+", "нарко",
    "взлом", "чит", "обход блокировок", "знакомств",
)


def normalize_identifier(source_type: str, value: str) -> str:
    """Нормализованный ключ дедупа для `discovered_sources.identifier`.

    * `telegram` → `@handle` / `-100…`;
    * `github` → `owner/repo` (lowercase);
    * `website` / `cloud_folder` → канонический URL (lowercase host, без `/`).
    """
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
    canonical = canonicalize_url(raw)
    return canonical.lower() if canonical else ""



def marker_hits(text: str) -> list[str]:
    """Совпавшие маркеры МАИ/учёбы в тексте (пустой список — не про учёбу)."""
    body = str(text or "")
    if not body.strip():
        return []
    hits: list[str] = []
    for label, pattern in _MARKER_PATTERNS:
        if pattern.search(body):
            hits.append(label)
    return hits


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
    except Exception:  # noqa: BLE001 — цензура не должна ломать скан
        return False


# --- Пакет F1: строгий фильтр качества GitHub-кандидатов ---------------------

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_MAI_TOKEN_RE = re.compile(r"(?<![a-z])mai(?![a-z])", re.I)
_GROUP_CODE_RE = re.compile(
    r"(?<![a-z0-9])[мm](?:1[0-24]|[1-9])\s*[оo0](?![a-z0-9])", re.I
)
_MAI_WORD_RE = re.compile(
    r"(?<![a-zа-яё])маи(?![a-zа-яё])|(?<![a-zа-яё])май(?![a-zа-яё])|"
    r"московск\w*\s+авиационн|moscow\s*aviation\s*institute",
    re.I,
)
_STRICT_EDU_RE = re.compile(
    r"lab|labs|lectur|notes?|homework|coursework|course|semester|exam|study|"
    r"graduate|practice|operating\s+systems|operation\s+systems|\bos\b|"
    r"лекц|конспект|лаба|лабы|лаборатор|курсов|курс|практик|билет|экзамен|семестр|"
    r"учебн|методичк|шпор|материал",
    re.I,
)
#: Иностранные/не-МАИ ложные срабатывания (`balajivis/mai-*-labs`, тайские
#: олимпиады `Chiang Mai University`, реклама курсов и т.п.).
_FOREIGN_NOISE_RE = re.compile(
    r"modern\s+ai|\bai\s+pro\b|strategy\s+architect|solutions?\s+architect|\bfde\b|"
    r"chiang\s+mai|olympiad|olympic|computer\s+camp|bootcamp|hackathon|skeleton|"
    r"calder\s*&\s*rowe|\bmcp\b|\bmovies\b|мирэа",
    re.I,
)
#: Сколько новых репо одного автора пропускать за цикл discovery.
MAX_REPOS_PER_AUTHOR = 4


def strict_github_filter(repo: dict[str, Any]) -> tuple[bool, str]:
    """Строгий фильтр качества GitHub-кандидата (Пакет F1).

    Пропускает только явные маркеры МАИ/российской вузовской учёбы:
    кириллица + учебные слова, шифры институтов/групп (`М1О..М12О`, `m3o`,
    `m8o`), слова `маи`/`май`/`московский авиационный`, либо учебные слова
    рядом с `mai`. Иностранные ложные срабатывания отсекаются жёстко.
    """
    parts = [
        str(repo.get("full_name") or repo.get("name") or ""),
        str(repo.get("description") or ""),
        " ".join(str(item) for item in (repo.get("topics") or [])),
        " ".join(str(item) for item in (repo.get("sample_files") or [])),
    ]
    body = " ".join(part for part in parts if part)
    if not body.strip():
        return False, "empty"
    if _FOREIGN_NOISE_RE.search(body):
        return False, "foreign_false_positive"
    has_strong = bool(_GROUP_CODE_RE.search(body) or _MAI_WORD_RE.search(body))
    has_mai_token = bool(_MAI_TOKEN_RE.search(body))
    has_edu = bool(_STRICT_EDU_RE.search(body))
    has_cyr = bool(_CYRILLIC_RE.search(body))
    if has_strong or has_mai_token or (has_cyr and has_edu):
        return True, "mai_markers"
    return False, "no_mai_markers"


def _qualify_repo(row: dict[str, Any]) -> tuple[int, int]:
    """Приоритет репозитория: звёзды и размер (самые содержательные — первыми)."""
    try:
        stars = int(row.get("stargazers_count") or 0)
    except (TypeError, ValueError):
        stars = 0
    try:
        size = int(row.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return stars, size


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
    base = {"telegram": 35, "github": 40, "website": 30, "cloud_folder": 35}.get(kind, 25)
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
        "sample_files": [str(item)[:120] for item in list(samples or [])[:5]],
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
    """Складывает кандидата в `discovered_sources` с дедупом и чёрным списком.

    Возвращает `{status: created|updated|blacklisted|approved|invalid|dry_run, id}`.
    """
    kind = str(source_type or "").strip().lower()
    normalized = normalize_identifier(kind, identifier)
    if kind not in SOURCE_TYPES or not normalized:
        return {"status": "invalid", "id": 0, "identifier": ""}
    preview = dict(preview_meta or {})
    computed = (
        int(score)
        if score is not None
        else score_candidate(
            kind,
            title=title or normalized,
            description=discovered_from,
            files_count=int(preview.get("files") or 0),
            markers=preview.get("matched_markers"),
        )
    )
    if dry_run:
        return {
            "status": "dry_run",
            "id": 0,
            "identifier": normalized,
            "score": computed,
            "preview_meta": preview,
        }
    try:
        existing = repository.get_discovered_source(normalized)
        if existing and str(existing.get("status")) == "rejected":
            return {"status": "blacklisted", "id": int(existing["id"]), "identifier": normalized}
        if existing and str(existing.get("status")) == "approved":
            return {"status": "approved", "id": int(existing["id"]), "identifier": normalized}
        item_id, created = repository.insert_discovered_source(
            {
                "source_type": kind,
                "identifier": normalized,
                "title": (title or normalized)[:300],
                "url": (url or (normalized if kind in {"website", "cloud_folder"} else ""))[:1000],
                "discovered_from": str(discovered_from or "")[:1000] or None,
                "preview_meta": preview,
                "score": computed,
            }
        )
    except Exception as exc:  # noqa: BLE001 — очередь находок не должна ронять сбор
        logger.warning("Не удалось записать кандидата %s: %s", normalized, exc)
        return {"status": "error", "id": 0, "identifier": normalized}
    if not item_id:
        return {"status": "invalid", "id": 0, "identifier": normalized}
    return {
        "status": "created" if created else "updated",
        "id": item_id,
        "identifier": normalized,
        "score": computed,
    }



# --- Снежный ком по Telegram -------------------------------------------------


def _tg_skip_sets(
    *,
    known: Iterable[str] | None = None,
    blacklisted: Iterable[str] | None = None,
) -> tuple[set[str], set[str]]:
    """Множества известных/запрещённых каналов (`@handle`, lowercase)."""
    known_set = {str(item).strip().lower() for item in (known or ()) if str(item).strip()}
    if not known_set:
        try:
            known_set = {
                str(item).strip().lower()
                for item in repository.known_source_identifiers()
                if str(item).strip()
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("known_source_identifiers недоступен: %s", exc)
            known_set = set()
    blocked_set = {str(item).strip().lower() for item in (blacklisted or ()) if str(item).strip()}
    if not blocked_set:
        try:
            blocked_set = {
                str(item).strip().lower()
                for item in repository.discovered_identifiers_by_status("rejected")
                if str(item).strip()
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("blacklist discovered_sources недоступен: %s", exc)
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
    """«Снежный ком»: `@username`, `t.me/...` и `fwd_from` → кандидаты-каналы.

    Отсекает уже подключённые каналы, чёрный список (`rejected`), шум/спам и
    каналы без маркеров МАИ/учёбы в описании/тексте вокруг ссылки.
    """
    from .tg.discover import (
        DEFAULT_BLOCKED_KEYWORDS,
        channel_evidence,
        extract_mentions,
        is_noise_channel,
    )

    body = str(text or "")
    context = f"{title} {about} {body}"
    hits = marker_hits(context)
    if len(hits) < max(1, int(min_markers)):
        return []
    if looks_like_spam(f"{title} {about}"):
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
        preview = preview_payload(files=0, markers=hits, evidence=evidence)
        proposed = propose_candidate(
            "telegram",
            identifier,
            title=title or f"@{handle}",
            url=f"https://t.me/{handle}",
            discovered_from=discovered_from or "tg-snowball",
            preview_meta=preview,
            dry_run=dry_run,
        )
        results.append(proposed)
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
    combined = "\n".join(texts[:40])[:8000]
    return scan_text_for_channels(
        combined,
        title=f"@{source_handle.lstrip('@')}" if source_handle else "",
        discovered_from=(
            f"tg:snowball:{source_handle.lstrip('@')}" if source_handle else "tg-snowball"
        ),
        known=known,
        blacklisted=blacklisted,
        dry_run=dry_run,
        max_candidates=max_candidates,
    )



# --- Внешние публичные страницы/облачные папки -------------------------------


_TG_LINK_HOSTS = frozenset(
    {"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog", "www.telegram.dog"}
)
_GITHUB_LINK_HOSTS = frozenset({"github.com", "www.github.com"})
_TG_PATH_SKIP = frozenset(
    {"s", "joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage"}
)
_HANDLE_PATH_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")


def classify_external_url(url: str) -> tuple[str, str]:
    """URL → (`website`|`cloud_folder`|`telegram`|`github`|`""`, нормализованный identifier).

    Пакет H: сюда же отнесены публичные ссылки `t.me/<handle>` (`telegram`) и
    `github.com/<owner>/<repo>` (`github`) — единая точка классификации для
    веб-/ретро-discovery. Прочие публичные http(s)-сайты — `classify_discovery_url`.
    """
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
        first = segments[0]
        # `t.me/s/<channel>` — веб-превью канала; `+invite`/`joinchat` — инвайты.
        if first.lower() == "s" and len(segments) >= 2:
            first = segments[1]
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
    if host in EXTERNAL_SITE_HOSTS:
        return "website", normalize_identifier("website", value)
    for pattern in _CLOUD_FOLDER_PATTERNS:
        if pattern.search(value):
            return "cloud_folder", normalize_identifier("cloud_folder", value)
    if host == "drive.google.com" and "/folders/" in value:
        return "cloud_folder", normalize_identifier("cloud_folder", value)
    return "", ""


def classify_discovery_url(url: str) -> tuple[str, str]:
    """URL из веб-поиска/ретро-прохода → (`source_type` схемы БД, identifier).

    `source_type` строго из CHECK-ограничения `discovered_sources`:
    `telegram` | `github` | `website` | `cloud_folder`. Любой прочий публичный
    http(s)-сайт классифицируется как `website` (идентификатор — канонический URL).
    """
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
    # Инвайты `t.me/+…`/`joinchat` и «голые» ссылки GitHub — не сайты.
    if host in _TG_LINK_HOSTS or host in _GITHUB_LINK_HOSTS:
        return "", ""
    normalized = normalize_identifier("website", value)
    return ("website", normalized) if normalized else ("", "")


def propose_external_links(
    text: str,
    *,
    discovered_from: str = "",
    dry_run: bool = False,
    max_candidates: int = 5,
) -> list[dict[str, Any]]:
    """Ссылки на telegra.ph / sites.google.com / Notion / папки облаков → очередь."""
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
        if not hits:
            continue
        if looks_like_spam(context):
            continue
        proposed = propose_candidate(
            kind,
            raw_url,
            title=raw_url[:200],
            url=raw_url,
            discovered_from=discovered_from or "tg:external-link",
            preview_meta=preview_payload(files=0, markers=hits),
            dry_run=dry_run,
        )
        results.append(proposed)
        if len(results) >= max(1, int(max_candidates)):
            break
    return results


def propose_yandex_folder(
    link_url: str,
    *,
    stats: dict[str, Any] | None = None,
    discovered_from: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Крупная публичная папка Я.Диска → `discovered_sources(cloud_folder)`."""
    info = dict(stats or {})
    total = int(info.get("total_files") or 0)
    if total < 2:
        return {"status": "skipped", "id": 0}
    samples = list(info.get("sample_names") or [])
    folder_paths = list(info.get("folder_paths") or [])
    markers = marker_hits(" ".join([*folder_paths, *samples, str(link_url)]))
    title = (folder_paths[0] if folder_paths else "") or "Публичная папка Яндекс.Диска"
    return propose_candidate(
        "cloud_folder",
        link_url,
        title=str(title)[:200],
        url=link_url,
        discovered_from=discovered_from or "yandex-folder",
        preview_meta=preview_payload(
            files=total,
            samples=samples,
            markers=markers,
            folders=int(info.get("folders") or 0),
            folder_paths=folder_paths[:5],
        ),
        dry_run=dry_run,
    )



# --- GitHub discovery: поиск по МАИ + обход всех репо автора ------------------


def _repo_markers(repo: dict[str, Any]) -> list[str]:
    """Маркеры МАИ/учёбы в имени/описании/топиках репозитория."""
    parts = [
        str(repo.get("full_name") or ""),
        str(repo.get("name") or ""),
        str(repo.get("description") or ""),
        " ".join(str(item) for item in (repo.get("topics") or [])),
    ]
    return marker_hits(" ".join(parts))


def _repo_is_educational(repo: dict[str, Any]) -> bool:
    from .adapters.github_mai import looks_like_mai

    if repo.get("fork") or bool(repo.get("private")):
        return False
    if looks_like_mai(repo):
        return True
    return bool(_repo_markers(repo))


def author_public_repos(
    api: Any, owner: str, *, limit: int = 50
) -> list[dict[str, Any]]:
    """Публичные репозитории автора (`/users/{owner}/repos`) без форков/приватных."""
    owner_value = str(owner or "").strip().strip("/")
    if not owner_value:
        return []
    data = api.get_json(
        f"https://api.github.com/users/{owner_value}/repos",
        params={"per_page": max(1, min(int(limit), 100)), "type": "owner", "sort": "updated"},
    )
    if not isinstance(data, list):
        return []
    return [
        dict(item)
        for item in data
        if isinstance(item, dict)
        and not item.get("fork")
        and not item.get("private")
        and item.get("full_name")
    ]


def propose_github_candidates(
    repos: Iterable[dict[str, Any]],
    *,
    discovered_from: str = "",
    dry_run: bool = False,
    max_candidates: int = 20,
    known: Iterable[str] | None = None,
    blacklisted: Iterable[str] | None = None,
    max_per_author: int | None = None,
) -> list[dict[str, Any]]:
    """Репозитории GitHub → `discovered_sources(github)` с дедупом/чёрным списком.

    Пакет F1: строгий фильтр качества (`strict_github_filter`) + лимит новых
    репозиториев одного автора за цикл (`MAX_REPOS_PER_AUTHOR`).
    """
    from .adapters.github_mai import looks_like_mai

    known_set = {str(item).strip().lower() for item in (known or ()) if str(item).strip()}
    blocked_set = {str(item).strip().lower() for item in (blacklisted or ()) if str(item).strip()}
    per_author_limit = max(
        1, int(max_per_author if max_per_author is not None else MAX_REPOS_PER_AUTHOR)
    )
    author_counts: dict[str, int] = {}
    results: list[dict[str, Any]] = []
    for repo in repos or []:
        if len(results) >= max(1, int(max_candidates)):
            break
        if not isinstance(repo, dict):
            continue
        full_name = str(repo.get("full_name") or repo.get("full") or "").strip().strip("/")
        if "/" not in full_name:
            continue
        identifier = full_name.lower()
        if identifier in known_set or identifier in blocked_set:
            continue
        if not (looks_like_mai(repo) or _repo_is_educational(repo)):
            continue
        allowed, _reason = strict_github_filter(repo)
        if not allowed:
            continue
        owner = identifier.split("/", 1)[0]
        if author_counts.get(owner, 0) >= per_author_limit:
            continue
        markers = _repo_markers(repo)
        description = str(repo.get("description") or "")
        if looks_like_spam(f"{full_name} {description}"):
            continue
        author_counts[owner] = author_counts.get(owner, 0) + 1
        preview = preview_payload(
            files=0,
            markers=markers,
            stars=int(repo.get("stargazers_count") or 0),
            size_kb=int(repo.get("size") or 0),
            description=description[:200],
            language=repo.get("language"),
        )
        proposed = propose_candidate(
            "github",
            full_name,
            title=full_name[:200],
            url=str(repo.get("html_url") or f"https://github.com/{full_name}"),
            discovered_from=discovered_from or "github-search",
            preview_meta=preview,
            dry_run=dry_run,
        )
        results.append(proposed)
    return results



def run_github_discovery(
    settings: Any,
    *,
    dry_run: bool = False,
    max_repos: int | None = None,
    queries: Iterable[str] | None = None,
    expand_authors: bool = True,
    client: Any = None,
    api: Any = None,
) -> dict[str, Any]:
    """GitHub Search API по МАИ/шифрам групп + обход всех репо найденного автора.

    Уважает лимиты (`X-RateLimit-Remaining`): при исчерпании квоты — мягкая
    пауза (`paused=True`) вместо падения. `dry_run=True` ничего не пишет в БД.
    """
    from .adapters.github_mai import DEFAULT_SEARCH_QUERIES, GithubApi, looks_like_mai
    from .fetching import make_client

    limit = int(max_repos or getattr(settings, "github_discovery_max_repos", 20) or 20)
    search_queries = [
        str(item)
        for item in (list(queries) if queries is not None else list(DEFAULT_SEARCH_QUERIES))
    ]
    report: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "queries": 0,
        "found": 0,
        "proposed": [],
        "blacklisted": 0,
        "authors_expanded": 0,
        "paused": False,
        "error": "",
    }
    owned_client = False
    if api is None:
        if client is None:
            client = make_client(settings)
            owned_client = True
        api = GithubApi(client, str(getattr(settings, "tg_github_token", "") or ""))
    known = {str(item).strip().lower() for item in repository.known_source_identifiers()}
    blacklisted = {
        str(item).strip().lower()
        for item in repository.discovered_identifiers_by_status("rejected")
    }
    approved = {
        str(item).strip().lower()
        for item in repository.discovered_identifiers_by_status("approved")
    }
    skip = known | blacklisted | approved
    seen_repos: set[str] = set()
    collected: list[dict[str, Any]] = []
    try:
        for query in search_queries:
            if len(collected) >= limit:
                break
            if getattr(api, "remaining", 1) <= 0:
                report["paused"] = True
                break
            items = api.search(query, per_page=20)
            report["queries"] += 1
            for row in items or []:
                if len(collected) >= limit:
                    break
                if not isinstance(row, dict) or row.get("fork"):
                    continue
                full_name = str(row.get("full_name") or "").strip().lower()
                if not full_name or full_name in seen_repos or full_name in skip:
                    continue
                if not looks_like_mai(row):
                    continue
                allowed, _reason = strict_github_filter(row)
                if not allowed:
                    continue
                seen_repos.add(full_name)
                collected.append(row)
        report["found"] = len(collected)
        # Пакет F1: самые содержательные репозитории — первыми (звёзды/размер).
        collected.sort(key=_qualify_repo, reverse=True)
        max_per_author = int(
            getattr(settings, "github_discovery_max_per_author", MAX_REPOS_PER_AUTHOR)
            or MAX_REPOS_PER_AUTHOR
        )
        proposals = propose_github_candidates(
            collected,
            discovered_from="github-search",
            dry_run=dry_run,
            max_candidates=limit,
            known=known | approved,
            blacklisted=blacklisted,
            max_per_author=max_per_author,
        )
        report["proposed"] = proposals
        report["blacklisted"] = sum(1 for item in proposals if item.get("status") == "blacklisted")

        if expand_authors:
            owners: list[str] = []
            for row in collected[:10]:
                owner = str(row.get("full_name") or "").split("/", 1)[0]
                if owner and owner not in owners:
                    owners.append(owner)
            extra_repos: list[dict[str, Any]] = []
            for owner in owners:
                if getattr(api, "remaining", 1) <= 0:
                    report["paused"] = True
                    break
                report["authors_expanded"] += 1
                for repo in author_public_repos(api, owner):
                    full_name = str(repo.get("full_name") or "").strip().lower()
                    if not full_name or full_name in seen_repos or full_name in skip:
                        continue
                    if not _repo_is_educational(repo):
                        continue
                    allowed, _reason = strict_github_filter(repo)
                    if not allowed:
                        continue
                    seen_repos.add(full_name)
                    extra_repos.append(repo)
            if extra_repos:
                extra_repos.sort(key=_qualify_repo, reverse=True)
                report["proposed"].extend(
                    propose_github_candidates(
                        extra_repos,
                        discovered_from="github-author",
                        dry_run=dry_run,
                        max_candidates=limit,
                        known=known | approved,
                        blacklisted=blacklisted,
                        max_per_author=max_per_author,
                    )
                )
    except Exception as exc:  # noqa: BLE001 — discovery не должен ронять тик
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.warning("GitHub discovery завершился ошибкой: %s", report["error"])
    finally:
        if owned_client and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    report["paused"] = bool(report.get("paused")) or getattr(api, "remaining", 1) <= 0
    report["proposed_count"] = sum(
        1 for p in (report.get("proposed") or []) if isinstance(p, dict) and p.get("status") == "created"
    )
    logger.info(
        "GitHub discovery: запросов=%s, найдено=%s, кандидатов=%s, авторов=%s, paused=%s",
        report["queries"],
        report["found"],
        report["proposed_count"],
        report["authors_expanded"],
        report["paused"],
    )
    return report



def _backend_base_url(settings: Any) -> str:
    """Базовый URL backend из `SCRAPER_INGEST_URL` (`…/internal/ingest/material`)."""
    raw = str(getattr(settings, "ingest_url", "") or "").strip().rstrip("/")
    marker = "/internal/"
    if marker in raw:
        return raw.split(marker, 1)[0]
    return raw


def apply_auto_decide(settings: Any, *, timeout: float = 120.0) -> dict[str, Any]:
    """Пакет F1: просит backend-автопилот разобрать `discovered_sources`.

    Вызывается после discovery-тика и по расписанию (`maybe_run_auto_decide`).
    Ошибки сети/HTTP не роняют сбор — возвращается `{"ok": False, "error": ...}`.
    """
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
        payload = response.json() if response.content else {}
        result = dict(payload or {})
        result["ok"] = True
        return result
    except Exception as exc:  # noqa: BLE001 — автопилот не должен ронять тик
        logger.warning("Автопилот источников недоступен: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_discovery_tick(
    settings: Any,
    *,
    dry_run: bool = False,
    include_tg: bool = False,
    include_web: bool = False,
) -> dict[str, Any]:
    """Точка входа планировщика: GitHub-поиск + автопилот решений (Пакет F1).

    Пакет H: `include_tg`/`include_web` дополнительно запускают глобальный
    поиск Telegram-каналов (`tg_discovery.run_tg_discovery`) и веб-поиск
    (`web_discovery.run_web_discovery`) в рамках того же тика. Планировщик
    вызывает их отдельными задачами со своими интервалами (24 ч по умолчанию).
    """
    if not bool(getattr(settings, "discovery_enabled", True)):
        return {"skipped": True, "reason": "discovery_disabled"}
    report: dict[str, Any] = run_github_discovery(settings, dry_run=dry_run)
    report["skipped"] = False
    if include_web:
        try:
            from .web_discovery import run_web_discovery

            report["web_discovery"] = run_web_discovery(settings, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001 — веб-поиск не должен ронять тик
            logger.warning("Веб-discovery завершился ошибкой: %s", exc)
            report["web_discovery"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    if include_tg:
        try:
            from .tg_discovery import run_tg_discovery

            report["tg_discovery"] = run_tg_discovery(settings, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001 — TG-поиск не должен ронять тик
            logger.warning("TG-discovery завершился ошибкой: %s", exc)
            report["tg_discovery"] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    if not dry_run:
        # Пакет F1: после discovery сразу запускаем автоверификатор кандидатов.
        report["auto_decide"] = apply_auto_decide(settings)
    return report


__all__ = [
    "EXTERNAL_SITE_HOSTS",
    "MAX_REPOS_PER_AUTHOR",
    "SOURCE_TYPES",
    "apply_auto_decide",
    "author_public_repos",
    "classify_discovery_url",
    "classify_external_url",
    "has_mai_markers",
    "looks_like_spam",
    "marker_hits",
    "normalize_identifier",
    "preview_payload",
    "propose_candidate",
    "propose_external_links",
    "propose_github_candidates",
    "propose_yandex_folder",
    "run_discovery_tick",
    "run_github_discovery",
    "scan_text_for_channels",
    "scan_tg_posts",
    "score_candidate",
    "strict_github_filter",
]

