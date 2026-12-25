"""Обход одного источника: frontier, лимиты, дедупликация и обработка файлов."""
from __future__ import annotations

import hashlib
import io
import re
from collections import deque
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import censorship
from . import repository
from . import privacy
from . import material_naming
from . import photo_marking
from .pipeline import censor_gate
from .adapters import create_adapter
from .ai.classifier import SubjectMatcher, classify_material
from .ai.client import DeepSeekJSON
from .ai.material_type_hint import infer_type_from_title
from .extract.attachments import FileTooLarge, UnsupportedAttachment, download_attachment
from .extract.html_to_markdown import content_hash, extract_text
from .extract.image_dedup import PerceptualIndex, dhash_from_bytes
from .extract.image_filters import collect_image_links, has_edu_marker
from .extract.image_utils import image_problem
from .extract.links import collect_links
from .extract.page_grouping import group_images_by_page
from .extract.urls import canonicalize_url
from .fetching import RobotsCache, fetch_page, fetch_sitemap_urls, make_client
from .logging_setup import get_logger
from .site_filter import url_denied, url_priority
from .pipeline.articles import save_article
from .pipeline.reviews import save_reviews, save_teachers
from .ratelimit import RateLimiter
from .settings import Settings
from .tg.signals import looks_like_edu_text
from .tg.merge import photos_to_pdf

logger = get_logger("crawler")

MAX_INGEST_FAILURES = 3

#: Вежливая задержка для источников с `respect_robots: false` (сек): сайт
#: доверенный и публичный, но залпом его обходить нельзя.
POLITE_DELAY_MIN = 2.0
POLITE_DELAY_MAX = 2.5

#: «Анти-мусор» для mai.ru / files.mai.ru: административные документы в
#: библиотеку не нужны, а `max_pages` на них тратится.
ADMIN_DOCUMENT_MARKERS = (
    "приказ",
    "объявлен",
    "договор",
    "положени",
    "устав",
    "лиценз",
    "анкета",
    "согласие",
    "бланк_заявлен",
    "бланк заявлен",
    "расписание_звонков",
    "расписание звонков",
    "конкурс_ппс",
    "конкурс ппс",
    "вакансии",
)
#: Домены, к которым применяется «анти-мусор» (официальные разделы МАИ).
ADMIN_FILTER_DOMAINS = ("mai.ru", "files.mai.ru")
#: Страницы сайтов, где картинки — реклама/новости/приёмная/логотипы, а не материал.
WEB_PHOTO_PAGE_NOISE_RE = re.compile(
    r"(?:priem\.|pre\.|predunivers|mailogo|/news|/novost|anons|abitur|shkol"
    r"|handbook|dictionary|/info/|/logo|/brand)",
    re.IGNORECASE,
)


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
        # Справочники для явной привязки материала к дереву знаний (без догадок в backend).
        self.institute_map = repository.institute_ids_by_number()
        # Фолбэк: институт по кафедре предмета (когда ИИ дал предмет, но не институт).
        self.subject_institute_map = repository.subject_institute_ids()
        self.subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
        self.limiter = RateLimiter(settings.delay_min, settings.delay_max)
        # robots.txt проверяется и для файлов (см. `_file_allowed`).
        # `respect_robots: false` — только для доверенных публичных учебных разделов МАИ
        # (files.mai.ru отдаёт `Disallow: /`, но методички кафедр — открытые).
        self.respect_robots = bool((self.source.get("config_json") or {}).get("respect_robots", True))
        self.anonymize_student = privacy.is_anonymous_source(self.source)
        self.skip_admin_documents = bool(
            (self.source.get("config_json") or {}).get("skip_admin_documents", True)
        )
        self.default_institute_id = _default_institute_id(self.source)
        self.robots = robots
        self.ignored_robot_paths = [
            str(p) for p in (self.source.get("config_json") or {}).get("robots_ignore_paths") or []
        ]
        self.ingested = 0
        # Перцептивный дедуп фото: один индекс на прогон (сохраняется в конце).
        self.image_phash: PerceptualIndex | None = None

    def resolve_institute_id(self, classification: dict[str, Any]) -> int | None:
        """`institute_id`: явный номер института от ИИ, иначе — по кафедре предмета."""
        institute_id = self.institute_map.get(classification.get("institute_number") or 0)
        if institute_id:
            return institute_id
        fallback = self.subject_institute_map.get(str(classification.get("canonical_subject") or ""))
        return fallback or self.default_institute_id


def _default_institute_id(source: dict[str, Any]) -> int | None:
    """`default_institute_id` (PK) источника или номер института из `config_json.default_institute` (1..12, 14)."""
    config = source.get("config_json") or {}
    by_number = repository.institute_ids_by_number()
    raw_pk = source.get("default_institute_id")
    if raw_pk is not None and raw_pk != "":
        try:
            pk = int(raw_pk)
        except (TypeError, ValueError):
            return None
        valid_pks = set(by_number.values())
        return pk if pk in valid_pks else None
    raw_num = config.get("default_institute")
    if raw_num is None or raw_num == "":
        return None
    try:
        number = int(raw_num)
    except (TypeError, ValueError):
        return None
    return by_number.get(number)


