"""Агрегаты по отзывам: детерминированный хэш и статистика."""
from __future__ import annotations

import hashlib
import re
from typing import Any

_SPACE_RE = re.compile(r"\s+")


def normalize_review_text(text: str | None) -> str:
    """Нормализация текста отзыва для дедупликации (регистр, ё→е, пробелы)."""
    return _SPACE_RE.sub(" ", (text or "").strip().lower().replace("ё", "е")).strip()


def review_hash(
    *,
    source_url: str,
    teacher_name: str,
    text: str,
    review_date: Any = None,
    teacher_id: int | None = None,
) -> str:
    """Стабильный хэш отзыва: защита от дублей при повторных обходах.

    W2-04: нормализуем текст (регистр, `ё→е`, пробелы). При переданном `teacher_id`
    хэш не зависит от плавающей даты или вариантов ФИО/URL со страницы-источника.
    """
    norm_text = normalize_review_text(text)[:2000]
    if teacher_id is not None:
        payload = f"t:{int(teacher_id)}|{norm_text}"
    else:
        payload = "|".join(
            [
                (source_url or "").strip(),
                (teacher_name or "").strip().lower().replace("ё", "е"),
                norm_text,
                str(review_date or ""),
            ]
        )
    return hashlib.sha256(payload.encode("utf-8", "ignore")).hexdigest()


def average_rating(reviews: list[dict[str, Any]]) -> float | None:
    values = [float(r["rating"]) for r in reviews if r.get("rating") is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 2)
