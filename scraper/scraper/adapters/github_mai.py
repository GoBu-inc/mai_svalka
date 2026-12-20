"""Адаптер студенческих учебных архивов МАИ на GitHub (Фаза 6).

Работает через публичный GitHub REST API (`api.github.com`), файлы качает с
`raw.githubusercontent.com` — это не тратит лимит API. Опциональный
`GITHUB_TOKEN` снимает ограничение 60 запросов/час.

**Строгая анонимизация обязательна** (`config_json.anonymize_student_content: true`):
* из пути/шифра группы берётся только номер института (`М8О` → 8);
* заголовок, имя файла и текст прогоняются через `scraper.privacy` с передачей
  `owner_login` и `repo_name` — ник автора и ссылка на его репозиторий не попадают
  ни в публичные поля, ни в файл, ни в чанки RAG;
* PDF/DOCX не отдаются как бинарники (в образе нет PyMuPDF для закраски) — из них
  собирается очищенный `.md`; скан без текстового слоя (меньше 300 символов)
  пропускается с логом `skipped_empty_or_scan_pdf`;
* публичное описание — «Открытый студенческий архив МАИ» (без URL и ника);
* исходный URL и sha256 живут только в `scraped_items_queue`.
"""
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

from .. import censorship, material_naming, privacy, repository
from .. import photo_marking
from ..pipeline import censor_gate
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..ai.material_type_hint import infer_type_from_title
from ..extract.attachments import AttachmentError, download_attachment
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_filters import filter_github_images, is_noise_image_path
from ..extract.image_utils import IMAGE_EXT, image_problem, order_image_items
from ..extract.page_grouping import group_images_by_dir
from ..extract.page_grouping import ImageGroup
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url
from ..tg.merge import photos_to_pdf
from .base import BaseSiteAdapter

logger = get_logger("adapter.github_mai")

GITHUB_API = "https://api.github.com"
RAW_BASE = "https://raw.githubusercontent.com"
GITHUB_ALLOWED_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "media.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
GITHUB_AUTH_HOSTS = frozenset({"api.github.com", "github.com"})
GITHUB_MAX_REDIRECTS = 5
GITHUB_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _strip_auth_header(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() != "authorization"}

#: Подтверждённые живые учебные репозитории МАИ (проверены 2026-12-11/12).
DEFAULT_SEED_REPOS: tuple[str, ...] = (
    # базовые (проверены в Фазе 6)
    "vitosotdihaet/mai-labs",              # → mai-fundinf-labs (GitHub редиректит)
    "vitosotdihaet/mai-oop-labs",
    "tutkarma/mai_study",
    "gosha20777/MAI",
    "mr8bit/ml_lecture",
    # найдены поиском GitHub API (Фаза 6.1): реальные МАИ-репы с лабами/конспектами
    "denfad/LabsMAI",                       # 27 МБ, лабы разных кафедр
    "Esillicher/MAI-projects",              # 17 МБ, проекты/курсовые
    "DVDemon/mai_oop_examples_public",      # 47 МБ, примеры ООП
    "DVDemon/mai_oop",                      # 41 МБ, ООП: лабы/лекции
    "calculation-methods/M8O-408B-20",      # 86 МБ, расчётные работы М8О
    "calculation-methods/M8O-409B-20",      # 24 МБ, расчётные работы М8О
    "Diwan1337/MAI-M8O-110BV",              # 59 МБ, М8О-110БВ
    "C4be/MAI-M8O-109CB-BD-2024-2025",      # 3.6 МБ, БД/М8О
    "andreysk0304/sem2_mai_python_labs",    # лабы Python
    "andreysk0304/ipr_labs_mai_2026",       # ИПР лабы
    "MilenaFugutova/Python-MAI",            # Python-практикум МАИ
    "zggff/MAI_OS",                         # операционные системы
    "Lidne/BigDataConspects",               # конспекты BigData
)

#: Автопоиск: шифры групп всех институтов МАИ + тематические запросы (Фаза 8).
#: Порядок важен: сначала «пустые» институты и тематика, затем общие шифры.
_THEMATIC_QUERIES: tuple[str, ...] = (
    '"МАИ" конспекты',
    '"МАИ" билеты',
    '"МАИ" лекции',
    '"МАИ" методичка',
    '"МАИ" экзамен',
    '"МАИ" коллоквиум',
    '"Московский авиационный" конспект',
    "mai.ru lectures",
    "mai university notes",
    "mai_labs",
    "mai-study",
    "mai-materials",
    "mai oop",
    "MAI M8O",
    "mai-labs",
)
#: Шифры групп: кириллические (М1О…М10О) и латинские (M1O…M9O).
_GROUP_CODE_QUERIES: tuple[str, ...] = tuple(
    [f"М{n}О" for n in range(1, 11)]
    + [f"M{n}O" for n in range(1, 10)]
    + ["М8О-", "М3О-", "М4О-", "М6О-", "М1О-", "М2О-", "М5О-", "М7О-", "М9О-", "М10О-"]
)
DEFAULT_SEARCH_QUERIES: tuple[str, ...] = _THEMATIC_QUERIES + _GROUP_CODE_QUERIES


#: Форматы учебных материалов (Фаза 8): методички, конспекты, билеты, ноутбуки.
ALLOWED_EXT: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)
#: Нижняя граница осмысленного файла: 500 Б (пустые заглушки не качаем).
MIN_FILE_BYTES = 500
#: Верхняя граница (ТЗ Фазы 8): 15 МБ — защита RAM `scraper`.
# Фаза 18: единый лимит файла 100 МБ (GITHUB_MAX_FILE_MB; стриминг на диск).
MAX_FILE_BYTES = 100 * 1024 * 1024
MIN_REPO_SIZE_KB = 30
#: По умолчанию не более 15 файлов с одного репо (одно гигантское не съест квоту).
MAX_FILES_PER_REPO = 15
#: Для `.md`/`.txt`/`.tex`/`.ipynb` — минимум 400 символов осмысленного текста.
MIN_TEXT_CHARS = 400
#: Для PDF/DOCX/PPTX — порог скана без текстового слоя (как в `privacy`).
MIN_BINARY_TEXT_CHARS = 300
#: `README.md` берём только как большой конспект/шпаргалку, а не оглавление.
README_MIN_CHARS = 1_500
#: Сколько репозиториев просматривать в планировании, если лимит не задан.
DEFAULT_MAX_REPOS = 60
#: Сколько файлов заливать за прогон, если лимит не задан.
DEFAULT_MAX_FILES = 200
DEFAULT_MAX_PER_REPO = 12
#: Чекпоинт прогона (`--resume`): обработанные репозитории не запрашиваются снова.
CHECKPOINT_PATH = os.getenv("SCRAPER_GH_CHECKPOINT", "/tmp/github_mai_sync_checkpoint.json")
#: Кэш деревьев: без него каждый прогон тратит квоту API на те же репозитории.
CACHE_PATH = os.getenv("SCRAPER_GH_CACHE", "/tmp/github_mai_cache.json")
CACHE_TTL_HOURS = float(os.getenv("SCRAPER_GH_CACHE_TTL_HOURS", "72"))
#: Нейтральный URL для классификатора: без ника/репы и без «доверенного» домена
#: (иначе сработал бы пониженный порог авто-одобрения для официальных пособий).
NEUTRAL_CLASSIFY_URL = "https://student-archive.example/{}"

SKIP_DIR_PARTS = frozenset(
    {
        "node_modules",
        ".github",
        ".git",
        ".idea",
        ".vscode",
        "__pycache__",
        "venv",
        ".venv",
        "site-packages",
        "dist",
        "build",
        # Пакет D: мусорные директории (сборки/зависимости) — игнорируем жёстко.
        "target",
        "vendor",
        "out",
        "obj",
        "bin",
        "coverage",
        "cmake-build-debug",
        "cmake-build-release",
        "tests",
        "test",
        "logs",
        "log",
        "doxygen",
        "htmlcov",
        ".pytest_cache",
        ".mypy_cache",
    }
)
#: Стоп-лист имён: лицензии, CI, зависимости, личные резюме — не учебные материалы.
SKIP_FILENAMES = frozenset(
    {
        "license",
        "license.md",
        "license.txt",
        "code_of_conduct.md",
        "contributing.md",
        "changelog.md",
        "security.md",
        "readme.md",
        "readme.txt",
        "cmakelists.txt",
        "makefile",
        "package-lock.json",
        "package.json",
        "requirements.txt",
        "dockerfile",
        "resume.pdf",
        "resume.docx",
        "cv.pdf",
        "cv.docx",
        "резюме.pdf",
    }
)
#: Фрагменты пути сгенерированного/служебного мусора.
SKIP_PATH_MARKERS = (
    "doxygen",
    "doxyfile",
    "htmlcov",
    "coverage/",
    "/_build/html/",
    "/site/",
    "generated/",
    "/resume/",
    "/резюме/",
)
#: Картинки/иконки: в библиотеку не идут даже если попали в ALLOWED_EXT (не попадут).
IMAGE_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico", ".svg",
)
SKIP_SUFFIXES = (".min.js", ".map", ".lock", ".log")


