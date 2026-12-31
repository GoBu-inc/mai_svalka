"""Вспомогательные шаги конвейера индексации `worker_pipeline` (Batch 1 split)."""
from __future__ import annotations

import logging
import sys
from typing import Any

from minio.error import S3Error
from sqlalchemy import text

from .services import material_naming
from .services.applicability_service import (
    acquire_material_lock_sync,
    clear_material_applicability_sync,
    refresh_material_applicability_sync,
)
from .services.public_sanitize import sanitize_vision_summary
from .services.variant_folder_service import process_variant_folder_after_index
from .worker_helpers import (
    _build_vision_meta_payload,
    _extract_page_count_from_tags,
    _has_other_file_chunks,
)
from .worker_locks import finalize_terminal_raw_cleanup
from .worker_moderation import _current_moderation, _is_locked_quarantine
from .worker_sanitization import _resolve_clean_fallback_record

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]


def _wp():
    return sys.modules.get("app.worker_pipeline")


def _call_wp(name: str, default: Any, *args: Any, **kwargs: Any) -> Any:
    wp = _wp()
    fn = getattr(wp, name, default) if wp is not None else default
    return fn(*args, **kwargs)


def _refresh_applicability_best_effort(material_id: int) -> None:
    """Обновляет `centroid_embedding`/`material_applicability` при раннем выходе `ready`."""
    try:
        with _w()._db_engine().begin() as conn:
            refresh_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — безопасно для mock-движков и не роняет воркер
        logger.warning(
            "Материал %s: не удалось обновить applicability при раннем ready: %s",
            material_id,
            exc,
        )


def resolve_reusable_clean_file(
    material_id: int,
    storage_key: str,
    file_id: int | None,
) -> tuple[dict[str, Any] | None, str, int | None, bool]:
    """Проверяет, можно ли переиспользовать уже очищенный объект вместо `quarantine-raw/`."""
    file_rec = _w()._resolve_file_record(material_id, storage_key)
    sanitized_ok = False
    if file_rec is not None:
        rec_status = str(file_rec.get("sanitization_status") or "").strip().lower()
        rec_key = str(file_rec.get("storage_key") or "")
        if (
            rec_status in ("clean", "skipped_official")
            and rec_key
            and not rec_key.startswith("quarantine-raw/")
        ):
            if rec_key != storage_key:
                logger.info(
                    "Материал %s: безопасный retry — загружаю %s вместо %s",
                    material_id,
                    rec_key,
                    storage_key,
                )
                storage_key = rec_key
            file_id = int(file_rec["id"])
            sanitized_ok = True
    return file_rec, storage_key, file_id, sanitized_ok


def download_with_clean_fallback(
    material_id: int,
    storage_key: str,
    file_rec: dict[str, Any] | None,
    file_id: int | None,
    sanitized_ok: bool,
) -> tuple[bool, bytes, str, dict[str, Any] | None, int | None, bool]:
    """Скачивает объект из MinIO с идемпотентным fallback на `clean` запись при NoSuchKey."""
    try:
        data = _w()._download(storage_key)
        return True, data, storage_key, file_rec, file_id, sanitized_ok
    except S3Error as dl_exc:
        if getattr(dl_exc, "code", "") not in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
            raise
        clean_rec = _call_wp(
            "_resolve_clean_fallback_record",
            _resolve_clean_fallback_record,
            material_id,
            storage_key,
            file_id=file_id,
        )
        if clean_rec is None:
            logger.warning(
                "Материал %s: объект %s не найден в MinIO и clean fallback отсутствует",
                material_id,
                storage_key,
            )
            _w().update_status(
                material_id,
                "failed",
                "Исходный файл отсутствует в хранилище (NoSuchKey).",
            )
            return False, b"", storage_key, file_rec, file_id, sanitized_ok
        clean_key = str(clean_rec["storage_key"])
        try:
            data = _w()._download(clean_key)
        except S3Error as clean_exc:
            if getattr(clean_exc, "code", "") in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
                _w().update_status(
                    material_id,
                    "failed",
                    "Исходный и очищенный файлы отсутствуют в хранилище.",
                )
                return False, b"", storage_key, file_rec, file_id, sanitized_ok
            raise
        logger.info(
            "Материал %s: идемпотентный retry — исходник %s уже удалён, использую %s",
            material_id,
            storage_key,
            clean_key,
        )
        return True, data, clean_key, clean_rec, int(clean_rec["id"]), True


