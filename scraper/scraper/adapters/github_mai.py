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

import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from .. import material_naming, privacy, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import GigaChatJSON
from ..extract.attachments import AttachmentError, download_attachment
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from .base import BaseSiteAdapter

logger = get_logger("adapter.github_mai")

GITHUB_API = "https://api.github.com"
RAW_BASE = "https://raw.githubusercontent.com"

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

#: Автопоиск: шифры групп МАИ, предметы и типовые названия студенческих реп.
DEFAULT_SEARCH_QUERIES: tuple[str, ...] = (
    "МАИ лабораторные",
    "МАИ конспекты",
    "М8О",
    "М3О",
    "М1О",
    "М2О",
    "М4О",
    "М5О",
    "М6О",
    "М7О",
    "МАИ методичка",
    "МАИ билеты",
    "МАИ лекции",
    "mai-labs",
    "mai oop",
    "MAI M8O",
)


ALLOWED_EXT: tuple[str, ...] = (".pdf", ".docx", ".md", ".txt")
MIN_FILE_BYTES = 1_536
MAX_FILE_BYTES = 20 * 1024 * 1024
MIN_REPO_SIZE_KB = 30
MAX_FILES_PER_REPO = 40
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
        "tests",
        "test",
        "logs",
        "log",
    }
)
SKIP_FILENAMES = frozenset(
    {
        "license",
        "license.md",
        "license.txt",
        "code_of_conduct.md",
        "contributing.md",
        "changelog.md",
        "readme.md",
        "security.md",
    }
)
SKIP_SUFFIXES = (".min.js", ".map", ".lock", ".log")


@dataclass(slots=True)
class HarvestStats:
    """Совместим с `crawler.RunStats` (без циклического импорта)."""

    pages_scanned: int = 0
    pages_changed: int = 0
    items_created: int = 0
    items_skipped: int = 0
    ingest_failures: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "pages_scanned": self.pages_scanned,
            "pages_changed": self.pages_changed,
            "items_created": self.items_created,
            "items_skipped": self.items_skipped,
        }


class GithubApi:
    """Минимальный клиент GitHub REST: лимиты, паузы, отсутствие секретов в логах."""

    def __init__(self, client: httpx.Client, token: str = "") -> None:
        self._client = client
        self._token = (token or "").strip()
        self.remaining = 5000 if self._token else 60

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _update_limits(self, response: httpx.Response) -> None:
        raw = response.headers.get("x-ratelimit-remaining")
        if raw is not None and str(raw).strip().isdigit():
            self.remaining = int(str(raw).strip())

    def _pacing_ok(self) -> bool:
        """Есть ли бюджет запросов. Паузы на 60 с при каждом запросе — вредны.

        Без токена GitHub даёт 60 запросов/час: когда счётчик дошёл до 0, запрос
        всё равно вернёт 403 — просто пропускаем его и идём к следующему источнику
        (сбор не должен стоять час из-за одного лимита).
        """
        if self.remaining > 0:
            return True
        logger.info("GitHub API: лимит исчерпан (нужен GITHUB_TOKEN) — запрос пропущен")
        return False

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(1, 4):
            if not self._pacing_ok():
                return None
            try:
                response = self._client.get(url, params=params, headers=self._headers())
            except httpx.HTTPError as exc:
                logger.warning("GitHub API недоступен (%s): %s", url, exc)
                time.sleep(2**attempt)
                continue
            self._update_limits(response)
            if response.status_code == 403 and self.remaining <= 0:
                logger.warning("GitHub API: лимит исчерпан, запрос %s пропущен", url)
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


class GithubMaiAdapter(BaseSiteAdapter):
    """Заглушка интерфейса: обход идёт не по HTML, а через GitHub API.

    Класс нужен, чтобы источник с `adapter_name: github_mai` проходил общий
    реестр адаптеров; работу выполняет `run_github_source`.
    """

    name = "github_mai"

    def seed_urls(self) -> list[str]:
        return []


# --- Фильтры файлов -------------------------------------------------------------

def skip_path(path: str) -> bool:
    """Мусорные пути/имена: зависимости, CI, тесты, логи, лицензии."""
    lower = str(path or "").lower().strip("/")
    if not lower:
        return True
    if lower.endswith(SKIP_SUFFIXES):
        return True
    parts = lower.split("/")
    if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
        return True
    if any(part.startswith(".") for part in parts[:-1]):
        return True
    return parts[-1] in SKIP_FILENAMES


