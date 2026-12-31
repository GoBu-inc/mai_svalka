"""Координатор индексации текста материала (Трек C: декомпозирован на DB/Embed)."""
from __future__ import annotations

import logging
import posixpath
import sys
import time
from typing import Any

from sqlalchemy import text

from .services.applicability_service import refresh_material_applicability_sync
from .worker_helpers import (
    _ORIG_SPLIT_TEXT,
    _annotate_chunks_with_pages,
    _has_other_file_chunks,
    classify_indexing_notice_code,
)
from .worker_indexing_db import MaterialIndexWriter
from .worker_indexing_embed import ChunkEmbedder
from .worker_indexing_meta import _prepare_index_metadata
from .worker_locks import finalize_terminal_raw_cleanup
from .worker_moderation import _current_moderation, is_manually_approved

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]


def _facade_dep(name: str, default):
    facade = sys.modules.get("app.worker_indexing")
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


def _resolve_code_file_meta(
    engine,
    *,
    file_id: int | None,
    fallback_filename: str | None,
    storage_key: str,
) -> tuple[str, str | None, str | None]:
    """Читает `(filename, variant_label, code_language)` для конкретного `file_id`."""
    filename = str(fallback_filename or "").strip() or posixpath.basename(str(storage_key or ""))
    variant_label: str | None = None
    code_language: str | None = None
    if file_id is not None:
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    text(
                        "SELECT filename, variant_label, code_language "
                        "FROM material_files WHERE id = :fid"
                    ),
                    {"fid": int(file_id)},
                ).fetchone()
            if row:
                if row[0]:
                    filename = str(row[0]).strip()
                if len(row) > 1 and row[1]:
                    variant_label = str(row[1]).strip()
                if len(row) > 2 and row[2]:
                    code_language = str(row[2]).strip()
        except Exception:  # noqa: BLE001 — безопасно для mock-движков в тестах
            pass
    return filename, variant_label, code_language


