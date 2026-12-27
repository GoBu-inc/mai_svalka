"""DeepSeek Vision: привязка предмета/преподавателя, спасение обложек PDF (W5-02)."""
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
from .services.subject_normalizer import normalize_alias_key
from .services.teacher_verify import parse_author, same_person
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]

from .worker_helpers import (
    MIN_TEXT_CHARS,
    PDF_COVER_RECHECK_PAGES,
    PDF_RECHECK_PROMPT,
    VISION_META_MIN_CONFIDENCE,
    VISION_PDF_REVIEW_NOTE,
    VISION_PENDING_NOTE,
    _build_vision_meta_payload,
    should_apply_vision_title,
)
from .worker_moderation import (
    _sanitize_vision_text,
    _set_moderation_status,
    is_manually_approved,
)


def _resolve_redirect_sync(conn, subject_id: int) -> tuple[int, str | None]:
    """Прозрачно разрешает цепочку `subject_redirects` в рамках открытой транзакции."""
    cur = int(subject_id)
    seen: set[int] = set()
    try:
        while cur not in seen and len(seen) < 6:
            seen.add(cur)
            nxt = conn.execute(
                text(
                    "SELECT canonical_subject_id FROM subject_redirects "
                    "WHERE old_subject_id = :sid LIMIT 1"
                ),
                {"sid": cur},
            ).scalar()
            if nxt is None or int(nxt) == cur:
                break
            cur = int(nxt)
        if cur != int(subject_id):
            name = conn.execute(
                text("SELECT canonical_name FROM subjects WHERE id = :sid LIMIT 1"),
                {"sid": cur},
            ).scalar()
            return cur, (str(name) if name else None)
    except Exception:  # noqa: BLE001 — в урезанных mock-БД таблицы может не быть
        return int(subject_id), None
    return cur, None


