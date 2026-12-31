"""Склейка фото-альбома Telegram в один многостраничный PDF.

Библиотеки: **Pillow** (нормализация: EXIF-поворот, даунскейл, JPEG) + **img2pdf**
(встраивает JPEG-байты в PDF без перекодирования). PyMuPDF/torch не используются —
`scraper` остаётся лёгким.

Детерминированность критична: одинаковый набор фото из трёх разных чатов должен
дать **тот же** `sha256`, иначе кросс-чатовый дедуп (`uq_queue_sha`) не сработает
и один конспект попадёт в библиотеку трижды. Для этого:

1. `img2pdf.convert(..., nodate=True)` — без `/CreationDate` и `/ModDate`;
2. `/ID` в trailer нормализуется детерминированно (`_stabilize_pdf_id`): img2pdf
   пишет туда случайный идентификатор, и без этого два прогона с разницей в
   секунду дают разный sha256.
"""
from __future__ import annotations

import hashlib
import io
import re
import threading

from PIL import Image, ImageOps

from ..logging_setup import get_logger

logger = get_logger("tg.merge")

MAX_SIDE = 1600
JPEG_QUALITY = 80
#: Защита 768 MiB RAM контейнера `scraper`: сборка фото-PDF строго по одному потоку.
_PDF_ASSEMBLE_SEM = threading.BoundedSemaphore(1)

# /ID [<hex32><hex32>] — единственное недетерминированное место в выводе img2pdf.
_PDF_ID_RE = re.compile(rb"(/ID\s*\[\s*<)([0-9A-Fa-f]+)(>\s*<)([0-9A-Fa-f]+)(>\s*\])")


def normalize_page(data: bytes, *, max_side: int = MAX_SIDE, quality: int = JPEG_QUALITY) -> bytes:
    """Приводит изображение к JPEG нужного размера (память: одна страница за раз)."""
    with Image.open(io.BytesIO(data)) as image:
        prepared = ImageOps.exif_transpose(image)
        if prepared.mode not in ("RGB", "L"):
            prepared = prepared.convert("RGB")
        if max_side and max(prepared.size) > max_side:
            prepared.thumbnail((max_side, max_side))
        output = io.BytesIO()
        prepared.save(output, format="JPEG", quality=quality, optimize=False, progressive=False)
        return output.getvalue()


def _hex_of_length(digest: str, length: int) -> bytes:
    """Строка из `length` hex-символов (повторяем digest при нехватке)."""
    if length <= 0:
        return b""
    repeated = (digest * (length // len(digest) + 1))[:length]
    return repeated.encode("ascii")


def _stabilize_pdf_id(pdf: bytes) -> bytes:
    """Заменяет случайный `/ID` на значение, выведенное из содержимого PDF.

    Длина hex-строк сохраняется, поэтому смещения xref/startxref не ломаются.
    Seed считается по PDF, из которого уже вырезаны ВСЕ случайные `/ID`
    (в incremental-выводе img2pdf их несколько), иначе замена остаётся случайной.
    """
    matches = list(_PDF_ID_RE.finditer(pdf))
    if not matches:
        return pdf

    scrubbed = _PDF_ID_RE.sub(b"/ID[]", pdf)
    seed = hashlib.sha256(scrubbed).hexdigest()

    output = bytearray()
    previous_end = 0
    for found in matches:
        output += pdf[previous_end : found.start()]
        output += found.group(1)
        output += _hex_of_length(seed, len(found.group(2)))
        output += found.group(3)
        output += _hex_of_length(seed, len(found.group(4)))
        output += found.group(5)
        previous_end = found.end()
    output += pdf[previous_end:]
    return bytes(output)


def photos_to_pdf(
    pages: list[bytes],
    *,
    max_pages: int = 12,
    max_side: int = MAX_SIDE,
    title: str = "",
) -> bytes:
    """Склеивает фото в PDF. Порядок страниц = порядок `pages`."""
    import img2pdf

    selected = [page for page in pages if page][: max(1, max_pages)]
    if not selected:
        raise ValueError("no pages to merge")

    with _PDF_ASSEMBLE_SEM:
        normalized = [normalize_page(page, max_side=max_side) for page in selected]
        kwargs: dict[str, object] = {"nodate": True}
        if title:
            kwargs["title"] = title[:200]
        pdf = img2pdf.convert(*normalized, **kwargs)
    return _stabilize_pdf_id(pdf)


def page_count(pdf_bytes: bytes) -> int:
    """Количество страниц PDF (для тестов/логов; pypdf — только dev-зависимость)."""
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(pdf_bytes)).pages)


__all__ = ["JPEG_QUALITY", "MAX_SIDE", "normalize_page", "page_count", "photos_to_pdf"]

