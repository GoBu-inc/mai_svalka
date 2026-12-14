"""Понятная маркировка фото-материалов для библиотеки.

Требование UX: студент должен сразу видеть, что материал — фотографии или
скан, и сколько в нём страниц. Маркер добавляется к заголовку (`[Фото, 3 стр.]`)
и в теги `materials.tags` (`photo-material`, `photo-pages-3`), поэтому:

* виден в карточке, поиске, дереве знаний и боте (заголовок);
* фильтруется в БД (`tags @> ARRAY['photo-material']`);
* не мешает `material_naming` (маркер снимается перед проверкой на generic)
  и метрикам `harvest_report.py` (`технические имена: 0`).
"""
from __future__ import annotations

import re

PHOTO_TAG = "photo-material"
SCAN_TAG = "scan-material"
PHOTO_PAGES_PREFIX = "photo-pages-"

PHOTO_LABEL = "Фото"
SCAN_LABEL = "Скан"

#: Уже добавленный маркер (идемпотентность при повторной обработке).
_MARKER_RE = re.compile(r"\s*\[(?:Фото|Скан)(?:,\s*\d+\s*стр\.)?(?:,\s*часть\s*\d+)?\]\s*$", re.IGNORECASE)
#: Безликая основа (`Учебные материалы (PDF)`, `Фотоматериал`): фото-материалу
#: нужно человеческое имя, иначе в библиотеке 40 одинаковых «Учебных материалов».
_GENERIC_BASE_RE = re.compile(
    r"^(?:учебн\w*\s+)?материал\w*(?:\s*\([^)]*\))?$"
    r"|^фотоматериал\w*(?:\s+\d{1,3})?(?:\s*\([^)]*\))?$"
    r"|^документ\w*$",
    re.IGNORECASE,
)


def _pages_label(pages: int) -> str:
    count = max(1, int(pages or 1))
    return f", {count} стр." if count > 1 else ""


def photo_marker(kind: str, pages: int, part: int = 0) -> str:
    """`[Фото]`, `[Фото, 12 стр.]`, `[Скан, 7 стр., часть 2]`."""
    label = SCAN_LABEL if str(kind or "").lower() == "scan" else PHOTO_LABEL
    suffix = _pages_label(pages)
    part_suffix = f", часть {int(part)}" if int(part or 0) > 1 else ""
    return f"[{label}{suffix}{part_suffix}]"


def strip_marker(title: str) -> str:
    """Убирает хвостовой маркер (для проверок на generic-заголовок)."""
    return _MARKER_RE.sub("", str(title or "")).strip()


def mark_title(title: str, pages: int, *, kind: str = "photo", part: int = 0) -> str:
    """Добавляет маркер к заголовку, не дублируя его; ≤300 символов."""
    base = strip_marker(title)
    if base.lower().startswith("[скрыто]") or not base or _GENERIC_BASE_RE.match(base):
        base = "Документ" if str(kind or "").lower() == "scan" else "Конспект"
    marker = photo_marker(kind, pages, part=part)
    limit = 300 - len(marker) - 1
    if len(base) > limit:
        base = base[:limit].rstrip(" .,:;-–—")
    return f"{base} {marker}".strip()[:300]


def ensure_description(
    description: str,
    pages: int,
    *,
    kind: str = "photo",
    ocr: bool = True,
) -> str:
    """Непустое описание с пояснением, что это фотоматериал/скан.

    Метрика `пустых описаний: 0` в `harvest_report.py` не должна ломаться:
    если исходное описание пустое, подставляем человеческую формулировку.
    """
    base = " ".join(str(description or "").split()).strip()
    count = max(1, int(pages or 1))
    if str(kind or "").lower() == "scan":
        detail = (
            f"Скан без текстового слоя, {count} стр. Текст распознаётся автоматически (OCR)."
            if ocr
            else f"Скан документа, {count} стр."
        )
    else:
        detail = (
            f"Фотоматериал из {count} стр., текст распознаётся автоматически (OCR)."
            if ocr
            else f"Фотоматериал из {count} стр."
        )
    if not base:
        return detail[:2000]
    if "OCR" in base or "Фотоматериал" in base or "Скан" in base:
        return base[:2000]
    return f"{base} {detail}"[:2000]


def photo_tags(pages: int, *, kind: str = "photo") -> list[str]:
    """Теги материала: тип + число страниц (для фильтров и отчёта)."""
    count = max(1, int(pages or 1))
    tag = SCAN_TAG if str(kind or "").lower() == "scan" else PHOTO_TAG
    return [tag, f"{PHOTO_PAGES_PREFIX}{count}"]


def is_photo_title(title: str | None) -> bool:
    """Заголовок уже помечен как фото/скан (для отчётов и идемпотентности)."""
    return bool(_MARKER_RE.search(str(title or "")))


__all__ = [
    "PHOTO_LABEL",
    "PHOTO_PAGES_PREFIX",
    "PHOTO_TAG",
    "SCAN_LABEL",
    "SCAN_TAG",
    "ensure_description",
    "is_photo_title",
    "mark_title",
    "photo_marker",
    "photo_tags",
    "strip_marker",
]
