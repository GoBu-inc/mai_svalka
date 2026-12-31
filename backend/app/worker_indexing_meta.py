"""Подготовка метаданных, ПДн-очистка, LLM-нейминг и UGC-аудит для _index_text (W5-02)."""
from __future__ import annotations

import json
import logging
import sys
from typing import Any

from .services import material_naming, material_types
from .services.materials_service import normalize_course
from .services.metadata_policy import metadata_provider
from .services.privacy import (
    SanitizeContext,
    clean_placeholder,
    is_personal_journal,
    mask_contacts,
    residual_code_pii,
    residual_pii,
    sanitize_code_text,
    sanitize_student_pii,
    sanitize_text,
)
from .services.teacher_name_index import get_teacher_name_index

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
from .worker_locks import finalize_terminal_raw_cleanup
from .worker_indexing_llm import (
    clean_llm_description,
    clean_llm_title,
    synthesize_metadata_with_cache,
)
from .worker_indexing_meta_helpers import (
    clean_ai_series_hint,
    handle_multifile_single_file_reject,
    strip_redacted_literal,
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
    file_kind: str | None = None,
) -> dict[str, Any] | None:
    """Чистит текст, тянет метаданные, пишет чанки и ставит `ready`/`failed`.

    `approve_moderation=True` (вердикт Vision: учебный материал) переводит
    фото/скан из карантина `pending` в `approved` и ставит `moderated_at=now()`
    в той же транзакции, что и метаданные; `rejected` не воскрешается.
    """
    context = _w()._material_context(material_id)
    if not context:
        return None
    if file_id is None and file_count == 0 and storage_key:
        file_id, file_count = _resolve_file_info(material_id, storage_key)
    eff_file_kind = str(file_kind or "").strip().lower() or _w().extractors.detect_kind(
        str(context.get("filename") or storage_key), None, None
    )
    if eff_file_kind == _w().extractors.KIND_CODE:
        extracted_text = _w().extractors.clean_extracted_text(
            extracted_text, kind=eff_file_kind
        )
    else:
        extracted_text = _w().extractors.clean_extracted_text(extracted_text)
    # M-2: контакты (e-mail, телефоны, личные ссылки/ники) вырезаются из ВСЕХ
    # материалов — не только из студенческого архива. ФИО преподавателей
    # сохраняются: правило трогает только контакты и ссылки.
    if eff_file_kind == _w().extractors.KIND_CODE:
        extracted_text = sanitize_code_text(extracted_text, strict=False)
    else:
        extracted_text = mask_contacts(extracted_text)
    # W0-01 (P0-09): студенческий источник — `anonymous-source` ИЛИ загрузка
    # web/бот; остальным (практики/методички) — мягкая `sanitize_student_pii`.
    is_multifile = bool(file_id is not None and file_count > 1)
    student_source = anonymous or (
        str(context.get("uploader_kind") or "").strip().lower() in STUDENT_UPLOADER_KINDS
    )
    teacher_index = get_teacher_name_index()
    if not student_source and eff_file_kind != _w().extractors.KIND_CODE:
        extracted_text = sanitize_student_pii(extracted_text, protected_teachers=teacher_index)

    if student_source:
        # Двойная защита (Фаза 6): scraper уже обезличил файл, но перед записью
        # чанков повторно вырезаем ФИО/контакты/ссылки/шифры групп. Если ПДн
        # остались — строгий проход; если и он не помог, чанки НЕ пишем вовсе
        # (аудит 11.12.2026, P0-1: «обезличено 8916 → 8916» было ложным успехом).
        before = len(extracted_text)
        if eff_file_kind == _w().extractors.KIND_CODE:
            extracted_text = sanitize_code_text(extracted_text, strict=True)
            residual = residual_code_pii(extracted_text, strict=True)
        else:
            extracted_text = sanitize_text(
                extracted_text,
                body_mode=True,
                context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
            )
            residual = residual_pii(
                extracted_text,
                body_mode=True,
                context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
            )
            if residual:
                extracted_text = sanitize_text(
                    extracted_text,
                    strict=True,
                    body_mode=True,
                    context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
                )
                residual = residual_pii(
                    extracted_text,
                    body_mode=True,
                    context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
                )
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
            if handle_multifile_single_file_reject(
                material_id, file_id, is_multifile=is_multifile,
                reason="multifile_residual_pii", note=RESIDUAL_PII_QUARANTINE_NOTE,
            ):
                return None
            if not _w()._quarantine_pii(material_id, RESIDUAL_PII_QUARANTINE_NOTE, context):
                finalize_terminal_raw_cleanup(material_id, file_id, reason="text_residual_manual")
            _w().update_status(material_id, "ready", PRIVACY_RESIDUAL_NOTE)
            return None

    if not extracted_text.strip():
        logger.warning("Материал %s: текст не извлечён вообще", material_id)
        if handle_multifile_single_file_reject(
            material_id, file_id, is_multifile=is_multifile,
            reason="multifile_empty_text", note=_w().extractors.NO_TEXT_NOTE, quarantine_file=False,
        ):
            return None
        if _current_moderation(context) != "rejected" and not is_manually_approved(context):
            _w()._set_moderation_status(material_id, "pending", _w().extractors.NO_TEXT_NOTE)
        _w().update_status(
            material_id,
            "ready",
            _w().extractors.NO_TEXT_NOTE,
            indexing_notice_code="empty_or_unindexable",
            sync_chunk_count=True,
        )
        finalize_terminal_raw_cleanup(material_id, file_id, reason="empty_text_terminal")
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
            if handle_multifile_single_file_reject(
                material_id, file_id, is_multifile=is_multifile,
                reason="multifile_junk_text", note=f"Анти-мусорный гейт: {junk_reason}",
            ):
                return None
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
            if handle_multifile_single_file_reject(
                material_id, file_id, is_multifile=is_multifile,
                reason="multifile_cover_only", note="Анти-мусорный гейт: cover_only",
            ):
                return None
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
            if handle_multifile_single_file_reject(
                material_id, file_id, is_multifile=is_multifile,
                reason="multifile_personal_journal", note=VISION_PII_JOURNAL_NOTE,
            ):
                return None
            if not _w()._quarantine_pii(material_id, VISION_PII_JOURNAL_NOTE, context):
                finalize_terminal_raw_cleanup(material_id, file_id, reason="text_journal_manual")
            _w().update_status(material_id, "ready", None)
            return None

    file_kind = eff_file_kind
    context_hint = " | ".join(
        p for p in (existing_title_raw, existing_filename_raw) if p
    )
    if skip_metadata_llm:
        logger.info(
            "Материал %s: LLM-синтез метаданных явно пропущен", material_id
        )
        ai_meta: dict[str, Any] = {}
        llm_meta_ok = False
    else:
        logger.info("Синтез метаданных (single JSON LLM) для материала %s...", material_id)
        ai_meta, llm_meta_ok = synthesize_metadata_with_cache(
            extracted_text=extracted_text,
            kind=file_kind,
            skip_metadata_llm=False,
            vision_meta=vision_meta,
            provider=metadata_provider(_w().settings.worker_llm_provider),
            context_hint=context_hint,
            extract_fn=_w().extract_metadata_sync,
        )

    if ai_meta.get("is_educational") is False and not manual_ok:
        rej_reason = str(ai_meta.get("reject_reason") or "не учебный материал")
        if handle_multifile_single_file_reject(
            material_id, file_id, is_multifile=is_multifile,
            reason="multifile_ai_non_educational", note=f"AI-метаданные: {rej_reason}",
        ):
            return None
        _reject_non_educational(
            material_id,
            rej_reason,
            note_prefix="AI-метаданные",
        )
        return None

    ai_title = clean_llm_title(
        ai_meta.get("title", ""),
        student_source=student_source,
        teacher_index=teacher_index,
    )
    ai_desc = clean_llm_description(
        ai_meta.get("description", ""),
        student_source=student_source,
        teacher_index=teacher_index,
    )
    ai_disc = clean_placeholder(
        ai_meta.get("discipline_raw") or ai_meta.get("discipline") or ""
    )
    # Для студенческого источника преподавателя из LLM не берём: модель легко
    # подставит сюда автора-студента с титульника.
    ai_teacher = "" if student_source else clean_placeholder(ai_meta.get("teacher", ""))
    ai_course = normalize_course(ai_meta.get("course"))
    ai_semester = material_naming.normalize_semester(ai_meta.get("semester"))
    ai_type = material_types.normalize_material_type(ai_meta.get("material_type"))
    ai_code_language = str(ai_meta.get("code_language") or "").strip()[:32] or None
    ai_series_base = clean_ai_series_hint(ai_meta.get("series_base"), student_source=student_source)
    ai_variant_label = clean_ai_series_hint(ai_meta.get("variant_label"), student_source=student_source)

    # --- Единый синтез заголовка/описания: без повторного LLM-вызова ---------
    existing_title = str(context.get("title") or "")
    existing_description = str(context.get("description") or "")
    names = None
    if (
        not skip_naming_llm
        and not llm_meta_ok
        and material_naming.needs_naming(existing_title, existing_description)
        and not vision_meta
    ):
        names = material_naming.suggest_names(
            content_text=extracted_text,
            discipline=str(context.get("discipline") or ai_disc or ""),
            material_type=str(context.get("type") or ai_type or "other"),
            filename=str(context.get("filename") or ""),
            course=context.get("course") or ai_course,
            material_id=material_id,
            use_llm=False,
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
            rej_reason = str(audit_verdict.get("reason") or "не учебный материал")
            if handle_multifile_single_file_reject(
                material_id, file_id, is_multifile=is_multifile,
                reason="multifile_ugc_reject", note=f"AI-аудит UGC: {rej_reason}",
            ):
                return None
            _w()._reject_ugc_material(material_id, rej_reason)
            return None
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
        residual_pii(
            vision_summary,
            body_mode=True,
            context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
        )
        or residual_pii(
            vision_title,
            body_mode=True,
            context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
        )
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
        elif vision_meta:
            vision_label = vision_title or "учебный материал"
            approve_note = f"AI Vision: учебный материал ({vision_label})"[:500]
        else:
            approve_note = "Авто-одобрено после обезличивания"
    # W2-03 (A.1, Баг 1+2): иерархия title_source и очистка legacy-тегов.
    existing_title_bad = (
        material_naming.is_generic_title(existing_title)
        or material_naming.is_noise_title(existing_title)
        or material_naming.is_noisy_title(existing_title)
        or _tq.is_garbage_or_broken_title(existing_title)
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
    elif (
        ai_title
        and existing_title_source != "manual"
        and (
            existing_title_bad
            or existing_title_source in ("raw", "filename", "heuristic", "legacy")
        )
    ):
        replace_title = True
        new_title = ai_title
        new_title_source = "llm"
    elif names and names.title and existing_title_bad and existing_title_source != "manual":
        replace_title = True
        new_title = names.title
        new_title_source = "llm" if names.source == "llm" else "heuristic"
    if not replace_title and existing_title_source != "manual":
        # Пакет F1 / F.2 / M3: generic/noise/OCR-мусор/оборванный заголовок (в т.ч. при
        # исчерпании квоты LLM) не должен остаться в approved — детерминированный fallback
        # с сохранением title_source='heuristic' для последующего добора в autoheal_fast.
        if existing_title_bad:
            def _is_bad_candidate(val: str | None) -> bool:
                return (
                    not val
                    or material_naming.is_generic_title(val)
                    or material_naming.is_noise_title(val)
                    or material_naming.is_noisy_title(val)
                    or _tq.is_garbage_or_broken_title(val)
                )

            candidate_title = material_naming.title_from_text(extracted_text)
            if _is_bad_candidate(candidate_title):
                candidate_title = material_naming.fallback_title(
                    discipline=str(context.get("discipline") or ai_disc or ""),
                    material_type=str(context.get("type") or ai_type or "other"),
                    filename=str(context.get("filename") or ""),
                    course=context.get("course") or ai_course,
                    material_id=material_id,
                    has_text=bool(extracted_text.strip()),
                )
            candidate_title = material_naming.extract_legacy_title_tags(candidate_title).clean_title
            if candidate_title and candidate_title != existing_title:
                replace_title = True
                new_title = candidate_title[:200]
                new_title_source = "heuristic"
            elif not llm_meta_ok and not skip_metadata_llm:
                new_title_source = "heuristic"
    if replace_title and new_title:
        cleaned_nt = strip_redacted_literal(material_naming.extract_legacy_title_tags(new_title).clean_title)
        if not cleaned_nt or len(cleaned_nt) < 5 or material_naming.is_generic_title(cleaned_nt):
            replace_title = False
            new_title = None
            new_title_source = ""
        else:
            new_title = cleaned_nt[:200]
    replace_description = False
    new_desc: str | None = None
    if vision_priority and vision_summary:
        replace_description = True
        new_desc = vision_summary
    elif ai_desc and (
        material_naming.is_service_description(existing_description)
        or material_naming.is_garbage_description(existing_description)
        or not existing_description.strip()
    ):
        replace_description = True
        new_desc = ai_desc
    elif (
        names
        and names.description
        and material_naming.is_service_description(existing_description)
    ):
        replace_description = True
        new_desc = names.description
    # W0-01 (P0-09): описание тоже без шифров групп/студбилетов/подписей студента.
    _desc_clean = (
        (
            lambda value: sanitize_text(
                value,
                strict=True,
                body_mode=True,
                context=SanitizeContext(body_mode=True, protected_teachers=teacher_index),
            )
        )
        if student_source
        else (lambda value: sanitize_student_pii(value, protected_teachers=teacher_index))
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