def is_upgraded_clean_reindex(
    context: dict[str, Any],
    *,
    needs_sanitize: bool,
    file_rec: dict[str, Any] | None,
    media_tagged: bool,
    kind: str,
) -> bool:
    """True для повторной индексации уже approved/clean апгрейднутого файла (без траты LLM/Vision)."""
    title_source = str(context.get("title_source") or "").strip().lower()
    return (
        _current_moderation(context) == "approved"
        and not needs_sanitize
        and file_rec is not None
        and bool(file_rec.get("legacy_storage_key"))
        and title_source not in ("", "raw", "filename")
        and str(file_rec.get("sanitization_status") or "").strip().lower()
        in ("clean", "skipped_official")
        and not media_tagged
        and kind != _w().extractors.KIND_IMAGE
    )


def compute_page_count(
    kind: str,
    data: bytes,
    tags: list[str],
    context: dict[str, Any],
) -> int | None:
    """Вычисляет число страниц из бинарника, тегов или legacy-заголовка."""
    computed: int | None = None
    if kind == _w().extractors.KIND_PDF:
        pdf_pages = _w().extractors.pdf_page_count(data)
        if pdf_pages > 0:
            computed = pdf_pages
    elif kind == _w().extractors.KIND_IMAGE:
        computed = 1
    if computed is None:
        computed = _extract_page_count_from_tags(tags)
    if computed is None:
        computed = material_naming.extract_legacy_title_tags(
            str(context.get("title") or "")
        ).page_count
    return computed


def handle_other_kind_terminal(
    material_id: int,
    file_id: int | None,
    file_count: int,
    kind: str,
    context: dict[str, Any],
    manual_approved: bool,
    computed_source_kind: str | None,
    computed_page_count: int | None,
) -> None:
    """Финализация неиндексируемого формата (`KIND_OTHER`) с переводом в `pending` и cleanup."""
    if file_count > 1 and _has_other_file_chunks(material_id, file_id):
        _w().update_status(material_id, "ready", None, sync_chunk_count=True)
        _call_wp(
            "finalize_terminal_raw_cleanup",
            finalize_terminal_raw_cleanup,
            material_id,
            file_id,
            reason="kind_other_multifile",
        )
        return
    if _current_moderation(context) != "rejected" and not manual_approved:
        _w()._set_moderation_status(
            material_id, "pending", _w().extractors.UNSUPPORTED_NOTE
        )
    _w().update_status(
        material_id,
        "ready",
        _w().extractors.UNSUPPORTED_NOTE,
        indexing_notice_code="empty_or_unindexable",
        sync_chunk_count=True,
        source_kind=computed_source_kind,
        page_count=computed_page_count,
    )
    _call_wp("_refresh_applicability_best_effort", _refresh_applicability_best_effort, material_id)
    _call_wp(
        "finalize_terminal_raw_cleanup",
        finalize_terminal_raw_cleanup,
        material_id,
        file_id,
        reason="kind_other_terminal",
    )
    logger.info("Материал %s: формат не индексируется (%s) → pending", material_id, kind)


def handle_vision_cover_needs_review(
    material_id: int,
    file_id: int | None,
    vision_meta: dict[str, Any],
    review_note: str,
    computed_source_kind: str | None,
    computed_page_count: int | None,
) -> None:
    """Оставляет PDF с обложкой-логотипом в `pending`, очищает старые чанки и raw."""
    _w()._set_moderation_status(material_id, "pending", review_note)
    try:
        with _w()._db_engine().begin() as conn:
            acquire_material_lock_sync(conn, material_id)
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("UPDATE materials SET centroid_embedding = NULL WHERE id = :id"),
                {"id": material_id},
            )
            clear_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Vision: не удалось очистить чанки карантина обложки материала %s: %s",
            material_id,
            exc,
        )
    _w().update_status(
        material_id,
        "ready",
        None,
        indexing_notice_code=None,
        sync_chunk_count=True,
        vision_meta=_build_vision_meta_payload(vision_meta, "", needs_review=True),
        source_kind=computed_source_kind,
        page_count=computed_page_count,
    )
    _call_wp(
        "finalize_terminal_raw_cleanup",
        finalize_terminal_raw_cleanup,
        material_id,
        file_id,
        reason="vision_needs_review",
    )
    logger.info(
        "Vision: материал %s оставлен в pending — обложка PDF, без индексации чанков",
        material_id,
    )


