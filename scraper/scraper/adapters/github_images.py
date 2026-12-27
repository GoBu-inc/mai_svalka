"""Обработка групп изображений GitHub-репозитория (W5-02)."""


from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .. import censorship, material_naming, photo_marking, privacy, repository
from ..extract.attachments import AttachmentError, download_attachment
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_utils import IMAGE_EXT, image_problem, order_image_items
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..tg.merge import photos_to_pdf

logger = get_logger("adapter.github_mai")
from .github_api import HarvestStats, raw_url, tree_html_url
from .github_ingest import _RunContext, _deterministic_classification, _skip_files
from .github_scoring import is_technical_stem, resolve_binding, title_from_path


def _gm():
    from . import github_mai as _mod

    return _mod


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
    if blob_shas and any(_gm().repository.find_queue_by_blob_sha(sha) for sha in blob_shas):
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
            with _gm().download_attachment(client, url, settings) as downloaded:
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
    if _gm().repository.find_existing_file(sha256, md5) or _gm().repository.find_queue_by_sha(sha256):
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
    else:
        classification["canonical_subject"] = ""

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

    item_id = _gm().repository.insert_queue_item(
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
        source_url=tree_html_url(owner, name, branch, folder)[:1000],
        sha256=sha256,
        institute_id=institute_map.get(int(binding["institute_number"] or 0)),
        subject_id=binding["subject_id"] or subject_map.get(binding["subject_name"] or ""),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        tags=photo_marking.photo_tags(len(pages), kind="photo"),
        quarantine_raw=True,
    )
    if result and result.get("material_id"):
        _gm().repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested (photo)"
        )
        stats.count_ingested(binding["institute_number"], material_type)
        return "ingested"
    if censor_gate.is_censored_result(result):
        reason = str(result.get("reason") or "censored")[:500]
        try:
            _gm().repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            _gm().repository.mark_item_ingested(int(item_id), None, reason)
        return _skip_files(stats, reason, folder or name)
    stats.ingest_failures += 1
    _gm().repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"
