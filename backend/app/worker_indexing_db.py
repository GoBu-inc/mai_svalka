"""Короткие транзакции БД под `pg_advisory_xact_lock` для индексации материалов."""
from __future__ import annotations

import logging
import sys
from typing import Any

from sqlalchemy import text

from .services import material_types
from .services.applicability_service import refresh_material_applicability_sync as _default_refresh
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_helpers import _refresh_multifile_material_text

logger = logging.getLogger(__name__)

_INSERT_EMBED_SQL = text(
    """
    INSERT INTO document_chunks (
        material_id, file_id, chunk_index, page_number, section_heading, content, embedding, search_tsv
    )
    VALUES (
        :mid, :file_id, :chunk_index, :page_number, :section_heading, :content, :vec, to_tsvector('russian', :tsv_content)
    )
    ON CONFLICT DO NOTHING
    """
)

_INSERT_NO_EMBED_SQL = text(
    """
    INSERT INTO document_chunks (
        material_id, file_id, chunk_index, page_number, section_heading, content, embedding, search_tsv
    )
    VALUES (
        :mid, :file_id, :chunk_index, :page_number, :section_heading, :content, NULL, to_tsvector('russian', :tsv_content)
    )
    ON CONFLICT DO NOTHING
    """
)


def _facade_dep(name: str, default: Any) -> Any:
    facade = sys.modules.get("app.worker_indexing")
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


