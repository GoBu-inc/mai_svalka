"""Обработка вложений, учебных изображений со страниц и доотправка одобренных."""
from __future__ import annotations

import hashlib
import io
import os
import re
import time
from pathlib import Path
from typing import Any

from .ai.material_type_hint import infer_type_from_title
from .extract.archive_ingest import ingest_crawler_zip
from .extract.attachments import FileTooLarge, UnsupportedAttachment
from .extract.image_dedup import PerceptualIndex, dhash_from_bytes
from .extract.page_grouping import group_images_by_page
from .logging_setup import get_logger

logger = get_logger("crawler")

_DB_TO_RU_TYPE = {
    "lecture": "конспект", "lab": "лаба", "exam": "билеты", "test": "контрольная",
    "homework": "дз", "coursework": "курсовая", "report": "реферат", "other": "другое",
}


def _cr():
    from . import crawler as _mod

    return _mod


def _finalize_ingest_result(
    ctx: Any, cr: Any, item_id: int, result: dict[str, Any] | None, *, label: str = "ingested"
) -> bool:
    if result and result.get("material_id"):
        cr.repository.mark_item_ingested(int(item_id), int(result["material_id"]), label)
        return True
    if cr.censor_gate.is_censored_result(result):
        reason = str((result or {}).get("reason") or "censored")[:500]
        ctx.stats.items_skipped += 1
        try:
            cr.repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            cr.repository.mark_item_ingested(int(item_id), None, reason)
        return False
    ctx.stats.ingest_failures += 1
    cr.repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return False


def _is_teacher_reviews(ctx: Any, adapter: Any) -> bool:
    source_meta = getattr(ctx, "source", None) or {}
    return (
        getattr(adapter, "name", None) == "teacher_reviews"
        or str(source_meta.get("adapter_name") or "").strip().lower() == "teacher_reviews"
        or str(source_meta.get("source_type") or "").strip().lower() == "teacher_reviews"
    )


