"""Подготовка метаданных, ПДн-очистка, LLM-нейминг и UGC-аудит для _index_text (W5-02)."""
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
from .services.outbox import collect_file_minio_keys, stage_delete_minio_object_sync
from .services.privacy import (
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
from .services.teacher_verify import parse_author, same_person
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_helpers import (
    MIN_TEXT_CHARS,
    PRIVACY_RESIDUAL_NOTE,
    RESIDUAL_PII_QUARANTINE_NOTE,
    STUDENT_UPLOADER_KINDS,
    VISION_META_MIN_CONFIDENCE,
    VISION_PENDING_NOTE,
    VISION_PII_JOURNAL_NOTE,
    _VISION_VALID_SOURCE_KINDS,
    _build_vision_meta_payload,
    _detect_source_kind,
    _extract_page_count_from_tags,
    _resolve_file_info,
    should_apply_vision_title,
)
from .worker_moderation import (
    _current_moderation,
    _is_locked_quarantine,
    _is_pii_quarantined,
    _quarantine_pii,
    _reject_non_educational,
    _reject_ugc_material,
    _sanitize_vision_text,
    _set_moderation_status,
    is_manually_approved,
    is_student_source,
)
from .worker_vision import vision_meta_priority


def _prepare_index_metadata(
    material_id: int,
    storage_key: str,
    extracted_text: str,
    note: str | None = None,
    *,
    anonymous: bool = False,
    skip_metadata_llm: bool = False,
    skip_naming_llm: bool = False,
    vision_meta: dict | None = None,
    approve_moderation: bool = False,
    file_id: int | None = None,
    file_count: int = 0,
    source_kind: str | None = None,
    page_count: int | None = None,
) -> dict[str, Any] | None:
    """Чистит текст, тянет метаданные, пишет чанки и ставит `ready`/`failed`.

    `approve_moderation=True` (вердикт Vision: учебный материал) переводит
    фото/скан из карантина `pending` в `approved` и ставит `moderated_at=now()`
    в той же транзакции, что и метаданные; `rejected` не воскрешается.
    """
    extracted_text = _w().extractors.clean_extracted_text(extracted_text)
    # M-2: контакты (e-mail, телефоны, личные ссылки/ники) вырезаются из ВСЕХ
    # материалов — не только из студенческого архива. ФИО преподавателей
    # сохраняются: правило трогает только контакты и ссылки.
    extracted_text = mask_contacts(extracted_text)
    # W0-01 (P0-09): студенческий источник — `anonymous-source` ИЛИ загрузка
    # web/бот; остальным (практики/методички) — мягкая `sanitize_student_pii`.
    context = _w()._material_context(material_id)
    if file_id is None and file_count == 0 and storage_key:
        file_id, file_count = _resolve_file_info(material_id, storage_key)
    is_multifile = bool(file_id is not None and file_count > 1)
    student_source = anonymous or (
        str(context.get("uploader_kind") or "").strip().lower() in STUDENT_UPLOADER_KINDS
    )
    if not student_source:
        extracted_text = sanitize_student_pii(extracted_text)

    if student_source:
        # Двойная защита (Фаза 6): scraper уже обезличил файл, но перед записью
        # чанков повторно вырезаем ФИО/контакты/ссылки/шифры групп. Если ПДн
        # остались — строгий проход; если и он не помог, чанки НЕ пишем вовсе
        # (аудит 11.12.2026, P0-1: «обезличено 8916 → 8916» было ложным успехом).
        before = len(extracted_text)
        extracted_text = sanitize_text(extracted_text)
        residual = residual_pii(extracted_text)
        if residual:
            extracted_text = sanitize_text(extracted_text, strict=True)
            residual = residual_pii(extracted_text)
        logger.info(
            "Материал %s: студенческий архив — текст обезличен (%s → %s симв.), остаток: %s",
            material_id,
            before,
            len(extracted_text),
            ",".join(residual) or "нет",
        )
        if residual:
            logger.warning(
                "privacy_residual material=%s categories=%s — чанки не записаны",
                material_id,
                ",".join(residual),
            )
            _w()._quarantine_pii(material_id, RESIDUAL_PII_QUARANTINE_NOTE, context)
            _w().update_status(material_id, "ready", PRIVACY_RESIDUAL_NOTE)
            return

    if not extracted_text.strip():
        logger.warning("Материал %s: текст не извлечён вообще", material_id)
        _w().update_status(material_id, "failed", _w().extractors.NO_TEXT_NOTE)
        return None

    # --- Анти-мусорный гейт F.2: бинарный/CJK-мусор, шаблоны, одиночный титульник, журнал ---
    from .services import title_quality as _tq

    _is_junk_fn = getattr(_tq, "is_junk_text_content", None)
    _is_cover_fn = getattr(_tq, "is_cover_page_only", None)
    existing_title_raw = str(context.get("title") or "")
    existing_disc_raw = str(context.get("discipline") or "")
    existing_filename_raw = str(context.get("filename") or "")
    manual_ok = is_manually_approved(context)
    if callable(_is_junk_fn) and not manual_ok:
        is_junk, junk_reason = _is_junk_fn(
            extracted_text,
            discipline=existing_disc_raw,
            title=existing_title_raw,
            filename=existing_filename_raw,
        )
        if is_junk:
            logger.warning(
                "Материал %s: отсеян анти-мусорным гейтом (%s)", material_id, junk_reason
            )
            _reject_non_educational(
                material_id,
                f"непригодное содержимое ({junk_reason})",
                note_prefix="Анти-мусорный гейт",
            )
            return None

    confirmed_vision_summary = bool(
        (
            vision_meta
            and vision_meta.get("is_educational") is True
            and str(vision_meta.get("summary") or "").strip()
        )
        or (
            isinstance(context.get("vision_meta"), dict)
            and context["vision_meta"].get("is_educational") is True
            and str(context.get("vision_summary") or "").strip()
        )
    )
    eff_page_count = page_count if page_count is not None else context.get("page_count")
    if callable(_is_cover_fn) and not confirmed_vision_summary and not manual_ok:
        if _is_cover_fn(extracted_text, page_count=eff_page_count):
            logger.warning(
                "Материал %s: одиночный титульный лист без содержания работы (cover_only)",
                material_id,
            )
            _reject_non_educational(
                material_id,
                "одиночный титульный лист без содержания работы (cover_only)",
                note_prefix="Анти-мусорный гейт",
            )
            return None

    eff_source_kind = str(source_kind or context.get("source_kind") or "").strip().lower()
    if (student_source or eff_source_kind in ("photo", "scan", "handwritten")) and not manual_ok:
        if is_personal_journal(extracted_text):
            logger.warning(
                "Материал %s: журнал посещаемости/оценок/ведомость — карантин ПДн без чанков",
                material_id,
            )
            _w()._quarantine_pii(material_id, VISION_PII_JOURNAL_NOTE, context)
            _w().update_status(material_id, "ready", None)
            return None

    if skip_metadata_llm:
        # Материалы scraper уже классифицированы на этапе сбора, а
        # anonymous-source вообще не использует teacher из LLM. Повторный вызов
        # DeepSeek в фоне не делаем (см. app/services/metadata_policy.py).
        logger.info(
            "Материал %s: метаданные заданы scraper — LLM не вызывается", material_id
        )
        ai_meta: dict = {}
    else:
        logger.info("Анализ метаданных для материала %s...", material_id)
        ai_meta = _w().extract_metadata_sync(
            extracted_text, provider=metadata_provider(_w().settings.worker_llm_provider)
        )
    ai_title = clean_placeholder(ai_meta.get("title", ""))
    if ai_title and material_naming.is_noisy_title(ai_title):
        ai_title = ""
    ai_disc = clean_placeholder(ai_meta.get("discipline", ""))
    # Для студенческого источника преподавателя из LLM не берём: модель легко
    # подставит сюда автора-студента с титульника.
    ai_teacher = "" if student_source else clean_placeholder(ai_meta.get("teacher", ""))
    ai_course = normalize_course(ai_meta.get("course"))

    # --- Авто-нейминг (Фаза 7D-1): generic title / служебное описание → DeepSeek ---
    # Фон, под дневным стоп-краном (llm_budget); при наличии Vision-описания LLM
    # повторно не вызывается (экономия токенов).
    existing_title = str(context.get("title") or "")
    existing_description = str(context.get("description") or "")
    names = None
    if (
        not skip_naming_llm
        and material_naming.needs_naming(existing_title, existing_description)
        and not vision_meta
    ):
        names = material_naming.suggest_names(
            content_text=extracted_text,
            discipline=str(context.get("discipline") or ""),
            material_type=str(context.get("type") or "other"),
            filename=str(context.get("filename") or ""),
            course=context.get("course"),
            material_id=material_id,
        )
        logger.info(
            "Материал %s: авто-нейминг (%s) → «%s»", material_id, names.source, names.title
        )

    # Пакет F1: автоматический AI-аудит UGC. Студенческая загрузка лежит в
    # `pending` только на время фоновой проверки: воркер сам переводит её в
    # `approved` (с нормализованным заголовком/предметом) или `rejected`
    # (с удалением файлов из MinIO и `material_files`).
    audit_verdict: dict | None = None
    uploader_kind = str(context.get("uploader_kind") or "").strip().lower()
    if (
        str(context.get("moderation_status") or "approved") == "pending"
        and not _is_locked_quarantine(context)
        and uploader_kind in {"web", "bot", "test"}
        and not vision_meta
        and not approve_moderation
    ):
        from .services.ugc_audit import PENDING_BUDGET_NOTE, audit_ugc

        audit_verdict = audit_ugc(
            material_id,
            title=existing_title,
            description=existing_description,
            text=extracted_text,
            filename=str(context.get("filename") or ""),
        )
        if audit_verdict.get("verdict") == "reject":
            _w()._reject_ugc_material(
                material_id, str(audit_verdict.get("reason") or "не учебный материал")
            )
            return
        if audit_verdict.get("verdict") == "approve":
            approve_moderation = True
            logger.info(
                "AI-аудит UGC: материал %s одобрен → «%s» (%s)",
                material_id,
                audit_verdict.get("title"),
                audit_verdict.get("reason"),
            )
        else:
            _w()._set_moderation_status(
                material_id,
                "pending",
                str(audit_verdict.get("reason") or PENDING_BUDGET_NOTE)[:500],
            )
    audit_title = str((audit_verdict or {}).get("title") or "").strip()
    audit_subject = str((audit_verdict or {}).get("subject") or "").strip()
    if audit_subject and not ai_disc:
        ai_disc = audit_subject[:200]

    vision_title = clean_placeholder((vision_meta or {}).get("title") or "")
    vision_title = material_naming.extract_legacy_title_tags(vision_title).clean_title
    if vision_title and (
        material_naming.is_noisy_title(vision_title)
        or material_naming.is_generic_title(vision_title)
    ):
        vision_title = ""
    vision_summary = str((vision_meta or {}).get("summary") or "").strip()[:600]
    vision_subject = clean_placeholder((vision_meta or {}).get("subject_name") or "")
    vision_teacher = clean_placeholder((vision_meta or {}).get("teacher_hint") or "")
    vision_db_type = str((vision_meta or {}).get("db_type") or "").strip() or None
    vision_subject_id = (vision_meta or {}).get("subject_id")
    # W0-01 (P0-07) + W2-03: описание/заголовок Vision ВСЕГДА проходят полную очистку
    # (strict для студенческих источников) — несанитизированный `vision_summary`
    # не попадает ни в `description`, ни в `vision_summary`, ни в `search_tsv`.
    vision_title, vision_summary = _sanitize_vision_text(
        vision_title, vision_summary, student_source=student_source
    )
    if vision_title and (
        material_naming.is_generic_title(vision_title)
        or material_naming.is_noisy_title(vision_title)
    ):
        vision_title = ""
    if student_source and (
        residual_pii(vision_summary) or residual_pii(vision_title)
    ):
        logger.warning("Материал %s: остаточные ПДн в описании Vision — не публикуем", material_id)
        vision_title, vision_summary = "", ""
        approve_moderation = False
    existing_title_source = str(context.get("title_source") or "legacy").strip().lower()
    existing_vm = context.get("vision_meta") if isinstance(context.get("vision_meta"), dict) else {}
    existing_vision_conf = existing_vm.get("confidence") if existing_vm else None
    vision_conf = float((vision_meta or {}).get("confidence") or 0.0)
    vision_priority = vision_meta_priority(vision_meta)
    vision_title_allowed = should_apply_vision_title(
        existing_title=existing_title,
        existing_title_source=existing_title_source,
        vision_title=vision_title,
        vision_confidence=vision_conf,
        existing_vision_confidence=(
            float(existing_vision_conf) if existing_vision_conf is not None else None
        ),
        is_educational=(vision_meta or {}).get("is_educational") if vision_meta else False,
        is_prohibited=bool((vision_meta or {}).get("is_prohibited")) if vision_meta else False,
    )
    vision_meta_db = _build_vision_meta_payload(vision_meta, vision_title)
    vision_meta_json = json.dumps(vision_meta_db, ensure_ascii=False) if vision_meta_db else None
    safe_source_kind = source_kind if source_kind in _VISION_VALID_SOURCE_KINDS else ""
    safe_page_count = int(page_count) if (page_count is not None and int(page_count) > 0) else None
    vision_teacher_id: int | None = None
    vision_teacher_set = False
    if vision_teacher and (student_source or vision_priority):
        resolved_teacher, resolved_teacher_id = _w()._resolve_vision_teacher(
            vision_teacher, anonymous=student_source
        )
        if resolved_teacher:
            vision_teacher = resolved_teacher
            vision_teacher_id = resolved_teacher_id
            vision_teacher_set = bool(vision_priority)
        else:
            # Неподтверждённую подпись не публикуем даже как заполнение пустого поля.
            vision_teacher = ""
    approve_note = None
    if approve_moderation:
        if (audit_verdict or {}).get("verdict") == "approve":
            approve_note = (
                f"AI-аудит UGC: учебный материал ({audit_verdict.get('title') or 'материал'})"
            )[:500]
        else:
            vision_label = vision_title or "учебный материал"
            approve_note = f"AI Vision: учебный материал ({vision_label})"[:500]
    # W2-03 (A.1, Баг 1+2): иерархия title_source и очистка legacy-тегов.
    existing_title_bad = (
        material_naming.is_generic_title(existing_title)
        or material_naming.is_noise_title(existing_title)
        or material_naming.is_noisy_title(existing_title)
    )
    replace_title = False
    new_title: str | None = None
    new_title_source = ""
    if vision_title_allowed:
        replace_title = True
        new_title = vision_title
        new_title_source = "vision"
    elif audit_title and audit_title != existing_title and existing_title_source != "manual":
        # Пакет F1: AI-аудит UGC нормализовал заголовок (мусор/обрыв → осмысленный).
        replace_title = True
        new_title = audit_title
        new_title_source = "llm"
    elif names and names.title and existing_title_bad and existing_title_source != "manual":
        replace_title = True
        new_title = names.title
        new_title_source = "llm" if names.source == "llm" else "heuristic"
    if not replace_title and existing_title_source != "manual":
        # Пакет F1 / F.2: generic/noise/OCR-мусор/оборванный заголовок (в т.ч. при
        # skip_naming_llm=True) не должен остаться в approved — заменяем детерминированно.
        from .services.title_quality import is_garbage_or_broken_title

        if existing_title_bad or is_garbage_or_broken_title(existing_title):
            def _is_bad_candidate(val: str | None) -> bool:
                return (
                    not val
                    or material_naming.is_generic_title(val)
                    or material_naming.is_noise_title(val)
                    or material_naming.is_noisy_title(val)
                    or is_garbage_or_broken_title(val)
                )

            candidate_title = material_naming.title_from_text(extracted_text)
            if _is_bad_candidate(candidate_title):
                candidate_title = material_naming.fallback_title(
                    discipline=str(context.get("discipline") or ""),
                    material_type=str(context.get("type") or "other"),
                    filename=str(context.get("filename") or ""),
                    course=context.get("course"),
                    material_id=material_id,
                )
            candidate_title = material_naming.extract_legacy_title_tags(candidate_title).clean_title
            if candidate_title and candidate_title != existing_title:
                replace_title = True
                new_title = candidate_title[:200]
                new_title_source = "heuristic"
    if replace_title and new_title:
        new_title = material_naming.extract_legacy_title_tags(new_title).clean_title[:200] or new_title[:200]
    replace_description = False
    new_desc: str | None = None
    if vision_priority and vision_summary:
        replace_description = True
        new_desc = vision_summary
    elif (
        names
        and names.description
        and material_naming.is_service_description(existing_description)
    ):
        replace_description = True
        new_desc = names.description
    # W0-01 (P0-09): описание тоже без шифров групп/студбилетов/подписей студента.
    _desc_clean = (
        (lambda value: sanitize_text(value, strict=True))
        if student_source
        else sanitize_student_pii
    )
    if replace_description and new_desc:
        new_desc = _desc_clean(new_desc)
    elif existing_description:
        cleaned_existing = _desc_clean(existing_description)
        if cleaned_existing != existing_description:
            replace_description = True
            new_desc = cleaned_existing
            existing_description = cleaned_existing
    tsv_title = (
        new_title
        if replace_title and new_title
        else (existing_title or vision_title or ai_title or "")
    )
    tsv_description = (
        new_desc
        if replace_description and new_desc
        else (existing_description or vision_summary)
    )
    tsv_discipline = (
        vision_subject
        if vision_priority and vision_subject
        else (context.get("discipline") or ai_disc)
    )
    return dict(locals())
