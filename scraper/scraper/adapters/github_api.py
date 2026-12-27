"""REST-клиент GitHub, кэш ETag/дерева и статистика сбора (W5-02)."""


from __future__ import annotations

import gc
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx

from .. import censorship, material_naming, photo_marking, privacy, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..ai.material_type_hint import infer_type_from_title
from ..extract.attachments import AttachmentError, download_attachment
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_filters import filter_github_images, is_noise_image_path
from ..extract.image_utils import IMAGE_EXT, image_problem, order_image_items
from ..extract.page_grouping import ImageGroup, group_images_by_dir
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url
from ..tg.merge import photos_to_pdf
from .base import BaseSiteAdapter

logger = get_logger("adapter.github_mai")


def _gm():
    from . import github_mai as _mod

    return _mod



from .github_consts import *  # noqa: F403
from .github_consts import (
    _THEMATIC_QUERIES,
    _GROUP_CODE_QUERIES,
    _STRONG_MAI_RE,
    _GROUP_CODE_RE,
    _STRONG_SLUG_RE,
    _WEAK_MAI_RE,
    _EDU_MARKER_RE,
    _FALSE_POSITIVE_RE,
    _NON_EDU_REPO_RE,
    _CYRILLIC_RE,
    _TEACHER_LABEL_RE,
    _A_NS,
    _TECHNICAL_STEM_RE,
    _TITUL_STEM_RE,
    _GITLAB_TEMPLATE_RE,
    _ADD_YOUR_FILES_RE,
    _PLAIN_TEXT_EXTS,
)



def _strip_auth_header(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() != "authorization"}


@dataclass
class HarvestStats:
    """Совместим с `crawler.RunStats` + детальная статистика антишума (Фаза 8)."""

    pages_scanned: int = 0
    pages_changed: int = 0
    items_created: int = 0
    items_skipped: int = 0
    ingest_failures: int = 0

    # --- Фаза 8: воронка отбора ---------------------------------------------
    repos_found: int = 0
    repos_accepted: int = 0
    repos_rejected: int = 0
    repos_resumed: int = 0
    files_selected: int = 0
    files_ingested: int = 0
    files_deduped: int = 0
    files_rejected: int = 0
    by_institute: dict[int, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)
    reject_reasons: dict[str, int] = field(default_factory=dict)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    budget_yield: bool = False

    def as_dict(self) -> dict[str, int]:
        return {
            "pages_scanned": self.pages_scanned,
            "pages_changed": self.pages_changed,
            "items_created": self.items_created,
            "items_skipped": self.items_skipped,
        }

    def reject(self, reason: str) -> None:
        self.reject_reasons[reason] = self.reject_reasons.get(reason, 0) + 1

    def count_ingested(self, institute_number: int | None, material_type: str) -> None:
        self.files_ingested += 1
        if institute_number:
            key = int(institute_number)
            self.by_institute[key] = self.by_institute.get(key, 0) + 1
        label = str(material_type or "other")
        self.by_type[label] = self.by_type.get(label, 0) + 1

    def report(self) -> dict[str, Any]:
        """Полный отчёт прогона (для CLI и лога): воронка, институты, типы."""
        return {
            "repos_found": self.repos_found,
            "repos_accepted": self.repos_accepted,
            "repos_rejected": self.repos_rejected,
            "repos_resumed": self.repos_resumed,
            "files_selected": self.files_selected,
            "files_ingested": self.files_ingested,
            "files_deduped": self.files_deduped,
            "files_rejected": self.files_rejected,
            "items_created": self.items_created,
            "ingest_failures": self.ingest_failures,
            "by_institute": dict(sorted(self.by_institute.items())),
            "by_type": dict(sorted(self.by_type.items())),
            "reject_reasons": dict(sorted(self.reject_reasons.items())),
            "decisions": self.decisions,
        }