def _handle_file(ctx: Any, client: Any, candidate: Any, page: Any, page_markdown: str) -> None:
    """Жёсткие фильтры -> классификация ИИ -> очередь -> (авто)ингест."""
    cr = _cr()
    settings = ctx.settings
    if ctx.skip_admin_documents and cr.is_admin_document(candidate.url, candidate.anchor_text):
        ctx.stats.items_skipped += 1
        logger.info("административный документ пропущен: %s", candidate.url)
        return
    if not cr._file_allowed(ctx, candidate.url):
        ctx.stats.items_skipped += 1
        return
    pre_verdict = cr.censorship.check_parts(
        candidate.anchor_text, getattr(candidate, "title", ""), candidate.filename, getattr(page, "title", "")
    )
    if cr.censor_gate.is_hard_or_profanity(pre_verdict):
        category, _ = cr.censor_gate.verdict_detail(pre_verdict)
        ctx.stats.items_skipped += 1
        logger.info("Цензура: пропуск вложения до скачивания %s (%s)", candidate.url, category)
        return
    try:
        with cr.download_attachment(client, candidate.url, settings) as downloaded:
            if cr.repository.find_existing_file(downloaded.sha256, downloaded.md5) or cr.repository.find_queue_by_sha(downloaded.sha256):
                ctx.stats.items_skipped += 1
                return
            if downloaded.filename.lower().endswith(".zip") or downloaded.mime == "application/zip":
                ingest_crawler_zip(ctx, cr, downloaded, candidate, page, page_markdown)
                return
            preview = cr.censor_gate.extract_text_preview(downloaded.tmp, filename=downloaded.filename, mime=downloaded.mime)
            body_verdict = cr.censorship.check_parts(downloaded.filename, preview)
            if cr.censor_gate.is_hard_or_profanity(body_verdict):
                category, _ = cr.censor_gate.verdict_detail(body_verdict)
                safe_name = cr.privacy.sanitize_filename(downloaded.filename) if ctx.anonymize_student else downloaded.filename
                safe_title = (
                    cr.privacy.sanitize_title(candidate.anchor_text or downloaded.filename)
                    if ctx.anonymize_student else (candidate.anchor_text or downloaded.filename)
                )
                cr.repository.insert_queue_item({
                    "source_id": ctx.source_id, "run_id": ctx.run_id, "item_kind": "material",
                    "url": candidate.page_url[:1000], "file_url": downloaded.url[:1000],
                    "filename": safe_name[:300], "mime_type": downloaded.mime[:120],
                    "file_size": downloaded.size, "file_sha256": downloaded.sha256, "file_md5": downloaded.md5,
                    "title": safe_title[:300],
                    "payload_json": {"page_url": candidate.page_url, "anchor_text": candidate.anchor_text, "censored": True, "category": category},
                    "ai_classification": {"is_educational": False, "censored": category, "auto_approve": False, "confidence": 0.0},
                    "ai_confidence": 0.0, "moderation_status": "rejected", "moderation_note": f"censored:{category}"[:500],
                })
                ctx.stats.items_skipped += 1
                logger.info("Цензура: отклонён файл %s (%s)", downloaded.url, category)
                return

            classification = cr.classify_material(
                ctx.ai, settings, ctx.matcher, url=downloaded.url, page_title=page.title,
                anchor_text=candidate.anchor_text, filename=downloaded.filename,
                mime=downloaded.mime, size_bytes=downloaded.size, page_markdown=page_markdown,
            )
            title_value = classification["clean_title"] or "Учебный материал"
            filename_value = downloaded.filename
            description_value = f"Автоматически собрано: {candidate.page_url}"
            if ctx.anonymize_student:
                title_value = cr.privacy.sanitize_title(title_value) or "Учебный материал"
                filename_value = cr.privacy.sanitize_filename(filename_value)
                description_value = cr.privacy.neutral_description()
            title_value, description_value = cr.material_naming.clean_material_fields(
                title=title_value, description=description_value,
                discipline=str(classification.get("canonical_subject") or ""),
                material_type=str(classification.get("db_type") or "other"),
                filename=filename_value, course=classification.get("course"),
            )

            fields_verdict = cr.censorship.check_parts(title_value, filename_value)
            if cr.censor_gate.is_hard_or_profanity(fields_verdict):
                category, _ = cr.censor_gate.verdict_detail(fields_verdict)
                classification.update({"is_educational": False, "auto_approve": False, "censored": category})
                moderation_status, note = "rejected", f"censored:{category}"[:500]
            elif any(cr.censor_gate.has_spam_links(v) for v in (body_verdict, fields_verdict, pre_verdict)):
                classification["auto_approve"] = False
                classification["censored_pending"] = "spam_links"
                moderation_status = "pending" if classification["is_educational"] else "rejected"
                note = "censored:spam_links (требуется проверка)" if classification["is_educational"] else "AI: не учебный материал"
            elif not classification["is_educational"]:
                moderation_status, note = "rejected", "AI: не учебный материал"
            elif classification["auto_approve"]:
                moderation_status, note = "approved", f"AI auto-approve ({classification['confidence']:.2f})"
            else:
                moderation_status, note = "pending", f"AI confidence {classification['confidence']:.2f} < порога"

            item_id = cr.repository.insert_queue_item({
                "source_id": ctx.source_id, "run_id": ctx.run_id, "item_kind": "material",
                "url": candidate.page_url[:1000], "file_url": downloaded.url[:1000],
                "filename": filename_value[:300], "mime_type": downloaded.mime[:120],
                "file_size": downloaded.size, "file_sha256": downloaded.sha256, "file_md5": downloaded.md5,
                "title": title_value[:300],
                "payload_json": {"page_url": candidate.page_url, "anchor_text": candidate.anchor_text, "material_type": classification["material_type"]},
                "ai_classification": classification, "ai_confidence": classification["confidence"],
                "moderation_status": moderation_status, "moderation_note": note,
            })
            if item_id is None:
                ctx.stats.items_skipped += 1
                return
            ctx.stats.items_created += 1

            if moderation_status == "approved" and ctx.ingested < settings.max_ingest_per_run:
                from .pipeline.materials import ingest_file

                if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
                    ctx.stats.budget_yield = True
                    return
                inst = f"Институт №{classification['institute_number']}" if classification.get("institute_number") else ""
                result = ingest_file(
                    settings, fileobj=downloaded.tmp, filename=filename_value, mime=downloaded.mime,
                    title=title_value, description=description_value,
                    discipline=classification["canonical_subject"], institute=inst,
                    course=classification.get("course"), teacher=classification.get("teacher_name") or "",
                    db_type=classification["db_type"], source_url=downloaded.url[:1000],
                    sha256=downloaded.sha256, institute_id=ctx.resolve_institute_id(classification),
                    subject_id=ctx.subject_map.get(str(classification.get("canonical_subject") or "")),
                    is_anonymous_source=ctx.anonymize_student,
                )
                if _finalize_ingest_result(ctx, cr, int(item_id), result, label="ingested"):
                    ctx.ingested += 1
    except (FileTooLarge, UnsupportedAttachment) as exc:
        ctx.stats.items_skipped += 1
        logger.debug("Файл отклонён %s: %s", candidate.url, exc)
    except Exception as exc:  # noqa: BLE001
        ctx.stats.items_skipped += 1
        logger.warning("Ошибка обработки файла %s: %s", candidate.url, exc)


