"""Короткие транзакции БД под `pg_advisory_xact_lock` для индексации материалов."""
from __future__ import annotations

import logging
import re
import sys
from typing import Any

from sqlalchemy import text

from .services import material_types
from .services.applicability_service import refresh_material_applicability_sync as _default_refresh
from .services.subject_resolution import SubjectResolutionService
from .services.tsvector import search_tsv_source, trim_for_tsvector
from .worker_helpers import _refresh_multifile_material_text
from mai_common.variant_grouping import normalize_variant_label

logger = logging.getLogger(__name__)
_GROUP_INST_RE = re.compile(r"[МMТT]\s*(\d{1,2})\s*[ОOо0]", re.IGNORECASE)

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
        ai_disc = str(meta_ctx.get("ai_disc") or "").strip()
        ai_course = meta_ctx.get("ai_course")
        ai_semester = meta_ctx.get("ai_semester")
        ai_type = material_types.normalize_material_type(meta_ctx.get("ai_type"))
        ai_code_language = meta_ctx.get("ai_code_language")
        raw_ai_vl = str(meta_ctx.get("ai_variant_label") or "").strip()[:120]
        if raw_ai_vl and meta_ctx.get("file_kind") != "code" and not ai_code_language:
            ai_variant_label = (normalize_variant_label(raw_ai_vl)[0] or raw_ai_vl)[:120]
        else:
            ai_variant_label = raw_ai_vl or None
        ctx_snap = meta_ctx.get("context") or {}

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

            fallback_origin_inst_id = self._resolve_origin_institute_fallback(
                conn,
                vision_teacher_inst_id=vision_teacher_inst_id,
                title=str(meta_ctx.get("new_title") or ctx_snap.get("title") or ""),
                extracted_text=extracted_text,
            )
            resolved_ai_subject_id: int | None = None
            resolved_ai_disc = ai_disc
            if ai_disc and (vision_subject_id is None and ctx_snap.get("subject_id") is None):
                try:
                    res = SubjectResolutionService.resolve_sync(
                        conn,
                        ai_disc,
                        institute_id=fallback_origin_inst_id,
                        semester=ai_semester,
                        course=ai_course or ctx_snap.get("course"),
                        source_kind="llm",
                        sample_material_id=self.material_id,
                        context_text=f"{ctx_snap.get('title') or ''} {extracted_text[:600]}",
                    )
                    logger.info(
                        "subject_resolve: material_id=%s mode=%s subject_id=%s",
                        self.material_id,
                        str(getattr(res, "mode", "") or "unmapped"),
                        res.subject_id,
                    )
                    if res.subject_id is not None:
                        resolved_ai_subject_id = int(res.subject_id)
                        if res.canonical_name:
                            resolved_ai_disc = res.canonical_name
                except Exception as exc:  # noqa: BLE001 — безопасно для mock-движков
                    logger.debug("Материал %s: SubjectResolutionService skipped: %s", self.material_id, exc)
            eff_vision_subject_id = (
                int(vision_subject_id) if vision_subject_id else resolved_ai_subject_id
            )
            eff_subject_id = eff_vision_subject_id or (
                int(ctx_snap["subject_id"]) if ctx_snap.get("subject_id") is not None else None
            )
            canon_disc = str(meta_ctx.get("vision_subject") or "").strip()
            if not canon_disc and resolved_ai_subject_id is not None:
                canon_disc = resolved_ai_disc
            if not canon_disc and eff_subject_id is not None and eff_subject_id != 24:
                try:
                    cname = conn.execute(
                        text("SELECT canonical_name FROM subjects WHERE id = :sid AND id <> 24 LIMIT 1"),
                        {"sid": int(eff_subject_id)},
                    ).scalar()
                    if cname:
                        canon_disc = str(cname).strip()
                except Exception:  # noqa: BLE001
                    pass
            if (ai_code_language or ai_variant_label) and file_id is not None:
                try:
                    conn.execute(
                        text(
                            "UPDATE material_files "
                            "SET code_language = COALESCE(code_language, :lang), "
                            "    variant_label = CASE WHEN variant_label IS NULL THEN :vl ELSE variant_label END "
                            "WHERE id = :fid"
                        ),
                        {
                            "lang": (str(ai_code_language)[:32] if ai_code_language else None),
                            "vl": ai_variant_label,
                            "fid": int(file_id),
                        },
                    )
                except Exception:  # noqa: BLE001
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
                        raw_title = CASE
                            WHEN :replace_title AND raw_title IS NULL THEN NULLIF(title, '')
                            ELSE raw_title END,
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
                            WHEN COALESCE(NULLIF(BTRIM(discipline), ''), 'Общее') IN ('Общее', 'Другое', 'new_subject')
                                 AND COALESCE(
                                     NULLIF(CAST(:vision_subject AS text), ''),
                                     NULLIF(CAST(:canon_disc AS text), ''),
                                     NULLIF(CAST(:ai_disc AS text), '')
                                 ) IS NOT NULL
                                THEN COALESCE(
                                     NULLIF(CAST(:vision_subject AS text), ''),
                                     NULLIF(CAST(:canon_disc AS text), ''),
                                     CAST(:ai_disc AS text)
                                 )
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
                                 AND CAST(:fallback_origin_inst_id AS integer) IS NOT NULL
                                THEN CAST(:fallback_origin_inst_id AS integer)
                            ELSE origin_institute_id END,
                        type = CASE
                            WHEN :vision_priority
                                 AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                                 AND CAST(:vision_db_type AS text) <> 'other'
                                THEN CAST(:vision_db_type AS text)
                            WHEN (type IS NULL OR type = '' OR type = 'other')
                                 AND NULLIF(CAST(:vision_db_type AS text), '') IS NOT NULL
                                 AND CAST(:vision_db_type AS text) <> 'other'
                                THEN CAST(:vision_db_type AS text)
                            WHEN (type IS NULL OR type = '' OR type = 'other')
                                 AND NULLIF(CAST(:ai_type AS text), '') IS NOT NULL
                                 AND CAST(:ai_type AS text) <> 'other'
                                THEN CAST(:ai_type AS text)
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
                        semester = CASE WHEN semester IS NULL THEN :ai_semester ELSE semester END,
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
                    "ai_disc": resolved_ai_disc,
                    "canon_disc": canon_disc,
                    "ai_teacher": meta_ctx.get("ai_teacher"),
                    "ai_course": ai_course,
                    "ai_semester": ai_semester,
                    "ai_type": ai_type,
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
                    "fallback_origin_inst_id": fallback_origin_inst_id,
                    "vision_teacher_set": meta_ctx.get("vision_teacher_set"),
                    "vision_db_type": meta_ctx.get("vision_db_type"),
                    "vision_subject_id": eff_vision_subject_id,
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

    def _resolve_origin_institute_fallback(
        self,
        conn: Any,
        *,
        vision_teacher_inst_id: int | None,
        title: str,
        extracted_text: str,
    ) -> int | None:
        """Дозаполняет `origin_institute_id`: преподаватель → кафедра → группа → default_institute_id."""
        if vision_teacher_inst_id is not None:
            return int(vision_teacher_inst_id)
        try:
            row = conn.execute(
                text(
                    "SELECT m.origin_institute_id, m.origin_group_code, "
                    "       d.institute_id AS dept_inst_id, "
                    "       ws.default_institute_id AS src_inst_id "
                    "FROM materials m "
                    "LEFT JOIN departments d ON d.id = m.origin_department_id "
                    "LEFT JOIN scraped_items_queue q ON q.material_id = m.id "
                    "LEFT JOIN web_sources ws ON ws.id = q.source_id "
                    "WHERE m.id = :mid "
                    "ORDER BY q.id DESC NULLS LAST LIMIT 1"
                ),
                {"mid": self.material_id},
            ).fetchone()
            if row is not None:
                if row[0] is not None:
                    return int(row[0])
                if row[2] is not None:
                    return int(row[2])
                group_src = str(row[1] or "")
            else:
                group_src = ""
            for probe in (group_src, title, extracted_text[:4000]):
                if not probe:
                    continue
                m = _GROUP_INST_RE.search(probe)
                if m:
                    num = int(m.group(1))
                    if 1 <= num <= 14:
                        inst_id = conn.execute(
                            text("SELECT id FROM institutes WHERE number = :num LIMIT 1"),
                            {"num": num},
                        ).scalar()
                        if inst_id is not None:
                            return int(inst_id)
            if row is not None and row[3] is not None:
                return int(row[3])
        except Exception:  # noqa: BLE001 — безопасно для mock-движков
            return None
        return None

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
        file_id: int | None = None,  # noqa: ARG002 — cleanup вынесен в post-index терминал (B1.4)
    ) -> bool:
        """Проверяет конкурентный reject и обновляет applicability.

        Удаление `raw_storage_key` выполняется строго после `process_variant_folder_after_index`
        через `finalize_terminal_raw_cleanup` (B1.4).
        Возвращает False, если материал стал `rejected` (чанки очищены).
        """
        was_rejected = False
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": self.material_id})
            mod_row = conn.execute(
                text("SELECT moderation_status FROM materials WHERE id = :id"),
                {"id": self.material_id},
            ).fetchone()
            if mod_row is not None and str(mod_row[0] or "").lower() == "rejected":
                conn.execute(text("DELETE FROM document_chunks WHERE material_id = :id"), {"id": self.material_id})
                logger.info("Материал %s: отклонён во время индексации — чанки очищены", self.material_id)
                was_rejected = True
            elif approve_moderation:
                conn.execute(
                    text(
                        "UPDATE materials SET moderation_status = 'approved', "
                        "moderation_note = CAST(:approve_note AS text), moderated_at = now() "
                        "WHERE id = :id AND COALESCE(moderation_status, 'approved') NOT IN ('rejected')"
                    ),
                    {"id": self.material_id, "approve_note": approve_note},
                )

        if was_rejected:
            return False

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
