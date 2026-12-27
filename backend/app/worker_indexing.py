"""Координатор индексации текста материала (Трек C: декомпозирован на DB/Embed)."""
from __future__ import annotations

import logging
import sys

from .services.applicability_service import refresh_material_applicability_sync
from .worker_helpers import (
    _ORIG_SPLIT_TEXT,
    _annotate_chunks_with_pages,
    classify_indexing_notice_code,
)
from .worker_indexing_db import MaterialIndexWriter
from .worker_indexing_embed import ChunkEmbedder
from .worker_indexing_meta import _prepare_index_metadata

logger = logging.getLogger(__name__)


def _w():
    return sys.modules["app.worker"]


def _facade_dep(name: str, default):
    facade = sys.modules.get("app.worker_indexing")
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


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
) -> None:
    prepare_fn = _facade_dep("_prepare_index_metadata", _prepare_index_metadata)
    _meta = prepare_fn(
        material_id,
        storage_key,
        extracted_text,
        note,
        anonymous=anonymous,
        skip_metadata_llm=skip_metadata_llm,
        skip_naming_llm=skip_naming_llm,
        vision_meta=vision_meta,
        approve_moderation=approve_moderation,
        file_id=file_id,
        file_count=file_count,
        source_kind=source_kind,
        page_count=page_count,
    )
    if _meta is None:
        return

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

    if worker_mod.extractors.split_text is not _ORIG_SPLIT_TEXT:
        raw_chunks = worker_mod.extractors.split_text(extracted_text)
        chunk_pieces = [
            worker_mod.extractors.ChunkPiece(text=chunk, page_number=page_num, section_heading=None)
            for chunk, page_num in _annotate_chunks_with_pages(raw_chunks)
        ]
    else:
        chunk_pieces = [
            piece
            for piece in worker_mod.extractors.split_text_with_meta(extracted_text)
            if len(str(piece.text or "").strip()) > 10
        ]
    if not chunk_pieces:
        logger.warning("Материал %s: после нарезки не осталось валидных чанков", material_id)
        worker_mod.update_status(material_id, "failed", "После нарезки не осталось валидных чанков.")
        return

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

    writer = MaterialIndexWriter(worker_mod._db_engine(), material_id)
    final_title, final_disc, _final_type, final_type_label = writer.prepare_material_and_clear_chunks(
        file_id=file_id,
        file_count=file_count,
        meta_ctx=_meta,
    )

    def _chunk_with_header(body: str, page_num: int | None, section_heading: str | None) -> str:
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
    )
    embedded_count, embed_notes = embedder.index_chunks(
        chunks=chunks,
        chunk_pages=chunk_pages,
        chunk_sections=chunk_sections,
        max_embed_chunks=max_embed_chunks,
        embed_batch_size=embed_batch_size,
        no_embed_batch_size=no_embed_batch_size,
    )
    extra_notes.extend(embed_notes)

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
    )
    if not still_active:
        return

    final_note = " ".join(part for part in [note, *extra_notes] if part) or None
    worker_mod.update_status(
        material_id,
        "ready",
        final_note,
        indexing_notice_code=classify_indexing_notice_code(final_note, status="ready"),
        sync_chunk_count=True,
    )
    worker_mod.bump_ai_cache_epoch_sync()
    logger.info(
        "Файл %s успешно обработан. Всего чанков: %s (эмбеддингов: %s).",
        storage_key,
        len(chunks),
        embedded_count,
    )


__all__ = [
    "ChunkEmbedder",
    "MaterialIndexWriter",
    "_index_text",
    "_prepare_index_metadata",
    "_w",
    "refresh_material_applicability_sync",
]