def _photo_classification(ctx: Any, page: Any, title_hint: str, page_urls: list[str], page_markdown: str) -> dict[str, Any]:
    breadcrumbs = ""
    if getattr(page, "soup", None) is not None:
        nodes = page.soup.select("nav[aria-label*='bread' i], .breadcrumb, .breadcrumbs, h1")
        breadcrumbs = " ".join(node.get_text(" ", strip=True) for node in nodes[:4])
    image_names = " ".join(url.rsplit("/", 1)[-1] for url in page_urls)
    free = ctx.matcher.match_free(title_hint, breadcrumbs, page.final_url, image_names, (page_markdown or "")[:1500])
    db_type = infer_type_from_title(f"{title_hint} {breadcrumbs} {image_names}") or "other"
    inferred_inst = next((num for num, pk in ctx.institute_map.items() if pk == ctx.default_institute_id), None)
    return {
        "is_educational": True, "confidence": float(free.get("confidence") or 0.5),
        "material_type": _DB_TO_RU_TYPE.get(db_type, "другое"), "db_type": db_type,
        "canonical_subject": str(free.get("canonical_subject") or ""), "subject_id": free.get("subject_id"),
        "clean_title": title_hint, "auto_approve": False, "course": None,
        "institute_number": inferred_inst, "teacher_name": "",
    }


