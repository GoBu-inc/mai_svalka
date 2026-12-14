"""Слой 2/3: фото → детерминированный многостраничный PDF (только Pillow).

Без `img2pdf` (его нет в образе `backend` и пересборка не требуется):
Pillow сохраняет все страницы одним `/Pages`-деревом, а детерминированность
обеспечивается тремя приёмами:

1. метаданные страницы вычищаются полностью (EXIF/GPS/модель телефона/ICC):
   JPEG перекодируется из **нового** `Image`, а не из исходного объекта;
2. в PDF передаются фиксированные `creationDate`/`modDate` (01.01.2000);
3. `/ID` в trailer нормализуется по содержимому (`_stabilize_pdf_id`) — Pillow
   пишет туда значение, зависящее от байтов, но при переупаковке оно может
   отличаться, поэтому подменяем его детерминированно, сохраняя длину
   (xref-смещения не ломаются).

Маркировка (`[Фото]` / `[Фото, N стр.]`, тег `photo-material`) совпадает с
`scraper/photo_marking.py`, чтобы метрики `harvest_report.py` не сломались.
"""
from __future__ import annotations

import hashlib
import io
import re

from PIL import Image, ImageOps

from ..config import settings

PHOTO_TAG = "photo-material"
SCAN_TAG = "scan-material"
PHOTO_PAGES_TAG = "photo-pages-{}"

#: Фиксированные даты PDF — иначе sha256 менялся бы каждую секунду.
#: Формат PDF-строки (`D:YYYYMMDDHHmmSS`), а не `datetime`: Pillow пишет её как есть.
_FIXED_DATE = "D:20000101000000"

# /ID [<hex><hex>] — единственное место с «плавающим» содержимым.
_PDF_ID_RE = re.compile(rb"(/ID\s*\[\s*<)([0-9A-Fa-f]+)(>\s*<)([0-9A-Fa-f]+)(>\s*\])")

_PHOTO_MARKER_RE = re.compile(r"\[\s*(?:фото|скан)", re.IGNORECASE)


def normalize_page(
    data: bytes,
    *,
    max_side: int | None = None,
    quality: int | None = None,
) -> bytes:
    """Фото → JPEG с EXIF-поворотом, даунскейлом и **без метаданных**.

    Память: одна страница за раз (`thumbnail` + временный буфер).
    """
    limit = max(400, int(max_side or settings.ugc_photo_max_side))
    jpeg_quality = min(95, max(40, int(quality or settings.ugc_photo_jpeg_quality)))
    with Image.open(io.BytesIO(data)) as source:
        prepared = ImageOps.exif_transpose(source)
        if prepared.mode not in ("RGB", "L"):
            prepared = prepared.convert("RGB")
        if max(prepared.size) > limit:
            prepared = prepared.copy()
            prepared.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        # Новый объект: ни EXIF, ни GPS, ни `Make`/`Model`, ни ICC-профиля.
        clean = Image.new("RGB", prepared.size)
        clean.paste(prepared.convert("RGB") if prepared.mode != "RGB" else prepared)
        output = io.BytesIO()
        clean.save(output, format="JPEG", quality=jpeg_quality, optimize=False)
        return output.getvalue()


def _hex_of_length(digest: str, length: int) -> bytes:
    if length <= 0:
        return b""
    return (digest * (length // len(digest) + 1))[:length].encode("ascii")


def _stabilize_pdf_id(pdf: bytes) -> bytes:
    """Подменяет `/ID` значением из содержимого (длина сохраняется)."""
    matches = list(_PDF_ID_RE.finditer(pdf))
    if not matches:
        return pdf
    seed = hashlib.sha256(_PDF_ID_RE.sub(b"/ID[]", pdf)).hexdigest()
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



def build_pdf(
    pages: list[bytes],
    *,
    max_side: int | None = None,
    quality: int | None = None,
    title: str = "",
) -> bytes:
    """Склеивает фото в один PDF. Порядок страниц = порядок `pages`."""
    selected = [page for page in pages if page]
    if not selected:
        raise ValueError("no pages to merge")

    normalized = [
        normalize_page(page, max_side=max_side, quality=quality) for page in selected
    ]
    images = [Image.open(io.BytesIO(page)).convert("RGB") for page in normalized]
    output = io.BytesIO()
    kwargs: dict[str, object] = {
        "save_all": True,
        "append_images": images[1:],
        "creator": "Student Hub",
        "producer": "Student Hub",
        "creationDate": _FIXED_DATE,
        "modDate": _FIXED_DATE,
    }
    clean_title = str(title or "").strip()[:200]
    if clean_title:
        kwargs["title"] = clean_title
    try:
        images[0].save(output, format="PDF", **kwargs)
    finally:
        for image in images:
            try:
                image.close()
            except Exception:  # noqa: BLE001
                pass
    return _stabilize_pdf_id(output.getvalue())


def page_count(pdf_bytes: bytes) -> int:
    """Количество страниц PDF (0 — битый файл)."""
    from . import extractors  # ленивый импорт: PyMuPDF нужен только здесь

    try:
        return int(extractors.pdf_page_count(pdf_bytes))
    except Exception:  # noqa: BLE001
        return 0


def has_photo_marker(title: str) -> bool:
    """Заголовок уже помечен как фото/скан — второй маркер не добавляем."""
    return bool(_PHOTO_MARKER_RE.search(str(title or "")))


def photo_title(base_title: str, pages: int) -> str:
    """`Название [Фото, N стр.]`; маркер не дублируется."""
    title = str(base_title or "").strip()
    count = max(1, int(pages))
    if has_photo_marker(title):
        return title[:300]
    marker = f"[Фото, {count} стр.]" if count > 1 else "[Фото]"
    if not title:
        return marker
    return f"{title} {marker}"[:300]


def photo_tags(pages: int) -> list[str]:
    """Теги фото-материала (совместимы с `harvest_report.py` и бейджем ФОТО)."""
    count = max(1, int(pages))
    return [PHOTO_TAG, PHOTO_PAGES_TAG.format(count)]


def photo_description(pages: int, base: str = "") -> str:
    """Непустое описание: сколько страниц и что текст распознаётся автоматически."""
    count = max(1, int(pages))
    prefix = str(base or "").strip()
    tail = f"Фотоматериал из {count} стр., текст распознаётся автоматически (OCR)."
    return f"{prefix} {tail}".strip()[:1000]


__all__ = [
    "PHOTO_PAGES_TAG",
    "PHOTO_TAG",
    "SCAN_TAG",
    "build_pdf",
    "has_photo_marker",
    "normalize_page",
    "page_count",
    "photo_description",
    "photo_tags",
    "photo_title",
]