class MaterialIndexWriter:
    """Выполняет короткие атомарные транзакции индексации без удержания блокировок на ML."""

    def __init__(self, engine: Any, material_id: int) -> None:
        self.engine = engine
        self.material_id = int(material_id)

    def prepare_material_and_clear_chunks(
        self,
        *,
        file_id: int | None,
        file_count: int,
        meta_ctx: dict[str, Any],
    ) -> tuple[str, str, str, str]:
        """Очищает старые чанки файла, обновляет метаданные `materials` и возвращает шапку чанка."""
        vision_teacher_id = meta_ctx.get("vision_teacher_id")
        vision_subject_id = meta_ctx.get("vision_subject_id")
        extracted_text = meta_ctx["extracted_text"]
        tsv_title = meta_ctx.get("tsv_title")
        tsv_description = meta_ctx.get("tsv_description")
        tsv_discipline = meta_ctx.get("tsv_discipline")
        vision_summary = meta_ctx.get("vision_summary")

        with self.engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": self.material_id},
            )
            if file_id is not None and file_count > 1:
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :id AND file_id = :fid"),
                    {"id": self.material_id, "fid": int(file_id)},
                )
            elif file_id is not None:
                conn.execute(
                    text(
                        "DELETE FROM document_chunks "
                        "WHERE material_id = :id AND (file_id = :fid OR file_id IS NULL)"
                    ),
                    {"id": self.material_id, "fid": int(file_id)},
                )
            else:
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :id"),
                    {"id": self.material_id},
                )

            vision_teacher_dept_id: int | None = None
            vision_teacher_inst_id: int | None = None
            if vision_teacher_id is not None:
                try:
                    t_row = conn.execute(
                        text(
                            "SELECT t.department_id, d.institute_id "
                            "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                            "WHERE t.id = :tid"
                        ),
                        {"tid": int(vision_teacher_id)},
                    ).fetchone()
                    if t_row is not None and len(t_row) >= 2:
                        vision_teacher_dept_id = int(t_row[0]) if t_row[0] is not None else None
                        vision_teacher_inst_id = int(t_row[1]) if t_row[1] is not None else None
                except Exception:  # noqa: BLE001 — безопасно для mock-движков
                    pass

            conn.execute(
                text(
                    """
                    UPDATE materials
                    SET content_text = CASE
                            WHEN :is_multifile AND COALESCE(content_text, '') <> ''
                                THEN content_text
                            ELSE :extracted_text END,
                        title = CASE
                            WHEN :vision_priority
                                 AND :vision_title_allowed
                                 AND NULLIF(CAST(:vision_title AS text), '') IS NOT NULL
                                THEN CAST(:vision_title AS text)
                            WHEN :replace_title THEN :new_title
                            WHEN title = '' OR title IS NULL
                                THEN COALESCE(NULLIF(CAST(:vision_title AS text), ''), :ai_title)
                            ELSE title END,
                        title_source = CASE
                            WHEN :new_title_source <> '' THEN :new_title_source
                            ELSE title_source END,
                        vision_summary = COALESCE(NULLIF(CAST(:vision_summary AS text), ''), vision_summary),
                        vision_meta = COALESCE(CAST(:vision_meta_json AS jsonb), vision_meta),
                        source_kind = CASE
                            WHEN :source_kind <> '' AND (:source_kind <> 'digital' OR source_kind = 'digital')
                                THEN :source_kind
                            ELSE source_kind END,
                        page_count = COALESCE(:page_count, page_count),
                        description = CASE
                            WHEN :vision_priority
                                 AND NULLIF(CAST(:vision_summary AS text), '') IS NOT NULL
                                THEN CAST(:vision_summary AS text)
                            WHEN :replace_description THEN :new_desc
                            WHEN (description = '' OR description IS NULL)
                                 AND NULLIF(CAST(:vision_summary AS text), '') IS NOT NULL
                                THEN CAST(:vision_summary AS text)
                            ELSE description END,
                        discipline = CASE
                            WHEN :vision_priority
                                 AND NULLIF(CAST(:vision_subject AS text), '') IS NOT NULL
                                THEN CAST(:vision_subject AS text)
                            WHEN discipline = '' OR discipline IS NULL
                                THEN COALESCE(NULLIF(CAST(:vision_subject AS text), ''), :ai_disc)
                            ELSE discipline END,
                        teacher = CASE
                            WHEN :vision_teacher_set THEN CAST(:vision_teacher AS text)
                            WHEN teacher = '' OR teacher IS NULL
                                THEN COALESCE(NULLIF(CAST(:vision_teacher AS text), ''), :ai_teacher)
                            ELSE teacher END,
                        teacher_id = CASE
                            WHEN :vision_teacher_set
                                THEN CAST(:vision_teacher_id AS integer)
                            WHEN teacher_id IS NULL
                                 AND CAST(:vision_teacher_id AS integer) IS NOT NULL
                                THEN CAST(:vision_teacher_id AS integer)
                            ELSE teacher_id END,
                        origin_teacher_id = CASE
                            WHEN :vision_teacher_set
                                THEN CAST(:vision_teacher_id AS integer)
                            WHEN origin_teacher_id IS NULL
                                 AND CAST(:vision_teacher_id AS integer) IS NOT NULL
                                THEN CAST(:vision_teacher_id AS integer)
                            ELSE origin_teacher_id END,
                        origin_department_id = CASE
                            WHEN :vision_teacher_set
                                 AND CAST(:vision_teacher_dept_id AS integer) IS NOT NULL
                                THEN CAST(:vision_teacher_dept_id AS integer)
                            WHEN origin_department_id IS NULL
                                 AND CAST(:vision_teacher_dept_id AS integer) IS NOT NULL
                                THEN CAST(:vision_teacher_dept_id AS integer)
                            ELSE origin_department_id END,
                        origin_institute_id = CASE
                            WHEN origin_institute_id IS NULL
                                 AND CAST(:vision_teacher_inst_id AS integer) IS NOT NULL
                                THEN CAST(:vision_teacher_inst_id AS integer)
                            ELSE origin_institute_id END,
                        type = CASE
                            WHEN :vision_priority
                                 AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                                 AND CAST(:vision_db_type AS text) <> 'other'
                                THEN CAST(:vision_db_type AS text)
                            WHEN (type IS NULL OR type = '' OR type = 'other')
                                 AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                                THEN CAST(:vision_db_type AS text)
                            ELSE type END,
                        subject_id = CASE
                            WHEN :vision_priority
                                 AND CAST(:vision_subject_id AS integer) IS NOT NULL
                                THEN CAST(:vision_subject_id AS integer)
                            WHEN subject_id IS NULL
                                 AND CAST(:vision_subject_id AS integer) IS NOT NULL
                                THEN CAST(:vision_subject_id AS integer)
                            ELSE subject_id END,
                        course = CASE WHEN course IS NULL THEN :ai_course ELSE course END,
                        error_message = NULL,
                        indexing_notice_code = NULL,
                        search_tsv = CASE
                            WHEN :is_multifile AND search_tsv IS NOT NULL
                                THEN search_tsv
                            ELSE to_tsvector('russian', :tsv_text) END
                    WHERE id = :id
                    """
                ),
                {
                    "extracted_text": extracted_text,
                    "is_multifile": meta_ctx.get("is_multifile"),
                    "approve_moderation": bool(meta_ctx.get("approve_moderation")),
                    "approve_note": meta_ctx.get("approve_note"),
                    "id": self.material_id,
                    "ai_title": meta_ctx.get("ai_title"),
                    "ai_disc": meta_ctx.get("ai_disc"),
                    "ai_teacher": meta_ctx.get("ai_teacher"),
                    "ai_course": meta_ctx.get("ai_course"),
                    "replace_title": meta_ctx.get("replace_title"),
                    "new_title": meta_ctx.get("new_title"),
                    "new_title_source": meta_ctx.get("new_title_source"),
                    "vision_priority": meta_ctx.get("vision_priority"),
                    "vision_title_allowed": bool(meta_ctx.get("vision_title_allowed")),
                    "replace_description": meta_ctx.get("replace_description"),
                    "new_desc": meta_ctx.get("new_desc"),
                    "vision_title": meta_ctx.get("vision_title"),
                    "vision_summary": vision_summary,
                    "vision_meta_json": meta_ctx.get("vision_meta_json"),
                    "source_kind": meta_ctx.get("safe_source_kind"),
                    "page_count": meta_ctx.get("safe_page_count"),
                    "vision_subject": meta_ctx.get("vision_subject"),
                    "vision_teacher": meta_ctx.get("vision_teacher"),
                    "vision_teacher_id": vision_teacher_id,
                    "vision_teacher_dept_id": vision_teacher_dept_id,
                    "vision_teacher_inst_id": vision_teacher_inst_id,
                    "vision_teacher_set": meta_ctx.get("vision_teacher_set"),
                    "vision_db_type": meta_ctx.get("vision_db_type"),
                    "vision_subject_id": int(vision_subject_id) if vision_subject_id else None,
                    "tsv_title": tsv_title,
                    "tsv_description": tsv_description,
                    "tsv_text": search_tsv_source(
                        tsv_title, tsv_description, tsv_discipline, vision_summary, extracted_text
                    ),
                },
            )
            meta = conn.execute(
                text(
                    "SELECT m.title, "
                    "COALESCE("
                    "  NULLIF(NULLIF(NULLIF(NULLIF(m.discipline, ''), 'Общее'), 'Другое'), 'new_subject'), "
                    "  CASE WHEN m.subject_id IS NOT NULL AND m.subject_id <> 24 THEN s.canonical_name END, "
                    "  NULLIF(m.discipline, ''), "
                    "  'Общее'"
                    ") AS eff_discipline, "
                    "m.type "
                    "FROM materials m LEFT JOIN subjects s ON s.id = m.subject_id "
                    "WHERE m.id = :id"
                ),
                {"id": self.material_id},
            ).fetchone()

        context = meta_ctx.get("context") or {}
        final_title = (meta[0] if meta and meta[0] else "") or "Без названия"
        final_disc = (meta[1] if meta and meta[1] else "") or "Общее"
        final_type = meta[2] if meta and len(meta) >= 3 and meta[2] else (context.get("type") or "")
        final_type_label = (
            material_types.type_label(final_type)
            if final_type and str(final_type).strip().lower() != "other"
            else ""
        )
        return final_title, final_disc, final_type, final_type_label

    def insert_chunk_batch(
        self,
        rows_params: list[dict[str, Any]],
        *,
        with_embeddings: bool,
    ) -> None:
        if not rows_params:
            return
        sql_stmt = _INSERT_EMBED_SQL if with_embeddings else _INSERT_NO_EMBED_SQL
        with self.engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": self.material_id},
            )
            conn.execute(sql_stmt, rows_params)

    def count_file_chunks(self, file_id: int | None) -> int:
        try:
            with self.engine.begin() as conn:
                if file_id is not None:
                    return int(
                        conn.execute(
                            text(
                                "SELECT count(*) FROM document_chunks "
                                "WHERE material_id = :id AND file_id = :fid"
                            ),
                            {"id": self.material_id, "fid": int(file_id)},
                        ).scalar()
                        or 0
                    )
                return int(
                    conn.execute(
                        text("SELECT count(*) FROM document_chunks WHERE material_id = :id"),
                        {"id": self.material_id},
                    ).scalar()
                    or 0
                )
        except Exception:  # noqa: BLE001 — точное число не критично
            return 0

    def refresh_multifile_text(
        self,
        *,
        extracted_text: str,
        tsv_title: Any,
        tsv_description: Any,
        tsv_discipline: Any,
        vision_summary: Any,
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": self.material_id},
            )
            agg_meta = conn.execute(
                text("SELECT title, description, discipline FROM materials WHERE id = :id"),
                {"id": self.material_id},
            ).fetchone()
            agg_title = agg_meta[0] if agg_meta and len(agg_meta) > 0 and agg_meta[0] else tsv_title
            agg_desc = agg_meta[1] if agg_meta and len(agg_meta) > 1 and agg_meta[1] else tsv_description
            agg_disc = agg_meta[2] if agg_meta and len(agg_meta) > 2 and agg_meta[2] else tsv_discipline
            _refresh_multifile_material_text(
                conn,
                self.material_id,
                fallback_text=extracted_text,
                title=agg_title,
                description=agg_desc,
                discipline=agg_disc,
                vision_summary=vision_summary,
            )

    def finalize_moderation_and_applicability(
        self,
        *,
        approve_moderation: bool,
        approve_note: str | None,
    ) -> bool:
        """Проверяет конкурентный reject и обновляет `material_applicability`.

        Возвращает False, если материал стал `rejected` (чанки очищены).
        """
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": self.material_id})
            mod_row = conn.execute(
                text("SELECT moderation_status FROM materials WHERE id = :id"),
                {"id": self.material_id},
            ).fetchone()
            if mod_row is not None and str(mod_row[0] or "").lower() == "rejected":
                conn.execute(text("DELETE FROM document_chunks WHERE material_id = :id"), {"id": self.material_id})
                logger.info("Материал %s: отклонён во время индексации — чанки очищены", self.material_id)
                return False
            if approve_moderation:
                conn.execute(
                    text(
                        "UPDATE materials SET moderation_status = 'approved', "
                        "moderation_note = CAST(:approve_note AS text), moderated_at = now() "
                        "WHERE id = :id AND COALESCE(moderation_status, 'approved') NOT IN ('rejected')"
                    ),
                    {"id": self.material_id, "approve_note": approve_note},
                )

        refresh_fn = _facade_dep("refresh_material_applicability_sync", _default_refresh)
        try:
            with self.engine.begin() as conn:
                refresh_fn(conn, self.material_id)
        except Exception as exc:  # noqa: BLE001 — не ломаем индексацию при mock-движках или сбое
            logger.warning(
                "Материал %s: не удалось обновить centroid/material_applicability: %s",
                self.material_id,
                exc,
            )
        return True
