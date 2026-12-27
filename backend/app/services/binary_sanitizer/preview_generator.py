"""Генератор WebP-превью поверх уже очищенных файлов `BinarySanitizer` (Фаза F.2)."""
from __future__ import annotations

import io
import logging
import os
import tempfile

from PIL import Image

from .image_redactor import _clean_image_pixels
from .models import (
    PREVIEW_DPI,
    PREVIEW_MAX_PAGES,
    PREVIEW_MAX_WIDTH,
    PREVIEW_WEBP_QUALITY,
    TEMPFILE_THRESHOLD_BYTES,
    _IMAGE_EXTS,
    _clean_ext,
    _import_pymupdf,
    pkg_attr,
)

logger = logging.getLogger(__name__)


def generate_webp_previews(
    clean_bytes: bytes,
    ext: str,
    *,
    max_pages: int = PREVIEW_MAX_PAGES,
    source_path: str | None = None,
) -> list[bytes]:
    """Генерирует WebP-превью СТРОГО поверх уже очищенных `clean_bytes` (или `source_path`)."""
    if not clean_bytes and not source_path:
        return []
    clean_ext = _clean_ext(ext)
    limit = max(1, int(max_pages or PREVIEW_MAX_PAGES))
    previews: list[bytes] = []

    if clean_ext == "pdf":
        try:
            fitz = pkg_attr("_import_pymupdf", _import_pymupdf)()
        except ImportError:
            return []
        doc = None
        tmp_path: str | None = None
        try:
            if source_path:
                doc = fitz.open(source_path, filetype="pdf")
            elif len(clean_bytes) > TEMPFILE_THRESHOLD_BYTES:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(clean_bytes)
                    tmp_path = tf.name
                doc = fitz.open(tmp_path, filetype="pdf")
            else:
                doc = fitz.open(stream=clean_bytes, filetype="pdf")
            if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
                return []
            count = min(limit, int(doc.page_count))
            zoom = PREVIEW_DPI / 72.0
            mat = fitz.Matrix(zoom, zoom)
            for pno in range(count):
                pix = doc[pno].get_pixmap(matrix=mat, alpha=False)
                try:
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    if img.width > PREVIEW_MAX_WIDTH:
                        new_h = max(1, int(img.height * (PREVIEW_MAX_WIDTH / float(img.width))))
                        img = img.resize((PREVIEW_MAX_WIDTH, new_h), Image.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format="WEBP", quality=PREVIEW_WEBP_QUALITY, method=4)
                    previews.append(buf.getvalue())
                finally:
                    del pix
        except Exception as exc:  # noqa: BLE001
            logger.warning("generate_webp_previews(pdf) error: %s", exc)
            return []
        finally:
            if doc is not None:
                doc.close()
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            try:
                fitz.TOOLS.store_shrink(100)
            except Exception:  # noqa: BLE001
                pass
        return previews

    if f".{clean_ext}" in _IMAGE_EXTS:
        try:
            with Image.open(io.BytesIO(clean_bytes)) as img:
                clean = _clean_image_pixels(img)
                if clean.width > PREVIEW_MAX_WIDTH:
                    new_h = max(1, int(clean.height * (PREVIEW_MAX_WIDTH / float(clean.width))))
                    clean = clean.resize((PREVIEW_MAX_WIDTH, new_h), Image.LANCZOS)
                buf = io.BytesIO()
                clean.save(buf, format="WEBP", quality=PREVIEW_WEBP_QUALITY, method=4)
                previews.append(buf.getvalue())
        except Exception as exc:  # noqa: BLE001
            logger.warning("generate_webp_previews(image) error: %s", exc)
            return []
        return previews

    return []
