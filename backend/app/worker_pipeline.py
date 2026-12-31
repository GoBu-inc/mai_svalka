"""Основной конвейер обработки файла и обёртка Celery-задачи (W5-02)."""
from __future__ import annotations

import logging
import sys
import time

from celery.exceptions import SoftTimeLimitExceeded
from minio.error import S3Error  # noqa: F401
from sqlalchemy import text  # noqa: F401

from .services import material_naming  # noqa: F401
from .services.metadata_policy import should_skip_metadata_llm
from .services.applicability_service import (  # noqa: F401
    acquire_material_lock_sync,
    clear_material_applicability_sync,
    refresh_material_applicability_sync,
)
from .services.privacy import is_anonymous_material, is_personal_journal, residual_pii
from .services.public_sanitize import sanitize_vision_summary  # noqa: F401
from .services.teacher_name_index import get_teacher_name_index
from .services.variant_folder_service import process_variant_folder_after_index  # noqa: F401

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]


from .worker_helpers import (  # noqa: E402
    _DEFAULT_ACQUIRE_MATERIAL_LOCK,
    INDEX_TASK_MAX_RETRIES,
    MATERIAL_LOCK_RETRY_DELAY,  # noqa: F401
    MEDIA_TAGS,
    MIN_TEXT_CHARS,
    OCR_DPI,
    OCR_LANG,
    OCR_MAX_PAGES,
    SOFT_TIME_LIMIT_NOTE,
    VISION_ERROR_NOTES,
    VISION_PDF_REVIEW_NOTE,
    VISION_PENDING_NOTE,
    VISION_PII_JOURNAL_NOTE,
    VISION_PII_RESIDUAL_NOTE,
    MaterialLockBusyError,
    _acquire_material_lock,  # noqa: F401
    _build_vision_meta_payload,  # noqa: F401
    _detect_source_kind,
    _extract_page_count_from_tags,  # noqa: F401
    _has_other_file_chunks,  # noqa: F401
    _is_transient_worker_error,
    _release_material_lock,  # noqa: F401
    _resolve_file_info,  # noqa: F401
    _retry_countdown,
)
from .worker_indexing import _index_text as _orig_index_text  # noqa: E402
from .worker_locks import (  # noqa: E402
    acquire_file_lock,
    extend_file_lease,
    finalize_terminal_raw_cleanup,
    release_file_lock,
)
from .worker_moderation import (  # noqa: E402
    _current_moderation,
    _is_locked_quarantine,
    _is_pii_quarantined,
    _sanitize_vision_text,
    is_manually_approved,
    is_student_source,
)
from .worker_pipeline_helpers import (  # noqa: E402
    _refresh_applicability_best_effort,  # noqa: F401
    compute_page_count,
    download_with_clean_fallback,
    handle_ocr_empty_terminal,
    handle_other_kind_terminal,
    handle_soft_time_limit_terminal,
    handle_vision_cover_needs_review,
    is_material_indexed_ok,
    is_upgraded_clean_reindex as _is_upgraded_clean_reindex_helper,
    resolve_reusable_clean_file,
    run_post_index_variant_and_cleanup,
)
from .worker_sanitization import (  # noqa: E402
    _handle_official_doc_conversion,
    _is_sanitizer_pending_note,  # noqa: F401
    _resolve_clean_fallback_record,  # noqa: F401
    _resolve_file_record,  # noqa: F401
)


