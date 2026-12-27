"""Дозаполнение дерева знаний, зачистка ПДн/контактов и анонимизация."""


from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db import session
from ..models import (
    crawl_runs,
    crawled_pages,
    discovered_sources,
    knowledge_articles,
    material_files,
    scraped_items_queue,
    teacher_reviews,
    teachers,
    telegram_messages,
    web_sources,
)
from .base import _now, logger
from .maintenance_repo import ANONYMOUS_TITLE_PII_PATTERN


def count_materials_missing_tree() -> int:
    """Сколько материалов не привязано хотя бы к одному узлу дерева."""
    with session() as db:
        return int(
            db.execute(
                text(
                    "SELECT count(*) FROM materials "
                    "WHERE institute_id IS NULL OR subject_id IS NULL OR teacher_id IS NULL"
                )
            ).scalar_one()
            or 0
        )


def materials_missing_tree(limit: int = 0) -> list[dict[str, Any]]:
    """Материалы с дырами в дереве (порядок `id` — прогон идемпотентен)."""
    stmt = text(
        """
        SELECT id, title, description, discipline, teacher,
               institute_id, subject_id, teacher_id
        FROM materials
        WHERE institute_id IS NULL OR subject_id IS NULL OR teacher_id IS NULL
        ORDER BY id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": int(limit) if limit else 1_000_000}).mappings().all()
    return [dict(row) for row in rows]


def material_chunk_heads(
    material_ids: list[int], per_material: int = 3
) -> dict[int, str]:
    """Первые `per_material` чанков каждого материала (для контекста привязки)."""
    if not material_ids:
        return {}
    stmt = text(
        """
        SELECT material_id, content
        FROM (
            SELECT material_id, content,
                   row_number() OVER (PARTITION BY material_id ORDER BY id) AS rn
            FROM document_chunks
            WHERE material_id = ANY(:ids)
        ) AS head
        WHERE rn <= :per
        ORDER BY material_id, rn
        """
    )
    with session() as db:
        rows = db.execute(
            stmt, {"ids": list(material_ids), "per": max(1, int(per_material))}
        ).all()
    heads: dict[int, list[str]] = {}
    for material_id, content in rows:
        heads.setdefault(int(material_id), []).append(str(content or ""))
    return {key: "\n".join(value) for key, value in heads.items()}


def tree_reference_data() -> dict[str, list[dict[str, Any]]]:
    """Справочники для авто-раскладки: институты, группы, связи, предметы, преподаватели."""
    queries = {
        "institutes": "SELECT id, number, name FROM institutes ORDER BY number",
        "groups": (
            "SELECT g.id, g.code, g.institute_id, i.number AS institute_number "
            "FROM study_groups g LEFT JOIN institutes i ON i.id = g.institute_id "
            "ORDER BY g.id"
        ),
        "links": "SELECT group_id, subject_id, teacher_id FROM group_subject_teachers",
        "subjects": (
            "SELECT s.id, s.canonical_name, s.aliases, d.institute_id "
            "FROM subjects s LEFT JOIN departments d ON d.id = s.department_id"
        ),
        "teachers": (
            "SELECT t.id, t.surname, t.full_name, t.normalized_name, "
            "i.number AS institute_number "
            "FROM teachers t "
            "LEFT JOIN departments d ON d.id = t.department_id "
            "LEFT JOIN institutes i ON i.id = d.institute_id"
        ),
    }
    data: dict[str, list[dict[str, Any]]] = {}
    with session() as db:
        for key, sql in queries.items():
            data[key] = [dict(row) for row in db.execute(text(sql)).mappings().all()]
    return data


def update_material_tree(
    material_id: int,
    *,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
) -> dict[str, bool]:
    """Заполняет ТОЛЬКО пустые поля дерева и `origin_*` (без COALESCE из `subjects.department_id`)."""
    stmt = text(
        """
        WITH before AS (
            SELECT id, institute_id, subject_id, teacher_id
            FROM materials WHERE id = :id
        )
        UPDATE materials AS m
        SET institute_id = COALESCE(m.institute_id, :institute_id),
            subject_id = COALESCE(m.subject_id, :subject_id),
            teacher_id = COALESCE(m.teacher_id, :teacher_id),
            origin_institute_id = COALESCE(m.origin_institute_id, :origin_institute_id),
            origin_department_id = COALESCE(m.origin_department_id, :origin_department_id),
            origin_teacher_id = COALESCE(m.origin_teacher_id, :teacher_id)
        FROM before b
        WHERE m.id = b.id
        RETURNING
            (b.institute_id IS NULL AND m.institute_id IS NOT NULL) AS set_institute,
            (b.subject_id IS NULL AND m.subject_id IS NOT NULL) AS set_subject,
            (b.teacher_id IS NULL AND m.teacher_id IS NOT NULL) AS set_teacher
        """
    )
    with session() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": int(material_id)})
        t_dept: int | None = None
        t_inst: int | None = None
        if teacher_id is not None:
            t_row = db.execute(
                text(
                    "SELECT t.department_id, d.institute_id "
                    "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                    "WHERE t.id = :tid"
                ),
                {"tid": int(teacher_id)},
            ).first()
            if t_row is not None:
                t_dept = int(t_row[0]) if t_row[0] is not None else None
                t_inst = int(t_row[1]) if t_row[1] is not None else None
        eff_origin_inst = institute_id if institute_id is not None else t_inst
        row = db.execute(
            stmt,
            {
                "id": int(material_id),
                "institute_id": institute_id,
                "subject_id": subject_id,
                "teacher_id": teacher_id,
                "origin_institute_id": eff_origin_inst,
                "origin_department_id": t_dept,
            },
        ).mappings().first()
    if not row:
        return {"institute": False, "subject": False, "teacher": False}
    return {
        "institute": bool(row["set_institute"]),
        "subject": bool(row["set_subject"]),
        "teacher": bool(row["set_teacher"]),
    }


def update_material_tree_force_subject(
    material_id: int,
    *,
    subject_id: int | None = None,
    institute_id: int | None = None,
    teacher_id: int | None = None,
    ai_confidence: float | None = None,
) -> dict[str, bool]:
    """Принудительно обновляет `subject_id` (если задан) и дозаполняет пустые поля дерева.

    Используется в `autoheal_fast`, когда автохил нашёл уверенный `subject_id`
    для материала с `ai_confidence < 0.7` или пустым предметом; при переданном
    `ai_confidence` обновляет `scraped_items_queue.ai_confidence`, чтобы
    прекратить повторный цикл.
    """
    stmt = text(
        """
        WITH before AS (
            SELECT id, institute_id, subject_id, teacher_id
            FROM materials WHERE id = :id
        )
        UPDATE materials AS m
        SET institute_id = COALESCE(m.institute_id, :institute_id),
            subject_id = COALESCE(:subject_id, m.subject_id),
            teacher_id = COALESCE(m.teacher_id, :teacher_id),
            origin_institute_id = COALESCE(m.origin_institute_id, :origin_institute_id),
            origin_department_id = COALESCE(m.origin_department_id, :origin_department_id),
            origin_teacher_id = COALESCE(m.origin_teacher_id, :teacher_id)
        FROM before b
        WHERE m.id = b.id
        RETURNING
            (b.institute_id IS NULL AND m.institute_id IS NOT NULL) AS set_institute,
            (b.subject_id IS DISTINCT FROM m.subject_id AND m.subject_id IS NOT NULL) AS set_subject,
            (b.teacher_id IS NULL AND m.teacher_id IS NOT NULL) AS set_teacher
        """
    )
    with session() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": int(material_id)})
        t_dept: int | None = None
        t_inst: int | None = None
        if teacher_id is not None:
            t_row = db.execute(
                text(
                    "SELECT t.department_id, d.institute_id "
                    "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                    "WHERE t.id = :tid"
                ),
                {"tid": int(teacher_id)},
            ).first()
            if t_row is not None:
                t_dept = int(t_row[0]) if t_row[0] is not None else None
                t_inst = int(t_row[1]) if t_row[1] is not None else None
        eff_origin_inst = institute_id if institute_id is not None else t_inst
        row = db.execute(
            stmt,
            {
                "id": int(material_id),
                "institute_id": institute_id,
                "subject_id": subject_id,
                "teacher_id": teacher_id,
                "origin_institute_id": eff_origin_inst,
                "origin_department_id": t_dept,
            },
        ).mappings().first()
        if ai_confidence is not None:
            db.execute(
                text(
                    "UPDATE scraped_items_queue SET ai_confidence = :conf, updated_at = now() "
                    "WHERE material_id = :id"
                ),
                {"id": int(material_id), "conf": float(ai_confidence)},
            )
    if not row:
        return {"institute": False, "subject": False, "teacher": False}
    return {
        "institute": bool(row["set_institute"]),
        "subject": bool(row["set_subject"]),
        "teacher": bool(row["set_teacher"]),
    }


def update_queue_ai_confidence(material_id: int, ai_confidence: float) -> int:
    """Обновляет `scraped_items_queue.ai_confidence` для материала."""
    stmt = text(
        "UPDATE scraped_items_queue SET ai_confidence = :conf, updated_at = now() "
        "WHERE material_id = :id"
    )
    with session() as db:
        result = db.execute(stmt, {"id": int(material_id), "conf": float(ai_confidence)})
    return int(result.rowcount or 0)


def count_materials_with_contacts() -> int:
    """Сколько материалов содержит контакты в `title`/`description`."""
    from ..pii_sanitizer import SQL_CONTACT_PATTERN

    stmt = text(
        "SELECT count(*) FROM materials "
        "WHERE title ~* :pat OR coalesce(description, '') ~* :pat"
    )
    with session() as db:
        return int(db.execute(stmt, {"pat": SQL_CONTACT_PATTERN}).scalar_one() or 0)


def materials_with_contacts(limit: int = 0) -> list[dict[str, Any]]:
    """Материалы с контактами в публичных полях."""
    from ..pii_sanitizer import SQL_CONTACT_PATTERN

    stmt = text(
        "SELECT id, title, description FROM materials "
        "WHERE title ~* :pat OR coalesce(description, '') ~* :pat "
        "ORDER BY id LIMIT :lim"
    )
    with session() as db:
        rows = db.execute(
            stmt,
            {"pat": SQL_CONTACT_PATTERN, "lim": int(limit) if limit else 1_000_000},
        ).mappings().all()
    return [dict(row) for row in rows]


def anonymous_materials(limit: int = 0) -> list[dict[str, Any]]:
    """Approved `anonymous-source` с признаками ПДн (title) или неподтверждённым teacher."""
    stmt = text(
        """
        SELECT m.id, m.title, m.description, m.teacher, m.teacher_id
        FROM materials m
        WHERE m.moderation_status = 'approved'
          AND 'anonymous-source' = ANY(m.tags)
          AND (
              m.title ~* :pii
              OR (m.teacher_id IS NULL AND coalesce(m.teacher, '') <> '')
          )
        ORDER BY m.id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = (
            db.execute(
                stmt,
                {
                    "pii": ANONYMOUS_TITLE_PII_PATTERN,
                    "lim": int(limit) if limit else 1_000_000,
                },
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def update_material_public_fields(
    material_id: int,
    *,
    title: str | None,
    description: str | None,
    teacher: str | None = None,
) -> bool:
    """Пишет очищенные `title`/`description`/`teacher`; `search_tsv` пересчитает триггер БД.

    `updated_at` НЕ трогается специально: иначе ретро-проход по ПДн выглядел бы
    для досье преподавателей как «появились новые материалы».
    """
    stmt = text(
        """
        UPDATE materials
        SET title = COALESCE(:title, title),
            description = COALESCE(:description, description),
            teacher = COALESCE(:teacher, teacher)
        WHERE id = :id
        """
    )
    with session() as db:
        result = db.execute(
            stmt,
            {
                "id": material_id,
                "title": title,
                "description": description,
                "teacher": teacher,
            },
        )
    return result.rowcount > 0


def count_chunks_with_contacts() -> int:
    """Сколько чанков содержит контакты (по тому же шаблону, что в отчёте)."""
    from ..pii_sanitizer import SQL_CONTACT_PATTERN

    with session() as db:
        return int(
            db.execute(
                text("SELECT count(*) FROM document_chunks WHERE content ~* :pat"),
                {"pat": SQL_CONTACT_PATTERN},
            ).scalar_one()
            or 0
        )


def chunks_with_contacts(limit: int = 0) -> list[dict[str, Any]]:
    """Чанки с контактами (порядок `id`)."""
    from ..pii_sanitizer import SQL_CONTACT_PATTERN

    stmt = text(
        "SELECT id, material_id, content FROM document_chunks "
        "WHERE content ~* :pat ORDER BY id LIMIT :lim"
    )
    with session() as db:
        rows = db.execute(
            stmt,
            {"pat": SQL_CONTACT_PATTERN, "lim": int(limit) if limit else 1_000_000},
        ).mappings().all()
    return [dict(row) for row in rows]


def update_chunk_content(chunk_id: int, content: str) -> bool:
    """Обновляет текст чанка и пересчитывает его `search_tsv` (триггеров в схеме нет)."""
    stmt = text(
        "UPDATE document_chunks "
        "SET content = :content, search_tsv = to_tsvector('russian', left(:content, 200000)) "
        "WHERE id = :id"
    )
    with session() as db:
        result = db.execute(stmt, {"id": chunk_id, "content": content})
    return result.rowcount > 0