def is_admin_document(url: str, anchor_text: str = "") -> bool:
    """Административный документ МАИ (приказ, положение, бланк…) — не учебный материал."""
    from urllib.parse import urlsplit as _urlsplit

    host = (_urlsplit(url).netloc or "").lower()
    if not any(host == domain or host.endswith("." + domain) for domain in ADMIN_FILTER_DOMAINS):
        return False
    haystack = f"{url} {anchor_text}".lower().replace("%20", " ")
    return any(marker in haystack for marker in ADMIN_DOCUMENT_MARKERS)


def _file_allowed(ctx: CrawlContext, url: str) -> bool:
    """Разрешено ли скачивание файла.

    `robots.txt` — правило хоста: `files.mai.ru` отдаёт `Disallow: /`, поэтому его
    файлы не качаем. Осознанные исключения:
    * `config_json.robots_ignore_paths: ["/site/unit/control/"]` — по префиксу пути;
    * `config_json.respect_robots: false` — только для доверенных публичных учебных
      разделов МАИ (задержка при этом поднимается до ≥ 2 с).
    """
    if not getattr(ctx, "respect_robots", True):
        return True
    if ctx.robots is None:
        return True
    path = urlsplit(url).path or "/"
    if any(pattern and path.startswith(pattern) for pattern in ctx.ignored_robot_paths):
        logger.info("robots.txt проигнорирован по конфигу источника: %s", url)
        return True
    if ctx.robots.allowed(url):
        return True
    logger.info("robots.txt запрещает скачивание файла %s — пропуск", url)
    return False


