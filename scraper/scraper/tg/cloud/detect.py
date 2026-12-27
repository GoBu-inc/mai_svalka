"""Распознавание публичных облачных ссылок в тексте поста.

Поддерживаются только три площадки (жёсткий allowlist — чтобы «случайная» ссылка
в спам-посте не привела к скачиванию чего угодно):

* **Яндекс.Диск** — `disk.yandex.ru|com`, `yadi.sk` (`/d/…`, `/i/…`, `?public_key=`);
* **Google Диск** — `drive.google.com/file/d/<id>`, `open?id=<id>`;
* **GitHub** — репозиторий (`→ zip`), `blob`/`raw`, `releases/download`, gist.

Telegram-инвайты (`t.me/+hash`) и прочие домены игнорируются: сборщик read-only
и не вступает в чаты.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

URL_RE = re.compile(r"https?://[^\s<>\"'`\[\]]+", re.IGNORECASE)

YANDEX_HOSTS = frozenset(
    {
        "disk.yandex.ru",
        "disk.yandex.com",
        "disk.yandex.by",
        "disk.yandex.kz",
        "disk.yandex.ua",
        "disk.yandex.com.tr",
        "yadi.sk",
    }
)
GDRIVE_HOSTS = frozenset({"drive.google.com", "drive.usercontent.google.com"})
GITHUB_HOSTS = frozenset({"github.com", "www.github.com", "raw.githubusercontent.com", "gist.github.com"})

HOST_YANDEX = "yandex"
HOST_GDRIVE = "gdrive"
HOST_GITHUB = "github"


@dataclass(slots=True)
class CloudLink:
    """Ссылка на публичный файл/папку/репозиторий."""

    host: str
    url: str
    kind: str = "file"
    ref: str = ""

    @property
    def is_supported(self) -> bool:
        return self.kind not in ("folder", "unsupported")


def _clean(url: str) -> str:
    """Убирает хвостовую пунктуацию и несбалансированные `)` в конце URL."""
    cleaned = str(url or "").rstrip(".,;:!?»»\"'")
    while cleaned.endswith(")") and cleaned.count(")") > cleaned.count("("):
        cleaned = cleaned[:-1].rstrip(".,;:!?»»\"'")
    return cleaned


def _yandex(url: str, parts) -> CloudLink | None:
    query = parse_qs(parts.query or "")
    public_key = (query.get("public_key") or [""])[0]
    if public_key:
        return CloudLink(HOST_YANDEX, url, "file", public_key)
    segments = [item for item in parts.path.split("/") if item]
    if not segments:
        return None
    # /d/<id> может быть и файлом, и папкой — уточняется запросом к REST API.
    return CloudLink(HOST_YANDEX, url, "file", segments[1] if len(segments) > 1 else "")


def _gdrive(url: str, parts) -> CloudLink | None:
    query = parse_qs(parts.query or "")
    segments = [item for item in parts.path.split("/") if item]
    if "folders" in segments:
        folder_id = segments[segments.index("folders") + 1] if segments[-1] != "folders" else ""
        return CloudLink(HOST_GDRIVE, url, "folder", folder_id or (query.get("id") or [""])[0])
    file_id = (query.get("id") or [""])[0]
    if not file_id and len(segments) >= 3 and segments[0] == "file" and segments[1] == "d":
        file_id = segments[2]
    if not file_id and len(segments) >= 2 and segments[0] == "d":
        file_id = segments[1]
    if not file_id:
        return None
    return CloudLink(HOST_GDRIVE, url, "file", file_id)


def _github(url: str, parts) -> CloudLink | None:
    host = (parts.hostname or "").lower()
    segments = [item for item in parts.path.split("/") if item]

    if host == "raw.githubusercontent.com":
        return CloudLink(HOST_GITHUB, url, "raw")
    if host == "gist.github.com":
        return CloudLink(HOST_GITHUB, url, "gist", "/".join(segments[:2]))
    if not segments:
        return None
    if len(segments) >= 4 and segments[2] == "releases" and segments[3] == "download":
        return CloudLink(HOST_GITHUB, url, "file")
    if len(segments) >= 4 and segments[2] == "blob":
        return CloudLink(HOST_GITHUB, url, "blob", "/".join(segments[:2]))
    if len(segments) >= 4 and segments[2] == "tree":
        return CloudLink(HOST_GITHUB, url, "tree", "/".join(segments[:2]))
    if len(segments) >= 3 and segments[2] in ("archive", "zipball"):
        return CloudLink(HOST_GITHUB, url, "file")
    if len(segments) >= 2:
        return CloudLink(HOST_GITHUB, url, "repo", "/".join(segments[:2]))
    return None


def classify_cloud_url(url: str) -> CloudLink | None:
    """Классифицирует одиночный URL (None — не облачная ссылка/не поддерживаем)."""
    candidate = _clean(url or "")
    if not candidate.lower().startswith(("http://", "https://")):
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in YANDEX_HOSTS:
        return _yandex(candidate, parts)
    if host in GDRIVE_HOSTS:
        return _gdrive(candidate, parts)
    if host in GITHUB_HOSTS:
        return _github(candidate, parts)
    return None


def detect_cloud_links(text: str, limit: int = 5) -> list[CloudLink]:
    """Все поддерживаемые облачные ссылки из текста (без дублей, с лимитом)."""
    if not text:
        return []
    found: list[CloudLink] = []
    seen: set[str] = set()
    for match in URL_RE.finditer(text):
        link = classify_cloud_url(match.group(0))
        if link is None or not link.is_supported:
            continue
        key = link.url.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(link)
        if len(found) >= max(1, limit):
            break
    return found


def detect_cloud_folders(text: str, limit: int = 5) -> list[CloudLink]:
    """Публичные папки облаков (например, Google Drive `/drive/folders/...`) для discovery."""
    if not text:
        return []
    found: list[CloudLink] = []
    seen: set[str] = set()
    for match in URL_RE.finditer(text):
        link = classify_cloud_url(match.group(0))
        if link is None or link.kind != "folder":
            continue
        key = link.url.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(link)
        if len(found) >= max(1, limit):
            break
    return found


__all__ = [
    "CloudLink",
    "HOST_GDRIVE",
    "HOST_GITHUB",
    "HOST_YANDEX",
    "classify_cloud_url",
    "detect_cloud_folders",
    "detect_cloud_links",
]