def _handle_page_images(
    ctx: Any, client: Any, page: Any, page_markdown: str, config: dict[str, Any] | None = None, *, adapter: Any = None
) -> None:
    """Учебные изображения страницы -> один многостраничный PDF-материал."""
    cr = _cr()
    if _is_teacher_reviews(ctx, adapter):
        return
    settings = ctx.settings
    if not bool((config or {}).get("collect_images", True)) or ctx.ingested >= settings.max_ingest_per_run:
        return
    if cr.WEB_PHOTO_PAGE_NOISE_RE.search(page.final_url):
        return
    urls = cr.collect_image_links(page.soup, page.final_url)
    if not urls:
        return
    groups = group_images_by_page(page.final_url, urls, max_pages=settings.web_max_images_per_page)
    if ctx.image_phash is None:
        try:
            ctx.image_phash = PerceptualIndex(settings.image_hash_path, max_distance=settings.image_phash_distance)
        except Exception as exc:  # noqa: BLE001
            logger.warning("dHash-индекс недоступен: %s", exc)
            ctx.image_phash = None

    for group in groups:
        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            ctx.stats.budget_yield = True
            return
        if ctx.ingested >= settings.max_ingest_per_run:
            return
        if not cr.has_edu_marker(" ".join(group.paths) + " " + page.final_url):
            logger.info("skipped_images_no_edu_context: %s", page.final_url)
            continue
        pages: list[bytes] = []
        page_urls: list[str] = []
        for url in group.paths:
            if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
                ctx.stats.budget_yield = True
                return
            try:
                with cr.download_attachment(client, url, settings) as downloaded:
                    if downloaded.size < max(1024, int(settings.image_min_bytes)):
                        ctx.stats.items_skipped += 1
                        continue
                    data = downloaded.tmp.read()
            except Exception as exc:  # noqa: BLE001
                ctx.stats.items_skipped += 1
                logger.debug("фото пропущено %s: %s", url, exc)
                continue
            _info, problem = cr.image_problem(data, min_side=settings.image_min_side)
            if problem:
                ctx.stats.items_skipped += 1
                logger.info("skipped_image_%s: %s", problem, url)
                continue
            if ctx.image_phash is not None:
                digest = dhash_from_bytes(data)
                if digest is not None and ctx.image_phash.is_duplicate(digest):
                    ctx.stats.items_skipped += 1
                    continue
                ctx.image_phash.add(digest)
            pages.append(data)
            page_urls.append(url)

        if not pages or (len(pages) == 1 and not cr.looks_like_edu_text(page_markdown, min_markers=1, min_chars=200)):
            continue

        title_hint = cr.privacy.sanitize_title(page.title or "")[:120] or "Фотоматериал"
        try:
            pdf_bytes = cr.photos_to_pdf(pages, max_pages=len(pages), title=title_hint)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось склеить фото страницы %s: %s", page.final_url, exc)
            continue
        classification = _photo_classification(ctx, page, title_hint, page_urls, page_markdown)
        canonical_subject = str(classification.get("canonical_subject") or "")
        subject_id = classification.get("subject_id")
        title_value = str(classification.get("clean_title") or title_hint)
        description_value = f"Автоматически собрано: {page.final_url}"
        if ctx.anonymize_student:
            title_value = cr.privacy.sanitize_title(title_value) or "Фотоматериал"
            description_value = cr.privacy.neutral_description()
        title_value, description_value = cr.material_naming.clean_material_fields(
            title=title_value, description=description_value, discipline=canonical_subject,
            material_type=str(classification.get("db_type") or "other"),
            filename=f"photo-{group.part}.pdf", course=classification.get("course"),
        )
        title_value = cr.photo_marking.mark_title(title_value, len(pages), part=group.part if group.parts > 1 else 0)
        img_verdict = cr.censorship.check_parts(getattr(page, "title", ""), title_value)
        if cr.censor_gate.is_hard_or_profanity(img_verdict):
            ctx.stats.items_skipped += 1
            continue
        description_value = cr.photo_marking.ensure_description(description_value, len(pages), ocr=True)
        slug = re.sub(r"[\s\-]+", "_", re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)).strip("_")[:80]
        filename_value = f"{slug or 'Фотоматериал'}.pdf"
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

        item_id = cr.repository.insert_queue_item({
            "source_id": ctx.source_id, "run_id": ctx.run_id, "item_kind": "material",
            "url": page.final_url[:1000], "file_url": (page_urls[0] if page_urls else page.final_url)[:1000],
            "filename": filename_value[:300], "mime_type": "application/pdf",
            "file_size": len(pdf_bytes), "file_sha256": pdf_sha, "file_md5": hashlib.md5(pdf_bytes).hexdigest(),
            "title": title_value[:300],
            "payload_json": {"page_url": page.final_url, "material_kind": "photo", "page_count": len(pages), "image_urls": page_urls[:50], "material_type": classification.get("material_type")},
            "ai_classification": classification, "ai_confidence": classification.get("confidence"),
            "moderation_status": "pending", "moderation_note": "web photo PDF: queued for quarantine Vision gate",
        })
        if item_id is None:
            ctx.stats.items_skipped += 1
            continue
        ctx.stats.items_created += 1

        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            ctx.stats.budget_yield = True
            return
        from .pipeline.materials import ingest_file

        inst = f"Институт №{classification['institute_number']}" if classification.get("institute_number") else ""
        result = ingest_file(
            settings, fileobj=io.BytesIO(pdf_bytes), filename=filename_value, mime="application/pdf",
            title=title_value, description=description_value, discipline=canonical_subject,
            institute=inst, course=classification.get("course"),
            teacher=str(classification.get("teacher_name") or ""),
            db_type=str(classification.get("db_type") or "other"),
            source_url=page.final_url[:1000], sha256=pdf_sha,
            institute_id=ctx.resolve_institute_id(classification),
            subject_id=subject_id or ctx.subject_map.get(canonical_subject),
            is_anonymous_source=ctx.anonymize_student,
            tags=cr.photo_marking.photo_tags(len(pages), kind="photo"), quarantine_raw=True,
        )
        if _finalize_ingest_result(ctx, cr, int(item_id), result, label="ingested (photo)"):
            ctx.ingested += 1


