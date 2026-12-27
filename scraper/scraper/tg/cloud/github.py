"""GitHub: ZIP-архив репозитория и raw-файлы без обязательного токена.

* `raw.githubusercontent.com/...` — как есть;
* `github.com/<owner>/<repo>/blob/...` — через `/raw/` (GitHub сам редиректит);
* `github.com/<owner>/<repo>[/tree/<branch>]` — ZIP через `codeload.github.com`
  (ветка по умолчанию определяется через публичный API, `GITHUB_TOKEN` опционален);
* `gist.github.com/<user>/<id>` — `/download` (ZIP).
"""
from __future__ import annotations

from urllib.parse import urljoin, urlsplit

import httpx

from ...logging_setup import get_logger
from ...ssrf import SsrfError, assert_public_url
from .base import CloudFile
from .detect import CloudLink

logger = get_logger("tg.cloud.github")

API_REPO = "https://api.github.com/repos/{owner}/{repo}"
CODELOAD_ZIP = "https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}"
DEFAULT_BRANCH = "main"
GITHUB_ALLOWED_HOSTS = frozenset(
    {
        "api.github.com",
        "github.com",
        "www.github.com",
        "codeload.github.com",
        "raw.githubusercontent.com",
        "gist.github.com",
    }
)
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5


def _api_headers(token: str) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        # Заголовок с токеном не логируется и не попадает в тексты ошибок.
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _check_github_hop(url: str) -> str:
    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").lower()
    if (parts.scheme or "").lower() != "https" or host not in GITHUB_ALLOWED_HOSTS:
        raise SsrfError(f"forbidden github redirect host: {host or url[:80]}")
    assert_public_url(url)
    return host


def default_branch(client: httpx.Client, owner: str, repo: str, *, token: str = "") -> str:
    current_url = API_REPO.format(owner=owner, repo=repo)
    headers = _api_headers(token)
    try:
        for hop in range(MAX_REDIRECTS + 1):
            current_host = _check_github_hop(current_url)
            response = client.get(
                current_url,
                headers=headers,
                timeout=15.0,
                follow_redirects=False,
            )
            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location or hop >= MAX_REDIRECTS:
                    return DEFAULT_BRANCH
                next_url = urljoin(current_url, str(location))
                next_host = _check_github_hop(next_url)
                if next_host != current_host and "Authorization" in headers:
                    headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
                current_url = next_url
                continue
            if response.status_code != 200:
                return DEFAULT_BRANCH
            return str((response.json() or {}).get("default_branch") or DEFAULT_BRANCH)
    except (httpx.HTTPError, SsrfError) as exc:
        logger.info("GitHub API недоступен (%s), беру ветку %s", exc, DEFAULT_BRANCH)
        return DEFAULT_BRANCH
    return DEFAULT_BRANCH


def resolve(
    client: httpx.Client,
    link: CloudLink,
    *,
    token: str = "",
) -> list[CloudFile]:
    url = link.url
    parts = urlsplit(url)
    segments = [item for item in parts.path.split("/") if item]

    if link.kind == "raw":
        return [CloudFile(host="github", url=url, kind="file")]

    if link.kind == "gist":
        return [CloudFile(host="github", url=url.rstrip("/") + "/download", kind="file")]

    if link.kind == "blob":
        # github.com/<owner>/<repo>/blob/<ref>/<path> -> /raw/ отдаёт содержимое файла.
        return [CloudFile(host="github", url=url.replace("/blob/", "/raw/", 1), kind="file")]

    if link.kind == "file":
        return [CloudFile(host="github", url=url, kind="file")]

    if len(segments) < 2:
        return []
    owner, repo = segments[0], segments[1]
    branch = ""
    if link.kind == "tree" and len(segments) >= 4:
        branch = segments[3]
    if not branch:
        branch = default_branch(client, owner, repo, token=token)
    return [
        CloudFile(
            host="github",
            url=CODELOAD_ZIP.format(owner=owner, repo=repo, branch=branch),
            filename_hint=f"{repo}-{branch}.zip",
            kind="file",
            ref=f"{owner}/{repo}@{branch}",
        )
    ]


__all__ = [
    "API_REPO",
    "CODELOAD_ZIP",
    "DEFAULT_BRANCH",
    "GITHUB_ALLOWED_HOSTS",
    "default_branch",
    "resolve",
]