def _handle_file(ctx: CrawlContext, client, candidate, page, page_markdown: str) -> None:
    """Жёсткие фильтры → классификация ИИ → очередь → (авто)ингест."""
    settings = ctx.settings
    if ctx.skip_admin_documents and is_admin_document(candidate.url, candidate.anchor_text):
        ctx.stats.items_skipped += 1
        logger.info("административный документ пропущен: %s", candidate.url)
        return
    if not _file_allowed(ctx, candidate.url):
        ctx.stats.items_skipped += 1
        return
    # W0-02b (P1-23): предфильтр до HTTP-скачивания вложения.
    pre_verdict = censorship.check_parts(
        candidate.anchor_text,
        getattr(candidate, "title", ""),
        candidate.filename,
        getattr(page, "title", ""),
    )
    if censor_gate.is_hard_or_profanity(pre_verdict):
        category, _fragment = censor_gate.verdict_detail(pre_verdict)
        ctx.stats.items_skipped += 1
        logger.info("Цензура: пропуск вложения до скачивания %s (%s)", candidate.url, category)
        return
    try:
        with download_attachment(client, candidate.url, settings) as downloaded:
            if repository.find_existing_file(downloaded.sha256, downloaded.md5):
                ctx.stats.items_skipped += 1
                return
            if repository.find_queue_by_sha(downloaded.sha256):
                ctx.stats.items_skipped += 1
                return

            # W0-02b (P1-23): проверка текстового превью файла до LLM/ингеста.
            preview = censor_gate.extract_text_preview(
                downloaded.tmp,
                filename=downloaded.filename,
                mime=downloaded.mime,
            )
            body_verdict = censorship.check_parts(downloaded.filename, preview)
            if censor_gate.is_hard_or_profanity(body_verdict):
                category, _fragment = censor_gate.verdict_detail(body_verdict)
                safe_name = (
                    privacy.sanitize_filename(downloaded.filename)
                    if ctx.anonymize_student
                    else downloaded.filename
                )
                safe_title = (
                    privacy.sanitize_title(candidate.anchor_text or downloaded.filename)
                    if ctx.anonymize_student
                    else (candidate.anchor_text or downloaded.filename)
                )
                repository.insert_queue_item(
                    {
                        "source_id": ctx.source_id,
                        "run_id": ctx.run_id,
                        "item_kind": "material",
                        "url": candidate.page_url[:1000],
                        "file_url": downloaded.url[:1000],
                        "filename": safe_name[:300],
                        "mime_type": downloaded.mime[:120],
                        "file_size": downloaded.size,
                        "file_sha256": downloaded.sha256,
                        "file_md5": downloaded.md5,
                        "title": safe_title[:300],
                        "payload_json": {
                            "page_url": candidate.page_url,
                            "anchor_text": candidate.anchor_text,
                            "censored": True,
                            "category": category,
                        },
                        "ai_classification": {
                            "is_educational": False,
                            "censored": category,
                            "auto_approve": False,
                            "confidence": 0.0,
                        },
                        "ai_confidence": 0.0,
                        "moderation_status": "rejected",
                        "moderation_note": f"censored:{category}"[:500],
                    }
                )
                ctx.stats.items_skipped += 1
                logger.info("Цензура: отклонён файл %s (%s)", downloaded.url, category)
                return

            classification = classify_material(
                ctx.ai,
                settings,
                ctx.matcher,
                url=downloaded.url,
                page_title=page.title,
                anchor_text=candidate.anchor_text,
                filename=downloaded.filename,
                mime=downloaded.mime,
                size_bytes=downloaded.size,
                page_markdown=page_markdown,
            )

            # Публичные поля: для студенческого источника имя/заголовок/описание очищаются.
            title_value = classification["clean_title"] or "Учебный материал"
            filename_value = downloaded.filename
            description_value = f"Автоматически собрано: {candidate.page_url}"
            if ctx.anonymize_student:
                title_value = privacy.sanitize_title(title_value) or "Учебный материал"
                filename_value = privacy.sanitize_filename(filename_value)
                description_value = privacy.neutral_description()

            # Авто-нейминг (Фаза 7D-1): «Учебный материал» → «Лабораторная работа · Информатика (PDF)».
            title_value, description_value = material_naming.clean_material_fields(
                title=title_value,
                description=description_value,
                discipline=str(classification.get("canonical_subject") or ""),
                material_type=str(classification.get("db_type") or "other"),
                filename=filename_value,
                course=classification.get("course"),
            )

            fields_verdict = censorship.check_parts(title_value, filename_value)
            if censor_gate.is_hard_or_profanity(fields_verdict):
                category, _fragment = censor_gate.verdict_detail(fields_verdict)
                classification["is_educational"] = False
                classification["auto_approve"] = False
                classification["censored"] = category
                moderation_status = "rejected"
                note = f"censored:{category}"[:500]
            elif (
                censor_gate.has_spam_links(body_verdict)
                or censor_gate.has_spam_links(fields_verdict)
                or censor_gate.has_spam_links(pre_verdict)
            ):
                classification["auto_approve"] = False
                classification["censored_pending"] = "spam_links"
                if not classification["is_educational"]:
                    moderation_status = "rejected"
                    note = "AI: не учебный материал"
                else:
                    moderation_status = "pending"
                    note = "censored:spam_links (требуется проверка)"
            elif not classification["is_educational"]:
                moderation_status = "rejected"
                note = "AI: не учебный материал"
            elif classification["auto_approve"]:
                moderation_status = "approved"
                note = f"AI auto-approve ({classification['confidence']:.2f})"
            else:
                moderation_status = "pending"
                note = f"AI confidence {classification['confidence']:.2f} < порога"

            item_id = repository.insert_queue_item(
                {
                    "source_id": ctx.source_id,
                    "run_id": ctx.run_id,
                    "item_kind": "material",
                    "url": candidate.page_url[:1000],
                    "file_url": downloaded.url[:1000],
                    "filename": filename_value[:300],
                    "mime_type": downloaded.mime[:120],
                    "file_size": downloaded.size,
                    "file_sha256": downloaded.sha256,
                    "file_md5": downloaded.md5,
                    "title": title_value[:300],
                    "payload_json": {
                        "page_url": candidate.page_url,
                        "anchor_text": candidate.anchor_text,
                        "material_type": classification["material_type"],
                    },
                    "ai_classification": classification,
                    "ai_confidence": classification["confidence"],
                    "moderation_status": moderation_status,
                    "moderation_note": note,
                }
            )
            if item_id is None:
                ctx.stats.items_skipped += 1
                return
            ctx.stats.items_created += 1

            if moderation_status == "approved" and ctx.ingested < settings.max_ingest_per_run:
                import time as _time
                from .pipeline.materials import ingest_file, wait_for_worker_slot

                if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
                    ctx.stats.budget_yield = True
                    return
                # Не заливаем залпом: ждём, пока `worker` разгребёт индексацию.
                wait_for_worker_slot(settings, deadline=ctx.deadline)
                if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
                    ctx.stats.budget_yield = True
                    return
                result = ingest_file(
                    settings,
                    fileobj=downloaded.tmp,
                    filename=filename_value,
                    mime=downloaded.mime,
                    title=title_value,
                    description=description_value,
                    discipline=classification["canonical_subject"],
                    institute=(
                        f"Институт №{classification['institute_number']}"
                        if classification.get("institute_number")
                        else ""
                    ),
                    course=classification.get("course"),
                    teacher=classification.get("teacher_name") or "",
                    db_type=classification["db_type"],
                    source_url="" if ctx.anonymize_student else downloaded.url,
                    sha256=downloaded.sha256,
                    institute_id=ctx.resolve_institute_id(classification),
                    subject_id=ctx.subject_map.get(str(classification.get("canonical_subject") or "")),
                    is_anonymous_source=ctx.anonymize_student,
                )
                if result and result.get("material_id"):
                    repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested")
                    ctx.ingested += 1
                elif censor_gate.is_censored_result(result):
                    reason = str(result.get("reason") or "censored")[:500]
                    ctx.stats.items_skipped += 1
                    try:
                        repository.set_moderation_status(int(item_id), "rejected", reason)
                    except AttributeError:
                        repository.mark_item_ingested(int(item_id), None, reason)
                else:
                    ctx.stats.ingest_failures += 1
                    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    except (FileTooLarge, UnsupportedAttachment) as exc:
        ctx.stats.items_skipped += 1
        logger.debug("Файл отклонён %s: %s", candidate.url, exc)
    except Exception as exc:  # noqa: BLE001 — один файл не должен ломать обход
        ctx.stats.items_skipped += 1
        logger.warning("Ошибка обработки файла %s: %s", candidate.url, exc)