def ingest_approved(ctx: Any, client: Any) -> int:
    """Отправляет в библиотеку ранее одобренные элементы (в т.ч. одобренные вручную)."""
    from .ai.classifier import is_trusted_domain
    from .fetching import make_client
    from .pipeline.materials import ingest_file

    cr = _cr()
    budget = max(0, ctx.settings.max_ingest_per_run - ctx.ingested)
    if budget <= 0:
        return 0
    done = 0
    for item in cr.repository.approved_items(limit=budget):
        file_url = item.get("file_url")
        if not file_url:
            continue
        if ctx.skip_admin_documents and cr.is_admin_document(file_url):
            cr.repository.mark_item_ingested(int(item["id"]), None, "административный документ — пропуск")
            continue
        if not cr._file_allowed(ctx, file_url):
            cr.repository.mark_item_ingested(int(item["id"]), None, "robots.txt запрещает скачивание")
            continue
        findings = item.get("ai_classification") or {}
        temp_client = make_client(ctx.settings) if is_trusted_domain(file_url, ctx.settings.trusted_domains) else None
        download_client = temp_client or client
        try:
            with cr.download_attachment(download_client, file_url, ctx.settings) as downloaded:
                title_value = item.get("title") or downloaded.filename
                filename_value = item.get("filename") or downloaded.filename
                description_value = f"Автоматически собрано: {item.get('url') or downloaded.url}"
                if ctx.anonymize_student:
                    title_value = cr.privacy.sanitize_title(title_value) or "Учебный материал"
                    filename_value = cr.privacy.sanitize_filename(filename_value)
                    description_value = cr.privacy.neutral_description()
                title_value, description_value = cr.material_naming.clean_material_fields(
                    title=title_value, description=description_value,
                    discipline=str(findings.get("canonical_subject") or ""),
                    material_type=str(findings.get("db_type") or "other"),
                    filename=filename_value, course=findings.get("course"),
                )
                override = findings.get("manual_override")
                has_override = bool(override) if isinstance(override, bool) else bool(
                    isinstance(override, dict) and any(v not in (None, "") for v in override.values())
                )
                preview = cr.censor_gate.extract_text_preview(
                    downloaded.tmp, filename=filename_value, mime=item.get("mime_type") or downloaded.mime
                )
                verdict = cr.censorship.check_parts(title_value, filename_value, preview)
                if verdict.hard_blocked or (cr.censorship.PROFANITY_CATEGORY in verdict.categories and not has_override):
                    category, _ = cr.censor_gate.verdict_detail(verdict)
                    reason = f"censored:{category}"[:500]
                    try:
                        cr.repository.set_moderation_status(int(item["id"]), "rejected", reason)
                    except AttributeError:
                        cr.repository.mark_item_ingested(int(item["id"]), None, reason)
                    ctx.stats.items_skipped += 1
                    continue
                inst = f"Институт №{findings['institute_number']}" if findings.get("institute_number") else ""
                result = ingest_file(
                    ctx.settings, fileobj=downloaded.tmp, filename=filename_value,
                    mime=item.get("mime_type") or downloaded.mime, title=title_value,
                    description=description_value, discipline=str(findings.get("canonical_subject") or ""),
                    institute=inst, course=findings.get("course"),
                    teacher=str(findings.get("teacher_name") or ""),
                    db_type=str(findings.get("db_type") or "other"),
                    source_url=str(item.get("url") or downloaded.url)[:1000],
                    sha256=downloaded.sha256, institute_id=ctx.resolve_institute_id(findings),
                    subject_id=ctx.subject_map.get(str(findings.get("canonical_subject") or "")),
                    is_anonymous_source=ctx.anonymize_student,
                )
        except (FileTooLarge, UnsupportedAttachment) as exc:
            cr.repository.mark_item_ingested(int(item["id"]), None, f"download failed: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ошибка ингеста элемента %s: %s", item.get("id"), exc)
            continue
        finally:
            if temp_client is not None:
                temp_client.close()
        if _finalize_ingest_result(ctx, cr, int(item["id"]), result, label="ingested"):
            done += 1
    return done