def _index_text(
    material_id: int,
    storage_key: str,
    extracted_text: str,
    note: str | None = None,
    *,
    anonymous: bool = False,
    skip_metadata_llm: bool = False,
    skip_naming_llm: bool = False,
    vision_meta: dict | None = None,
    approve_moderation: bool = False,
    file_id: int | None = None,
    file_count: int = 0,
    source_kind: str | None = None,
    page_count: int | None = None,
    file_kind: str | None = None,
    lease_cb=None,
    variant_hints_out: dict[str, Any] | None = None,
) -> bool:
    t_index_start = time.perf_counter()
    prepare_fn = _facade_dep("_prepare_index_metadata", _prepare_index_metadata)
    prep_kw: dict = {
        "anonymous": anonymous,
        "skip_metadata_llm": skip_metadata_llm,
        "skip_naming_llm": skip_naming_llm,
        "vision_meta": vision_meta,
        "approve_moderation": approve_moderation,
        "file_id": file_id,
        "file_count": file_count,
        "source_kind": source_kind,
        "page_count": page_count,
    }
    if file_kind is not None:
        prep_kw["file_kind"] = file_kind
    t0 = time.perf_counter()
    _meta = prepare_fn(
        material_id,
        storage_key,
        extracted_text,
        note,
        **prep_kw,
    )
    meta_ms = int((time.perf_counter() - t0) * 1000)
    if _meta is None:
        return False

    if variant_hints_out is not None:
        variant_hints_out["series_base"] = _meta.get("ai_series_base")
        variant_hints_out["variant_label"] = _meta.get("ai_variant_label")

    extracted_text = _meta["extracted_text"]
    note = _meta["note"]
    anonymous = _meta["anonymous"]
    approve_moderation = _meta["approve_moderation"]
    file_id = _meta["file_id"]
    file_count = _meta["file_count"]

    worker_fn = _facade_dep("_w", _w)
    worker_mod = worker_fn()
    max_index_chunks = worker_mod.MAX_INDEX_CHUNKS
    max_embed_chunks = worker_mod.MAX_EMBED_CHUNKS
    embed_batch_size = worker_mod.EMBED_BATCH_SIZE
    no_embed_batch_size = worker_mod.NO_EMBED_BATCH_SIZE

    ctx_snap = _meta.get("context") or {}
    code_filename, code_variant_label, code_language = _resolve_code_file_meta(
        worker_mod._db_engine(),
        file_id=file_id,
        fallback_filename=ctx_snap.get("filename"),
        storage_key=storage_key,
    )
    if not code_variant_label and _meta.get("ai_variant_label"):
        code_variant_label = str(_meta["ai_variant_label"]).strip()
    if not code_language and _meta.get("ai_code_language"):
        code_language = str(_meta["ai_code_language"]).strip()

    eff_kind = str(_meta.get("file_kind") or file_kind or "").strip().lower()
    if not eff_kind:
        eff_kind = worker_mod.extractors.detect_kind(code_filename or storage_key, None, None)
    is_code = eff_kind == worker_mod.extractors.KIND_CODE

    t_chunk = time.perf_counter()
    if worker_mod.extractors.split_text is not _ORIG_SPLIT_TEXT:
        raw_chunks = worker_mod.extractors.split_text(extracted_text)
        chunk_pieces = [
            worker_mod.extractors.ChunkPiece(text=chunk, page_number=page_num, section_heading=None)
            for chunk, page_num in _annotate_chunks_with_pages(raw_chunks)
        ]
    elif is_code:
        chunk_pieces = [
            piece
            for piece in worker_mod.extractors.split_code_with_meta(
                extracted_text,
                code_language=code_language,
                filename=code_filename or storage_key,
            )
            if len(str(piece.text or "").strip()) > 10
        ]
    else:
        chunk_pieces = [
            piece
            for piece in worker_mod.extractors.split_text_with_meta(extracted_text)
            if len(str(piece.text or "").strip()) > 10
        ]
    chunk_ms = int((time.perf_counter() - t_chunk) * 1000)
    if not chunk_pieces:
        logger.warning("Материал %s: после нарезки не осталось валидных чанков", material_id)
        if file_count > 1 and _has_other_file_chunks(material_id, file_id):
            worker_mod.update_status(material_id, "ready", None, sync_chunk_count=True)
        else:
            ctx = _meta.get("context") or {}
            if _current_moderation(ctx) != "rejected" and not is_manually_approved(ctx):
                worker_mod._set_moderation_status(
                    material_id, "pending", "После нарезки не осталось валидных чанков."
                )
            worker_mod.update_status(
                material_id,
                "ready",
                "После нарезки не осталось валидных чанков.",
                indexing_notice_code="empty_or_unindexable",
                sync_chunk_count=True,
            )
        finalize_terminal_raw_cleanup(
            material_id, file_id, reason="zero_chunks_terminal", engine=worker_mod._db_engine()
        )
        return False

    logger.info("Материал %s: файл разбит на %s чанков", material_id, len(chunk_pieces))

    total_chunks = len(chunk_pieces)
    extra_notes: list[str] = []
    if total_chunks > max_index_chunks:
        logger.warning(
            "Материал %s: %s чанков — аномально много, в document_chunks пишу первые %s (файл и tsvector целиком)",
            material_id,
            total_chunks,
            max_index_chunks,
        )
        chunk_pieces = chunk_pieces[:max_index_chunks]
        extra_notes.append(
            f"Очень большой файл: в поисковые чанки взяты первые {len(chunk_pieces)} из {total_chunks}."
        )
    chunks = [piece.text for piece in chunk_pieces]
    chunk_pages = [piece.page_number for piece in chunk_pieces]
    chunk_sections = [piece.section_heading for piece in chunk_pieces]

    t_db_prep = time.perf_counter()
    writer = MaterialIndexWriter(worker_mod._db_engine(), material_id)
    final_title, final_disc, _final_type, final_type_label = writer.prepare_material_and_clear_chunks(
        file_id=file_id,
        file_count=file_count,
        meta_ctx=_meta,
    )
    db_prep_ms = int((time.perf_counter() - t_db_prep) * 1000)

    code_lang_display = (
        worker_mod.extractors.display_code_language(code_language, code_filename or storage_key)
        if is_code
        else ""
    )

    def _chunk_with_header(body: str, page_num: int | None, section_heading: str | None) -> str:
        if is_code:
            header = worker_mod.extractors.build_code_chunk_header(
                discipline=final_disc,
                lang=code_lang_display,
                variant_label=code_variant_label,
                filename=code_filename,
                symbol_name=section_heading,
                title=final_title,
            )
            return header + body
        header = worker_mod.extractors.build_chunk_header(
            discipline=final_disc,
            material_type_label=final_type_label,
            title=final_title,
            section_heading=section_heading,
            page_number=page_num,
        )
        return header + body

    embedder = ChunkEmbedder(
        worker_mod=worker_mod,
        writer=writer,
        material_id=material_id,
        file_id=file_id,
        header_builder=_chunk_with_header,
        lease_cb=lease_cb,
    )
    t_embed = time.perf_counter()
    embedded_count, embed_notes = embedder.index_chunks(
        chunks=chunks,
        chunk_pages=chunk_pages,
        chunk_sections=chunk_sections,
        max_embed_chunks=max_embed_chunks,
        embed_batch_size=embed_batch_size,
        no_embed_batch_size=no_embed_batch_size,
    )
    embed_ms = int((time.perf_counter() - t_embed) * 1000)
    extra_notes.extend(embed_notes)

    t_fin = time.perf_counter()
    if _meta.get("is_multifile"):
        writer.refresh_multifile_text(
            extracted_text=extracted_text,
            tsv_title=_meta.get("tsv_title"),
            tsv_description=_meta.get("tsv_description"),
            tsv_discipline=_meta.get("tsv_discipline"),
            vision_summary=_meta.get("vision_summary"),
        )

    still_active = writer.finalize_moderation_and_applicability(
        approve_moderation=bool(approve_moderation),
        approve_note=_meta.get("approve_note"),
        file_id=file_id,
    )
    if not still_active:
        return False

    final_note = " ".join(part for part in [note, *extra_notes] if part) or None
    worker_mod.update_status(
        material_id,
        "ready",
        final_note,
        indexing_notice_code=classify_indexing_notice_code(final_note, status="ready"),
        sync_chunk_count=True,
    )
    worker_mod.bump_ai_cache_epoch_sync()
    finalize_ms = int((time.perf_counter() - t_fin) * 1000)
    total_ms = int((time.perf_counter() - t_index_start) * 1000)
    logger.info(
        "pipeline_stage_timings: material_id=%s stage=index total_ms=%d meta_ms=%d chunk_ms=%d db_prep_ms=%d embed_ms=%d finalize_ms=%d chunks=%d embedded=%d",
        material_id,
        total_ms,
        meta_ms,
        chunk_ms,
        db_prep_ms,
        embed_ms,
        finalize_ms,
        len(chunks),
        embedded_count,
    )
    return True


__all__ = [
    "ChunkEmbedder",
    "MaterialIndexWriter",
    "_index_text",
    "_prepare_index_metadata",
    "_w",
    "refresh_material_applicability_sync",
]