@dataclass(slots=True)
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

        `304 Not Modified` → `(304, None, etag)` — репозиторий не изменился и
        не тратит квоту GitHub (0 расхода при 304). При `X-RateLimit-Remaining=0`
        — мягкая пауза: возвращаем `(0, None, etag)` без исключения.
        """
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
            return 0, None, etag
        self._update_limits(response)
        if response.status_code == 304:
            return 304, None, str(response.headers.get("etag") or etag)
        if response.status_code == 403 and self.remaining <= 0:
            logger.warning("GitHub API: лимит исчерпан, запрос %s пропущен", url)
            return 403, None, etag
        if response.status_code >= 400:
            logger.info("GitHub API ответил HTTP %s на %s", response.status_code, url)
            return response.status_code, None, etag
        try:
            data = response.json()
        except ValueError:
            return response.status_code, None, etag
        return response.status_code, data, str(response.headers.get("etag") or etag)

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
        return decode_plain(raw)[:limit]


class GithubMaiAdapter(BaseSiteAdapter):
    """Заглушка интерфейса: обход идёт не по HTML, а через GitHub API.

    Класс нужен, чтобы источник с `adapter_name: github_mai` проходил общий
    реестр адаптеров; работу выполняет `run_github_source`.
    """

    name = "github_mai"

    def seed_urls(self) -> list[str]:
        return []


# --- Фильтры файлов -------------------------------------------------------------

def _is_readme_path(lower: str) -> bool:
    """Корневой README (`readme.md`/`readme.txt`) — кандидат «большой конспект»."""
    parts = lower.strip("/").split("/")
    return len(parts) <= 2 and parts[-1] in {"readme.md", "readme.txt"}


def skip_path(path: str, *, allow_readme: bool = False, allow_images: bool = False) -> bool:
    """Мусорные пути/имена: зависимости, CI, тесты, логи, лицензии, резюме.

    `allow_readme=True` пропускает корневой README: содержимое проверит
    `_process_file` (нужен большой учебный текст ≥ `README_MIN_CHARS`).
    `allow_images=True` не отбрасывает картинку только за расширение —
    решение принимает `filter_github_images` (учебный путь/галерея).
    """
    lower = str(path or "").lower().strip("/")
    if not lower:
        return True
    if lower.endswith(SKIP_SUFFIXES):
        return True
    if lower.endswith(IMAGE_SUFFIXES) and not allow_images:
        return True
    parts = lower.split("/")
    if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
        return True
    if any(part.startswith(".") for part in parts[:-1]):
        return True
    if any(marker in lower for marker in SKIP_PATH_MARKERS):
        return True
    name = parts[-1]
    if name in SKIP_FILENAMES:
        return not (allow_readme and _is_readme_path(lower))
    return False


def select_files(tree: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    """Отбирает ценные учебные файлы (документы) и изображения из дерева репозитория.

    Документы — как раньше (формат + размер + стоп-лист, дедуп по Git blob SHA).
    Изображения — только «учебные» (папка/маркер пути, галерея ≥2 фото), с
    жёстким антишумом против бейджей/логотипов/иконок (`filter_github_images`).
    `config["images_only"]` (флаг `--images-only`) отключает документы, чтобы
    повторный проход добирал только фото и не дублировал текстовые материалы.
    """
    min_bytes = int(float(config.get("min_file_kb", MIN_FILE_BYTES / 1024)) * 1024)
    max_bytes = int(float(config.get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024)
    limit = int(config.get("max_files_per_repo", MAX_FILES_PER_REPO))
    image_limit = int(config.get("max_images_per_repo", 80))
    images_only = bool(config.get("images_only"))
    selected: list[dict[str, Any]] = []
    image_paths: list[dict[str, Any]] = []
    for item in tree or []:
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        lower = path.lower()
        is_image = lower.endswith(IMAGE_EXT)
        if not is_image and (images_only or not lower.endswith(ALLOWED_EXT)):
            continue
        if is_image:
            if skip_path(lower, allow_images=True):
                continue
            size = int(item.get("size") or 0)
            if size < max(min_bytes, 12 * 1024) or size > max_bytes:
                continue
            image_paths.append(
                {
                    "path": path,
                    "size": size,
                    "sha": str(item.get("sha") or ""),
                    "kind": "image",
                }
            )
            continue
        readme = _is_readme_path(lower)
        if skip_path(lower, allow_readme=readme):
            continue
        size = int(item.get("size") or 0)
        if size < min_bytes or size > max_bytes:
            continue
        entry: dict[str, Any] = {
            "path": path,
            "size": size,
            "sha": str(item.get("sha") or ""),
            "kind": "document",
        }
        if readme:
            entry["readme"] = True
        selected.append(entry)
        if len(selected) >= limit:
            break

    accepted_images = filter_github_images(
        [str(entry["path"]) for entry in image_paths]
    )
    accepted_set = set(accepted_images)
    for entry in image_paths:
        if str(entry["path"]) not in accepted_set:
            continue
        selected.append(entry)
        if len(selected) >= limit + image_limit:
            break
    return selected


def repo_full_name(value: str) -> str:
    """«owner/name» без лишних сегментов (`github.com/owner/name` → `owner/name`)."""
    cleaned = str(value or "").strip().strip("/")
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    parts = [part for part in cleaned.split("/") if part]
    return "/".join(parts[:2])


# --- Кэш деревьев (экономия квоты GitHub API) ------------------------------------

def load_cache(path: str | None = None) -> dict[str, dict[str, Any]]:
    """Читает кэш деревьев, отбрасывая просроченные записи."""
    target = path or CACHE_PATH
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
    target = path or CACHE_PATH
    tmp = f"{target}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(cache, handle, ensure_ascii=False)
        os.replace(tmp, target)
    except OSError as exc:  # noqa: BLE001 — кэш не должен ронять сбор
        logger.warning("Не удалось сохранить кэш GitHub-деревьев: %s", exc)



#: Явная принадлежность к МАИ: «Московский авиационный», mai.ru, шифр группы.
_STRONG_MAI_RE = re.compile(
    r"(?:московск\w*\s+авиационн|mai\.ru|moscow[\s_\-]*aviation[\s_\-]*institute)",
    re.IGNORECASE,
)
#: Шифр группы МАИ: М8О-211Б / M3O-101 / Т3О-205 — ОБЯЗАТЕЛЬНО с номером группы.
#: Без номера `M2O`/`m2o` — это аббревиатуры (Mafia 2 Online), а не МАИ.
_GROUP_CODE_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])[МMТT]\s*\d{1,2}\s*[ОOо0]\s*[-–—_ ]\s*\d{1,3}"
    r"(?:\s*[А-ЯЁA-Zа-яё]{1,3})?(?:\s*[-–—_ ]\s*\d{2})?",
    re.IGNORECASE,
)
#: Слитные названия-«визитки» студенческих репозиториев МАИ.
_STRONG_SLUG_RE = re.compile(
    r"(?:labs?mai|maistudy|mailabs|maioop|maiprojects|maimaterials|maiconspects"
    r"|python[-_]?mai|mai[-_](?:labs?|oop|study|materials|notes|fundinf|projects)"
    r"|mai-fundinf)",
    re.IGNORECASE,
)
#: Одиночное «mai»/«маи» — слабое свидетельство: сам по себе «Mai» — японское имя.
_WEAK_MAI_RE = re.compile(r"(?<![0-9A-Za-zА-Яа-яЁё])(?:mai|маи)(?![0-9A-Za-zА-Яа-яЁё])", re.IGNORECASE)
#: Учебные маркеры: превращают слабое «MAI» в подтверждение.
_EDU_MARKER_RE = re.compile(
    r"(?:лаборатор|лаб\w*\b|конспект|лекц|методич|курсов|семестр|экзамен|билет|шпор"
    r"|ргр|типов\w*\s*расч|study|labs?\b|notes\b|university|institute|univer\b)",
    re.IGNORECASE,
)
#: Ложные совпадения GitHub-поиска по подстроке.
_FALSE_POSITIVE_RE = re.compile(
    r"(?:mainloop|mailgen|mail[-_]?bot|gmail|maimai|maize|maidcafe|maison|mailgun)",
    re.IGNORECASE,
)
#: Имя репозитория-«приложения» (бот/сайт/калькулятор/шаблон): не учебный архив.
_NON_EDU_REPO_RE = re.compile(
    r"(?:^|[^a-zа-я])(?:blog|admin|bot|website|site|game|parser|dashboard|attender"
    r"|calculator|sdk|sample|template|test|demo)(?:[^a-zа-я]|$)",
    re.IGNORECASE,
)


def mai_evidence(row: dict[str, Any], *extra: str, rare_surnames: set[str] | None = None) -> str:
    """Сила подтверждения «это про МАИ»: `strong` | `weak` | `none`.

    Смотрится имя/описание/топики репозитория и любые дополнительные тексты
    (README, пути дерева). Ложные совпадения (`MainLoop`, `MailGen`, `Mai`-персонаж,
    «май» как месяц) отсекаются до проверки учебных маркеров.
    """
    topics = row.get("topics") or []
    haystack = " ".join(
        [
            str(row.get("full_name") or ""),
            str(row.get("name") or ""),
            str(row.get("description") or ""),
            " ".join(str(topic) for topic in topics if topic),
            *[str(chunk) for chunk in extra if chunk],
        ]
    )
    if not haystack.strip():
        return "none"
    if _FALSE_POSITIVE_RE.search(haystack):
        return "none"
    if _GROUP_CODE_RE.search(haystack) or _STRONG_MAI_RE.search(haystack):
        return "strong"
    if _STRONG_SLUG_RE.search(haystack):
        return "strong"
    if rare_surnames:
        lowered = haystack.lower()
        for surname in rare_surnames:
            if len(surname) >= 5 and re.search(
                rf"(?<![а-яёa-z]){re.escape(surname)}(?![а-яёa-z])", lowered
            ):
                return "strong"
    weak = _WEAK_MAI_RE.search(haystack)
    if weak and _EDU_MARKER_RE.search(haystack):
        return "weak"
    return "none"


def looks_like_mai(
    row: dict[str, Any],
    *extra: str,
    rare_surnames: set[str] | None = None,
) -> bool:
    """Похож ли результат поиска/репозиторий на учебный архив МАИ.

    GitHub ищет по подстроке, поэтому `mai labs` приносит `MainLoop.js`,
    `Start-MailGen.ps1` и `maimai-*` — их отбрасываем до запроса дерева.
    Учитываются имя, описание, топики, README и пути файлов (`extra`).
    """
    return mai_evidence(row, *extra, rare_surnames=rare_surnames) in {"strong", "weak"}


_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")


def has_cyrillic(text: str | None) -> bool:
    """Есть ли в тексте русские буквы (контекст «настоящего» МАИ-репозитория)."""
    return bool(_CYRILLIC_RE.search(str(text or "")))


def name_has_mai(row: dict[str, Any]) -> bool:
    """Слово «mai»/«маи» именно в имени репозитория (не в описании/README).

    Ловит `MaiLabs`/`MAI_study`/`маи-labs`, но не `mailgen`, `mainloop`, `maimai`.
    """
    name = str(row.get("full_name") or row.get("name") or "").rsplit("/", 1)[-1]
    for token in re.split(r"[^A-Za-zА-Яа-яЁё]+", name):
        lowered = token.lower()
        if lowered in {"mai", "маи"}:
            return True
        if len(token) > 3 and lowered[:3] in {"mai", "маи"} and token[3].isupper():
            return True
    return False




# --- Извлечение и очистка текста ------------------------------------------------

_TEACHER_LABEL_RE = re.compile(
    r"^[ \t]*(?:проверил(?:а|и)?|преподаватель|научный\s+руководитель|руководитель"
    r"|рецензент|консультант)\s*[:\-–—]\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)


def decode_plain(data: bytes) -> str:
    """TXT/MD: utf-8(-sig) → cp1251 → utf-8 с заменой битых байт."""
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


def pptx_text(data: bytes) -> str:
    """Текст PPTX стандартной библиотекой: `ppt/slides/slideN.xml` → абзацы."""
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = sorted(
            name
            for name in archive.namelist()
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
        )
        if not names:
            raise ValueError("в архиве нет слайдов — это не PPTX")
        parts: list[str] = []
        for name in names:
            try:
                root = ET.fromstring(archive.read(name))
            except ET.ParseError:
                continue
            texts = [node.text or "" for node in root.iter(f"{{{_A_NS}}}t")]
            chunk = " ".join(item.strip() for item in texts if item.strip())
            if chunk:
                parts.append(chunk)
    return "\n\n".join(parts)


def notebook_text(data: bytes) -> str:
    """Текст Jupyter-ноутбука: markdown-ячейки + код (без outputs)."""
    try:
        payload = json.loads(decode_plain(data))
    except ValueError as exc:
        raise ValueError(f"битый .ipynb: {exc}") from exc
    cells = (payload or {}).get("cells") or []
    parts: list[str] = []
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = cell.get("source") or []
        if isinstance(source, str):
            source = [source]
        text = "".join(str(line) for line in source).strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def _printable_runs(text: str, min_len: int = 20) -> list[str]:
    return [
        run.strip()
        for run in re.findall(rf"[^\x00-\x08\x0b\x0c\x0e-\x1f]{{{min_len},}}", text)
        if run.strip()
    ]


def legacy_doc_text(data: bytes) -> str:
    """Best-effort текст старого `.doc` (OLE): UTF-16LE / cp1251 без python-docx.

    Формат бинарный; если осмысленного текста не набирается, файл считается
    сканом без текстового слоя и пропускается.
    """
    best = ""
    for encoding in ("utf-16-le", "cp1251", "utf-8"):
        try:
            decoded = data.decode(encoding, errors="ignore")
        except Exception:  # noqa: BLE001 — кодировка недоступна
            continue
        candidate = "\n".join(_printable_runs(decoded))
        if len(candidate) > len(best):
            best = candidate
    letters = sum(1 for char in best if char.isalpha())
    if not best or letters / max(1, len(best)) < 0.5:
        raise ValueError("legacy .doc без читаемого текстового слоя")
    return best


def read_source_text(data: bytes, extension: str) -> str:
    """Текст исходного файла: PDF, DOCX, PPTX, IPYNB, DOC или plain-text."""
    if extension == ".pdf":
        return privacy.pdf_text(data)
    if extension == ".docx":
        return privacy.docx_text(data)
    if extension == ".pptx":
        return pptx_text(data)
    if extension == ".ipynb":
        return notebook_text(data)
    if extension == ".doc":
        return legacy_doc_text(data)
    if extension == ".djvu":
        # DjVu без djvulibre: текстовый слой не извлекается — как скан.
        raise ValueError("djvu без текстового слоя")
    return decode_plain(data)


def teacher_from_text(text: str) -> str:
    """ФИО преподавателя из строки «Проверил: …» — только для привязки к справочнику.

    Никогда не подставляет студента: берём ТОЛЬКО строки «Проверил/Преподаватель/…».
    """
    for match in _TEACHER_LABEL_RE.finditer(text or ""):
        # Точки инициалов сохраняем: «Петров П.П.», а не «Петров П.П».
        raw = re.split(r"[,;(]", match.group(1).strip(" ;,"))[0].strip()
        raw = re.sub(
            r"^(?:проф\.?|доцент|к\.?\s?т\.?\s?н\.?|д\.?\s?т\.?\s?н\.?|ст\.?\s?преподаватель)\s+",
            "",
            raw,
            flags=re.IGNORECASE,
        )
        if 3 <= len(raw) <= 100:
            return raw[:100]
    return ""


def build_markdown(title: str, text: str) -> bytes:
    """Очищенный конспект: заголовок + текст (без ПДн) в UTF-8."""
    body = f"# {title}\n\n{text}".strip()
    return (body + "\n").encode("utf-8")


def raw_url(owner: str, name: str, branch: str, path: str) -> str:
    return f"{RAW_BASE}/{owner}/{name}/{branch}/{quote(path)}"


# --- Привязка к БД: институт, курс, предмет, преподаватель, тип (Фаза 8) --------

# Индексы справочников (предмет/преподаватель/группа) живут в `scraper.classify_index`:
# их использует и этот адаптер, и Telegram-движок (Фаза 9A) — код не дублируется.
from ..classify_index import (  # noqa: E402  — реэкспорт после констант адаптера
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    compact_group_code,
    detect_course,
    detect_institute_number,
    dominant_course,
    dominant_institute,
    normalize_key,
    translit_key,
)


_TECHNICAL_STEM_RE = re.compile(
    r"^(?:"
    r"tickets?|lectures?|lections?|lec[\s_\-]*\d+|labs?|lab[\s_\-]*\d+|notes?|seminars?|exams?"
    r"|homework|hw|tasks?|variants?|questions?|answers?"
    r"|[a-z]{1,7}"                              # proto, oop, main, report…
    r"|[a-z]{2,6}(?:\s+\d{2,4}){2,}"            # OOP 2024 01 02
    r")$",
    re.IGNORECASE,
)


def is_technical_stem(title: str | None) -> bool:
    """Сырое имя файла (`tickets`, `lections`, `lab1`) — нужен авто-нейминг."""
    return bool(_TECHNICAL_STEM_RE.match(title_from_path(str(title or ""))))


def title_from_path(path: str) -> str:
    """`2_course/difury/lections.pdf` → «lections» (сырое имя без расширения)."""
    stem = str(path or "").rsplit("/", 1)[-1]
    if "." in stem:
        stem = stem[: stem.rfind(".")]
    return re.sub(r"\s+", " ", stem.replace("_", " ").replace("-", " ")).strip()


def infer_material_type(path: str, title: str = "", text_head: str = "") -> str:
    """Тип материала: детерминированные правила `material_type_hint` + путь."""
    for candidate in (title, title_from_path(path), text_head[:300]):
        hinted = infer_type_from_title(candidate)
        if hinted:
            return hinted
    haystack = f"{path} {title}".lower().replace("ё", "е")
    if "шпор" in haystack or "билет" in haystack or "экзамен" in haystack or "ticket" in haystack:
        return "exam"
    if "методич" in haystack or "пособ" in haystack or "указани" in haystack:
        return "other"
    if "семинар" in haystack or "практик" in haystack:
        return "other"
    if "ргр" in haystack or "расчет" in haystack:
        return "test"
    if "лекц" in haystack or "конспект" in haystack:
        return "lecture"
    # Латинские имена студенческих папок: `lections/lec_04`, `labs/lab2`.
    if "lect" in haystack or "notes" in haystack:
        return "lecture"
    if re.search(r"\blab", haystack):
        return "lab"
    return "other"


def meaningful_length(text: str | None) -> int:
    """Символы осмысленного текста: без ссылок, разметки и повторяющихся строк."""
    raw = re.sub(r"(?:https?://|www\.)\S+", " ", str(text or ""))
    raw = re.sub(r"^\s*(?:[-*+>#]+|\d+[.)])\s*", "", raw, flags=re.MULTILINE)
    seen: set[str] = set()
    lines: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        compact = re.sub(r"\s+", " ", line).strip()
        if len(compact) < 12:
            continue
        key = compact.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(compact)
    return len(" ".join(lines))


def looks_like_toc(text: str | None) -> bool:
    """README-оглавление со ссылками (а не конспект): больше половины строк — ссылки."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if len(lines) < 8:
        return False
    linkish = sum(
        1
        for line in lines
        if "](" in line or re.match(r"^[-*]\s*\[", line) or line.lower().endswith(".pdf")
    )
    return linkish / len(lines) > 0.5