class GithubApi:
    """Минимальный клиент GitHub REST: авторизация, лимиты, паузы, без секретов в логах."""

    #: Поиск GitHub — отдельный лимит (30 запросов/мин с токеном): держим паузу.
    SEARCH_MIN_INTERVAL = 2.2

    def __init__(self, client: httpx.Client, token: str = "") -> None:
        self._client = client
        self._token = (token or "").strip()
        self._last_search = 0.0
        self.remaining = 5000 if self._token else 60
        self.reset_at = 0.0

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _update_limits(self, response: httpx.Response) -> None:
        raw = response.headers.get("x-ratelimit-remaining")
        if raw is not None and str(raw).strip().isdigit():
            self.remaining = int(str(raw).strip())
        reset = response.headers.get("x-ratelimit-reset")
        if reset is not None and str(reset).strip().isdigit():
            self.reset_at = float(str(reset).strip())

    def _pacing_ok(self) -> bool:
        """Есть ли бюджет запросов. Час ждать нельзя — пропускаем вызов."""
        if self.remaining > 0:
            return True
        logger.info("GitHub API: лимит исчерпан (нужен/проверьте GITHUB_TOKEN) — запрос пропущен")
        return False

    def _sleep_until_reset(self, seconds: float) -> None:
        """Пауза на secondary rate limit: не больше 60 с за раз."""
        delay = max(1.0, min(float(seconds or 1.0), 60.0))
        logger.info("GitHub API: secondary rate limit — пауза %.0f c", delay)
        time.sleep(delay)

    def _get_with_redirects(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """GET с ручным следованием редиректам, allowlist GitHub и снятием токена на CDN."""
        current_url = str(url or "").strip()
        current_params = params
        current_headers = dict(headers or {})
        prev_host = ""
        for hop in range(GITHUB_MAX_REDIRECTS + 1):
            assert_public_url(current_url)
            parts = urlsplit(current_url)
            host = (parts.hostname or "").lower()
            if (parts.scheme or "").lower() != "https" or host not in GITHUB_ALLOWED_HOSTS:
                raise SsrfError(f"github host not allowed: {host or current_url[:120]}")
            if host not in GITHUB_AUTH_HOSTS or (hop > 0 and host != prev_host):
                current_headers = _strip_auth_header(current_headers)
            response = self._client.get(
                current_url,
                params=current_params,
                headers=current_headers,
                follow_redirects=False,
            )
            current_params = None
            if response.status_code not in GITHUB_REDIRECT_STATUSES:
                return response
            location = response.headers.get("location")
            if not location:
                return response
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
            if hop >= GITHUB_MAX_REDIRECTS:
                raise SsrfError(f"too many redirects: {str(url)[:120]}")
            prev_host = host
            current_url = urljoin(current_url, str(location))
            next_host = (urlsplit(current_url).hostname or "").lower()
            if next_host != prev_host:
                current_headers = _strip_auth_header(current_headers)
        raise SsrfError(f"too many redirects: {str(url)[:120]}")

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(1, 4):
            if not self._pacing_ok():
                return None
            try:
                response = self._get_with_redirects(
                    url, params=params, headers=self._headers()
                )
            except SsrfError as exc:
                logger.warning("GitHub API: SSRF-отклонение (%s): %s", url, exc)
                return None
            except httpx.HTTPError as exc:
                logger.warning("GitHub API недоступен (%s): %s", url, exc)
                time.sleep(2**attempt)
                continue
            self._update_limits(response)
            if response.status_code == 403:
                if self.remaining <= 0:
                    logger.warning("GitHub API: лимит исчерпан, запрос %s пропущен", url)
                    return None
                # Secondary rate limit: GitHub просит подождать (Retry-After).
                retry_after = response.headers.get("retry-after") or 60
                try:
                    wait_for = float(str(retry_after).strip())
                except ValueError:
                    wait_for = 60.0
                if attempt < 3:
                    self._sleep_until_reset(wait_for)
                    continue
                logger.info("GitHub API: 403 на %s после повторов — пропуск", url)
                return None
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2**attempt)
                continue
            if response.status_code >= 400:
                logger.info("GitHub API ответил HTTP %s на %s", response.status_code, url)
                return None
            try:
                return response.json()
            except ValueError:
                return None
        return None

    def get_json_conditional(
        self, url: str, etag: str = "", params: dict[str, Any] | None = None
    ) -> tuple[int, Any, str]:
        """Условный GET (`If-None-Match`): `(status, data, new_etag)`.

        `304 Not Modified` -> `(304, None, etag)` — 0 расхода квоты.
        Ретраи (до 3 попыток) на `429, 500, 502, 503, 504` и учёт `Retry-After`
        при secondary rate limit `403` (`remaining > 0`).
        """
        for attempt in range(1, 4):
            if not self._pacing_ok():
                return 0, None, etag
            headers = self._headers()
            if etag:
                headers["If-None-Match"] = str(etag)
            try:
                response = self._get_with_redirects(url, params=params, headers=headers)
            except SsrfError as exc:
                logger.warning("GitHub API: SSRF-отклонение (%s): %s", url, exc)
                return 0, None, etag
            except httpx.HTTPError as exc:
                logger.warning("GitHub API недоступен (%s): %s", url, exc)
                if attempt < 3:
                    time.sleep(2**attempt)
                    continue
                return 0, None, etag
            self._update_limits(response)
            if response.status_code == 304:
                return 304, None, str(response.headers.get("etag") or etag)
            if response.status_code == 403:
                if self.remaining <= 0:
                    logger.warning("GitHub API: лимит исчерпан, запрос %s пропущен", url)
                    return 403, None, etag
                retry_after = response.headers.get("retry-after") or 60
                try:
                    wait_for = float(str(retry_after).strip())
                except ValueError:
                    wait_for = 60.0
                if attempt < 3:
                    self._sleep_until_reset(wait_for)
                    continue
                logger.info("GitHub API: 403 на %s после повторов — пропуск", url)
                return 403, None, etag
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                retry_after = response.headers.get("retry-after")
                if retry_after:
                    try:
                        self._sleep_until_reset(float(str(retry_after).strip()))
                        continue
                    except ValueError:
                        pass
                time.sleep(2**attempt)
                continue
            if response.status_code >= 400:
                logger.info("GitHub API ответил HTTP %s на %s", response.status_code, url)
                return response.status_code, None, etag
            try:
                data = response.json()
            except ValueError:
                return response.status_code, None, etag
            return response.status_code, data, str(response.headers.get("etag") or etag)
        return 0, None, etag

    def search(self, query: str, per_page: int = 20) -> list[dict[str, Any]]:
        """`/search/repositories` с вежливой паузой (отдельный лимит поиска)."""
        elapsed = time.monotonic() - self._last_search
        if elapsed < self.SEARCH_MIN_INTERVAL:
            time.sleep(self.SEARCH_MIN_INTERVAL - elapsed)
        data = self.get_json(
            f"{GITHUB_API}/search/repositories",
            params={
                "q": str(query),
                "sort": "stars",
                "order": "desc",
                "per_page": max(1, min(int(per_page), 100)),
            },
        )
        self._last_search = time.monotonic()
        return list((data or {}).get("items") or [])

    def readme_head(self, full_name: str, limit: int = 4000) -> str:
        """Первые `limit` символов README (base64) — подтверждение принадлежности МАИ."""
        data = self.get_json(f"{GITHUB_API}/repos/{full_name}/readme")
        if not isinstance(data, dict):
            return ""
        content = str(data.get("content") or "")
        if not content:
            return ""
        try:
            import base64

            raw = base64.b64decode(content, validate=False)
        except Exception:  # noqa: BLE001 — битый README не должен ломать план
            return ""
        for enc in ("utf-8-sig", "cp1251"):
            try:
                return raw.decode(enc)[:limit]
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")[:limit]


