"""Карантин, ПДн-блокировка, пропуск и отклонение материалов в воркере (W5-02)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
import urllib3.exceptions
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from minio.error import S3Error
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from . import storage
from .config import settings
from .llm_client import LLMUnavailable
from .ml_embed import get_embeddings
from .rag_prompts import extract_metadata_sync
from .redis_client import get_sync_redis
from .services import binary_sanitizer
from .services import extractors
from .services import image_ocr
from .services import material_naming
from .services import material_types
from .services import vision
from .services.materials_service import normalize_course
from .services.metadata_policy import metadata_provider, should_skip_metadata_llm
from .services.ai_cache import bump_ai_cache_epoch_sync
from .services.applicability_service import (
    acquire_material_lock_sync,
    clear_material_applicability_sync,
)
from .services.outbox import collect_file_minio_keys, stage_delete_minio_object_sync
from .services.privacy import (
    SanitizeContext,
    clean_placeholder,
    is_anonymous_material,
    is_personal_journal,
    mask_contacts,
    residual_pii,
    sanitize_student_pii,
    sanitize_text,
    sanitize_title,
)
from .services.censorship import censor_mask
from .services.public_sanitize import sanitize_vision_summary
from .services.teacher_name_index import get_teacher_name_index
from .services.teacher_verify import parse_author, same_person
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_locks import cleanup_raw_storage_keys_sync
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_helpers import (
    AUTO_MODERATION_NOTE_PREFIXES,
    LOCKED_QUARANTINE_NOTE_PREFIXES,
    PII_QUARANTINE_NOTE_PREFIXES,
    PRIVACY_RESIDUAL_NOTE,
    STUDENT_UPLOADER_KINDS,
    VISION_PENDING_NOTE,
    VISION_PII_JOURNAL_NOTE,
    VISION_PII_RESIDUAL_NOTE,
)


def _set_moderation_status(
    material_id: int,
    moderation_status: str,
    note: str | None = None,
    *,
    moderated: bool = False,
) -> None:
    """Ставит `moderation_status`/`moderation_note` (без падения воркера).

    W0-01 (P1-08): `rejected` — финальное решение, воркер его не перезаписывает.
    """
    try:
        sets = ["moderation_status = :st", "moderation_note = :note", "updated_at = now()"]
        if moderated:
            sets.append("moderated_at = now()")
        with _w()._db_engine().begin() as conn:
            if str(moderation_status).strip().lower() != "approved":
                acquire_material_lock_sync(conn, material_id)
            conn.execute(
                text(
                    f"UPDATE materials SET {', '.join(sets)} WHERE id = :id "
                    "AND COALESCE(moderation_status, '') <> 'rejected'"
                ),
                {
                    "st": str(moderation_status)[:20],
                    "note": (str(note)[:500] if note else None),
                    "id": material_id,
                },
            )
            if str(moderation_status).strip().lower() != "approved":
                clear_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — модерация не должна ронять воркер
        logger.error(
            "Не удалось обновить модерацию материала %s на %s: %s",
            material_id,
            moderation_status,
            exc,
        )


def is_student_source(tags: list[str] | None, uploader_kind: str | None) -> bool:
    """W0-01 (P0-09): студенческий источник — `anonymous-source` ИЛИ загрузка web/бот."""
    kind = str(uploader_kind or "").strip().lower()
    return is_anonymous_material(tags) or kind in STUDENT_UPLOADER_KINDS


def _current_moderation(context: dict | None) -> str:
    """Текущий `moderation_status` из контекста материала ('' — неизвестен)."""
    return str((context or {}).get("moderation_status") or "").strip().lower()


def is_manually_approved(context: dict | None) -> bool:
    """W0-01 (P1-08): `approved` вручную (админ), а не авто-вердиктом Vision/UGC-аудита.

    Ручным считаем `approved`, если загрузил админ, либо есть `moderated_at` и
    пометка не начинается с автоматических префиксов (`AI …`, `Фото/скан:`).
    Пустая пометка ручным решением НЕ считается: ручной approve всегда пишет
    note (`Одобрено модератором` по умолчанию), а soak-сброс 17.12.2026 обнулил
    `AI Vision:` у авто-одобренных scraper-материалов (188 строк с `moderated_at`).
    """
    ctx = context or {}
    if _current_moderation(ctx) != "approved":
        return False
    if str(ctx.get("uploader_kind") or "").strip().lower() == "admin":
        return True
    note = str(ctx.get("moderation_note") or "").strip()
    return (
        ctx.get("moderated_at") is not None
        and bool(note)
        and not note.startswith(AUTO_MODERATION_NOTE_PREFIXES)
    )


def _set_pending_if_unmoderated(material_id: int, note: str, context: dict | None) -> None:
    """Карантин `pending` только для ещё не решённых материалов (P1-08).

    Уже `approved` (ручной или авто) и `rejected` при reprocess / недоступности
    Vision не прячем и не «воскрешаем».
    """
    if _current_moderation(context) in ("approved", "rejected"):
        logger.info(
            "Материал %s: статус модерации %s сохранён (pending не ставится)",
            material_id,
            _current_moderation(context),
        )
        return
    _w()._set_moderation_status(material_id, "pending", note)


def _is_pii_quarantined(context: dict | None) -> bool:
    """Материал закрыт в карантине ПДн — фоновый reprocess/Vision его не публикует."""
    ctx = context or {}
    if _current_moderation(ctx) != "pending":
        return False
    note = str(ctx.get("moderation_note") or "").strip()
    return note.startswith(PII_QUARANTINE_NOTE_PREFIXES)


def _is_locked_quarantine(context: dict | None) -> bool:
    """Материал в принудительном карантине (ПДн или жалоба) — авто-approve запрещён."""
    ctx = context or {}
    if _current_moderation(ctx) != "pending":
        return False
    note = str(ctx.get("moderation_note") or "").strip()
    return note.startswith(LOCKED_QUARANTINE_NOTE_PREFIXES)


def _quarantine_pii(material_id: int, note: str, context: dict | None) -> bool:
    """Карантин ПДн (P0-07): `pending`, кроме ручного `approved` и `rejected`.

    Возвращает True, если статус переведён в `pending` (при этом старые чанки удаляются).
    Исключения БД НЕ глотаются (чтобы транзакционный/терминальный сбой не остался скрытым).
    """
    if _current_moderation(context) == "rejected" or is_manually_approved(context):
        logger.warning(
            "Материал %s: карантин ПДн не применён — решение модератора (%s) сохранено",
            material_id,
            _current_moderation(context),
        )
        return False
    custom_setter = _w()._set_moderation_status is not _set_moderation_status
    if custom_setter:
        _w()._set_moderation_status(material_id, "pending", note)
    staged_raw: list[str] = []
    engine = _w()._db_engine()
    try:
        with engine.begin() as conn:
            acquire_material_lock_sync(conn, material_id)
            if not custom_setter:
                conn.execute(
                    text(
                        "UPDATE materials SET moderation_status = 'pending', "
                        "moderation_note = :note, updated_at = now() "
                        "WHERE id = :id AND COALESCE(moderation_status, '') <> 'rejected'"
                    ),
                    {"note": (str(note)[:500] if note else None), "id": material_id},
                )
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("UPDATE materials SET chunk_count = 0, centroid_embedding = NULL WHERE id = :id"),
                {"id": material_id},
            )
            clear_material_applicability_sync(conn, material_id)
            staged_raw = cleanup_raw_storage_keys_sync(
                conn,
                material_id,
                reason="quarantine_pii_terminal",
                allow_all_files=True,
            )
    except Exception as exc:
        logger.error("Ошибка БД при карантине ПДн материала %s: %s", material_id, exc)
        raise
    if staged_raw:
        _w().drain_outbox_sync_best_effort(limit=max(20, len(staged_raw)), engine=engine)
    return True


_VISION_STUB_PHRASE_RE = re.compile(
    r"^(?:описание\s+изображения\s*\(?\s*deepseek\s+vision\s*\)?|titlepage|add\s+your\s+files|new[_\s]subject)$",
    re.IGNORECASE,
)


def _sanitize_vision_text(
    title: str, summary: str, *, student_source: bool
) -> tuple[str, str]:
    """Полная очистка `vision_title`/`vision_summary` ДО любой записи (P0-07, W2-03, F.2)."""
    title_value = material_naming.extract_legacy_title_tags(str(title or "")).clean_title
    summary_value = str(summary or "").replace("\x00", "").strip()
    if is_personal_journal(title_value, summary_value):
        return "", ""
    teacher_index = get_teacher_name_index()
    if student_source:
        if title_value:
            title_value = censor_mask(sanitize_title(title_value))
        if summary_value:
            summary_value = censor_mask(
                sanitize_text(
                    summary_value,
                    strict=True,
                    body_mode=True,
                    context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
                )
            )
    else:
        title_value = censor_mask(
            sanitize_student_pii(title_value, protected_teachers=teacher_index)
        )
        summary_value = censor_mask(
            sanitize_student_pii(summary_value, protected_teachers=teacher_index)
        )
    title_value = re.sub(r"\s+", " ", title_value).strip()
    summary_value = re.sub(r"«\s*»|\"\s*\"|\(\s*\)", " ", summary_value)
    summary_value = re.sub(r"\s+", " ", summary_value).strip()
    if _VISION_STUB_PHRASE_RE.match(title_value):
        title_value = ""
    if _VISION_STUB_PHRASE_RE.match(summary_value) or "описание изображения (deepseek vision)" in summary_value.lower():
        summary_value = ""
    return title_value, summary_value[:600]


def _finish_skipped(material_id: int) -> None:
    """Снимает `processing`, не трогая модерацию и `error_message` (rejected при reprocess)."""
    try:
        with _w()._db_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', updated_at = now() "
                    "WHERE id = :id AND status = 'processing'"
                ),
                {"id": material_id},
            )
    except Exception as exc:  # noqa: BLE001 — статус не должен ронять воркер
        logger.error("Не удалось снять processing у материала %s: %s", material_id, exc)


def _reject_ugc_material(material_id: int, reason: str) -> None:
    """Пакет F1 / W1-04 / W2-02a: отклоняет UGC-материал — удаление всех MinIO-объектов через Outbox."""
    reason_text = str(reason or "").strip()[:400] or "не учебный материал"
    note = f"AI-аудит UGC: {reason_text}"[:500]
    all_keys: list[str] = []
    engine = _w()._db_engine()
    from .repositories.variant_folder_repo import has_file_phashes_table_sync

    has_file_phashes = has_file_phashes_table_sync(engine)
    try:
        with engine.begin() as conn:
            acquire_material_lock_sync(conn, material_id)
            rows = conn.execute(
                text(
                    "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                    "FROM material_files WHERE material_id = :id"
                ),
                {"id": material_id},
            ).fetchall()
            file_dicts = []
            for r in rows:
                if hasattr(r, "_mapping"):
                    file_dicts.append(dict(r._mapping))
                elif isinstance(r, dict):
                    file_dicts.append(r)
                elif r:
                    file_dicts.append(
                        {
                            "id": r[0] if len(r) > 1 else None,
                            "storage_key": r[1] if len(r) > 1 else r[0],
                            "raw_storage_key": r[2] if len(r) > 2 else None,
                            "legacy_storage_key": r[3] if len(r) > 3 else None,
                            "preview_pages": r[4] if len(r) > 4 else 0,
                        }
                    )
            primary_keys, aux_keys = collect_file_minio_keys(file_dicts)
            all_keys = primary_keys + aux_keys
            if has_file_phashes:
                conn.execute(
                    text("DELETE FROM material_file_phashes WHERE material_id = :id"),
                    {"id": material_id},
                )
            conn.execute(
                text("DELETE FROM material_files WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM material_phashes WHERE material_id = :id"),
                {"id": material_id},
            )
            for key in all_keys:
                stage_delete_minio_object_sync(
                    conn,
                    storage_key=key,
                    material_id=material_id,
                    reason="ugc_audit_reject",
                )
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', moderation_status = 'rejected', "
                    "moderation_note = :note, error_message = :note, "
                    "indexing_notice_code = NULL, chunk_count = 0, files_count = 0, is_folder = false, "
                    "centroid_embedding = NULL, moderated_at = now(), updated_at = now() WHERE id = :id"
                ),
                {"note": note, "id": material_id},
            )
            clear_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — сбой БД не должен ронять воркер
        logger.error("AI-аудит UGC: не удалось отклонить материал %s: %s", material_id, exc)
        return
    _w().bump_ai_cache_epoch_sync()
    if all_keys:
        _w().drain_outbox_sync_best_effort(limit=max(20, len(all_keys)), engine=engine)
    logger.info(
        "AI-аудит UGC: материал %s отклонён (%s); поставлено удалений MinIO в outbox: %s",
        material_id,
        note,
        len(all_keys),
    )


def _reject_non_educational(
    material_id: int, reason: str, *, note_prefix: str = "AI Vision"
) -> None:
    """Отклоняет неучебное фото/скан по вердикту Vision — удаление всех MinIO-объектов через Outbox."""
    reason_text = str(reason or "").strip()[:400] or "неучебный контент"
    prefix = str(note_prefix or "AI Vision").strip() or "AI Vision"
    note = f"{prefix}: {reason_text}"[:500]
    all_keys: list[str] = []
    engine = _w()._db_engine()
    from .repositories.variant_folder_repo import has_file_phashes_table_sync

    has_file_phashes = has_file_phashes_table_sync(engine)
    try:
        with engine.begin() as conn:
            acquire_material_lock_sync(conn, material_id)
            rows = conn.execute(
                text(
                    "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                    "FROM material_files WHERE material_id = :id"
                ),
                {"id": material_id},
            ).fetchall()
            file_dicts = []
            for r in rows:
                if hasattr(r, "_mapping"):
                    file_dicts.append(dict(r._mapping))
                elif isinstance(r, dict):
                    file_dicts.append(r)
                elif r:
                    file_dicts.append(
                        {
                            "id": r[0] if len(r) > 1 else None,
                            "storage_key": r[1] if len(r) > 1 else r[0],
                            "raw_storage_key": r[2] if len(r) > 2 else None,
                            "legacy_storage_key": r[3] if len(r) > 3 else None,
                            "preview_pages": r[4] if len(r) > 4 else 0,
                        }
                    )
            primary_keys, aux_keys = collect_file_minio_keys(file_dicts)
            all_keys = primary_keys + aux_keys
            if has_file_phashes:
                conn.execute(
                    text("DELETE FROM material_file_phashes WHERE material_id = :id"),
                    {"id": material_id},
                )
            conn.execute(
                text("DELETE FROM material_files WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM document_chunks WHERE material_id = :id"),
                {"id": material_id},
            )
            conn.execute(
                text("DELETE FROM material_phashes WHERE material_id = :id"),
                {"id": material_id},
            )
            for key in all_keys:
                stage_delete_minio_object_sync(
                    conn,
                    storage_key=key,
                    material_id=material_id,
                    reason="vision_reject",
                )
            conn.execute(
                text(
                    "UPDATE materials SET status = 'ready', moderation_status = 'rejected', "
                    "moderation_note = :note, error_message = :note, "
                    "indexing_notice_code = NULL, chunk_count = 0, files_count = 0, is_folder = false, "
                    "centroid_embedding = NULL, moderated_at = now(), updated_at = now() WHERE id = :id"
                ),
                {"note": note, "id": material_id},
            )
            clear_material_applicability_sync(conn, material_id)
    except Exception as exc:  # noqa: BLE001 — сбой БД не должен ронять воркер
        logger.error("Vision: не удалось отклонить материал %s: %s", material_id, exc)
        return
    _w().bump_ai_cache_epoch_sync()
    if all_keys:
        _w().drain_outbox_sync_best_effort(limit=max(20, len(all_keys)), engine=engine)
    logger.info(
        "Vision: материал %s отклонён (%s); поставлено удалений MinIO в outbox: %s",
        material_id,
        note,
        len(all_keys),
    )