def resolve_binding(
    ctx: Any,
    *,
    path: str,
    repo_name: str,
    text: str,
    classification: dict[str, Any],
) -> dict[str, Any]:
    """Автопривязка файла: институт, курс, предмет, преподаватель, тип материала."""
    path_text = f"{repo_name} {path}"
    group_index = getattr(ctx, "group_index", None)
    subject_index = getattr(ctx, "subject_index", None)

    institute_number = detect_institute_number(
        path_text, text[:2000], group_index=group_index
    )
    course = detect_course(path_text, text[:2000], group_index=group_index)
    subject_id: int | None = None
    subject_name = ""
    subject_status = "none"
    if subject_index:
        subject_id, subject_name, subject_status = subject_index.match(path, repo_name)
        if not subject_name:
            # Из текста берём только длинные названия (≥6): иначе английские слова
            # (`audit` → «Аудит») дают ложную привязку к предмету.
            subject_id, subject_name, subject_status = subject_index.match(
                text[:1500], min_len=6
            )
    if not institute_number and subject_name:
        subject_institute_map = getattr(ctx, "subject_institute_map", None) or {}
        institute_id = subject_institute_map.get(subject_name)
        if institute_id:
            inverse = {
                value: key
                for key, value in (getattr(ctx, "institute_map", {}) or {}).items()
            }
            institute_number = inverse.get(int(institute_id))
    if not institute_number and classification.get("institute_number"):
        try:
            institute_number = int(classification["institute_number"])
        except (TypeError, ValueError):
            institute_number = None
    if not course and classification.get("course"):
        try:
            course = int(classification["course"])
        except (TypeError, ValueError):
            course = None
    if not subject_name:
        candidate = str(classification.get("canonical_subject") or "")
        subject_name = "" if candidate == "new_subject" else candidate
    if subject_id is None and subject_name:
        subject_map = getattr(ctx, "subject_map", None) or {}
        subject_id = subject_map.get(subject_name)

    teacher_raw = teacher_from_text(text)
    teacher_name = teacher_raw
    teacher_id: int | None = None
    teacher_index = getattr(ctx, "teacher_index", None)
    if teacher_index and teacher_raw:
        teacher_id, resolved_name = teacher_index.resolve(teacher_raw, institute_number)
        # Однофамильцы без контекста института не склеиваем: имя студента не публикуем.
        teacher_name = resolved_name

    material_type = infer_material_type(
        path, str(classification.get("clean_title") or ""), text[:2000]
    )
    return {
        "institute_number": institute_number,
        "course": course,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "subject_status": subject_status,
        "teacher_id": teacher_id,
        "teacher_name": teacher_name,
        "material_type": material_type,
    }