def _handle_page_images(
    ctx: CrawlContext,
    client,
    page,
    page_markdown: str,
    config: dict[str, Any] | None = None,
) -> None:
    """Учебные изображения страницы → один многостраничный PDF-материал.

    Вызывается и для неизменённых страниц (иначе повторный проход не увидел бы
    фото, добавленные раньше). Антишум — в `collect_image_links` (логотипы,
    иконки, баннеры, мелкие превью) + проверка разрешения после скачивания.
    """
    settings = ctx.settings
    config = config or {}
    if not bool(config.get("collect_images", True)):
        return
    if ctx.ingested >= settings.max_ingest_per_run:
        return
    if WEB_PHOTO_PAGE_NOISE_RE.search(page.final_url):
        return
    urls = collect_image_links(page.soup, page.final_url)
    if not urls:
        return
    groups = group_images_by_page(
        page.final_url, urls, max_pages=settings.web_max_images_per_page
    )
    if ctx.image_phash is None:
        try:
            ctx.image_phash = PerceptualIndex(
                settings.image_hash_path, max_distance=settings.image_phash_distance
            )
        except Exception as exc:  # noqa: BLE001 — без индекса дедуп по sha256
            logger.warning("dHash-индекс недоступен: %s", exc)
            ctx.image_phash = None

    for group in groups:
        import time as _time

        if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
            ctx.stats.budget_yield = True
            return
        if ctx.ingested >= settings.max_ingest_per_run:
            return
        # Картинки принимаем только при учебном маркере в URL/именах файлов:
        # главные страницы и «учебные материалы» в заголовке — ещё не конспект.
        if not has_edu_marker(" ".join(group.paths) + " " + page.final_url):
            logger.info("skipped_images_no_edu_context: %s", page.final_url)
            continue
        pages: list[bytes] = []
        page_urls: list[str] = []
        for url in group.paths:
            if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
                ctx.stats.budget_yield = True
                return
            try:
                with download_attachment(client, url, settings) as downloaded:
                    if downloaded.size < max(1024, int(settings.image_min_bytes)):
                        ctx.stats.items_skipped += 1
                        continue
                    data = downloaded.tmp.read()
            except (FileTooLarge, UnsupportedAttachment) as exc:
                ctx.stats.items_skipped += 1
                logger.debug("фото отклонено %s: %s", url, exc)
                continue
            except Exception as exc:  # noqa: BLE001 — одна картинка не рвёт страницу
                ctx.stats.items_skipped += 1
                logger.debug("фото недоступно %s: %s", url, exc)
                continue
            _info, problem = image_problem(data, min_side=settings.image_min_side)
            if problem:
                ctx.stats.items_skipped += 1
                logger.info("skipped_image_%s: %s", problem, url)
                continue
            if ctx.image_phash is not None:
                digest = dhash_from_bytes(data)
                if digest is not None and ctx.image_phash.is_duplicate(digest):
                    ctx.stats.items_skipped += 1
                    logger.info("skipped_image_duplicate_phash: %s", url)
                    continue
                ctx.image_phash.add(digest)
            pages.append(data)
            page_urls.append(url)

        if not pages:
            continue
        # Одиночная картинка без учебного контекста — почти всегда оформление.
        if len(pages) == 1 and not looks_like_edu_text(
            page_markdown, min_markers=1, min_chars=200
        ):
            continue

        title_hint = privacy.sanitize_title(page.title or "")[:120] or "Фотоматериал"
        try:
            pdf_bytes = photos_to_pdf(pages, max_pages=len(pages), title=title_hint)
        except Exception as exc:  # noqa: BLE001 — битые страницы
            logger.warning("Не удалось склеить фото страницы %s: %s", page.final_url, exc)
            continue
        # __WEB_PHOTO_TAIL__
        # W5-01 (P2-29): бесплатные правила вместо заглушки `new_subject`/`other`/`auto_approve=True`.
        breadcrumbs = ""
        if getattr(page, "soup", None) is not None:
            crumb_nodes = page.soup.select("nav[aria-label*='bread' i], .breadcrumb, .breadcrumbs, h1")
            breadcrumbs = " ".join(node.get_text(" ", strip=True) for node in crumb_nodes[:4])
        image_names = " ".join(url.rsplit("/", 1)[-1] for url in page_urls)
        free_match = ctx.matcher.match_free(
            title_hint,
            breadcrumbs,
            page.final_url,
            image_names,
            (page_markdown or "")[:1500],
        )
        canonical_subject = str(free_match.get("canonical_subject") or "")
        subject_id = free_match.get("subject_id")
        inferred_db_type = infer_type_from_title(
            f"{title_hint} {breadcrumbs} {image_names}"
        ) or "other"
        _db_to_ru_type = {
            "lecture": "конспект",
            "lab": "лаба",
            "exam": "билеты",
            "test": "контрольная",
            "homework": "дз",
            "coursework": "курсовая",
            "report": "реферат",
            "other": "другое",
        }
        default_inst_id = ctx.default_institute_id
        inferred_inst_number = None
        if default_inst_id:
            for num, pk in ctx.institute_map.items():
                if pk == default_inst_id:
                    inferred_inst_number = num
                    break
        classification = {
            "is_educational": True,
            "confidence": float(free_match.get("confidence") or 0.5),
            "material_type": _db_to_ru_type.get(inferred_db_type, "другое"),
            "db_type": inferred_db_type,
            "canonical_subject": canonical_subject,
            "subject_id": subject_id,
            "clean_title": title_hint,
            "auto_approve": False,
            "course": None,
            "institute_number": inferred_inst_number,
            "teacher_name": "",
        }
        # Фото-PDF со страниц всегда проходят обязательный Vision-гейт в карантине backend.
        moderation_status = "pending"
        note = "web photo PDF: queued for quarantine Vision gate"

        title_value = str(classification.get("clean_title") or title_hint)
        description_value = f"Автоматически собрано: {page.final_url}"
        if ctx.anonymize_student:
            title_value = privacy.sanitize_title(title_value) or "Фотоматериал"
            description_value = privacy.neutral_description()
        title_value, description_value = material_naming.clean_material_fields(
            title=title_value,
            description=description_value,
            discipline=str(classification.get("canonical_subject") or ""),
            material_type=str(classification.get("db_type") or "other"),
            filename=f"photo-{group.part}.pdf",
            course=classification.get("course"),
        )
        title_value = photo_marking.mark_title(
            title_value,
            len(pages),
            part=group.part if group.parts > 1 else 0,
        )
        img_verdict = censorship.check_parts(getattr(page, "title", ""), title_value)
        if censor_gate.is_hard_or_profanity(img_verdict):
            category, _fragment = censor_gate.verdict_detail(img_verdict)
            ctx.stats.items_skipped += 1
            logger.info("Цензура: пропуск фото со страницы %s (%s)", page.final_url, category)
            continue
        description_value = photo_marking.ensure_description(
            description_value, len(pages), ocr=True
        )
        slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
        slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
        filename_value = f"{slug or 'Фотоматериал'}.pdf"
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

        item_id = repository.insert_queue_item(
            {
                "source_id": ctx.source_id,
                "run_id": ctx.run_id,
                "item_kind": "material",
                "url": page.final_url[:1000],
                "file_url": (page_urls[0] if page_urls else page.final_url)[:1000],
                "filename": filename_value[:300],
                "mime_type": "application/pdf",
                "file_size": len(pdf_bytes),
                "file_sha256": pdf_sha,
                "file_md5": hashlib.md5(pdf_bytes).hexdigest(),
                "title": title_value[:300],
                "payload_json": {
                    "page_url": page.final_url,
                    "material_kind": "photo",
                    "page_count": len(pages),
                    "image_urls": page_urls[:50],
                    "material_type": classification.get("material_type"),
                },
                "ai_classification": classification,
                "ai_confidence": classification.get("confidence"),
                "moderation_status": moderation_status,
                "moderation_note": note,
            }
        )
        if item_id is None:
            ctx.stats.items_skipped += 1
            continue
        ctx.stats.items_created += 1

        # W5-01 (P2-29): отправляем web photo PDF в quarantine-raw/ с тегом photo-material,
        # чтобы backend прогнал BinarySanitizer + обязательный Vision-гейт в pending.
        if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
            ctx.stats.budget_yield = True
            return
        from .pipeline.materials import ingest_file, wait_for_worker_slot

        wait_for_worker_slot(settings, deadline=ctx.deadline)
        if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
            ctx.stats.budget_yield = True
            return
        result = ingest_file(
            settings,
            fileobj=io.BytesIO(pdf_bytes),
            filename=filename_value,
            mime="application/pdf",
            title=title_value,
            description=description_value,
            discipline=canonical_subject,
            institute=(
                f"Институт №{classification['institute_number']}"
                if classification.get("institute_number")
                else ""
            ),
            course=classification.get("course"),
            teacher=str(classification.get("teacher_name") or ""),
            db_type=str(classification.get("db_type") or "other"),
            source_url="" if ctx.anonymize_student else page.final_url[:1000],
            sha256=pdf_sha,
            institute_id=ctx.resolve_institute_id(classification),
            subject_id=subject_id or ctx.subject_map.get(canonical_subject),
            is_anonymous_source=ctx.anonymize_student,
            tags=photo_marking.photo_tags(len(pages), kind="photo"),
            quarantine_raw=True,
        )
        if result and result.get("material_id"):
            repository.mark_item_ingested(
                int(item_id), int(result["material_id"]), "ingested (photo)"
            )
            ctx.ingested += 1
        elif censor_gate.is_censored_result(result):
            reason = str(result.get("reason") or "censored")[:500]
            ctx.stats.items_skipped += 1
            try:
                repository.set_moderation_status(int(item_id), "rejected", reason)
            except AttributeError:
                repository.mark_item_ingested(int(item_id), None, reason)
        else:
            ctx.stats.ingest_failures += 1
            repository.mark_item_ingested(int(item_id), None, "ingest failed")