def load_cache(path: str | None = None) -> dict[str, dict[str, Any]]:
    """Читает кэш деревьев, отбрасывая просроченные записи."""
    target = path or _gm().CACHE_PATH
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    now = time.time()
    ttl = CACHE_TTL_HOURS * 3600
    fresh: dict[str, dict[str, Any]] = {}
    for repo, entry in data.items():
        if not isinstance(entry, dict):
            continue
        try:
            checked = float(entry.get("checked_at") or 0)
        except (TypeError, ValueError):
            continue
        if now - checked <= ttl:
            fresh[str(repo)] = entry
    return fresh


def save_cache(cache: dict[str, dict[str, Any]], path: str | None = None) -> None:
    """Пишет кэш атомарно (`tmp` + `os.replace`): обрыв не портит файл."""
    target = path or _gm().CACHE_PATH
    tmp = f"{target}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(cache, handle, ensure_ascii=False)
        os.replace(tmp, target)
    except OSError as exc:  # noqa: BLE001 — кэш не должен ронять сбор
        logger.warning("Не удалось сохранить кэш GitHub-деревьев: %s", exc)


def raw_url(owner: str, name: str, branch: str, path: str) -> str:
    return f"{RAW_BASE}/{owner}/{name}/{branch}/{quote(path)}"