def _process(
    material_id: int,
    storage_key: str,
    *,
    reraise_transient: bool = False,
    lease_cb=None,
) -> None:
    """Синхронная обработка одного файла — общая для обеих задач Celery."""
    context = _w()._material_context(material_id)
    if not context:
        logger.info(
            "Материал %s: запись не найдена (вероятно, удалена параллельным merge) — fast-exit",
            material_id,
        )
        return
    file_id, file_count = _w()._resolve_file_info(material_id, storage_key)
    if _current_moderation(context) == "rejected":
        logger.info(
            "Материал %s: отклонён модератором (rejected) — обработка пропущена",
            material_id,
        )
        _w()._finish_skipped(material_id)
        finalize_terminal_raw_cleanup(material_id, file_id, reason="already_rejected_terminal")
        return
    if _is_pii_quarantined(context):
        logger.info(
            "Материал %s: закрыт в карантине ПДн (%s) — авто-обработка пропущена",
            material_id,
            context.get("moderation_note"),
        )
        _w()._finish_skipped(material_id)
        finalize_terminal_raw_cleanup(material_id, file_id, reason="already_pii_quarantined_terminal")
        return

    _w().update_status(material_id, "processing")

    t_proc = time.perf_counter()
    timings_ms: dict[str, int] = {
        "download": 0, "sanitize": 0, "extract": 0, "vision": 0, "index": 0, "variant": 0,
    }
    try:
        tags = _w()._material_tags(material_id)
        anonymous = is_anonymous_material(tags)
        student_source = is_student_source(tags, context.get("uploader_kind"))
        manual_approved = is_manually_approved(context)
        skip_llm = should_skip_metadata_llm(tags)
        media_tagged = any(tag in MEDIA_TAGS for tag in tags)

        t0 = time.perf_counter()
        file_rec, storage_key, file_id, sanitized_ok_for_publish = resolve_reusable_clean_file(
            material_id, storage_key, file_id
        )
        dl_ok, data, storage_key, file_rec, file_id, sanitized_ok_for_publish = download_with_clean_fallback(
            material_id, storage_key, file_rec, file_id, sanitized_ok_for_publish
        )
        timings_ms["download"] = int((time.perf_counter() - t0) * 1000)
        if not dl_ok:
            return

        needs_sanitize = (
            not sanitized_ok_for_publish
            and (
                str(storage_key).startswith("quarantine-raw/")
                or bool(file_rec and file_rec.get("raw_storage_key"))
            )
        )
        if needs_sanitize:
            if file_rec is None:
                logger.warning(
                    "Материал %s: файл %s в quarantine-raw/ не найден в material_files — стоп (fail-closed)",
                    material_id,
                    storage_key,
                )
                _w().update_status(material_id, "failed", "Запись файла в карантине не найдена.")
                return
            t0 = time.perf_counter()
            san_ok, data, storage_key, _san_ext = _w()._sanitize_quarantined_file(
                material_id,
                file_rec,
                data,
                anonymous=anonymous,
                context=context,
            )
            timings_ms["sanitize"] = int((time.perf_counter() - t0) * 1000)
            if not san_ok:
                return
            sanitized_ok_for_publish = True
            file_id = int(file_rec["id"])
        if lease_cb:
            lease_cb()

        kind = _w().extractors.detect_kind(storage_key, None, data)
        is_upgraded_clean_reindex = _is_upgraded_clean_reindex_helper(
            context,
            needs_sanitize=needs_sanitize,
            file_rec=file_rec,
            media_tagged=media_tagged,
            kind=kind,
        )

        computed_source_kind = _detect_source_kind(
            kind=kind,
            tags=tags,
            existing_title=str(context.get("title") or ""),
            filename=str(context.get("filename") or storage_key),
        )
        computed_page_count = compute_page_count(kind, data, tags, context)

        if kind == _w().extractors.KIND_DOC:
            t0 = time.perf_counter()
            doc_ok, data, storage_key = _handle_official_doc_conversion(
                material_id,
                file_id,
                file_count,
                storage_key,
                data,
                context=context,
                computed_source_kind=computed_source_kind,
            )
            timings_ms["sanitize"] += int((time.perf_counter() - t0) * 1000)
            if not doc_ok:
                return
            kind = _w().extractors.KIND_PDF
            pdf_pages = _w().extractors.pdf_page_count(data)
            if pdf_pages > 0:
                computed_page_count = pdf_pages

        if kind == _w().extractors.KIND_OTHER:
            handle_other_kind_terminal(
                material_id, file_id, file_count, kind, context,
                manual_approved, computed_source_kind, computed_page_count,
            )
            return

        # Фаза 21: фото/сканы и изображения скрыты (pending) до вердикта Vision —
        # даже во время OCR/таймаута они не должны мелькать в поиске и боте.
        # W0-01 (P1-08): уже approved/rejected материалы не сбрасываем в pending.
        if kind == _w().extractors.KIND_IMAGE or (
            media_tagged and kind == _w().extractors.KIND_PDF
        ):
            _w()._set_pending_if_unmoderated(material_id, VISION_PENDING_NOTE, context)

        t0 = time.perf_counter()
        if kind == _w().extractors.KIND_PDF:
            extracted_text, note = _w().image_ocr.extract_pdf_text(
                data,
                lang=OCR_LANG,
                max_pages=OCR_MAX_PAGES,
                dpi=OCR_DPI,
                min_chars=MIN_TEXT_CHARS,
            )
        elif kind == _w().extractors.KIND_IMAGE:
            extracted_text, note = _w().image_ocr.extract_image_text(data, lang=OCR_LANG)
        else:
            extracted_text, note = _w().extractors.extract_text(kind, data)
        timings_ms["extract"] = int((time.perf_counter() - t0) * 1000)
        if lease_cb:
            lease_cb()

        # Фаза 21: Vision обязателен для ВСЕХ фото/сканов (изображения, теги
        # `photo-material`/`scan-material`, сканированные PDF). За один вызов он
        # и описывает материал, и классифицирует контент (`is_educational`).
        vision_meta: dict | None = None
        vision_gated = False
        vision_status: dict = {}
        if kind in (_w().extractors.KIND_PDF, _w().extractors.KIND_IMAGE) and not is_upgraded_clean_reindex:
            t0 = time.perf_counter()
            is_scanned_pdf = kind == _w().extractors.KIND_PDF and _w().image_ocr.pdf_is_scan(
                data, min_chars=MIN_TEXT_CHARS
            )
            force_media = media_tagged or kind == _w().extractors.KIND_IMAGE
            vision_gated = force_media or is_scanned_pdf
            vision_meta = _w()._vision_for_material(
                material_id,
                data,
                kind,
                extracted_text,
                context,
                force_media=force_media,
                is_scanned_pdf=is_scanned_pdf,
                status_out=vision_status,
            )
            timings_ms["vision"] = int((time.perf_counter() - t0) * 1000)
            if vision_meta is not None and vision_meta.get("is_educational") is False:
                if manual_approved:
                    logger.warning(
                        "Vision: материал %s вручную approved — авто-отклонение/pending пропущены",
                        material_id,
                    )
                    vision_meta = None
                else:
                    prohibited = bool(vision_meta.get("is_prohibited")) and str(
                        vision_meta.get("prohibited_category") or "none"
                    ) != "none"
                    if prohibited:
                        category = str(vision_meta.get("prohibited_category") or "other")
                        reason = str(
                            vision_meta.get("reject_reason") or "запрещённый контент"
                        )
                        _w()._reject_non_educational(
                            material_id,
                            reason,
                            note_prefix=f"AI Vision [CENSORED: {category}]",
                        )
                        logger.info(
                            "Vision: материал %s отклонён цензурой (категория %s)",
                            material_id,
                            category,
                        )
                        return
                    if vision_meta.get("needs_review"):
                        review_note = str(vision_meta.get("review_note") or VISION_PDF_REVIEW_NOTE)[:500]
                        handle_vision_cover_needs_review(
                            material_id, file_id, vision_meta, review_note,
                            computed_source_kind, computed_page_count,
                        )
                        return
                    _w()._reject_non_educational(
                        material_id, str(vision_meta.get("reject_reason") or "")
                    )
                    return
            if vision_meta and not vision_meta.get("needs_review"):
                raw_vision_title = str(vision_meta.get("title") or "").strip()
                raw_vision_summary = str(vision_meta.get("summary") or "").strip()
                if is_personal_journal(raw_vision_title, raw_vision_summary):
                    if not _w()._quarantine_pii(material_id, VISION_PII_JOURNAL_NOTE, context):
                        finalize_terminal_raw_cleanup(material_id, file_id, reason="vision_journal_manual")
                    logger.warning(
                        "Vision: материал %s — журнал посещаемости/оценок, карантин ПДн без чанков",
                        material_id,
                    )
                    _w().update_status(material_id, "ready", None)
                    return
                clean_title, clean_summary = _sanitize_vision_text(
                    raw_vision_title, raw_vision_summary, student_source=student_source
                )
                teacher_idx = get_teacher_name_index()
                if student_source and (
                    residual_pii(clean_summary, body_mode=True, protected_teachers=teacher_idx)
                    or residual_pii(clean_title, body_mode=True, protected_teachers=teacher_idx)
                ):
                    if not _w()._quarantine_pii(material_id, VISION_PII_RESIDUAL_NOTE, context):
                        finalize_terminal_raw_cleanup(material_id, file_id, reason="vision_residual_manual")
                    logger.warning(
                        "Vision: материал %s — остаточные ПДн в описании, карантин без чанков",
                        material_id,
                    )
                    _w().update_status(material_id, "ready", None)
                    return
                vision_meta = dict(vision_meta)
                vision_meta["title"] = clean_title
                vision_meta["summary"] = clean_summary
                summary = clean_summary or clean_title
                if summary:
                    if extracted_text.strip():
                        extracted_text = f"{extracted_text.strip()}\n\n[DeepSeek Vision] {summary}\n"
                    else:
                        extracted_text = f"Описание изображения (DeepSeek Vision):\n{summary}\n"
            elif vision_gated and vision_meta is None:
                err_kind = str(vision_status.get("error_kind") or "").strip()
                if err_kind == "transient" and reraise_transient:
                    raise _w().vision.VisionTransientError(
                        str(vision_status.get("detail") or "transient vision error")
                    )
                err_note = VISION_ERROR_NOTES.get(err_kind, VISION_PENDING_NOTE)
                _w()._set_pending_if_unmoderated(material_id, err_note, context)
                if _w().vision.is_noisy_ocr(extracted_text):
                    logger.info(
                        "Материал %s: Vision не отработал (%s) и OCR шумный — пропускаю индексацию чанков",
                        material_id,
                        err_kind or "unknown",
                    )
                    _w().update_status(material_id, "ready", None)
                    finalize_terminal_raw_cleanup(material_id, file_id, reason="noisy_ocr_terminal")
                    return
        if lease_cb:
            lease_cb()

        if not extracted_text.strip() and kind in (_w().extractors.KIND_PDF, _w().extractors.KIND_IMAGE):
            handle_ocr_empty_terminal(
                material_id, file_id, file_count, kind, context,
                manual_approved, vision_meta, computed_source_kind, computed_page_count,
            )
            return

        auto_approve_sanitized = (
            sanitized_ok_for_publish
            and anonymous
            and str(context.get("uploader_kind") or "").strip().lower() == "scraper"
            and not vision_gated
            and not manual_approved
            and not _is_locked_quarantine(context)
            and _current_moderation(context) != "rejected"
        )
        index_kw = {
            "anonymous": anonymous,
            "skip_metadata_llm": (skip_llm or is_upgraded_clean_reindex),
            "skip_naming_llm": is_upgraded_clean_reindex,
            "vision_meta": vision_meta,
            "approve_moderation": (
                (
                    bool(vision_meta)
                    and not bool((vision_meta or {}).get("needs_review"))
                    and not manual_approved
                    and not _is_locked_quarantine(context)
                )
                or auto_approve_sanitized
            ),
            "file_id": file_id,
            "file_count": file_count,
            "source_kind": computed_source_kind,
            "page_count": computed_page_count,
        }
        is_orig = _w()._index_text is _orig_index_text
        variant_hints: dict[str, str | None] = {}
        if is_orig:
            index_kw["file_kind"] = kind
            index_kw["variant_hints_out"] = variant_hints
            if lease_cb is not None:
                index_kw["lease_cb"] = lease_cb
        t0 = time.perf_counter()
        index_res = _w()._index_text(material_id, storage_key, extracted_text, note, **index_kw)
        timings_ms["index"] = int((time.perf_counter() - t0) * 1000)
        if index_res is False:
            indexed_ok = False
        elif index_res is None and is_orig:
            indexed_ok = is_material_indexed_ok(material_id)
        else:
            indexed_ok = index_res is not False
        if indexed_ok:
            t0 = time.perf_counter()
            run_post_index_variant_and_cleanup(
                material_id,
                file_id,
                is_orig_indexer=is_orig,
                series_base_hint=variant_hints.get("series_base"),
            )
            timings_ms["variant"] = int((time.perf_counter() - t0) * 1000)
        else:
            finalize_terminal_raw_cleanup(material_id, file_id, reason="index_skipped_terminal")

    except SoftTimeLimitExceeded:
        logger.warning(
            "Материал %s: мягкий лимит времени до индексации — финализирую статус",
            material_id,
        )
        handle_soft_time_limit_terminal(material_id, file_id, context)
    except Exception as exc:  # noqa: BLE001 — транзиентный сбой отдаём на Celery retry
        if reraise_transient and _is_transient_worker_error(exc):
            raise
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        _w().update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])
        finalize_terminal_raw_cleanup(material_id, file_id, reason="failed_terminal")
    finally:
        total_ms = int((time.perf_counter() - t_proc) * 1000)
        logger.info(
            "pipeline_stage_timings: material_id=%s stage=process total_ms=%d download_ms=%d sanitize_ms=%d extract_ms=%d vision_ms=%d index_ms=%d variant_ms=%d",
            material_id,
            total_ms,
            timings_ms["download"],
            timings_ms["sanitize"],
            timings_ms["extract"],
            timings_ms["vision"],
            timings_ms["index"],
            timings_ms["variant"],
        )