def enqueue_frontier(
    frontier: deque[tuple[str, int]], url: str, depth: int
) -> None:
    """Пакет D: учебные разделы (`/study/`, `/labs/`, …) обходятся первыми."""
    if url_priority(url) > 0:
        frontier.appendleft((url, depth))
    else:
        frontier.append((url, depth))


def _enqueue_links(
    adapter,
    page,
    frontier: deque[tuple[str, int]],
    seen_urls: set[str],
    depth: int,
    max_depth: int,
) -> int:
    """Кладёт в очередь ссылки страницы (в т.ч. когда контент не изменился).

    Нужен для двухуровневого обхода: даже если список преподавателей не менялся
    по хэшу, на нём могли появиться новые карточки — без этого шага
    инкрементальный сбор «слепнет» после первого прогона.

    Пакет D: мусорные разделы (`/news/`, `/priem/`, `/login`, …) отсекаются ДО
    загрузки; учебные разделы получают приоритет.
    """
    if depth + 1 > max_depth:
        return 0
    added = 0
    for link, _text in collect_links(page.soup, page.final_url):
        if link in seen_urls or not adapter.should_follow(link) or url_denied(link):
            continue
        seen_urls.add(link)
        enqueue_frontier(frontier, link, depth + 1)
        added += 1
    return added


