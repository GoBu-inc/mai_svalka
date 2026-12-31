"""Вспомогательные функции мета-подготовки и изоляции отказа 1 файла в мультифайл-папке (B3.5, B3.7)."""
from __future__ import annotations

import logging
import re
import sys

from sqlalchemy import text

from .services.applicability_service import (
    acquire_material_lock_sync,
    refresh_material_applicability_sync,
)
from .services.privacy import clean_placeholder, sanitize_title
from .worker_helpers import _has_other_file_chunks, _refresh_multifile_material_text
from .worker_locks import finalize_terminal_raw_cleanup

logger = logging.getLogger(__name__)
_REDACTED_RE = re.compile(r"\[\s*скрыто\s*\]", re.IGNORECASE)


def _w():
    return sys.modules["app.worker"]


def clean_ai_series_hint(raw_value: str | None, *, student_source: bool) -> str | None:
    """Санитизирует `ai_series_base` / `ai_variant_label` из LLM (без ПДн и `[скрыто]`)."""
    val = clean_placeholder(str(raw_value or ""))
    if not val:
        return None
    if student_source:
        val = sanitize_title(val)
    val = _REDACTED_RE.sub(" ", val)
    val = re.sub(r"\s+", " ", val).strip(" .,:;-–—")[:120]
    return val or None


def strip_redacted_literal(title: str | None) -> str:
    """Удаляет буквальный `[скрыто]` из заголовка материала."""
    val = _REDACTED_RE.sub(" ", str(title or ""))
    return re.sub(r"\s+", " ", val).strip(" .,:;-–—")


def handle_multifile_single_file_reject(
    material_id: int,
    file_id: int | None,
    *,
    is_multifile: bool,
    reason: str,
    note: str,
    quarantine_file: bool = True,
) -> bool:
    """Изолирует отказ/карантин одного файла при `reprocess` многофайловой папки (B3.7).

    Возвращает `True`, если у папки остались чанки других файлов и папка сохранена `ready`.
    """
    if not (is_multifile and file_id is not None and _has_other_file_chunks(material_id, file_id)):
        return False

    worker_mod = _w()
    engine = worker_mod._db_engine()
    safe_note = str(note or reason)[:500]
    with engine.begin() as conn:
        acquire_material_lock_sync(conn, material_id)
        conn.execute(
            text("DELETE FROM document_chunks WHERE material_id = :mid AND file_id = :fid"),
            {"mid": int(material_id), "fid": int(file_id)},
        )
        if quarantine_file:
            conn.execute(
                text(
                    "UPDATE material_files "
                    "SET sanitization_status = 'manual_review', sanitization_note = :note "
                    "WHERE id = :fid AND material_id = :mid"
                ),
                {"note": safe_note, "fid": int(file_id), "mid": int(material_id)},
            )
        conn.execute(
            text(
                "UPDATE materials "
                "SET status = 'ready', "
                "    chunk_count = (SELECT count(*) FROM document_chunks WHERE material_id = :mid), "
                "    updated_at = now() "
                "WHERE id = :mid"
            ),
            {"mid": int(material_id)},
        )
        meta = conn.execute(
            text(
                "SELECT title, description, discipline, vision_summary "
                "FROM materials WHERE id = :mid"
            ),
            {"mid": int(material_id)},
        ).fetchone()
        if meta:
            _refresh_multifile_material_text(
                conn,
                int(material_id),
                fallback_text="",
                title=str(meta[0] or ""),
                description=str(meta[1] or ""),
                discipline=str(meta[2] or ""),
                vision_summary=str(meta[3] or ""),
            )
        try:
            refresh_material_applicability_sync(conn, int(material_id))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Материал %s: applicability refresh после изоляции файла: %s", material_id, exc)

    finalize_terminal_raw_cleanup(
        material_id, file_id, reason=reason, engine=engine
    )
    logger.info(
        "Материал %s (file=%s): отказ одного файла (%s) не снёс многофайловую папку",
        material_id,
        file_id,
        reason,
    )
    return True


__all__ = [
    "clean_ai_series_hint",
    "handle_multifile_single_file_reject",
    "strip_redacted_literal",
]
