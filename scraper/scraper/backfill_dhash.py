"""Backfill dHash для исторических фото-материалов (Фаза 18).

Идемпотентная CLI-команда `python -m scraper backfill-dhash`:
проходит по всем фото/сканам с тегами `photo-material`/`scan-material`, у
которых ещё нет записи в `material_phashes`, считает 64-битный dHash по первому
изображению (страница PDF из img2pdf/Pillow или сама картинка) и сохраняет его
в БД (`ON CONFLICT (material_id) DO NOTHING`). Повторный запуск безопасен:
уже посчитанные материалы в выборку не попадают.

После backfill визуальный антидубль (`ugc_dedup.find_phash_duplicate`) работает
по всей исторической базе ещё до следующего сбора.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import repository, storage
from .extract import image_dedup
from .logging_setup import get_logger
from .settings import Settings

logger = get_logger("backfill_dhash")


def dhash_from_pdf_bytes(data: bytes, *, max_pages: int = 3) -> int | None:
    """dHash первого изображения PDF (страницы 1..max_pages) через pypdf."""
    if not data:
        return None
    try:
        from pypdf import PdfReader
    except Exception:  # noqa: BLE001 — без pypdf backfill недоступен
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:  # noqa: BLE001 — битый PDF
        return None
    for page in list(reader.pages)[: max(1, int(max_pages))]:
        try:
            images = list(page.images)
        except Exception:  # noqa: BLE001 — страница без извлекаемых картинок
            continue
        for image in images:
            try:
                raw = image.data
            except Exception:  # noqa: BLE001
                continue
            value = image_dedup.dhash_from_bytes(raw)
            if value is not None:
                return value
    return None


def dhash_for_material_file(data: bytes, filename: str = "") -> int | None:
    """dHash файла материала: PDF (склейка фото) или обычная картинка."""
    if not data:
        return None
    if data[:5] == b"%PDF-" or str(filename or "").lower().endswith(".pdf"):
        return dhash_from_pdf_bytes(data)
    return image_dedup.dhash_from_bytes(data)


def phash_hex(value: int) -> str:
    """64-битный hash → 16 hex-символов (как `backend/app/services/ugc_dedup.py`)."""
    return f"{int(value) & 0xFFFFFFFFFFFFFFFF:016x}"


def run_backfill_dhash(
    settings: Settings | None = None,
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Идемпотентный backfill dHash по фото-материалам без записи в `material_phashes`."""
    rows = repository.photo_materials_missing_phash(limit=limit)
    stats: dict[str, Any] = {
        "candidates": len(rows),
        "downloaded": 0,
        "written": 0,
        "skipped_no_object": 0,
        "skipped_no_image": 0,
        "errors": 0,
        "dry_run": dry_run,
        "limit": int(limit or 0),
    }
    for row in rows:
        material_id = int(row["id"])
        storage_key = str(row.get("storage_key") or "")
        try:
            data = storage.download_object(storage_key)
            if data is None:
                stats["skipped_no_object"] += 1
                continue
            stats["downloaded"] += 1
            value = dhash_for_material_file(data, str(row.get("filename") or ""))
            if value is None:
                stats["skipped_no_image"] += 1
                logger.info(
                    "backfill-dhash: материал %s — изображение не извлечено (%s)",
                    material_id,
                    storage_key,
                )
                continue
            if dry_run:
                stats["written"] += 1
                continue
            if repository.save_material_phash(material_id, phash_hex(value)):
                stats["written"] += 1
            else:
                # Гонка/уже записано — идемпотентно считаем пропуском.
                stats["skipped_already_exists"] = int(
                    stats.get("skipped_already_exists") or 0
                ) + 1
        except Exception as exc:  # noqa: BLE001 — один материал не ломает backfill
            stats["errors"] += 1
            logger.warning("backfill-dhash: материал %s не обработан: %s", material_id, exc)
        every = max(1, len(rows) // 10)
        if stats["downloaded"] and stats["downloaded"] % every == 0:
            print(
                f"[backfill-dhash] {stats['downloaded']}/{len(rows)} "
                f"записано={stats['written']} ошибок={stats['errors']}",
                flush=True,
            )
    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    return stats


__all__ = [
    "dhash_for_material_file",
    "dhash_from_pdf_bytes",
    "phash_hex",
    "run_backfill_dhash",
]