def ingest_approved(ctx: CrawlContext, client) -> int:
    """Отправляет в библиотеку ранее одобренные элементы (в т.ч. одобренные вручную)."""
    from .ai.classifier import is_trusted_domain
    from .fetching import make_client
    from .pipeline.materials import ingest_file

    budget = max(0, ctx.settings.max_ingest_per_run - ctx.ingested)
    if budget <= 0:
        return 0

    items = repository.approved_items(limit=budget)
    done = 0
    for item in items:
        file_url = item.get("file_url")
        if not file_url:
            continue
        if ctx.skip_admin_documents and is_admin_document(file_url):
            repository.mark_item_ingested(
                int(item["id"]), None, "административный документ — пропуск"
            )
            continue
        if not _file_allowed(ctx, file_url):
            repository.mark_item_ingested(
                int(item["id"]), None, "robots.txt запрещает скачивание"
            )
            continue

        # Файл мог быть найден другим источником: у mai.ru цепочка Минцифры —
        # Пакет E: объединённый CA-бандл (`certifi` + Russian Trusted CA) уже
        # в `make_client`, поэтому проверка TLS остаётся включённой.
        findings = item.get("ai_classification") or {}
        temp_client = None
        download_client = client
        if is_trusted_domain(file_url, ctx.settings.trusted_domains):
            temp_client = make_client(ctx.settings)
            download_client = temp_client

        try:
            with download_attachment(download_client, file_url, ctx.settings) as downloaded:
                from .pipeline.materials import ingest_file, wait_for_worker_slot

                title_value = item.get("title") or downloaded.filename
                filename_value = item.get("filename") or downloaded.filename
                description_value = f"Автоматически собрано: {item.get('url') or downloaded.url}"
                if ctx.anonymize_student:
                    title_value = privacy.sanitize_title(title_value) or "Учебный материал"
                    filename_value = privacy.sanitize_filename(filename_value)
                    description_value = privacy.neutral_description()

                # Авто-нейминг (Фаза 7D-1): безликий заголовок не уходит в библиотеку.
                title_value, description_value = material_naming.clean_material_fields(
                    title=title_value,
                    description=description_value,
                    discipline=str(findings.get("canonical_subject") or ""),
                    material_type=str(findings.get("db_type") or "other"),
                    filename=filename_value,
                    course=findings.get("course"),
                )
                # W0-02b (P1-23): повторная проверка перед ingest одобренного элемента.
                override = findings.get("manual_override")
                has_manual_override = (
                    bool(override)
                    if isinstance(override, bool)
                    else bool(
                        isinstance(override, dict)
                        and any(v not in (None, "") for v in override.values())
                    )
                )
                preview = censor_gate.extract_text_preview(
                    downloaded.tmp,
                    filename=filename_value,
                    mime=item.get("mime_type") or downloaded.mime,
                )
                approved_verdict = censorship.check_parts(title_value, filename_value, preview)
                if approved_verdict.hard_blocked or (
                    censorship.PROFANITY_CATEGORY in approved_verdict.categories
                    and not has_manual_override
                ):
                    category, _fragment = censor_gate.verdict_detail(approved_verdict)
                    reason = f"censored:{category}"[:500]
                    try:
                        repository.set_moderation_status(int(item["id"]), "rejected", reason)
                    except AttributeError:
                        repository.mark_item_ingested(int(item["id"]), None, reason)
                    ctx.stats.items_skipped += 1
                    logger.info("Цензура: отклонён approved-элемент %s (%s)", item.get("id"), category)
                    continue

                wait_for_worker_slot(ctx.settings)
                result = ingest_file(
                    ctx.settings,
                    fileobj=downloaded.tmp,
                    filename=filename_value,
                    mime=item.get("mime_type") or downloaded.mime,
                    title=title_value,
                    description=description_value,
                    discipline=str(findings.get("canonical_subject") or ""),
                    institute=(
                        f"Институт №{findings['institute_number']}"
                        if findings.get("institute_number")
                        else ""
                    ),
                    course=findings.get("course"),
                    teacher=str(findings.get("teacher_name") or ""),
                    db_type=str(findings.get("db_type") or "other"),
                    source_url="" if ctx.anonymize_student else (item.get("url") or downloaded.url),
                    sha256=downloaded.sha256,
                    institute_id=ctx.resolve_institute_id(findings),
                    subject_id=ctx.subject_map.get(str(findings.get("canonical_subject") or "")),
                    is_anonymous_source=ctx.anonymize_student,
                )
        except (FileTooLarge, UnsupportedAttachment) as exc:
            repository.mark_item_ingested(int(item["id"]), None, f"download failed: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ошибка ингеста элемента %s: %s", item.get("id"), exc)
            continue
        finally:
            if temp_client is not None:
                temp_client.close()

        if result and result.get("material_id"):
            repository.mark_item_ingested(int(item["id"]), int(result["material_id"]), "ingested")
            done += 1
        elif censor_gate.is_censored_result(result):
            reason = str(result.get("reason") or "censored")[:500]
            ctx.stats.items_skipped += 1
            try:
                repository.set_moderation_status(int(item["id"]), "rejected", reason)
            except AttributeError:
                repository.mark_item_ingested(int(item["id"]), None, reason)
        else:
            ctx.stats.ingest_failures += 1
            repository.mark_item_ingested(int(item["id"]), None, "ingest failed")
    return done