def handle_ocr_empty_terminal(
    material_id: int,
    file_id: int | None,
    file_count: int,
    kind: str,
    context: dict[str, Any],
    manual_approved: bool,
    vision_meta: dict[str, Any] | None,
    computed_source_kind: str | None,
    computed_page_count: int | None,
) -> None:
    """Финализация PDF/изображения с пустым OCR без потери файла."""
    logger.info("Материал %s: OCR не распознал текст (%s)", material_id, kind)
    if file_count > 1 and _has_other_file_chunks(material_id, file_id):
        _w().update_status(material_id, "ready", None, sync_chunk_count=True)
        _call_wp(
            "finalize_terminal_raw_cleanup",
            finalize_terminal_raw_cleanup,
            material_id,
            file_id,
            reason="ocr_empty_multifile",
        )
        return
    if _current_moderation(context) != "rejected" and not manual_approved:
        _w()._set_moderation_status(
            material_id, "pending", _w().extractors.OCR_EMPTY_NOTE
        )
    vm_clean_title = str((vision_meta or {}).get("title") or "").strip()
    vm_clean_summary = sanitize_vision_summary(
        (vision_meta or {}).get("summary") or vm_clean_title
    )
    _w().update_status(
        material_id,
        "ready",
        _w().extractors.OCR_EMPTY_NOTE,
        indexing_notice_code="ocr_empty",
        sync_chunk_count=True,
        vision_summary=vm_clean_summary,
        vision_meta=_build_vision_meta_payload(vision_meta, vm_clean_title),
        source_kind=computed_source_kind,
        page_count=computed_page_count,
    )
    _call_wp("_refresh_applicability_best_effort", _refresh_applicability_best_effort, material_id)
    _call_wp(
        "finalize_terminal_raw_cleanup",
        finalize_terminal_raw_cleanup,
        material_id,
        file_id,
        reason="ocr_empty_terminal",
    )


def is_material_indexed_ok(material_id: int) -> bool:
    """Проверяет, что материал имеет >0 чанков и не отклонён/не в карантине ПДн."""
    try:
        with _w()._db_engine().begin() as conn:
            row = conn.execute(
                text(
                    "SELECT moderation_status, moderation_note, COALESCE(chunk_count, 0) "
                    "FROM materials WHERE id = :id"
                ),
                {"id": int(material_id)},
            ).fetchone()
            if row is None or len(row) < 3:
                return False
            mod_st = str(row[0] or "").strip().lower()
            mod_note = str(row[1] or "").strip()
            chunks = int(row[2] or 0)
            if mod_st == "rejected" or chunks <= 0:
                return False
            if _is_locked_quarantine({"moderation_status": mod_st, "moderation_note": mod_note}):
                return False
            return True
    except Exception:  # noqa: BLE001
        return False


def handle_soft_time_limit_terminal(
    material_id: int,
    file_id: int | None,
    context: dict[str, Any],
) -> None:
    """Обрабатывает SoftTimeLimitExceeded: не оставляет 0-чанк approved в статусе ready."""
    cur_mod = _current_moderation(context)
    cur_chunks = 0
    try:
        with _w()._db_engine().begin() as conn:
            row = conn.execute(
                text(
                    "SELECT moderation_status, COALESCE(chunk_count, 0) "
                    "FROM materials WHERE id = :id"
                ),
                {"id": int(material_id)},
            ).fetchone()
            if row is not None and len(row) >= 2:
                cur_mod = str(row[0] or "").strip().lower()
                cur_chunks = int(row[1] or 0)
    except Exception:  # noqa: BLE001
        pass

    note_txt = _w().SOFT_TIME_LIMIT_NOTE
    if cur_chunks == 0:
        if cur_mod == "approved":
            _w()._set_moderation_status(material_id, "pending", note_txt)
        _w().update_status(material_id, "failed", note_txt)
    else:
        _w().update_status(material_id, "ready", note_txt)
    _call_wp(
        "finalize_terminal_raw_cleanup",
        finalize_terminal_raw_cleanup,
        material_id,
        file_id,
        reason="soft_time_limit_terminal",
    )


def run_post_index_variant_and_cleanup(
    material_id: int,
    file_id: int | None,
    *,
    is_orig_indexer: bool,
    series_base_hint: str | None = None,
) -> None:
    """Склейка вариантов после индексации и очистка `quarantine-raw/` (если не слито)."""
    pv_kw: dict[str, Any] = {"file_id": file_id}
    if series_base_hint:
        pv_kw["series_base_hint"] = series_base_hint
    merged_target_id = _call_wp(
        "process_variant_folder_after_index",
        process_variant_folder_after_index,
        material_id,
        **pv_kw,
    )
    if merged_target_id != material_id:
        return
    if is_orig_indexer:
        _call_wp(
            "finalize_terminal_raw_cleanup",
            finalize_terminal_raw_cleanup,
            material_id,
            file_id,
            reason="post_index_terminal",
        )