def select_files(tree: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    """Отбирает ценные учебные файлы из дерева репозитория."""
    min_bytes = int(float(config.get("min_file_kb", MIN_FILE_BYTES / 1024)) * 1024)
    max_bytes = int(float(config.get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024)
    limit = int(config.get("max_files_per_repo", MAX_FILES_PER_REPO))
    selected: list[dict[str, Any]] = []
    for item in tree or []:
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        lower = path.lower()
        if not lower.endswith(ALLOWED_EXT) or skip_path(lower):
            continue
        size = int(item.get("size") or 0)
        if size < min_bytes or size > max_bytes:
            continue
        selected.append({"path": path, "size": size})
        if len(selected) >= limit:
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



#: Признаки «это про МАИ» в имени/описании репозитория (для автопоиска).
_MAI_MARKERS = (
    "mai", "маи", "m8o", "m3o", "m1o", "m2o", "m4o", "m5o", "m6o", "m7o",
    "м8о", "м3о", "м1о", "м2о", "м4о", "м5о", "м6о", "м7о",
)
#: Ложные срабатывания поиска («MainLoop», «MailGen», «maimai»).
_MAI_FALSE_POSITIVE = (
    "mainloop", "mailgen", "mail-", "maimai", "main", "gmail", "mail",
)
def looks_like_mai(row: dict[str, Any]) -> bool:
    """Похож ли результат `/search/repositories` на учебный репозиторий МАИ.

    GitHub ищет по подстроке, поэтому `mai labs` приносит `MainLoop.js`,
    `Start-MailGen.ps1` и `maimai-*`. Отбрасываем их до запроса дерева
    (экономия квоты API без токена).
    """
    name = str(row.get("full_name") or "").lower()
    description = str(row.get("description") or "").lower()
    haystack = (
        f"{name} {description}".replace("/", " ").replace("-", " ").replace("_", " ")
    )
    for token in haystack.split():
        if token in {"mai", "маи"}:
            return True
        if not token.startswith(("mai", "маи")) and not token.endswith(("mai", "маи")):
            continue
        if any(bad in token for bad in ("maimai", "mail", "main")):
            continue
        if 3 < len(token) <= 12:
            return True
    # Шифр группы МАИ: M8O-110BV, М8О-211Б, m3o
    return bool(re.search(r"[mм]\s*[1-9]\s*[oо]", name))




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


def read_source_text(data: bytes, extension: str) -> str:
    """Текст исходного файла: PDF (pypdf), DOCX (stdlib) или plain-text."""
    if extension == ".pdf":
        return privacy.pdf_text(data)
    if extension == ".docx":
        return privacy.docx_text(data)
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


# --- Обработка одного файла -----------------------------------------------------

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
        self.ai = GigaChatJSON(settings)


def _process_file(
    ctx: _RunContext,
    client: httpx.Client,
    item: dict[str, Any],
    owner: str,
    name: str,
    branch: str,
    stats: HarvestStats,
) -> str:
    """Скачивает файл репозитория и заливает анонимизированный `.md`.

    Возвращает `ingested` | `skipped` | `failed`.
    """
    settings = ctx.settings
    path = str(item["path"])
    extension = path.lower()[path.rfind(".") :]
    url = raw_url(owner, name, branch, path)

    try:
        with download_attachment(client, url, settings) as downloaded:
            stats.pages_scanned += 1
            if downloaded.size < MIN_FILE_BYTES:
                stats.items_skipped += 1
                logger.info("skipped_tiny_file: %s", path)
                return "skipped"

            data = downloaded.tmp.read()
            try:
                raw_text = read_source_text(data, extension)
            except Exception as exc:  # noqa: BLE001 — битый PDF/DOCX не должен рвать прогон
                stats.items_skipped += 1
                logger.info("skipped_unreadable_file: %s (%s)", path, type(exc).__name__)
                return "skipped"

            clean_text = privacy.sanitize_text(raw_text, owner_login=owner, repo_name=name)
            if not privacy.has_useful_text(clean_text):
                # Скан без текстового слоя или пустышка: в библиотеку не отдаём.
                stats.items_skipped += 1
                logger.info("skipped_empty_or_scan_pdf: %s (%s симв.)", path, len(clean_text))
                return "skipped"

            stem = path.rsplit("/", 1)[-1]
            stem = stem[: stem.rfind(".")] if "." in stem else stem
            raw_title = stem.replace("_", " ").replace("-", " ")
            safe_stem = privacy.sanitize_title(raw_title, owner_login=owner, repo_name=name)
            institute_number = privacy.extract_institute_number(path, clean_text[:2000])
            if not institute_number:
                # Нет шифра группы — пробуем код кафедры с титульника («Кафедра 402»).
                institute_number = privacy.institute_from_department(clean_text[:5000])
            safe_filename = privacy.sanitize_filename(path, owner_login=owner, repo_name=name)

            classification = classify_material(
                ctx.ai,
                settings,
                ctx.matcher,
                url=NEUTRAL_CLASSIFY_URL.format(quote(safe_filename or "material")),
                page_title=safe_stem,
                anchor_text=safe_stem,
                filename=safe_filename,
                mime="application/pdf" if extension == ".pdf" else "text/plain",
                size_bytes=downloaded.size,
                page_markdown=clean_text[:4000],
            )
            if institute_number and not classification.get("institute_number"):
                classification["institute_number"] = institute_number

            title_value = (
                privacy.sanitize_title(
                    classification.get("clean_title") or "", owner_login=owner, repo_name=name
                )
                or safe_stem
                or "Учебный материал"
            )
            # Имя файла строим из УЖЕ очищенного заголовка: оно описательное и
            # гарантированно без ФИО/шифра группы/ника.
            slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
            slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
            filename_value = f"{slug or 'Учебный_материал'}.md"
            teacher_value = teacher_from_text(raw_text)

            # Авто-нейминг (Фаза 7D-1): GitHub-конспект без темы получает
            # «Лабораторная работа · Информатика (MD)», а не «Учебный материал».
            title_value, _description_value = material_naming.clean_material_fields(
                title=title_value,
                description=privacy.neutral_description(),
                discipline=str(classification.get("canonical_subject") or ""),
                material_type=str(classification.get("db_type") or "other"),
                filename=filename_value,
                course=classification.get("course"),
                content_text=clean_text,
            )

            payload = build_markdown(title_value, clean_text)
            sha256 = hashlib.sha256(payload).hexdigest()
            md5 = hashlib.md5(payload).hexdigest()
            raw_sha256 = downloaded.sha256
            if repository.find_existing_file(sha256, md5) or repository.find_queue_by_sha(sha256):
                stats.items_skipped += 1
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
    # --- CHUNK_B ---
    if classification["is_educational"] and classification["auto_approve"]:
        moderation_status = "approved"
        note = f"AI auto-approve ({classification['confidence']:.2f})"
    elif classification["is_educational"]:
        moderation_status = "pending"
        note = f"AI confidence {classification['confidence']:.2f} < порога"
    else:
        moderation_status = "rejected"
        note = "AI: не учебный материал"

    item_id = repository.insert_queue_item(
        {
            "source_id": ctx.source_id,
            "run_id": ctx.run_id,
            "item_kind": "material",
            "url": url[:1000],
            "file_url": url[:1000],
            "filename": filename_value[:300],
            "mime_type": "text/markdown",
            "file_size": len(payload),
            "file_sha256": sha256,
            "file_md5": md5,
            "title": title_value[:300],
            "payload_json": {
                "source": "github_mai",
                "repo_file": path,
                "raw_sha256": raw_sha256,
                "material_type": classification["material_type"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": moderation_status,
            "moderation_note": note,
        }
    )
    if item_id is None:
        stats.items_skipped += 1
        return "skipped"
    stats.items_created += 1

    if moderation_status != "approved":
        return "skipped"

    # Не заливаем залпом: ждём, пока `worker` разгребёт индексацию.
    wait_for_worker_slot(settings)
    result = ingest_file(
        settings,
        fileobj=io.BytesIO(payload),
        filename=filename_value,
        mime="text/markdown",
        title=title_value,
        description=privacy.neutral_description(),
        discipline=(
            classification["canonical_subject"]
            if classification["canonical_subject"] != "new_subject"
            else ""
        ),
        institute=(
            f"Институт №{classification['institute_number']}"
            if classification.get("institute_number")
            else ""
        ),
        course=classification.get("course"),
        teacher=teacher_value,
        db_type=classification["db_type"],
        source_url="",
        sha256=sha256,
        institute_id=ctx.institute_map.get(int(classification.get("institute_number") or 0)),
        subject_id=ctx.subject_map.get(str(classification.get("canonical_subject") or "")),
        is_anonymous_source=True,
    )
    if result and result.get("material_id"):
        repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested")
        return "ingested"
    stats.ingest_failures += 1
    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


# --- Обход ----------------------------------------------------------------------

def collect_repos(api: GithubApi, config: dict[str, Any]) -> list[str]:
    """Seed-репозитории + автопоиск по `/search/repositories` без мусора."""
    repos: list[str] = []
    seen: set[str] = set()

    for raw in config.get("seed_repos") or list(DEFAULT_SEED_REPOS):
        full = repo_full_name(str(raw))
        if full and full.lower() not in seen:
            seen.add(full.lower())
            repos.append(full)

    if not bool(config.get("search_repositories", True)):
        return repos

    min_size = int(config.get("min_repo_size_kb", MIN_REPO_SIZE_KB))
    max_found = int(config.get("max_search_repos", 15))
    queries = config.get("search_queries") or list(DEFAULT_SEARCH_QUERIES)
    found = 0
    for query in queries:
        if found >= max_found:
            break
        data = api.get_json(
            f"{GITHUB_API}/search/repositories",
            params={"q": str(query), "sort": "stars", "order": "desc", "per_page": 10},
        )
        for row in (data or {}).get("items") or []:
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
            repos.append(full)
            found += 1
    return repos



def run_github_source(
    settings: Settings, source: dict[str, Any], trigger: str = "schedule"
) -> HarvestStats:
    """Полный прогон студенческого GitHub-архива: дерево → файлы → анонимный `.md`."""
    source_id = int(source["id"])
    config = dict(source.get("config_json") or {})
    stats = HarvestStats()
    run_id = repository.create_run(source_id, trigger)
    status = "ok"
    error_summary: str | None = None
    logger.info("Старт GitHub-сбора #%s (строгая анонимизация студентов)", run_id)
    try:
        ctx = _RunContext(settings, config, source_id=source_id, run_id=run_id)
        budget = max(1, int(settings.max_ingest_per_run))
        cache = load_cache()
        with make_client(settings) as client:
            api = GithubApi(client, settings.tg_github_token)
            repos = collect_repos(api, config)
            logger.info("GitHub-сбор: репозиториев %s, бюджет ингеста %s", len(repos), budget)
            ingested = 0
            for index, full in enumerate(repos, start=1):
                if ingested >= budget:
                    logger.info("Бюджет ингеста исчерпан (%s) — прогон завершён досрочно", budget)
                    break
                owner, _, name = full.partition("/")
                if not owner or not name:
                    continue

                cached = cache.get(full) or {}
                branch = str(cached.get("branch") or "")
                files = cached.get("files")
                if branch and isinstance(files, list):
                    logger.info(
                        "[%s/%s] %s: дерево из кэша (%s файлов)", index, len(repos), full, len(files)
                    )
                else:
                    meta = api.get_json(f"{GITHUB_API}/repos/{full}") or {}
                    branch = str(meta.get("default_branch") or "master")
                    if int(meta.get("size") or 0) < int(
                        config.get("min_repo_size_kb", MIN_REPO_SIZE_KB)
                    ):
                        logger.info(
                            "[%s/%s] %s: репозиторий слишком мал — пропуск",
                            index,
                            len(repos),
                            full,
                        )
                        cache[full] = {"branch": branch, "files": [], "checked_at": time.time()}
                        save_cache(cache)
                        continue
                    tree_data = api.get_json(
                        f"{GITHUB_API}/repos/{full}/git/trees/{branch}",
                        params={"recursive": "1"},
                    ) or {}
                    files = select_files(tree_data.get("tree") or [], config)
                    cache[full] = {
                        "branch": branch,
                        "files": files,
                        "checked_at": time.time(),
                    }
                    save_cache(cache)
                    logger.info(
                        "[%s/%s] %s: файлов к обработке %s", index, len(repos), full, len(files)
                    )
                stats.pages_changed += 1
                for item in files:
                    if ingested >= budget:
                        break
                    outcome = _process_file(ctx, client, item, owner, name, branch, stats)
                    if outcome == "ingested":
                        ingested += 1
                    # Вежливая пауза к raw.githubusercontent.com.
                    time.sleep(1.0)
                logger.info("[%s/%s] %s: всего залито %s файлов", index, len(repos), full, ingested)

    except Exception as exc:  # noqa: BLE001 — источник не должен ронять ночь/сбор
        logger.exception("GitHub-сбор источника %s упал", source_id)
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {stats.ingest_failures}"

    repository.finish_run(run_id, status=status, **stats.as_dict(), error_summary=error_summary)
    repository.update_source_state(
        source_id, status=status, error=error_summary, clear_request=(trigger == "manual")
    )
    logger.info(
        "GitHub-сбор #%s завершён: status=%s, файлов=%s, создано=%s, пропущено=%s",
        run_id,
        status,
        stats.pages_scanned,
        stats.items_created,
        stats.items_skipped,
    )
    return stats