def _handle_page_cloud_links(
    ctx: Any, page: Any, page_markdown: str, config: dict[str, Any] | None = None
) -> int:
    """Находит и скачивает/ингестит ссылки на Яндекс.Диск и Google Drive со страниц кафедр."""
    from .extract.links import collect_links
    from .extract.urls import file_extension
    from .fetching import make_client
    from .pipeline.materials import ingest_file
    from .tg import staging
    from .tg.cloud import classify_cloud_url, download as cloud_download, resolve as cloud_resolve
    from .tg.cloud.detect import HOST_GDRIVE, HOST_YANDEX

    cr = _cr()
    settings = ctx.settings
    cfg = config or {}
    if not bool(cfg.get("follow_cloud_links", True)):
        return 0
    if ctx.ingested >= settings.max_ingest_per_run:
        return 0
    if getattr(page, "soup", None) is None:
        return 0

    cloud_items: list[tuple[Any, str]] = []
    seen_urls: set[str] = set()
    for url, anchor_text in collect_links(page.soup, page.final_url):
        link = classify_cloud_url(url)
        if link is None or link.host not in (HOST_YANDEX, HOST_GDRIVE):
            continue
        if link.url in seen_urls:
            continue
        seen_urls.add(link.url)
        cloud_items.append((link, anchor_text))
    if not cloud_items:
        return 0

    max_files = max(1, min(10, int(cfg.get("max_files_per_page") or 5)))
    allowed_ext = tuple(getattr(settings, "tg_allowed_ext", ()) or ()) or (
        ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".ipynb", ".zip",
    )
    dest_dir = Path(staging.spool_dir(settings))
    ingested_now = 0
    with make_client(settings, verify=True) as cloud_client:
        for link, anchor_text in cloud_items:
            if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
                ctx.stats.budget_yield = True
                break
            if ctx.ingested >= settings.max_ingest_per_run:
                break
            try:
                resolved = cloud_resolve(
                    cloud_client,
                    link,
                    limit=max_files,
                    max_file_bytes=settings.max_file_bytes,
                    allowed_ext=allowed_ext,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Облачная ссылка недоступна %s: %s", link.url, exc)
                continue
            for cf in resolved[:max_files]:
                if ctx.ingested >= settings.max_ingest_per_run:
                    break
                if cf.sha256 and (
                    cr.repository.find_existing_file(cf.sha256, cf.md5 or "")
                    or cr.repository.find_queue_by_sha(cf.sha256)
                ):
                    ctx.stats.items_skipped += 1
                    continue
                dl = None
                try:
                    dl = cloud_download(
                        cloud_client,
                        cf,
                        dest_dir,
                        max_bytes=settings.max_file_bytes,
                        allowed_ext=allowed_ext,
                    )
                    if cr.repository.find_existing_file(dl.sha256, dl.md5) or cr.repository.find_queue_by_sha(dl.sha256):
                        ctx.stats.items_skipped += 1
                        continue
                    preview = cr.censor_gate.extract_text_preview(
                        Path(dl.path), filename=dl.filename, mime=dl.mime
                    )
                    verdict = cr.censorship.check_parts(dl.filename, anchor_text, preview)
                    if cr.censor_gate.is_hard_or_profanity(verdict):
                        ctx.stats.items_skipped += 1
                        continue
                    classification = cr.classify_material(
                        ctx.ai,
                        settings,
                        ctx.matcher,
                        url=link.url,
                        page_title=getattr(page, "title", ""),
                        anchor_text=anchor_text or cf.folder_path or dl.filename,
                        filename=dl.filename,
                        mime=dl.mime,
                        size_bytes=dl.size,
                        page_markdown=page_markdown,
                    )
                    if not classification.get("is_educational"):
                        ctx.stats.items_skipped += 1
                        continue
                    title_value = classification.get("clean_title") or anchor_text or dl.filename
                    filename_value = dl.filename
                    description_value = f"Автоматически собрано: {page.final_url}"
                    if ctx.anonymize_student:
                        title_value = cr.privacy.sanitize_title(title_value) or "Учебный материал"
                        filename_value = cr.privacy.sanitize_filename(filename_value)
                        description_value = cr.privacy.neutral_description()
                    title_value, description_value = cr.material_naming.clean_material_fields(
                        title=title_value,
                        description=description_value,
                        discipline=str(classification.get("canonical_subject") or ""),
                        material_type=str(classification.get("db_type") or "other"),
                        filename=filename_value,
                        course=classification.get("course"),
                    )
                    item_id = cr.repository.insert_queue_item(
                        {
                            "source_id": ctx.source_id,
                            "run_id": ctx.run_id,
                            "item_kind": "material",
                            "url": page.final_url[:1000],
                            "file_url": (cf.url or link.url)[:1000],
                            "filename": filename_value[:300],
                            "mime_type": dl.mime[:120],
                            "file_size": dl.size,
                            "file_sha256": dl.sha256,
                            "file_md5": dl.md5,
                            "title": title_value[:300],
                            "payload_json": {"page_url": page.final_url, "cloud_url": link.url, "folder_path": cf.folder_path},
                            "ai_classification": classification,
                            "ai_confidence": classification["confidence"],
                            "moderation_status": "approved" if classification.get("auto_approve") else "pending",
                            "moderation_note": "department cloud link",
                        }
                    )
                    if item_id is None:
                        ctx.stats.items_skipped += 1
                        continue
                    ctx.stats.items_created += 1
                    if classification.get("auto_approve"):
                        inst = f"Институт №{classification['institute_number']}" if classification.get("institute_number") else ""
                        with open(dl.path, "rb") as fh:
                            result = ingest_file(
                                settings,
                                fileobj=fh,
                                filename=filename_value,
                                mime=dl.mime,
                                title=title_value,
                                description=description_value,
                                discipline=classification["canonical_subject"],
                                institute=inst,
                                course=classification.get("course"),
                                teacher=classification.get("teacher_name") or "",
                                db_type=classification["db_type"],
                                source_url=link.url[:1000],
                                sha256=dl.sha256,
                                institute_id=ctx.resolve_institute_id(classification),
                                subject_id=ctx.subject_map.get(str(classification.get("canonical_subject") or "")),
                                is_anonymous_source=ctx.anonymize_student,
                            )
                        if _finalize_ingest_result(ctx, cr, int(item_id), result, label="ingested (cloud)"):
                            ctx.ingested += 1
                            ingested_now += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Ошибка скачивания облачного файла %s: %s", cf.url, exc)
                finally:
                    if dl is not None and getattr(dl, "path", ""):
                        try:
                            os.unlink(dl.path)
                        except OSError:
                            pass
    return ingested_now


__all__ = ["_handle_file", "_handle_page_cloud_links", "_handle_page_images", "ingest_approved"]
