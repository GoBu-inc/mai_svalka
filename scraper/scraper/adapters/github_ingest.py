"""Обработка отдельных файлов и групп изображений GitHub-репозитория (W5-02)."""


from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .. import censorship, material_naming, photo_marking, privacy, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..classify_index import GroupIndex, SubjectIndex, TeacherIndex, detect_institute_number
from ..extract.attachments import AttachmentError, download_attachment
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from .github_api import HarvestStats, raw_url
from .github_consts import *  # noqa: F403
from .github_consts import (
    _PLAIN_TEXT_EXTS,
    _TECHNICAL_STEM_RE,
    _TEACHER_LABEL_RE,
)
from .github_scoring import (
    _safe_call,
    _safe_index,
    build_markdown,
    infer_material_type,
    is_technical_stem,
    looks_like_toc,
    meaningful_length,
    resolve_binding,
    teacher_from_text,
    title_from_path,
)

logger = get_logger("adapter.github_mai")



def _gm():
    from . import github_mai as _mod

    return _mod


class _RunContext:
    """Разделяемые зависимости прогона (LLM, матчер, справочники)."""

    def __init__(
        self,
        settings: Settings,
        config: dict[str, Any],
        *,
        source_id: int = 0,
        run_id: int | None = None,
        deadline: float | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.source_id = source_id
        self.run_id = run_id
        self.deadline = deadline
        subjects = _gm().repository.list_subjects()
        self.matcher = SubjectMatcher(subjects)
        self.subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
        self.institute_map = _gm().repository.institute_ids_by_number()
        self.ai = DeepSeekJSON(settings)
        # --- Фаза 8: компактные индексы БД для автопривязки -------------------
        self.subject_index = SubjectIndex(subjects)
        self.teacher_index = _safe_index(TeacherIndex, _gm().repository.teachers_surname_index)
        self.group_index = _safe_index(GroupIndex, _gm().repository.study_group_index)
        self.subject_institute_map = _safe_call(_gm().repository.subject_institute_ids, {})
        self.institute_material_counts = _safe_call(_gm().repository.material_counts_by_institute, {})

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
        if blob_sha and _gm().repository.find_queue_by_blob_sha(blob_sha):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_blob")
            logger.info("skipped_duplicate_blob: %s", path)
            return "skipped"
        if _gm().repository.find_queue_by_url(url):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_url")
            logger.info("skipped_duplicate_url: %s", path)
            return "skipped"
    except Exception as exc:  # noqa: BLE001 — дедуп-проверка не должна рвать файл
        logger.debug("дедуп до скачивания недоступен: %s", exc)

    try:
        with _gm().download_attachment(client, url, settings) as downloaded:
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
                raw_text = _gm().read_source_text(data, extension)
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
                classification = _gm().classify_material(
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
                or _gm().repository.find_existing_file(sha256, md5)
                or _gm().repository.find_queue_by_sha(sha256)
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

    item_id = _gm().repository.insert_queue_item(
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
    deadline = getattr(ctx, "deadline", None)
    if deadline is not None and time.monotonic() >= deadline:
        stats.budget_yield = True
        return "budget_yield"
    _gm().wait_for_worker_slot(settings, deadline=deadline)
    if deadline is not None and time.monotonic() >= deadline:
        stats.budget_yield = True
        return "budget_yield"
    institute_map = getattr(ctx, "institute_map", {}) or {}
    subject_map = getattr(ctx, "subject_map", {}) or {}
    result = _gm().ingest_file(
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
        _gm().repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested")
        stats.count_ingested(binding["institute_number"], material_type)
        return "ingested"
    if censor_gate.is_censored_result(result):
        reason = str(result.get("reason") or "censored")[:500]
        try:
            _gm().repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            _gm().repository.mark_item_ingested(int(item_id), None, reason)
        return _skip_files(stats, reason, path)
    stats.ingest_failures += 1
    _gm().repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"

from .github_images import _process_image_group
