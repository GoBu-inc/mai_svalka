"""Батчевое вычисление эмбеддингов и запись чанков (Трек C)."""
from __future__ import annotations

import logging
from typing import Any, Callable

from celery.exceptions import SoftTimeLimitExceeded

from .services.tsvector import trim_for_tsvector
from .worker_indexing_db import MaterialIndexWriter

logger = logging.getLogger(__name__)


class ChunkEmbedder:
    """Считает эмбеддинги батчами вне транзакций и пишет чанки через `MaterialIndexWriter`."""

    def __init__(
        self,
        *,
        worker_mod: Any,
        writer: MaterialIndexWriter,
        material_id: int,
        file_id: int | None,
        header_builder: Callable[[str, int | None, str | None], str],
        lease_cb: Callable[[], Any] | None = None,
    ) -> None:
        self.worker_mod = worker_mod
        self.writer = writer
        self.material_id = int(material_id)
        self.file_id = file_id
        self.header_builder = header_builder
        self.lease_cb = lease_cb

    def index_chunks(
        self,
        *,
        chunks: list[str],
        chunk_pages: list[int | None],
        chunk_sections: list[str | None],
        max_embed_chunks: int,
        embed_batch_size: int,
        no_embed_batch_size: int,
    ) -> tuple[int, list[str]]:
        """Возвращает `(written, extra_notes)` после записи чанков с/без эмбеддингов."""
        embed_limit = min(len(chunks), max_embed_chunks)
        written = 0
        soft_limit_hit = False
        extra_notes: list[str] = []

        try:
            for start in range(0, embed_limit, embed_batch_size):
                batch_chunks = chunks[start : start + embed_batch_size]
                batch_pages = chunk_pages[start : start + embed_batch_size]
                batch_sections = chunk_sections[start : start + embed_batch_size]
                batch = [
                    self.header_builder(chunk, page_num, section)
                    for chunk, page_num, section in zip(batch_chunks, batch_pages, batch_sections)
                ]
                vectors = self.worker_mod.get_embeddings(batch)
                rows_params = [
                    {
                        "mid": self.material_id,
                        "file_id": self.file_id,
                        "chunk_index": start + offset,
                        "page_number": page_num,
                        "section_heading": section,
                        "content": chunk,
                        "vec": str(vector),
                        "tsv_content": trim_for_tsvector(chunk),
                    }
                    for offset, (chunk, vector, page_num, section) in enumerate(
                        zip(batch, vectors, batch_pages, batch_sections)
                    )
                ]
                self.writer.insert_chunk_batch(rows_params, with_embeddings=True)
                written = start + len(batch_chunks)
                if self.lease_cb:
                    self.lease_cb()
        except SoftTimeLimitExceeded:
            soft_limit_hit = True
            logger.warning(
                "Материал %s: мягкий лимит времени на эмбеддингах (%s из %s чанков) — "
                "остальные чанки сохраняю без эмбеддингов",
                self.material_id,
                written,
                len(chunks),
            )
            counted = self.writer.count_file_chunks(self.file_id)
            if counted > 0:
                written = counted
            extra_notes.append(
                f"Мягкий лимит времени: эмбеддинги посчитаны для {written} из {len(chunks)} чанков."
            )

        if written < len(chunks):
            if not soft_limit_hit and embed_limit < len(chunks):
                extra_notes.append(
                    f"Эмбеддинги рассчитаны для первых {embed_limit} из {len(chunks)} чанков "
                    f"(лимит MAX_EMBED_CHUNKS={max_embed_chunks})."
                )
            logger.info(
                "Материал %s: %s чанков сохраняются без эмбеддингов (поиск по tsvector работает)",
                self.material_id,
                len(chunks) - written,
            )
            for start in range(written, len(chunks), no_embed_batch_size):
                batch_chunks = chunks[start : start + no_embed_batch_size]
                batch_pages = chunk_pages[start : start + no_embed_batch_size]
                batch_sections = chunk_sections[start : start + no_embed_batch_size]
                batch = [
                    self.header_builder(chunk, page_num, section)
                    for chunk, page_num, section in zip(batch_chunks, batch_pages, batch_sections)
                ]
                rows_params = [
                    {
                        "mid": self.material_id,
                        "file_id": self.file_id,
                        "chunk_index": start + offset,
                        "page_number": page_num,
                        "section_heading": section,
                        "content": chunk,
                        "tsv_content": trim_for_tsvector(chunk),
                    }
                    for offset, (chunk, page_num, section) in enumerate(
                        zip(batch, batch_pages, batch_sections)
                    )
                ]
                self.writer.insert_chunk_batch(rows_params, with_embeddings=False)
                if self.lease_cb:
                    self.lease_cb()

        return min(written, embed_limit), extra_notes
