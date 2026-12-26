"""Слой 2/3: фото -> детерминированный многостраничный PDF (только Pillow, без раздувания RAM)."""
from __future__ import annotations

import hashlib
import io
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from ..config import settings

PHOTO_TAG = "photo-material"
SCAN_TAG = "scan-material"
PHOTO_PAGES_TAG = "photo-pages-{}"

_FIXED_DATE = "D:20000101000000"
_PDF_ID_RE = re.compile(rb"(/ID\s*\[\s*<)([0-9A-Fa-f]+)(>\s*<)([0-9A-Fa-f]+)(>\s*\])")
_PHOTO_MARKER_RE = re.compile(r"\[\s*(?:фото|скан)", re.IGNORECASE)


def normalize_page(
    data: bytes,
    *,
    max_side: int | None = None,
    quality: int | None = None,
) -> bytes:
    """Фото -> JPEG с EXIF-поворотом, даунскейлом и без метаданных."""
    limit = max(400, int(max_side or settings.ugc_photo_max_side))
    jpeg_quality = min(95, max(40, int(quality or settings.ugc_photo_jpeg_quality)))
    with Image.open(io.BytesIO(data)) as source:
        prepared = ImageOps.exif_transpose(source)
        if prepared.mode not in ("RGB", "L"):
            prepared = prepared.convert("RGB")
        if max(prepared.size) > limit:
            prepared = prepared.copy()
            prepared.thumbnail((limit, limit), Image.Resampling.LANCZOS)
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


def _read_page_bytes(item: Any) -> bytes:
    if isinstance(item, (bytes, bytearray)):
        return bytes(item)
    read_fn = getattr(item, "read_bytes", None)
    if callable(read_fn):
        return read_fn()
    read_all = getattr(item, "read_all_bytes", None)
    if callable(read_all):
        return read_all()
    return b""


def build_pdf(
    pages: Sequence[Any],
    *,
    max_side: int | None = None,
    quality: int | None = None,
    title: str = "",
) -> bytes:
    """Последовательно нормализует фото и склеивает их в один PDF (`CORE-107`)."""
    selected = [page for page in pages if page]
    if not selected:
        raise ValueError("no pages to merge")

    clean_title = str(title or "").strip()[:200]
    with tempfile.TemporaryDirectory(prefix="ugc_pdf_") as tmp_dir:
        page_paths: list[Path] = []
        for idx, item in enumerate(selected):
            blob = _read_page_bytes(item)
            if not blob:
                continue
            norm_jpeg = normalize_page(blob, max_side=max_side, quality=quality)
            del blob
            page_path = Path(tmp_dir) / f"p_{idx:04d}.jpg"
            page_path.write_bytes(norm_jpeg)
            del norm_jpeg
            page_paths.append(page_path)

        if not page_paths:
            raise ValueError("no pages to merge")

        images: list[Image.Image] = []
        output = io.BytesIO()
        try:
            for p_path in page_paths:
                img = Image.open(p_path)
                if img.mode != "RGB":
                    converted = img.convert("RGB")
                    img.close()
                    img = converted
                images.append(img)

            kwargs: dict[str, object] = {
                "save_all": True,
                "append_images": images[1:],
                "creator": "Student Hub",
                "producer": "Student Hub",
                "creationDate": _FIXED_DATE,
                "modDate": _FIXED_DATE,
            }
            if clean_title:
                kwargs["title"] = clean_title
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
    from . import extractors

    try:
        return int(extractors.pdf_page_count(pdf_bytes))
    except Exception:  # noqa: BLE001
        return 0


def has_photo_marker(title: str) -> bool:
    return bool(_PHOTO_MARKER_RE.search(str(title or "")))


def photo_title(base_title: str, pages: int) -> str:
    title = str(base_title or "").strip()
    count = max(1, int(pages))
    if has_photo_marker(title):
        return title[:300]
    marker = f"[Фото, {count} стр.]" if count > 1 else "[Фото]"
    if not title:
        return marker
    return f"{title} {marker}"[:300]


def photo_tags(pages: int) -> list[str]:
    count = max(1, int(pages))
    return [PHOTO_TAG, PHOTO_PAGES_TAG.format(count)]


def photo_description(pages: int, base: str = "") -> str:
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
