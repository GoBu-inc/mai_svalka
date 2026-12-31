"""Сохранение отзывов: entity resolution + дедупликация + пересчёт статистики."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.privacy_core.public_contacts import mask_public_contacts  # noqa: E402

from .. import repository
from ..adapters.base import ReviewItem
from ..censorship import ACTION_PENDING, ACTION_REJECT, check_text
from ..logging_setup import get_logger
from ..teachers.resolver import find_or_create_teacher
from ..teachers.stats import review_hash

logger = get_logger("pipeline.reviews")


def save_reviews(
    items: list[ReviewItem],
    *,
    source_id: int | None,
    department_map: dict[str, int] | None = None,
) -> int:
    """Возвращает число новых (не дублирующихся) отзывов."""
    if not items:
        return 0

    department_map = department_map or repository.department_ids_by_code()
    saved = 0
    touched: set[int] = set()

    for item in items:
        if not item.teacher_name or len(item.text) < 10:
            continue

        # Пакет C (Контур 2): hard_block/спам в отзывах не публикуем, мат маскируем
        # (`censor_mask` сохраняет оценку и полезную критику преподавателя).
        verdict = check_text(item.text, mask_profanity=True)
        if verdict.action in (ACTION_REJECT, ACTION_PENDING):
            logger.info(
                "Отзыв отклонён цензурой (%s): %s", verdict.action, item.teacher_name
            )
            continue
        clean_text = mask_public_contacts(
            verdict.cleaned_text or item.text, strict=True
        )

        teacher_id = find_or_create_teacher(
            full_name=item.teacher_name,
            department_code=item.department_code,
            subjects=[item.subject] if item.subject else None,
            department_map=department_map,
        )
        if not teacher_id:
            continue

        inserted = repository.upsert_review(
            {
                "teacher_id": teacher_id,
                "source_id": source_id,
                "source_url": item.url[:1000],
                "raw_text": clean_text,
                "rating": item.rating,
                "review_date": item.review_date,
                "review_hash": review_hash(
                    source_url=item.url,
                    teacher_name=item.teacher_name,
                    text=clean_text,
                    review_date=item.review_date,
                    teacher_id=teacher_id,
                ),
            }
        )
        if inserted:
            saved += 1
            touched.add(teacher_id)

    for teacher_id in touched:
        try:
            repository.refresh_review_stats(teacher_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось пересчитать статистику %s: %s", teacher_id, exc)

    logger.info("Отзывов сохранено: %s (затронуто преподавателей: %s)", saved, len(touched))
    return saved


def save_teachers(candidates: list[Any], *, department_map: dict[str, int] | None = None) -> int:
    """Сохраняет найденных на официальных страницах преподавателей."""
    if not candidates:
        return 0
    department_map = department_map or repository.department_ids_by_code()
    saved = 0
    for candidate in candidates:
        teacher_id = find_or_create_teacher(
            full_name=candidate.full_name,
            department_code=candidate.department_code,
            academic_degree=candidate.academic_degree,
            official_url=candidate.official_url,
            subjects=list(candidate.subjects or []),
            bio=candidate.bio,
            department_map=department_map,
        )
        if teacher_id:
            saved += 1
    logger.info("Преподавателей обработано: %s", saved)
    return saved