# --- Обработка одного файла -----------------------------------------------------

def _safe_call(func: Any, default: Any) -> Any:
    """Справочник БД не должен ронять прогон (например, при недоступной БД)."""
    try:
        return func()
    except Exception as exc:  # noqa: BLE001 — деградация до пустого индекса
        logger.warning("Не удалось загрузить индекс %s: %s", getattr(func, "__name__", func), exc)
        return default


def _safe_index(factory: Any, loader: Any) -> Any:
    rows = _safe_call(loader, [])
    try:
        return factory(rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось построить индекс %s: %s", getattr(factory, "__name__", factory), exc)
        return None


class _RunContext:
    """Разделяемые зависимости прогона (LLM, матчер, справочники)."""

    def __init__(
        self,
        settings: Settings,
        config: dict[str, Any],
        *,
        source_id: int = 0,
        run_id: int | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.source_id = source_id
        self.run_id = run_id
        subjects = repository.list_subjects()
        self.matcher = SubjectMatcher(subjects)
        self.subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
        self.institute_map = repository.institute_ids_by_number()
        self.ai = DeepSeekJSON(settings)
        # --- Фаза 8: компактные индексы БД для автопривязки -------------------
        self.subject_index = SubjectIndex(subjects)
        self.teacher_index = _safe_index(TeacherIndex, repository.teachers_surname_index)
        self.group_index = _safe_index(GroupIndex, repository.study_group_index)
        self.subject_institute_map = _safe_call(repository.subject_institute_ids, {})
        self.institute_material_counts = _safe_call(repository.material_counts_by_institute, {})

    @property
    def rare_surnames(self) -> set[str]:
        return self.teacher_index.rare_surnames() if self.teacher_index else set()


def _skip_files(
    stats: HarvestStats, reason: str, path: str, detail: str = ""
) -> str:
    """Единая точка отказа файла: счётчики воронки + причина в логе."""
    stats.files_rejected += 1
    stats.items_skipped += 1
    stats.reject(reason)
    suffix = f" ({detail})" if detail else ""
    logger.info("skipped_%s: %s%s", reason, path, suffix)
    return "skipped"


def _mime_for(extension: str) -> str:
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".ipynb": "application/x-ipynb+json",
        ".tex": "application/x-tex",
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".doc": "application/msword",
    }.get(extension, "application/octet-stream")


#: Подлинно текстовые форматы, которые допустимо упаковывать в `.md`.
_PLAIN_TEXT_EXTS = frozenset({".md", ".txt"})


def _deterministic_classification(title: str, extension: str) -> dict[str, Any]:
    """Классификация без LLM (Фаза 8): файл прошёл антишум → он учебный.

    Предмет/институт/курс/тип определяет `resolve_binding` по нашей БД;
    LLM для классификации не нужен (экономим квоту и время).
    """
    return {
        "is_educational": True,
        "confidence": 0.9,
        "material_type": "другое",
        "db_type": "other",
        "canonical_subject": "new_subject",
        "new_subject_suggestion": None,
        "course": None,
        "institute_number": None,
        "teacher_name": None,
        "clean_title": title or "Учебный материал",
        "auto_approve": True,
        "auto_approve_threshold": 0.0,
    }


def _process_file(
    ctx: _RunContext,
    client: httpx.Client,
    item: dict[str, Any],
    owner: str,
    name: str,
    branch: str,
    stats: HarvestStats,
    *,
    repo_description: str = "",
) -> str:
    """Скачивает файл репозитория и заливает анонимизированный `.md`.

    Возвращает `ingested` | `pending` | `skipped` | `failed`.
    """
    settings = ctx.settings
    path = str(item["path"])
    extension = path.lower()[path.rfind(".") :]
    url = raw_url(owner, name, branch, path)
    blob_sha = str(item.get("sha") or "")
    readme_candidate = bool(item.get("readme"))

    # W0-02b (P1-23): предфильтр по описанию репозитория, пути и имени файла до скачивания.
    raw_filename = path.rsplit("/", 1)[-1]
    title_hint_pre = privacy.fix_mojibake(title_from_path(path))
    pre_verdict = censorship.check_parts(repo_description, path, raw_filename, title_hint_pre)
    if censor_gate.is_hard_or_profanity(pre_verdict):
        category, _fragment = censor_gate.verdict_detail(pre_verdict)
        return _skip_files(stats, f"censored:{category}", path)

    # Дедуп ДО скачивания: URL файла и Git blob SHA (одинаковые PDF из разных реп).
    try:
        if blob_sha and repository.find_queue_by_blob_sha(blob_sha):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_blob")
            logger.info("skipped_duplicate_blob: %s", path)
            return "skipped"
        if repository.find_queue_by_url(url):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_url")
            logger.info("skipped_duplicate_url: %s", path)
            return "skipped"
    except Exception as exc:  # noqa: BLE001 — дедуп-проверка не должна рвать файл
        logger.debug("дедуп до скачивания недоступен: %s", exc)

    try:
        with download_attachment(client, url, settings) as downloaded:
            stats.pages_scanned += 1
            if downloaded.size < MIN_FILE_BYTES:
                return _skip_files(stats, "tiny_file", path, f"{downloaded.size} Б")
            max_bytes = int(
                float(ctx.config.get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024
            )
            if downloaded.size > max_bytes:
                return _skip_files(stats, "file_too_large", path, f"{downloaded.size} Б")

            data = downloaded.tmp.read()
            try:
                raw_text = read_source_text(data, extension)
            except Exception as exc:  # noqa: BLE001 — битый PDF/DOCX не должен рвать прогон
                return _skip_files(stats, "unreadable_file", path, type(exc).__name__)

            clean_text = privacy.sanitize_text(
                raw_text, owner_login=owner, repo_name=name, strict=True
            )
            minimum = (
                MIN_TEXT_CHARS
                if extension in {".md", ".txt", ".tex", ".ipynb"}
                else MIN_BINARY_TEXT_CHARS
            )
            useful = meaningful_length(clean_text)
            if useful < minimum:
                reason = "readme_stub" if readme_candidate else "empty_or_scan"
                return _skip_files(stats, reason, path, f"{useful} симв.")
            if readme_candidate:
                # README берём только как реальный конспект/шпаргалку, не оглавление.
                if useful < README_MIN_CHARS:
                    return _skip_files(stats, "readme_stub", path, f"{useful} симв.")
                if looks_like_toc(clean_text):
                    return _skip_files(stats, "readme_toc", path)

            # W0-02b (P1-23): hard_block отклоняет файл; одиночный мат в теле
            # маскируем `[***]`, чтобы не терять учебные лабы/курсовые.
            body_verdict = censorship.check_text(clean_text[:50000], mask_profanity=True)
            if body_verdict.hard_blocked or body_verdict.action == censorship.ACTION_REJECT:
                category, _fragment = censor_gate.verdict_detail(body_verdict)
                return _skip_files(stats, f"censored:{category}", path)
            if censorship.PROFANITY_CATEGORY in body_verdict.categories:
                clean_text = censorship.censor_mask(clean_text)
            body_pending = (
                censor_gate.has_spam_links(body_verdict)
                or censor_gate.has_spam_links(censorship.check_text(raw_text[:50000]))
                or censor_gate.has_spam_links(pre_verdict)
            )

            raw_title = privacy.fix_mojibake(title_from_path(path))
            safe_stem = privacy.sanitize_title(raw_title, owner_login=owner, repo_name=name)
            safe_filename = privacy.sanitize_filename(path, owner_login=owner, repo_name=name)

            config = getattr(ctx, "config", {}) or {}
            if bool(config.get("classify_with_llm", True)):
                classification = classify_material(
                    ctx.ai,
                    settings,
                    ctx.matcher,
                    url=NEUTRAL_CLASSIFY_URL.format(quote(safe_filename or "material")),
                    page_title=safe_stem,
                    anchor_text=safe_stem,
                    filename=safe_filename,
                    mime=_mime_for(extension),
                    size_bytes=downloaded.size,
                    page_markdown=clean_text[:4000],
                )
            else:
                classification = _deterministic_classification(safe_stem, extension)
            # Файл прошёл двухуровневый антишум → он учебный по определению.
            # LLM лишь уточняет название; её отказ не должен терять материал.
            classification["is_educational"] = True
            classification["auto_approve"] = True
            classification["confidence"] = max(
                0.9, float(classification.get("confidence") or 0.0)
            )

            binding = resolve_binding(
                ctx, path=path, repo_name=name, text=clean_text, classification=classification
            )
            material_type = (
                binding["material_type"] or classification.get("db_type") or "other"
            )
            classification["db_type"] = material_type
            classification["institute_number"] = binding["institute_number"]
            classification["course"] = binding["course"]
            if binding["subject_name"]:
                classification["canonical_subject"] = binding["subject_name"]

            title_candidate = privacy.sanitize_title(
                classification.get("clean_title") or "", owner_login=owner, repo_name=name
            )
            if (
                not title_candidate
                or material_naming.is_generic_title(title_candidate)
                or is_technical_stem(title_candidate)
            ):
                title_candidate = ""
            # Авто-нейминг (Фаза 7D-1): GitHub-конспект без темы получает
            # «Лабораторная работа · Информатика (MD)», а не «Учебный материал».
            title_value, _description_value = material_naming.clean_material_fields(
                title=title_candidate,
                description=privacy.neutral_description(),
                discipline=binding["subject_name"],
                material_type=material_type,
                filename=safe_filename or f"material{extension}",
                course=binding["course"],
                content_text=clean_text,
            )
            # Публичный заголовок: без ника, URL, ФИО студента и шифра группы.
            title_value = privacy.sanitize_title(
                title_value, owner_login=owner, repo_name=name
            )
            # Имя файла строим из УЖЕ очищенного заголовка, но сохраняем оригинальное
            # расширение для богатых форматов (W2-02a, P1-14: не деградируем в .md).
            keep_original = extension not in _PLAIN_TEXT_EXTS
            slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
            slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
            out_ext = extension if keep_original else ".md"
            out_mime = _mime_for(extension) if keep_original else "text/markdown"
            filename_value = f"{slug or 'Учебный_материал'}{out_ext}"

            meta_verdict = censorship.check_parts(title_value, filename_value)
            if censor_gate.is_hard_or_profanity(meta_verdict):
                category, _fragment = censor_gate.verdict_detail(meta_verdict)
                return _skip_files(stats, f"censored:{category}", path)
            if censor_gate.has_spam_links(meta_verdict):
                body_pending = True

            raw_sha256 = downloaded.sha256
            if keep_original:
                payload = data
                sha256 = hashlib.sha256(payload).hexdigest()
                md5 = hashlib.md5(payload).hexdigest()
            else:
                payload = build_markdown(title_value, clean_text)
                sha256 = hashlib.sha256(payload).hexdigest()
                md5 = hashlib.md5(payload).hexdigest()

            _find_orig = getattr(repository, "find_existing_file_by_original_sha", None)
            dup_orig = bool(raw_sha256 and callable(_find_orig) and _find_orig(raw_sha256))
            if (
                dup_orig
                or repository.find_existing_file(sha256, md5)
                or repository.find_queue_by_sha(sha256)
            ):
                stats.files_deduped += 1
                stats.items_skipped += 1
                stats.reject("duplicate_content")
                logger.info("skipped_duplicate: %s", filename_value)
                return "skipped"
    except AttachmentError as exc:
        stats.items_skipped += 1
        logger.info("skipped_download_%s: %s (%s)", type(exc).__name__, path, exc)
        return "skipped"
    except Exception as exc:  # noqa: BLE001 — один файл не должен рвать прогон
        stats.items_skipped += 1
        logger.warning("Ошибка обработки файла репозитория %s: %s", path, exc)
        return "failed"
    # --- Очередь модерации + ингест -----------------------------------------
    if body_pending:
        classification["auto_approve"] = False
        classification["censored_pending"] = "spam_links"
        moderation_status = "pending"
        note = "censored:spam_links (требуется проверка)"
    else:
        moderation_status = "approved"
        note = f"deterministic anti-noise ({classification['confidence']:.2f})"

    item_id = repository.insert_queue_item(
        {
            "source_id": ctx.source_id,
            "run_id": ctx.run_id,
            "item_kind": "material",
            "url": url[:1000],
            "file_url": url[:1000],
            "filename": filename_value[:300],
            "mime_type": out_mime,
            "file_size": len(payload),
            "file_sha256": sha256,
            "file_md5": md5,
            "title": title_value[:300],
            "payload_json": {
                "source": "github_mai",
                "repo_file": path,
                "raw_sha256": raw_sha256,
                "blob_sha": blob_sha,
                "material_type": material_type,
                "institute_number": binding["institute_number"],
                "course": binding["course"],
                "subject_id": binding["subject_id"],
                "subject_status": binding["subject_status"],
                "teacher_id": binding["teacher_id"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": moderation_status,
            "moderation_note": note,
        }
    )
    if item_id is None:
        stats.files_deduped += 1
        stats.items_skipped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1
    if moderation_status != "approved":
        stats.reject("censored_pending:spam_links")
        logger.info("Цензура: %s отправлен в карантин pending (spam_links)", path)
        return "pending"

    # Не заливаем залпом: ждём, пока `worker` разгребёт индексацию.
    wait_for_worker_slot(settings)
    institute_map = getattr(ctx, "institute_map", {}) or {}
    subject_map = getattr(ctx, "subject_map", {}) or {}
    result = ingest_file(
        settings,
        fileobj=io.BytesIO(payload),
        filename=filename_value,
        mime=out_mime,
        title=title_value,
        description=privacy.neutral_description(),
        discipline=binding["subject_name"],
        institute=(
            f"Институт №{binding['institute_number']}"
            if binding["institute_number"]
            else ""
        ),
        course=binding["course"],
        teacher=binding["teacher_name"],
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=institute_map.get(int(binding["institute_number"] or 0)),
        subject_id=binding["subject_id"] or subject_map.get(binding["subject_name"] or ""),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        original_sha256=raw_sha256,
        quarantine_raw=keep_original,
    )
    if result and result.get("material_id"):
        repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested")
        stats.count_ingested(binding["institute_number"], material_type)
        return "ingested"
    if censor_gate.is_censored_result(result):
        reason = str(result.get("reason") or "censored")[:500]
        try:
            repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            repository.mark_item_ingested(int(item_id), None, reason)
        return _skip_files(stats, reason, path)
    stats.ingest_failures += 1
    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


# --- Обход ----------------------------------------------------------------------

def _process_image_group(
    ctx: _RunContext,
    client: httpx.Client,
    entries: list[dict[str, Any]],
    *,
    owner: str,
    name: str,
    branch: str,
    folder: str,
    part: int,
    parts: int,
    stats: HarvestStats,
    phash: PerceptualIndex | None = None,
) -> str:
    """Изображения одной папки репозитория → один многостраничный PDF-материал.

    Порядок страниц — естественные имена (`1, 2, …, 10`), EXIF-даты только для
    безымянных `IMG_1234.jpg`. Антишум и размеры проверяются до склейки, двойной
    дедуп: `sha256` итогового PDF + dHash каждой страницы (пережатые дубли).
    """
    settings = ctx.settings
    if not entries:
        return "skipped"
    blob_shas = [str(entry.get("sha") or "") for entry in entries if entry.get("sha")]
    if blob_shas and any(repository.find_queue_by_blob_sha(sha) for sha in blob_shas):
        stats.files_deduped += 1
        stats.reject("duplicate_blob")
        logger.info("skipped_duplicate_blob: %s/*", folder)
        return "skipped"

    collected: dict[str, bytes] = {}
    exif_dates: dict[str, Any] = {}
    page_urls: dict[str, str] = {}
    for entry in entries:
        path = str(entry.get("path") or "")
        url = raw_url(owner, name, branch, path)
        try:
            with download_attachment(client, url, settings) as downloaded:
                if downloaded.size < max(1024, int(settings.image_min_bytes)):
                    stats.files_rejected += 1
                    stats.reject("tiny_image")
                    continue
                data = downloaded.tmp.read()
        except AttachmentError as exc:
            stats.files_rejected += 1
            stats.reject("download_rejected")
            logger.info("skipped_image_download_%s: %s (%s)", type(exc).__name__, path, exc)
            continue
        except Exception as exc:  # noqa: BLE001 — одна страница не рвёт папку
            stats.files_rejected += 1
            stats.reject("download_error")
            logger.warning("Ошибка скачивания изображения %s: %s", path, exc)
            continue
        _info, problem = image_problem(data, min_side=settings.image_min_side)
        if problem:
            stats.files_rejected += 1
            stats.reject(problem.split(":", 1)[0])
            logger.info("skipped_image_%s: %s", problem, path)
            continue
        if phash is not None:
            digest = dhash_from_bytes(data)
            if digest is not None and phash.is_duplicate(digest):
                stats.files_deduped += 1
                stats.reject("duplicate_phash")
                logger.info("skipped_image_duplicate_phash: %s", path)
                continue
            phash.add(digest)
        collected[path] = data
        exif_dates[path] = _info.exif_date if _info else None
        page_urls[path] = url

    if not collected:
        stats.reject("no_usable_photos")
        return "skipped"
    ordered = order_image_items(
        [(path, exif_dates.get(path)) for path in collected]
    )
    pages = [collected[path] for path in ordered]
    title_hint = privacy.fix_mojibake(title_from_path(folder)) if folder else name
    try:
        pdf_bytes = photos_to_pdf(
            pages,
            max_pages=len(pages),
            title=privacy.sanitize_title(title_hint)[:120],
        )
    except Exception as exc:  # noqa: BLE001 — битые страницы
        stats.files_rejected += 1
        stats.reject("merge_failed")
        logger.warning("Не удалось склеить фото %s: %s", folder, exc)
        return "failed"

    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    md5 = hashlib.md5(pdf_bytes).hexdigest()
    if repository.find_existing_file(sha256, md5) or repository.find_queue_by_sha(sha256):
        stats.files_deduped += 1
        stats.reject("duplicate_content")
        logger.info("skipped_duplicate_photo: %s", folder)
        return "skipped"
    # __GH_PHOTO_TAIL__
    title_seed = title_from_path(folder) if folder and folder != "." else name
    title_seed = privacy.fix_mojibake(title_seed)
    classification = _deterministic_classification(title_seed, ".pdf")
    binding = resolve_binding(
        ctx,
        path=folder or name,
        repo_name=name,
        text=f"{folder} {name}",
        classification=classification,
    )
    material_type = str(binding["material_type"] or "other")
    classification["db_type"] = material_type
    classification["institute_number"] = binding["institute_number"]
    classification["course"] = binding["course"]
    if binding["subject_name"]:
        classification["canonical_subject"] = binding["subject_name"]

    title_candidate = privacy.sanitize_title(title_seed, owner_login=owner, repo_name=name)
    if (
        not title_candidate
        or material_naming.is_generic_title(title_candidate)
        or is_technical_stem(title_candidate)
    ):
        title_candidate = ""
    title_value, description = material_naming.clean_material_fields(
        title=title_candidate,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        material_type=material_type,
        filename=f"photo-{part}.pdf",
        course=binding["course"],
        content_text="",
    )
    title_value = photo_marking.mark_title(
        privacy.sanitize_title(title_value, owner_login=owner, repo_name=name),
        len(pages),
        part=part if parts > 1 else 0,
    )
    description = photo_marking.ensure_description(description, len(pages), ocr=True)
    slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
    slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
    filename_value = f"{slug or 'Фотоматериал'}.pdf"

    img_verdict = censorship.check_parts(folder, name, title_value)
    if censor_gate.is_hard_or_profanity(img_verdict):
        category, _fragment = censor_gate.verdict_detail(img_verdict)
        return _skip_files(stats, f"censored:{category}", folder or name)

    item_id = repository.insert_queue_item(
        {
            "source_id": ctx.source_id,
            "run_id": ctx.run_id,
            "item_kind": "material",
            "url": (page_urls.get(ordered[0]) if ordered else "")[:1000],
            "file_url": (page_urls.get(ordered[0]) if ordered else "")[:1000],
            "filename": filename_value[:300],
            "mime_type": "application/pdf",
            "file_size": len(pdf_bytes),
            "file_sha256": sha256,
            "file_md5": md5,
            "title": title_value[:300],
            "payload_json": {
                "source": "github_mai",
                "repo_file": folder or name,
                "material_kind": "photo",
                "page_count": len(pages),
                "part": int(part or 0),
                "blob_sha": blob_shas[0] if blob_shas else "",
                "blob_shas": blob_shas,
                "image_paths": ordered[:50],
                "material_type": material_type,
                "institute_number": binding["institute_number"],
                "course": binding["course"],
                "subject_id": binding["subject_id"],
                "subject_status": binding["subject_status"],
                "teacher_id": binding["teacher_id"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": "approved",
            "moderation_note": "deterministic anti-noise (github_mai photo)",
        }
    )
    if item_id is None:
        stats.files_deduped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1

    wait_for_worker_slot(settings)
    institute_map = getattr(ctx, "institute_map", {}) or {}
    subject_map = getattr(ctx, "subject_map", {}) or {}
    result = ingest_file(
        settings,
        fileobj=io.BytesIO(pdf_bytes),
        filename=filename_value,
        mime="application/pdf",
        title=title_value,
        description=description,
        discipline=str(binding["subject_name"] or ""),
        institute=(
            f"Институт №{binding['institute_number']}"
            if binding["institute_number"]
            else ""
        ),
        course=binding["course"],
        teacher=str(binding["teacher_name"] or ""),
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=institute_map.get(int(binding["institute_number"] or 0)),
        subject_id=binding["subject_id"] or subject_map.get(binding["subject_name"] or ""),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        tags=photo_marking.photo_tags(len(pages), kind="photo"),
    )
    if result and result.get("material_id"):
        repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested (photo)"
        )
        stats.count_ingested(binding["institute_number"], material_type)
        return "ingested"
    if censor_gate.is_censored_result(result):
        reason = str(result.get("reason") or "censored")[:500]
        try:
            repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            repository.mark_item_ingested(int(item_id), None, reason)
        return _skip_files(stats, reason, folder or name)
    stats.ingest_failures += 1
    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


def collect_repo_rows(api: GithubApi, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Seed-репозитории + автопоиск: метаданные нужны для скоринга (Фаза 8)."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    for raw in config.get("seed_repos") or list(DEFAULT_SEED_REPOS):
        full = repo_full_name(str(raw))
        if full and full.lower() not in seen:
            seen.add(full.lower())
            rows.append({"full_name": full, "seed": True, "stars": 0, "size": 0})

    if not bool(config.get("search_repositories", True)):
        return rows

    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    max_found = int(config.get("max_search_repos", 15))
    queries = config.get("search_queries") or list(DEFAULT_SEARCH_QUERIES)
    found = 0
    for query in queries:
        if found >= max_found:
            break
        if hasattr(api, "search"):
            items = api.search(str(query), per_page=20)
        else:  # совместимость с тестовыми заглушками без `search()`
            data = api.get_json(
                f"{GITHUB_API}/search/repositories",
                params={"q": str(query), "sort": "stars", "order": "desc", "per_page": 10},
            )
            items = list((data or {}).get("items") or [])
        for row in items:
            if found >= max_found:
                break
            if row.get("fork"):
                continue
            if int(row.get("size") or 0) < min_size:
                continue
            # GitHub ищет по подстроке: «mai labs» приносит MainLoop.js и MailGen.ps1.
            if not looks_like_mai(row):
                continue
            full = repo_full_name(str(row.get("full_name") or ""))
            if not full or full.lower() in seen:
                continue
            seen.add(full.lower())
            enriched = dict(row)
            enriched["full_name"] = full
            enriched.setdefault("seed", False)
            rows.append(enriched)
            found += 1
    return rows


def collect_repos(api: GithubApi, config: dict[str, Any]) -> list[str]:
    """Seed-репозитории + автопоиск по `/search/repositories` без мусора."""
    return [str(row["full_name"]) for row in collect_repo_rows(api, config)]



@dataclass(slots=True)
class PlanEntry:
    """Принятый к обработке репозиторий: файлы, привязка и скор полезности."""

    full_name: str
    owner: str
    name: str
    branch: str
    files: list[dict[str, Any]]
    institute_number: int | None
    course: int | None
    score: float
    stars: int = 0
    seed: bool = False
    description: str = ""


def _parse_iso(value: Any) -> float:
    """ISO-дата GitHub → epoch seconds (0 при ошибке)."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        from datetime import datetime, timezone

        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def repo_score(
    *,
    stars: int,
    pushed_at: Any,
    file_count: int,
    seed: bool,
    institute_number: int | None,
    institute_counts: dict[int, int],
    institute_map: dict[int, int],
) -> float:
    """Полезность репозитория: звёзды + свежесть + плотность + «пустой» институт."""
    score = min(max(int(stars or 0), 0), 50) * 0.4
    score += min(max(int(file_count or 0), 0), 20) * 0.8
    if seed:
        score += 2.0
    pushed = _parse_iso(pushed_at)
    if pushed:
        age_days = max(0.0, (time.time() - pushed) / 86_400)
        if age_days <= 365:
            score += 2.0
        elif age_days <= 730:
            score += 1.0
    if institute_number:
        score += 1.0
        institute_id = (institute_map or {}).get(int(institute_number))
        if institute_id and int((institute_counts or {}).get(institute_id, 0)) < 15:
            score += 5.0
    return round(score, 3)


def load_checkpoint(path: str | None = None) -> dict[str, Any]:
    target = path or CHECKPOINT_PATH
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_checkpoint(data: dict[str, Any], path: str | None = None) -> None:
    target = path or CHECKPOINT_PATH
    tmp = f"{target}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp, target)
    except OSError as exc:  # noqa: BLE001 — чекпоинт не должен ронять прогон
        logger.warning("Не удалось сохранить чекпоинт %s: %s", target, exc)
def build_plan(
    ctx: Any,
    api: GithubApi,
    config: dict[str, Any],
    cache: dict[str, dict[str, Any]],
    *,
    max_repos: int = 0,
    institutes: set[int] | None = None,
    stats: HarvestStats | None = None,
) -> list[PlanEntry]:
    """Поиск → скоринг → двухуровневый антишум → список репозиториев к обработке."""
    stats = stats or HarvestStats()
    rows = collect_repo_rows(api, config)
    stats.repos_found = len(rows)
    target = max_repos if max_repos and max_repos > 0 else DEFAULT_MAX_REPOS
    scan_budget = max(target, 1) * 2
    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    rare = getattr(ctx, "rare_surnames", set()) or set()
    institute_map = getattr(ctx, "institute_map", {}) or {}
    institute_counts = getattr(ctx, "institute_material_counts", {}) or {}
    group_index = getattr(ctx, "group_index", None)
    accepted: list[PlanEntry] = []
    scanned = 0
    cache_dirty = False

    def decide(full: str, decision: str, **extra: Any) -> None:
        stats.decisions.append({"repo": full, "decision": decision, **extra})
        if decision.startswith("reject_"):
            stats.reject(decision)
        logger.info("repo_plan %s: %s %s", full, decision, extra or "")

    for row in rows:
        if len(accepted) >= target or scanned >= scan_budget:
            break
        scanned += 1
        full = str(row["full_name"])
        cached = cache.get(full) or {}
        meta = cached.get("meta") if isinstance(cached.get("meta"), dict) else None
        if meta is None:
            # Пакет D: условный запрос метаданных (`If-None-Match`):
            # 304 Not Modified → репозиторий не изменился, пропускаем без
            # перекачивания и без расхода квоты.
            meta_etag = str(cached.get("meta_etag") or "")
            if meta_etag and hasattr(api, "get_json_conditional"):
                cond_status, cond_data, cond_etag = api.get_json_conditional(
                    f"{GITHUB_API}/repos/{full}", meta_etag
                )
                if cond_status == 304:
                    stats.repos_resumed += 1
                    decide(full, "not_modified", etag=meta_etag)
                    continue
                if cond_status == 200 and isinstance(cond_data, dict):
                    meta = cond_data
                    cache[full] = {**cached, "meta": meta, "meta_etag": cond_etag}
                    cache_dirty = True
                elif cond_status == 0:
                    decide(full, "paused_rate_limit")
                    continue
            if meta is None:
                meta = api.get_json(f"{GITHUB_API}/repos/{full}") or {}
                cache[full] = {**cached, "meta": meta}
                cache_dirty = True
        repo_description = str(meta.get("description") or row.get("description") or "")
        repo_verdict = censorship.check_parts(repo_description, full)
        if censor_gate.is_hard_or_profanity(repo_verdict):
            category, _fragment = censor_gate.verdict_detail(repo_verdict)
            stats.repos_rejected += 1
            decide(full, f"reject_censored:{category}")
            continue
        if meta.get("fork"):
            stats.repos_rejected += 1
            decide(full, "reject_fork")
            continue
        if int(meta.get("size") or row.get("size") or 0) < min_size:
            stats.repos_rejected += 1
            decide(full, "reject_small")
            continue
        branch = str(meta.get("default_branch") or cached.get("branch") or "master")
        files = cached.get("files")
        paths_hint = str(cached.get("paths") or "")
        # `--images-only` требует свежее дерево: старый кэш (Фаза 11) не содержал
        # изображений, иначе добор фото молча не увидел бы ни одной картинки.
        if bool(config.get("images_only")):
            files = None
        if isinstance(files, list) and files and not all("sha" in item for item in files):
            files = None  # старый кэш без blob SHA: перечитываем дерево
        if not isinstance(files, list):
            tree = api.get_json(
                f"{GITHUB_API}/repos/{full}/git/trees/{branch}", params={"recursive": "1"}
            ) or {}
            tree_items = list(tree.get("tree") or [])
            files = select_files(tree_items, config)
            paths = [
                str(item.get("path") or "")
                for item in tree_items
                if item.get("type") == "blob"
            ]
            paths_hint = " ".join(paths[:300])[:6000]
            cache[full] = {
                **cached,
                "branch": branch,
                "files": files,
                "paths": paths_hint,
                "checked_at": time.time(),
            }
            cache_dirty = True
        if not files:
            stats.repos_rejected += 1
            decide(full, "reject_no_educational_files")
            continue
        if (
            not bool(row.get("seed"))
            and len(files) < 3
            and _NON_EDU_REPO_RE.search(full.rsplit("/", 1)[-1])
        ):
            stats.repos_rejected += 1
            decide(full, "reject_not_educational_repo")
            continue
        readme = str(cached.get("readme") or "")
        if not readme and mai_evidence(row, paths_hint, rare_surnames=rare) != "strong":
            readme = api.readme_head(full) if hasattr(api, "readme_head") else ""
            if readme:
                cache[full] = {**cache.get(full, cached), "readme": readme}
                cache_dirty = True
        evidence = mai_evidence(row, paths_hint, readme, rare_surnames=rare)
        if evidence == "none":
            stats.repos_rejected += 1
            decide(full, "reject_not_mai")
            continue
        if evidence == "weak" and not bool(row.get("seed")):
            # Слабое совпадение принимаем только при «mai» в имени И русском контексте.
            russian_context = has_cyrillic(
                f"{row.get('description') or ''} {readme} {paths_hint}"
            )
            if not (name_has_mai(row) and russian_context):
                stats.repos_rejected += 1
                decide(full, "reject_weak_evidence")
                continue
        file_paths = [str(item.get("path") or "") for item in files]
        institute_number = dominant_institute(
            file_paths, group_index
        ) or detect_institute_number(
            full, paths_hint, readme[:2000], group_index=group_index
        )
        if institutes and (institute_number is None or institute_number not in institutes):
            stats.repos_rejected += 1
            decide(full, "reject_institute_filter", institute=institute_number)
            continue
        course = dominant_course(file_paths, group_index) or detect_course(
            full, paths_hint, readme[:2000], group_index=group_index
        )
        stars = int(row.get("stargazers_count") or meta.get("stargazers_count") or 0)
        score = repo_score(
            stars=stars,
            pushed_at=meta.get("pushed_at") or row.get("pushed_at"),
            file_count=len(files),
            seed=bool(row.get("seed")),
            institute_number=institute_number,
            institute_counts=institute_counts,
            institute_map=institute_map,
        )
        owner, _, name = full.partition("/")
        accepted.append(
            PlanEntry(
                full_name=full,
                owner=owner,
                name=name,
                branch=branch,
                files=list(files),
                institute_number=institute_number,
                course=course,
                score=score,
                stars=stars,
                seed=bool(row.get("seed")),
                description=repo_description,
            )
        )
        decide(
            full,
            "accept",
            institute=institute_number,
            course=course,
            files=len(files),
            score=score,
            evidence=evidence,
        )
    if cache_dirty:
        save_cache(cache)
    accepted.sort(key=lambda entry: (-entry.score, entry.full_name.lower()))
    stats.repos_accepted = len(accepted)
    stats.files_selected = sum(len(entry.files) for entry in accepted)
    logger.info(
        "GitHub-план: найдено %s, принято %s, файлов %s",
        stats.repos_found,
        len(accepted),
        stats.files_selected,
    )
    return accepted



def run_github_source(
    settings: Settings,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    max_repos: int = 0,
    max_files: int = 0,
    max_per_repo: int = 0,
    institutes: set[int] | None = None,
    dry_run: bool = False,
    checkpoint: str | None = None,
    resume: bool = False,
    images_only: bool = False,
) -> HarvestStats:
    """Прогон GitHub-архива: поиск → антишум → скоринг → анонимный ingest.

    `dry_run=True` — только план и отчёт, без записи в БД/MinIO (Шаг A).
    `resume=True` — продолжить по чекпоинту, обработанные репозитории не трогать.
    """
    source_id = int(source.get("id") or 0)
    config = dict(source.get("config_json") or {})
    # Фаза 18: единый лимит 100 МБ из GITHUB_MAX_FILE_MB (не из устаревшего конфига).
    config["max_file_mb"] = max(
        1, min(100, int(getattr(settings, "github_max_file_mb", 100) or 100))
    )
    if max_per_repo:
        config["max_files_per_repo"] = int(max_per_repo)
    if images_only:
        config["images_only"] = True
    stats = HarvestStats()
    run_id = None
    if not dry_run and source_id:
        run_id = repository.create_run(source_id, trigger)
    status = "ok"
    error_summary: str | None = None
    logger.info(
        "Старт GitHub-сбора #%s (dry_run=%s, max_repos=%s, max_files=%s)",
        run_id or "-",
        dry_run,
        max_repos,
        max_files,
    )
    try:
        ctx = _RunContext(settings, config, source_id=source_id, run_id=run_id)
        budget = (
            int(max_files)
            if max_files and max_files > 0
            else max(1, int(settings.max_ingest_per_run))
        )
        cache = load_cache()
        # W0-05 (P1-27): редиректы GitHub API обрабатываются вручную в GithubApi
        # (`GITHUB_ALLOWED_HOSTS`, `assert_public_url`, снятие `Authorization` на CDN).
        with make_client(settings, follow_redirects=False) as client:
            api = GithubApi(client, settings.tg_github_token)
            if not api.has_token:
                logger.warning(
                    "GITHUB_TOKEN не задан: лимит 60 запросов/час — сбор может не дойти до файлов"
                )
            plan = build_plan(
                ctx,
                api,
                config,
                cache,
                max_repos=max_repos,
                institutes=institutes,
                stats=stats,
            )
            if dry_run:
                logger.info(
                    "DRY-RUN: запись в БД/MinIO не выполняется (репозиториев %s, файлов %s)",
                    len(plan),
                    stats.files_selected,
                )
                return stats
            logger.info(
                "GitHub-сбор: принято репозиториев %s, файлов к обработке %s, бюджет %s",
                len(plan),
                stats.files_selected,
                budget,
            )
            done: set[str] = set()
            if resume:
                state = load_checkpoint(checkpoint)
                done = {str(item) for item in state.get("done_repos") or []}
                logger.info("Resume: уже обработано репозиториев %s", len(done))
            checkpoint_path = checkpoint or CHECKPOINT_PATH
            checkpoint_state: dict[str, Any] = {
                "done_repos": sorted(done),
                "ingested": 0,
                "files_selected": stats.files_selected,
                "updated_at": time.time(),
            }
            per_repo = int(config.get("max_files_per_repo", MAX_FILES_PER_REPO))
            try:
                phash: PerceptualIndex | None = PerceptualIndex(
                    settings.image_hash_path,
                    max_distance=settings.image_phash_distance,
                )
            except Exception as exc:  # noqa: BLE001 — дедуп по sha256 продолжит работать
                logger.warning("dHash-индекс недоступен: %s", exc)
                phash = None
            ingested = 0
            for index, entry in enumerate(plan, start=1):
                if ingested >= budget:
                    logger.info("Бюджет ингеста исчерпан (%s) — прогон завершён досрочно", budget)
                    break
                if entry.full_name in done:
                    stats.repos_resumed += 1
                    continue
                all_files = list(entry.files)
                documents = [
                    item
                    for item in all_files
                    if not (
                        str(item.get("kind") or "") == "image"
                        or str(item.get("path") or "").lower().endswith(IMAGE_EXT)
                    )
                ][: max(1, per_repo)]
                images = [
                    item
                    for item in all_files
                    if str(item.get("kind") or "") == "image"
                    or str(item.get("path") or "").lower().endswith(IMAGE_EXT)
                ]
                image_by_path = {str(item.get("path")): item for item in images}
                image_groups = group_images_by_dir(
                    [str(item.get("path")) for item in images],
                    max_pages=settings.gh_max_images_per_group,
                )[: max(1, settings.gh_max_image_groups_per_repo)]
                logger.info(
                    "[%s/%s] %s: институт %s, курс %s, документов %s, фото-групп %s, score %.1f",
                    index,
                    len(plan),
                    entry.full_name,
                    entry.institute_number,
                    entry.course,
                    len(documents),
                    len(image_groups),
                    entry.score,
                )
                stats.pages_changed += 1
                for item in documents:
                    if ingested >= budget:
                        break
                    outcome = _process_file(
                        ctx,
                        client,
                        item,
                        entry.owner,
                        entry.name,
                        entry.branch,
                        stats,
                        repo_description=entry.description,
                    )
                    if outcome == "ingested":
                        ingested += 1
                        checkpoint_state["ingested"] = ingested
                    # Вежливая пауза к raw.githubusercontent.com + освобождение памяти
                    # после больших PDF (цель Фазы 8: scraper < 200 МБ).
                    time.sleep(1.0)
                    gc.collect()
                for group in image_groups:
                    if ingested >= budget:
                        break
                    group_entries = [
                        image_by_path[path]
                        for path in group.paths
                        if path in image_by_path
                    ]
                    outcome = _process_image_group(
                        ctx,
                        client,
                        group_entries,
                        owner=entry.owner,
                        name=entry.name,
                        branch=entry.branch,
                        folder=group.key,
                        part=group.part,
                        parts=group.parts,
                        stats=stats,
                        phash=phash,
                    )
                    if outcome == "ingested":
                        ingested += 1
                        checkpoint_state["ingested"] = ingested
                    time.sleep(0.5)
                    gc.collect()
                logger.info(
                    "[%s/%s] %s: залито всего %s", index, len(plan), entry.full_name, ingested
                )
                done.add(entry.full_name)
                checkpoint_state["done_repos"] = sorted(done)
                checkpoint_state["updated_at"] = time.time()
                save_checkpoint(checkpoint_state, checkpoint_path)
            if phash is not None:
                phash.save()

    except Exception as exc:  # noqa: BLE001 — источник не должен ронять ночь/сбор
        logger.exception("GitHub-сбор источника %s упал", source_id)
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {stats.ingest_failures}"

    if run_id is not None:
        repository.finish_run(
            run_id, status=status, **stats.as_dict(), error_summary=error_summary
        )
        repository.update_source_state(
            source_id,
            status=status,
            error=error_summary,
            clear_request=(trigger == "manual"),
            new_items=int(stats.items_created or 0),
        )
    logger.info(
        "GitHub-сбор #%s завершён: status=%s, репо принято %s из %s, файлов отобрано %s, "
        "залито %s, дублей %s, отказов %s",
        run_id or "-",
        status,
        stats.repos_accepted,
        stats.repos_found,
        stats.files_selected,
        stats.files_ingested,
        stats.files_deduped,
        stats.files_rejected,
    )
    return stats