def run_source(
    settings: Settings,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    deadline: float | None = None,
) -> RunStats:
    """Полный обход одного источника с записью в crawl_runs/crawled_pages."""
    import time as _time

    if str(source.get("source_type") or "") == "telegram":
        # Фаза 3: Telegram-каналы обслуживает tg_collector (Telethon), а не HTTP-краулер.
        logger.warning(
            "Источник %s — telegram: HTTP-обход запрещён, используйте tg_collector",
            source.get("id"),
        )
        return RunStats()

    # Фаза 6: студенческие GitHub-архивы собираются отдельным адаптером (API, не HTML).
    if str(source.get("adapter_name") or "").strip().lower() == "github_mai":
        from .adapters.github_mai import run_github_source

        return run_github_source(settings, source, trigger=trigger, deadline=deadline)

    # Пакет H: публичные папки Я.Диска (адаптер `yandex_disk`, публичный cloud-api).
    if str(source.get("adapter_name") or "").strip().lower() == "yandex_disk":
        from .adapters.yandex_disk import run_yandex_source

        return run_yandex_source(settings, source, trigger=trigger)

    source_id = int(source["id"])
    run_id = repository.create_run(source_id, trigger)
    ctx = CrawlContext(settings, source, run_id, deadline=deadline)
    adapter = create_adapter(source, settings)

    if not ctx.respect_robots:
        # Доверенный публичный раздел МАИ: robots игнорируем, но держим паузу ≥ 2 c.
        ctx.limiter = RateLimiter(
            max(settings.delay_min, POLITE_DELAY_MIN), max(settings.delay_max, POLITE_DELAY_MAX)
        )
        logger.info(
            "Источник %s: respect_robots=false, задержка %.1f–%.1f c",
            source_id,
            ctx.limiter.min_delay,
            ctx.limiter.max_delay,
        )

    max_pages = max(1, min(int(source.get("max_pages") or settings.max_pages_default), 5000))
    max_depth = int(adapter.config.get("max_depth", settings.max_depth_default))

    status = "ok"
    error_summary: str | None = None
    seen_urls: set[str] = set()
    # Один dHash-индекс на прогон: фото, найденное на одной странице, не
    # повторится на другой/при следующем проходе.
    try:
        ctx.image_phash = PerceptualIndex(
            settings.image_hash_path, max_distance=settings.image_phash_distance
        )
    except Exception as exc:  # noqa: BLE001 — дедуп по sha256 продолжит работать
        logger.warning("dHash-индекс недоступен: %s", exc)
        ctx.image_phash = None

    logger.info(
        "Старт обхода #%s '%s' (adapter=%s, max_pages=%s)",
        run_id,
        source.get("name"),
        adapter.name,
        max_pages,
    )

    try:
        requested_verify = adapter.config.get("verify_ssl", settings.verify_ssl)
        if requested_verify is False:
            if bool(getattr(settings, "allow_insecure_tls", False)):
                logger.warning(
                    "Источник %s: TLS-проверка отключена (config_json.verify_ssl=false, SCRAPER_ALLOW_INSECURE_TLS=true)",
                    source.get("name"),
                )
                verify_ssl = False
            else:
                logger.warning(
                    "Источник %s: config_json.verify_ssl=false проигнорирован (SCRAPER_ALLOW_INSECURE_TLS=false); используем проверку TLS",
                    source.get("name"),
                )
                verify_ssl = bool(settings.verify_ssl)
        else:
            verify_ssl = bool(requested_verify)
        with make_client(settings, verify=verify_ssl) as client:
            if ctx.respect_robots:
                robots = RobotsCache(
            client,
            settings.user_agent,
            allow_local=bool(getattr(settings, "allow_local_domains", False)),
        )
            else:
                robots = None
            ctx.robots = robots
            frontier: deque[tuple[str, int]] = deque()

            # Некоторые сайты (institutes.mai.ru) отдают разный контент для `/p` и `/p/`.
            keep_slash = bool(adapter.config.get("keep_trailing_slash"))
            for seed in adapter.seed_urls():
                canonical = canonicalize_url(
                    seed, source["base_url"], keep_trailing_slash=keep_slash
                )
                if canonical and canonical not in seen_urls and not url_denied(canonical):
                    seen_urls.add(canonical)
                    enqueue_frontier(frontier, canonical, 0)

            # Пакет D: sitemap.xml (если есть) → страницы-кандидаты в пределах домена.
            if bool(adapter.config.get("use_sitemap", True)) and max_depth >= 1:
                try:
                    sitemap_urls = fetch_sitemap_urls(
                        client,
                        str(source.get("base_url") or ""),
                        settings,
                        limit=min(max_pages, 200),
                    )
                except Exception as exc:  # noqa: BLE001 — sitemap не обязателен
                    logger.debug("sitemap недоступен: %s", exc)
                    sitemap_urls = []
                for link in sitemap_urls:
                    canonical = canonicalize_url(link, source["base_url"])
                    if (
                        canonical
                        and canonical not in seen_urls
                        and not url_denied(canonical)
                        and adapter.should_follow(canonical)
                    ):
                        seen_urls.add(canonical)
                        enqueue_frontier(frontier, canonical, 1)
                if sitemap_urls:
                    logger.info("sitemap.xml: добавлено в очередь %s страниц", len(sitemap_urls))

            while frontier and ctx.stats.pages_scanned < max_pages:
                if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
                    ctx.stats.budget_yield = True
                    logger.info(
                        "Обход #%s: бюджет времени исчерпан — уступаю тик (просмотрено %s стр.)",
                        run_id,
                        ctx.stats.pages_scanned,
                    )
                    break
                url, depth = frontier.popleft()
                ctx.stats.pages_scanned += 1
                ctx.limiter.wait(url)

                if robots is not None and not robots.allowed(url):
                    ctx.stats.items_skipped += 1
                    logger.info("robots.txt запрещает обход %s", url)
                    continue

                previous = repository.get_page(url)
                page = fetch_page(
                    client,
                    url,
                    settings,
                    etag=(previous or {}).get("etag"),
                    last_modified=(previous or {}).get("last_modified"),
                )
                if page is None:
                    continue

                # Пакет D: условные запросы — 304 Not Modified: страница не
                # изменилась, не перекачиваем и не парсим её заново.
                if page.status == 304:
                    ctx.stats.items_skipped += 1
                    repository.upsert_page(
                        source_id=source_id,
                        url=url,
                        title=(previous or {}).get("title"),
                        content_hash=(previous or {}).get("content_hash"),
                        etag=(previous or {}).get("etag"),
                        last_modified=(previous or {}).get("last_modified"),
                        http_status=304,
                    )
                    continue

                if page.status in (404, 410):
                    repository.upsert_page(
                        source_id=source_id,
                        url=url,
                        title=None,
                        content_hash=None,
                        etag=None,
                        last_modified=None,
                        http_status=page.status,
                    )
                    continue

                title, markdown = extract_text(page.html)
                digest = content_hash(markdown)

                if previous and previous.get("content_hash") == digest:
                    ctx.stats.items_skipped += 1
                    # Контент не изменился, но фото на странице могли быть
                    # добавлены раньше (до Фазы 13) — добираем их и сейчас.
                    _handle_page_images(ctx, client, page, markdown, adapter.config)
                    # Новые карточки/страницы могли появиться.
                    _enqueue_links(adapter, page, frontier, seen_urls, depth, max_depth)
                    repository.upsert_page(
                        source_id=source_id,
                        url=url,
                        title=title,
                        content_hash=digest,
                        etag=(page.headers or {}).get("etag"),
                        last_modified=(page.headers or {}).get("last-modified"),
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
                    if ctx.deadline is not None and _time.monotonic() >= ctx.deadline:
                        ctx.stats.budget_yield = True
                        break
                    _handle_file(ctx, client, candidate, page, markdown)
                if not ctx.stats.budget_yield:
                    _handle_page_images(ctx, client, page, markdown, adapter.config)

                for link, _index in parsed.links:
                    canonical = canonicalize_url(link, page.final_url)
                    if not canonical or canonical in seen_urls:
                        continue
                    if depth + 1 > max_depth:
                        continue
                    if not adapter.should_follow(canonical) or url_denied(canonical):
                        continue
                    seen_urls.add(canonical)
                    enqueue_frontier(frontier, canonical, depth + 1)

                # Пакет D: telegra.ph / sites.google.com / Notion / папки облаков
                # со страницы сайта → единая очередь находок (best-effort).
                if bool(adapter.config.get("discover_external_links", True)):
                    try:
                        from . import discovery

                        discovery.propose_external_links(
                            page.html or "",
                            discovered_from=f"site:{source_id}",
                            max_candidates=3,
                        )
                    except Exception as exc:  # noqa: BLE001 — очередь находок не рвёт обход
                        logger.debug("propose_external_links недоступен: %s", exc)

                repository.upsert_page(
                    source_id=source_id,
                    url=url,
                    title=title,
                    content_hash=digest,
                    etag=(page.headers or {}).get("etag"),
                    last_modified=(page.headers or {}).get("last-modified"),
                    http_status=page.status,
                )

            if not ctx.stats.budget_yield:
                ingest_approved(ctx, client)

    except Exception as exc:  # noqa: BLE001 — фиксируем и не роняем сервис
        logger.exception("Обход источника '%s' завершился ошибкой", source.get("name"))
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]

    if status == "ok" and ctx.stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {ctx.stats.ingest_failures}"

    if ctx.image_phash is not None:
        try:
            ctx.image_phash.save()
        except Exception as exc:  # noqa: BLE001 — индекс не должен ронять отчёт
            logger.warning("Не удалось сохранить dHash-индекс: %s", exc)

    repository.finish_run(run_id, status=status, **ctx.stats.as_dict(), error_summary=error_summary)
    repository.update_source_state(
        source_id,
        status=status,
        error=error_summary,
        clear_request=(trigger == "manual"),
        new_items=int(ctx.stats.items_created or 0),
        budget_yield=bool(ctx.stats.budget_yield),
    )

    logger.info(
        "Обход #%s завершён: status=%s, страниц=%s, изменено=%s, создано=%s, пропущено=%s",
        run_id,
        status,
        ctx.stats.pages_scanned,
        ctx.stats.pages_changed,
        ctx.stats.items_created,
        ctx.stats.items_skipped,
    )
    return ctx.stats