def _resolve_vision_subject(hint: str | None) -> tuple[int | None, str]:
    """Резолв `subject_hint` через `subject_aliases` (`normalize_alias_key` + `pg_trgm >= 0.65`, `subject_id <> 24`, `subject_redirects`)."""
    value = str(hint or "").strip()
    if not value:
        return None, ""
    q_norm = normalize_alias_key(value)
    if len(q_norm) < 2:
        return None, ""
    try:
        with _w()._db_engine().begin() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT sa.subject_id, s.canonical_name
                    FROM subject_aliases sa
                    JOIN subjects s ON s.id = sa.subject_id
                    WHERE sa.alias_norm = :q_norm
                      AND sa.subject_id <> 24
                    ORDER BY sa.priority DESC, sa.id ASC
                    LIMIT 1
                    """
                ),
                {"q_norm": q_norm},
            ).fetchone()
            if not row and len(q_norm) >= 3:
                try:
                    conn.execute(
                        text("SELECT set_config('pg_trgm.similarity_threshold', '0.65', true)")
                    )
                    row = conn.execute(
                        text(
                            """
                            SELECT sa.subject_id, s.canonical_name
                            FROM subject_aliases sa
                            JOIN subjects s ON s.id = sa.subject_id
                            WHERE sa.alias_norm % :q_norm
                              AND sa.subject_id <> 24
                              AND similarity(sa.alias_norm, :q_norm) >= 0.65
                            ORDER BY similarity(sa.alias_norm, :q_norm) DESC, sa.priority DESC, sa.id ASC
                            LIMIT 1
                            """
                        ),
                        {"q_norm": q_norm},
                    ).fetchone()
                except Exception:  # noqa: BLE001 — fallback без pg_trgm
                    row = None
            if not row:
                row = conn.execute(
                    text(
                        """
                        SELECT s.id, s.canonical_name
                        FROM subjects s
                        WHERE s.id <> 24
                          AND lower(s.canonical_name) = lower(:hint)
                        ORDER BY s.id
                        LIMIT 1
                        """
                    ),
                    {"hint": value},
                ).fetchone()
            if row:
                sid = int(row[0])
                cname = str(row[1] or "")
                canon_sid, canon_name = _resolve_redirect_sync(conn, sid)
                return canon_sid, (canon_name or cname)
    except Exception as exc:  # noqa: BLE001 — матч подсказки не обязателен
        logger.warning("Vision: не удалось сопоставить subject_hint %r: %s", value, exc)
        return None, ""
    return None, ""


def vision_meta_priority(vision_meta: dict | None) -> bool:
    """Приоритет метаданных Vision над эвристиками scraper (Фаза 22).

    True только когда Vision дал учебный вердикт (`is_educational != False`) и
    уверенность не ниже `VISION_META_MIN_CONFIDENCE`. Ниже порога (или без
    вердикта) старые `title`/`subject_id`/`discipline`/`type`/`teacher`/
    `description` не перезаписываются.
    """
    if not vision_meta:
        return False
    if vision_meta.get("is_educational") is False or vision_meta.get("is_prohibited"):
        return False
    try:
        confidence = float(vision_meta.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return confidence >= VISION_META_MIN_CONFIDENCE


def _resolve_vision_teacher(
    hint: str | None, *, anonymous: bool
) -> tuple[str | None, int | None]:
    """Сверка `teacher_hint` Vision со справочником `teachers` (без LLM).

    Для `anonymous-source` подпись публикуется ТОЛЬКО при точном совпадении
    (фамилия + имя/инициалы, как в `services.teacher_verify.verify_author`):
    иначе вернётся `(None, None)` и старый `teacher` останется нетронутым.
    Для обычных материалов свободная строка допустима, но `teacher_id`
    заполняется только при подтверждённом совпадении.
    """
    value = clean_placeholder(hint or "")
    if not value:
        return None, None
    identity = parse_author(value)
    canonical: str | None = None
    teacher_id: int | None = None
    if identity is not None:
        try:
            with _w()._db_engine().begin() as conn:
                rows = conn.execute(
                    text(
                        "SELECT id, full_name FROM teachers "
                        "WHERE lower(replace(coalesce(surname, ''), 'ё', 'е')) = :surname "
                        "ORDER BY id LIMIT 25"
                    ),
                    {"surname": identity.surname},
                ).fetchall()
            for row in rows:
                parsed = parse_author(str(row[1] or ""))
                if parsed is not None and same_person(identity, parsed):
                    canonical = str(row[1])
                    teacher_id = int(row[0])
                    break
        except Exception as exc:  # noqa: BLE001 — сверка не должна ронять воркер
            logger.warning("Vision: не удалось сверить teacher_hint %r: %s", value, exc)
    if canonical:
        return canonical, teacher_id
    if anonymous:
        return None, None
    return value, None


def _vision_pdf_cover_rescue(
    material_id: int,
    data: bytes,
    extracted_text: str,
    first_result: dict,
    *,
    pages_already_sent: int,
) -> dict | None:
    """Перепроверка многостраничного PDF, если Vision увидел только обложку.

    Возвращает:
    * новый результат Vision (учебный материал), если на страницах 2–3 нашёлся
      учебный контент;
    * копию `first_result` с `needs_review=True` и понятной пометкой, если
      Vision по-прежнему говорит «не учебный», но в тексте остальных страниц
      PDF уже есть содержательный учебный текст (не удаляем — `pending`);
    * `None` — ложного отказа по обложке нет, вердикт `rejected` остаётся.
    """
    # Пакет C: запрещённый контент (18+, насилие, наркотики, спам) не спасаем
    # ни перепроверкой страниц, ни содержательным текстом остальных страниц.
    if first_result.get("is_prohibited"):
        return None
    page_count = _w().vision.pdf_page_count(data)
    if page_count < 2:
        return None
    extra_checked = False
    if page_count > max(1, int(pages_already_sent)):
        start_page = max(2, int(pages_already_sent) + 1)
        end_page = min(
            max(start_page + PDF_COVER_RECHECK_PAGES - 1, 2), page_count
        )
        extra_pages = _w().vision.prepare_page_images(
            data,
            max_pages=max(1, end_page - start_page + 1),
            max_px=int(getattr(_w().settings, "vision_max_image_px", 1280) or 1280),
            quality=int(getattr(_w().settings, "vision_jpeg_quality", 75) or 75),
            is_pdf=True,
            first_page=start_page,
        )
        if extra_pages:
            extra_checked = True
            recheck = _w().vision.describe_pages(extra_pages, user_text=PDF_RECHECK_PROMPT)
            if (
                recheck
                and recheck.get("is_educational") is not False
                and not recheck.get("is_prohibited")
                and (recheck.get("title") or recheck.get("summary"))
            ):
                recheck["pdf_cover_rescue"] = True
                return recheck
    tail_text = _w().vision.text_beyond_first_page(extracted_text, skip_pages=1)
    if _w().vision.is_substantive_text(tail_text):
        review = dict(first_result)
        review["needs_review"] = True
        review["review_note"] = VISION_PDF_REVIEW_NOTE
        review["review_pages_checked"] = extra_checked
        return review
    return None


def _vision_for_material(
    material_id: int,
    data: bytes,
    kind: str,
    extracted_text: str,
    context: dict,
    *,
    force_media: bool = False,
    is_scanned_pdf: bool | None = None,
    status_out: dict | None = None,
) -> dict | None:
    """DeepSeek Vision: двойной триггер + обязательный гейт для фото/сканов.

    `status_out` (опционально) получает `{"error_kind": ..., "detail": ..., "retryable": ...}`
    для классификации ошибок (W2-02a, P2-08, B-2.4).
    """
    is_image = kind == _w().extractors.KIND_IMAGE
    if is_scanned_pdf is None:
        is_scanned_pdf = kind == _w().extractors.KIND_PDF and _w().image_ocr.pdf_is_scan(
            data, min_chars=MIN_TEXT_CHARS
        )
    subject_id = context.get("subject_id")
    should, reason = _w().vision.vision_trigger(
        _w().settings,
        is_image=is_image,
        is_scanned_pdf=is_scanned_pdf,
        ocr_text=extracted_text,
        subject_id=int(subject_id) if subject_id else None,
        force_media=bool(force_media or is_scanned_pdf),
    )
    if not should:
        logger.debug("Vision не нужен (материал %s): %s", material_id, reason)
        if status_out is not None and reason == "disabled":
            status_out.update({"error_kind": "disabled", "detail": reason, "retryable": False})
        return None
    pages = _w().vision.prepare_page_images(
        data,
        max_pages=int(getattr(_w().settings, "vision_max_pages", 2) or 2),
        max_px=int(getattr(_w().settings, "vision_max_image_px", 1280) or 1280),
        quality=int(getattr(_w().settings, "vision_jpeg_quality", 75) or 75),
        is_pdf=kind == _w().extractors.KIND_PDF,
    )
    if not pages:
        if status_out is not None:
            status_out.update({"error_kind": "no_images", "detail": "empty pages", "retryable": False})
        return None
    title = str(context.get("title") or "").strip()[:200]
    user_text = (
        f"Подпись/название материала: {title}. Опиши учебный материал на изображении. "
        "Ответ — строго JSON по схеме."
        if title
        else "Опиши учебный материал на изображении. Ответ — строго JSON по схеме."
    )
    # Уважаем возможный мок `vision.describe_pages` в существующих тестах.
    if getattr(_w().vision.describe_pages, "__module__", "") == _w().vision.__name__:
        v_res = _w().vision.describe_pages_detailed(pages, user_text=user_text)
        result = v_res.meta
        if status_out is not None:
            status_out.update(
                {
                    "error_kind": v_res.error_kind,
                    "detail": v_res.detail,
                    "retryable": v_res.retryable,
                }
            )
    else:
        result = _w().vision.describe_pages(pages, user_text=user_text)
        if status_out is not None:
            status_out.update(
                {
                    "error_kind": "ok" if result else "bad_json",
                    "detail": "",
                    "retryable": False,
                }
            )
    if not result:
        return None
    if result.get("is_prohibited"):
        # Пакет C: запрещённый контент → принудительно не учебный, без rescue.
        result["is_educational"] = False
    if (
        result.get("is_educational") is False
        and not result.get("is_prohibited")
        and kind == _w().extractors.KIND_PDF
    ):
        # Фаза 23 (P2-6): логотип/обложка на первых страницах ещё не повод
        # удалять весь PDF — перепроверяем страницы 2–3 и текст остальных страниц.
        rescued = _w()._vision_pdf_cover_rescue(
            material_id,
            data,
            extracted_text,
            result,
            pages_already_sent=len(pages),
        )
        if rescued is not None:
            result = rescued
            logger.info(
                "Vision материал %s: PDF не отклонён по обложке (%s)",
                material_id,
                "needs_review" if result.get("needs_review") else "учебный контент далее",
            )
    subject_id, subject_name = _w()._resolve_vision_subject(result.get("subject_hint"))
    result["subject_id"] = subject_id
    # Каноническое название из справочника, а если правила не сматчили подсказку —
    # сама подсказка Vision (она всё равно информативнее ветки форума).
    result["subject_name"] = subject_name or clean_placeholder(
        str(result.get("subject_hint") or "")
    )
    logger.info(
        "Vision материал %s: title=%r, type=%s, subject=%r, educational=%s, confidence=%s",
        material_id,
        result.get("title"),
        result.get("db_type"),
        result.get("subject_hint"),
        result.get("is_educational"),
        result.get("confidence"),
    )
    return result