def blob_html_url(owner: str, name: str, branch: str, path: str) -> str:
    return f"https://github.com/{owner}/{name}/blob/{quote(branch)}/{quote(path)}"


def tree_html_url(owner: str, name: str, branch: str, folder: str = "") -> str:
    clean = str(folder or "").strip("/")
    if not clean or clean == ".":
        return f"https://github.com/{owner}/{name}"
    return f"https://github.com/{owner}/{name}/tree/{quote(branch)}/{quote(clean)}"


def rotated_search_queries(config: dict[str, Any], settings: Any = None) -> tuple[list[str], int, str]:
    """Круговая ротация `DEFAULT_SEARCH_QUERIES` по курсору в `scheduler_state.json`."""
    custom = config.get("search_queries")
    if custom:
        return [str(q) for q in custom], 0, ""
    pool = list(DEFAULT_SEARCH_QUERIES)
    state_path = str(config.get("state_path") or getattr(settings, "scheduler_state", "") or "")
    cursor = 0
    if state_path:
        try:
            from ..maintenance import read_state

            cursor = max(0, int(read_state(state_path).get(SEARCH_CURSOR_KEY) or 0)) % len(pool)
        except Exception:  # noqa: BLE001
            cursor = 0
    return pool[cursor:] + pool[:cursor], cursor, state_path


def save_search_cursor(state_path: str, cursor: int, used: int, pool_len: int) -> None:
    if not state_path or pool_len <= 0 or used <= 0:
        return
    next_cursor = (cursor + used) % pool_len
    try:
        from ..maintenance import read_state, update_state, write_state

        if callable(update_state):
            update_state(state_path, lambda st: {**st, SEARCH_CURSOR_KEY: next_cursor})
        else:
            st = read_state(state_path)
            st[SEARCH_CURSOR_KEY] = next_cursor
            write_state(state_path, st)
    except Exception:  # noqa: BLE001
        pass


def has_pending_tracked_files(provider: str, full_name: str) -> bool:
    getter = getattr(_gm().repository, "get_tracked_repo", None)
    if not callable(getter):
        return False
    try:
        row = getter(provider, full_name)
        return bool(row and int(row.get("pending_files_count") or 0) > 0)
    except Exception:  # noqa: BLE001
        return False


def sync_repo_progress(
    *,
    provider: str,
    full_name: str,
    html_url: str,
    branch: str,
    last_commit_sha: str,
    etag: str,
    last_status: str,
    files_total: int,
    files_ingested: int,
    pending_files_count: int,
    institute_number: int | None,
) -> None:
    upsert = getattr(_gm().repository, "upsert_tracked_repo_state", None)
    if callable(upsert):
        try:
            upsert(
                provider,
                full_name,
                html_url=html_url,
                default_branch=branch,
                last_commit_sha=last_commit_sha or None,
                etag=etag or None,
                last_status=last_status,
                files_total=files_total,
                files_ingested=files_ingested,
                pending_files_count=pending_files_count,
                institute_number=institute_number,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("upsert_tracked_repo_state недоступен: %s", exc)
