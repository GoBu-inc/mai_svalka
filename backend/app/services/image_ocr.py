"""OCR изображений и PDF-сканов — без torch/sentence-transformers.

Модуль сознательно не импортирует `app.worker`/`app.ai_service`: его можно
проверять отдельным процессом (`python -m tests.test_worker_photo_ocr`) и он не
увеличивает память воркера. Используется `worker._process` для фото-конспектов
и сканов без текстового слоя.

Ключевые свойства:
* страницы PDF рендерятся и распознаются **по одной** (`first_page=i`), поэтому
  пик RAM не зависит от длины конспекта;
* каждая страница отделяется `--- Страница N ---`, чтобы текст читался
  монолитом и индексировался в `document_chunks`;
* пустой/нечитаемый лист не бросает исключение — воркер поставит `ready` с
  пометкой и файл останется доступным.
"""
from __future__ import annotations

import gc
import io
import logging
import re

import pytesseract
from pdf2image import convert_from_bytes
from PIL import Image, ImageOps

from . import extractors

logger = logging.getLogger(__name__)


def pdf_is_scan(pdf_bytes: bytes, *, min_chars: int = 100, max_probe_pages: int = 5) -> bool:
    """PDF — скан без текстового слоя? (проверяем первые `max_probe_pages` страниц)."""
    try:
        import pymupdf  # noqa: PLC0415 — лёгкий импорт только для PDF

        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            total = 0
            for index, page in enumerate(doc):
                if index >= max(1, int(max_probe_pages)):
                    break
                text = str(page.get_text("text") or "")
                total += len(re.findall(r"[0-9A-Za-zА-Яа-яЁё]", text))
                if total >= max(1, int(min_chars)):
                    return False
            return True
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 — битый PDF считаем сканом
        return True


def ocr_image(image: Image.Image, lang: str = "rus+eng") -> str:
    """OCR одной страницы (rus+eng); пустая строка, если текста нет."""
    prepared = image
    try:
        prepared = ImageOps.exif_transpose(image)
    except Exception:  # noqa: BLE001 — битая ориентация
        prepared = image
    if prepared.mode not in ("RGB", "L"):
        prepared = prepared.convert("RGB")
    return str(pytesseract.image_to_string(prepared, lang=lang or "rus+eng") or "").strip()


def extract_image_text(data: bytes, *, lang: str = "rus+eng") -> tuple[str, str | None]:
    """Фото/скан-картинка → текст OCR с разделителем страницы."""
    with Image.open(io.BytesIO(data)) as image:
        text = ocr_image(image, lang=lang)
    if not text:
        return "", None
    return extractors.page_separator(1) + text + "\n", None


def extract_pdf_text(
    pdf_bytes: bytes,
    *,
    lang: str = "rus+eng",
    max_pages: int = 40,
    dpi: int = 200,
    min_chars: int = 100,
) -> tuple[str, str | None]:
    """Текст PDF по страницам; если слоя нет — постраничный OCR."""
    try:
        page_texts = extractors.extract_pdf_pages(pdf_bytes)
    except Exception as exc:  # noqa: BLE001 — битый PDF отдадим в OCR как скан
        logger.info("Не удалось прочитать текстовый слой PDF (%s) — OCR", exc)
        page_texts = []
    joined = "".join(
        extractors.page_separator(index) + (text or "").strip() + "\n"
        for index, text in enumerate(page_texts, start=1)
        if (text or "").strip()
    )
    if len(joined.strip()) >= max(1, int(min_chars)):
        return joined, None

    page_count = len(page_texts) or extractors.pdf_page_count(pdf_bytes)
    limit = min(max(1, page_count or 1), max(1, int(max_pages)))
    logger.info("Текстовый слой отсутствует или мал — OCR %s стр. (dpi=%s)", limit, dpi)
    parts: list[str] = []
    for page in range(1, limit + 1):
        images = []
        try:
            images = convert_from_bytes(
                pdf_bytes, dpi=max(100, int(dpi)), first_page=page, last_page=page
            )
            if not images:
                continue
            text = ocr_image(images[0], lang=lang)
            if text:
                parts.append(extractors.page_separator(page) + text + "\n")
        except Exception as exc:  # noqa: BLE001 — одна битая страница не рвёт PDF
            logger.warning("OCR страницы %s не удался: %s", page, exc)
        finally:
            for image in images:
                try:
                    image.close()
                except Exception:  # noqa: BLE001
                    pass
            gc.collect()
    note = (
        extractors.OCR_LIMIT_NOTE.format(pages=limit)
        if page_count and page_count > limit
        else None
    )
    return "".join(parts), note


__all__ = ["extract_image_text", "extract_pdf_text", "ocr_image", "pdf_is_scan"]