def _run_bound_index_task(task, material_id: int, storage_key: str) -> None:  # noqa: ANN001
    """Обёртка bound-задачи Celery: файловый Redis-лок + lease и авто-ретраи."""
    retries = int(getattr(getattr(task, "request", None), "retries", 0) or 0)
    max_retries = int(getattr(task, "max_retries", INDEX_TASK_MAX_RETRIES) or INDEX_TASK_MAX_RETRIES)

    use_legacy_hook = _w()._acquire_material_lock is not _DEFAULT_ACQUIRE_MATERIAL_LOCK
    file_id: int | None = None
    lock_key = ""
    if use_legacy_hook:
        acquired, lock_token = _w()._acquire_material_lock(material_id)
    else:
        file_id, _ = _w()._resolve_file_info(material_id, storage_key)
        acquired, lock_token, lock_key = acquire_file_lock(material_id, file_id, storage_key)

    if not acquired:
        if retries < max_retries:
            countdown = min(120, 15 * (2 ** max(0, retries)))
            logger.warning(
                "Материал %s (file=%s): лок занят другим воркером — retry %d/%d через %ds",
                material_id,
                file_id,
                retries + 1,
                max_retries,
                countdown,
            )
            raise task.retry(
                exc=MaterialLockBusyError(f"material {material_id} file {file_id} is locked"),
                countdown=countdown,
            )
        logger.warning(
            "Материал %s (file=%s): лок занят после %d попыток — пропускаю дубликат задачи",
            material_id,
            file_id,
            max_retries,
        )
        return

    lease_cb = (
        (lambda: extend_file_lease(file_id, lock_token, storage_key, material_id=material_id))
        if (not use_legacy_hook and lock_token)
        else None
    )
    try:
        if _w()._process is _process:
            _process(
                material_id,
                storage_key,
                reraise_transient=(retries < max_retries),
                lease_cb=lease_cb,
            )
        else:
            _w()._process(material_id, storage_key, reraise_transient=(retries < max_retries))
    except Exception as exc:  # noqa: BLE001
        if retries < max_retries and _is_transient_worker_error(exc):
            countdown = _retry_countdown(retries)
            logger.warning(
                "Материал %s: транзиентный сбой (%s: %s) — retry %d/%d через %ds",
                material_id,
                type(exc).__name__,
                exc,
                retries + 1,
                max_retries,
                countdown,
            )
            raise task.retry(exc=exc, countdown=countdown)
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        _w().update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])
        finalize_terminal_raw_cleanup(material_id, file_id, reason="failed_terminal")
    finally:
        if use_legacy_hook:
            _w()._release_material_lock(material_id, lock_token)
        else:
            release_file_lock(lock_key, lock_token, file_id, storage_key, material_id=material_id)
