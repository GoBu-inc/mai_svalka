"""Учебные группы, расписание и связки `group_subject_teachers`."""


from __future__ import annotations

import json
import re
import uuid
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



def upsert_study_group(
    *,
    code: str,
    institute_id: int | None,
    course: int,
    group_no: str,
    level: str,
    raw_suffix: str | None,
    form: str | None,
    enrollment_year: int | None,
    track_key: str,
) -> int:
    """Идемпотентно создать/обновить группу по шифру (`code` уникален)."""
    with session() as db:
        row = db.execute(
            text(
                """
                INSERT INTO study_groups (
                    code, institute_id, course, group_no, level, raw_suffix, form,
                    enrollment_year, track_key, is_active, created_at, updated_at
                )
                VALUES (
                    :code, :inst, :course, :gno, :level, :suffix, :form,
                    :year, :track, true, now(), now()
                )
                ON CONFLICT (code) DO UPDATE
                SET institute_id = EXCLUDED.institute_id,
                    course = EXCLUDED.course,
                    group_no = EXCLUDED.group_no,
                    level = EXCLUDED.level,
                    raw_suffix = EXCLUDED.raw_suffix,
                    form = EXCLUDED.form,
                    enrollment_year = EXCLUDED.enrollment_year,
                    track_key = EXCLUDED.track_key,
                    is_active = true,
                    updated_at = now()
                RETURNING id
                """
            ),
            {
                "code": code,
                "inst": institute_id,
                "course": course,
                "gno": group_no,
                "level": level,
                "suffix": raw_suffix,
                "form": form,
                "year": enrollment_year,
                "track": track_key,
            },
        ).scalar_one()
    return int(row)


def upsert_schedule_subject(canonical_name: str) -> tuple[int | None, bool]:
    """Закрытый реестр МАИ: поиск по `subjects`/`subject_aliases`; при промахе → `unmapped_subject_candidates`."""
    from ..subject_normalizer import normalize_alias_key

    name = " ".join((canonical_name or "").split())[:200]
    if not name:
        raise ValueError("Пустое название предмета")
    norm_key = normalize_alias_key(name)[:200]
    with session() as db:
        row = db.execute(
            text(
                "SELECT COALESCE(sr.canonical_subject_id, s.id) "
                "FROM subjects s "
                "LEFT JOIN subject_redirects sr ON sr.old_subject_id = s.id "
                "WHERE s.id <> 24 AND lower(s.canonical_name) = lower(:n) "
                "AND COALESCE(sr.canonical_subject_id, s.id) <> 24 "
                "LIMIT 1"
            ),
            {"n": name},
        ).first()
        if row and row[0] is not None:
            return int(row[0]), False
        if norm_key:
            row = db.execute(
                text(
                    "SELECT COALESCE(sr.canonical_subject_id, sa.subject_id) "
                    "FROM subject_aliases sa "
                    "LEFT JOIN subject_redirects sr ON sr.old_subject_id = sa.subject_id "
                    "WHERE sa.alias_norm = :k AND sa.subject_id <> 24 "
                    "AND COALESCE(sr.canonical_subject_id, sa.subject_id) <> 24 "
                    "ORDER BY sa.priority DESC, sa.id ASC LIMIT 1"
                ),
                {"k": norm_key},
            ).first()
            if row and row[0] is not None and int(row[0]) != 24:
                return int(row[0]), False
        row = db.execute(
            text(
                """
                SELECT COALESCE(sr.canonical_subject_id, s.id)
                FROM subjects s
                LEFT JOIN subject_redirects sr ON sr.old_subject_id = s.id,
                     jsonb_array_elements_text(s.aliases) AS alias
                WHERE s.id <> 24 AND lower(alias) = lower(:n)
                  AND COALESCE(sr.canonical_subject_id, s.id) <> 24
                ORDER BY s.id
                LIMIT 1
                """
            ),
            {"n": name},
        ).first()
        if row and row[0] is not None:
            return int(row[0]), False
        if norm_key:
            db.execute(
                text(
                    """
                    INSERT INTO unmapped_subject_candidates (
                        raw_name, norm_key, source_kind, occurrences, status, created_at, updated_at
                    )
                    VALUES (:raw_name, :norm_key, 'schedule', 1, 'pending', now(), now())
                    ON CONFLICT (norm_key) DO UPDATE SET
                        occurrences = unmapped_subject_candidates.occurrences + 1,
                        updated_at = now()
                    """
                ),
                {"raw_name": name, "norm_key": norm_key},
            )
    logger.info("Неизвестный предмет расписания направлен в unmapped_subject_candidates: %s", name)
    return None, False


def _valid_uuid_str(guid: str | None) -> str | None:
    raw = str(guid or "").strip()
    if not raw:
        return None
    try:
        return str(uuid.UUID(raw))
    except (ValueError, TypeError, AttributeError):
        logger.warning("Невалидный schedule_guid=%r — игнорирую", guid)
        return None


def resolve_schedule_teacher(
    *, full_name: str, guid: str | None, official_url: str | None
) -> tuple[int | None, str]:
    """Стыковка преподавателя из расписания.

    Порядок: `schedule_guid` (100 % точность) → строгое совпадение
    `normalized_name` без коллизий → создание новой записи.
    Возвращает `(teacher_id, status)`, где status ∈
    `guid | matched | created | ambiguous | invalid`.
    Однофамильцев не склеиваем: при 2+ кандидатах вернётся `(None, "ambiguous")`.
    """
    from ..teachers.normalize import normalize_fio

    parts = normalize_fio(full_name)
    if parts is None:
        return None, "invalid"
    safe_guid = _valid_uuid_str(guid)

    with session() as db:
        if safe_guid:
            row = db.execute(
                text("SELECT id FROM teachers WHERE schedule_guid = CAST(:g AS uuid)"),
                {"g": safe_guid},
            ).first()
            if row:
                return int(row[0]), "guid"

        rows = db.execute(
            text("SELECT id FROM teachers WHERE normalized_name = :n"),
            {"n": parts.normalized_name},
        ).all()
        if len(rows) == 1:
            teacher_id = int(rows[0][0])
            if safe_guid:
                db.execute(
                    text(
                        """
                        UPDATE teachers
                        SET schedule_guid = COALESCE(teachers.schedule_guid, CAST(:g AS uuid)),
                            official_url = COALESCE(official_url, :url),
                            updated_at = now()
                        WHERE id = :id
                        """
                    ),
                    {"g": safe_guid, "url": official_url, "id": teacher_id},
                )
            return teacher_id, "matched"
        if len(rows) > 1:
            logger.warning(
                "Однофамильцы для %r (%s) — не склеиваем", parts.full_name, parts.normalized_name
            )
            return None, "ambiguous"

        inserted = db.execute(
            text(
                """
                INSERT INTO teachers (
                    full_name, surname, normalized_name, schedule_guid, official_url,
                    subjects_json, aliases, reviews_count, created_at, updated_at
                )
                VALUES (
                    :fn, :sn, :norm, CAST(:g AS uuid), :url,
                    '[]'::jsonb, '[]'::jsonb, 0, now(), now()
                )
                ON CONFLICT (schedule_guid) WHERE schedule_guid IS NOT NULL DO UPDATE
                SET schedule_guid = COALESCE(teachers.schedule_guid, EXCLUDED.schedule_guid),
                    official_url = COALESCE(teachers.official_url, EXCLUDED.official_url),
                    updated_at = now()
                RETURNING id
                """
            )
            if safe_guid
            else text(
                """
                INSERT INTO teachers (
                    full_name, surname, normalized_name, schedule_guid, official_url,
                    subjects_json, aliases, reviews_count, created_at, updated_at
                )
                VALUES (
                    :fn, :sn, :norm, NULL, :url,
                    '[]'::jsonb, '[]'::jsonb, 0, now(), now()
                )
                ON CONFLICT DO NOTHING
                RETURNING id
                """
            ),
            {
                "fn": parts.full_name,
                "sn": parts.surname,
                "norm": parts.normalized_name,
                **({"g": safe_guid} if safe_guid else {}),
                "url": official_url,
            },
        ).first()
        if inserted:
            logger.info("Новый преподаватель из расписания: %s", parts.full_name)
            return int(inserted[0]), "created"

        # Параллельный/повторный конфликт: ищем, что уже есть.
        if safe_guid:
            row = db.execute(
                text(
                    "SELECT id FROM teachers WHERE normalized_name = :n "
                    "AND schedule_guid = CAST(:g AS uuid)"
                ),
                {"n": parts.normalized_name, "g": safe_guid},
            ).first()
            if row:
                return int(row[0]), "guid"
        row = db.execute(
            text("SELECT id FROM teachers WHERE normalized_name = :n ORDER BY id LIMIT 1"),
            {"n": parts.normalized_name},
        ).first()
    if row is None:
        return None, "ambiguous"
    return int(row[0]), "matched"


def schedule_groups(institutes: set[int] | None = None) -> list[dict[str, Any]]:
    """Активные группы для дозагрузки недель: `code`, `institute_id`, номер института.

    `institutes` — точечный фильтр по номерам институтов (1..14).
    """
    with session() as db:
        rows = db.execute(
            text(
                "SELECT g.code, g.institute_id, i.number "
                "FROM study_groups g JOIN institutes i ON i.id = g.institute_id "
                "WHERE g.is_active ORDER BY g.code"
            )
        ).all()
    groups = [
        {"code": str(row.code), "institute_id": int(row.institute_id), "number": int(row.number)}
        for row in rows
        if row.institute_id is not None
    ]
    if institutes:
        groups = [group for group in groups if group["number"] in institutes]
    return groups


def merge_group_schedule_links(
    code: str, links: list[dict[str, Any]], *, count_new: bool = False
) -> int:
    """Мёрж связей недели в уже существующую группу (`ON CONFLICT`, без удаления).

    В отличие от `save_schedule_group`, метаданные группы не перезаписываются:
    используется на докачке недель (`week=7`, полный обход 18 недель), когда
    группы уже залиты.

    Возвращает число обработанных связей, а при `count_new=True` — число **новых**
    пар «предмет + преподаватель», которых у группы ещё не было (для строки
    прогресса фонового обхода).
    """
    if not links:
        return 0

    existing: set[tuple[int, int]] | None = None
    with session() as db:
        if count_new:
            row = db.execute(
                text("SELECT id FROM study_groups WHERE code = :code"), {"code": code}
            ).first()
            if row is None:
                logger.warning("merge_group_schedule_links: группы %s нет в study_groups", code)
                return 0
            existing = {
                (int(item[0]), int(item[1] or 0))
                for item in db.execute(
                    text(
                        "SELECT subject_id, teacher_id FROM group_subject_teachers "
                        "WHERE group_id = :group_id"
                    ),
                    {"group_id": int(row[0])},
                ).all()
            }
        db.execute(
            text(
                """
                INSERT INTO group_subject_teachers
                    (group_id, subject_id, teacher_id, lesson_types, updated_at)
                SELECT g.id, :s, :t, CAST(:types AS text[]), now()
                FROM study_groups g
                WHERE g.code = :code
                ON CONFLICT (group_id, subject_id, (COALESCE(teacher_id, 0))) DO UPDATE
                SET lesson_types = (
                        SELECT array_agg(DISTINCT item ORDER BY item)
                        FROM unnest(
                            group_subject_teachers.lesson_types || EXCLUDED.lesson_types
                        ) AS item
                    ),
                    updated_at = now()
                """
            ),
            [
                {
                    "code": code,
                    "s": int(link["subject_id"]),
                    "t": link.get("teacher_id"),
                    "types": list(link.get("lesson_types") or []),
                }
                for link in links
            ],
        )
    if existing is None:
        return len(links)
    return sum(
        1
        for link in links
        if (int(link["subject_id"]), int(link.get("teacher_id") or 0)) not in existing
    )


def upsert_group_subject_teacher(
    *,
    group_id: int,
    subject_id: int,
    teacher_id: int | None,
    lesson_types: list[str],
) -> None:
    """Идемпотентная связь «группа ↔ предмет ↔ преподаватель», объединяет типы."""
    types = sorted({str(item).strip() for item in (lesson_types or []) if str(item).strip()})
    with session() as db:
        db.execute(
            text(
                """
                INSERT INTO group_subject_teachers
                    (group_id, subject_id, teacher_id, lesson_types, updated_at)
                VALUES (:g, :s, :t, CAST(:types AS text[]), now())
                ON CONFLICT (group_id, subject_id, (COALESCE(teacher_id, 0))) DO UPDATE
                SET lesson_types = (
                        SELECT array_agg(DISTINCT item ORDER BY item)
                        FROM unnest(
                            group_subject_teachers.lesson_types || EXCLUDED.lesson_types
                        ) AS item
                    ),
                    updated_at = now()
                """
            ),
            {"g": group_id, "s": subject_id, "t": teacher_id, "types": types},
        )


def scheduled_group_codes() -> set[str]:
    """Шифры групп, у которых уже есть связи (для `--skip-synced`)."""
    with session() as db:
        rows = db.execute(
            text(
                "SELECT DISTINCT g.code FROM study_groups g "
                "JOIN group_subject_teachers gst ON gst.group_id = g.id"
            )
        ).all()
    return {str(row[0]) for row in rows}


def save_schedule_group(
    *,
    group: dict[str, Any],
    institute_id: int | None,
    links: list[dict[str, Any]],
) -> int:
    """Одна транзакция на группу: upsert группы + всех связей (executemany).

    `links` — `[{subject_id, teacher_id, lesson_types}]`. Повторный прогон
    идемпотентен: `ON CONFLICT` мёржит `lesson_types`.
    """
    with session() as db:
        row = db.execute(
            text(
                """
                INSERT INTO study_groups (
                    code, institute_id, course, group_no, level, raw_suffix, form,
                    enrollment_year, track_key, is_active, created_at, updated_at
                )
                VALUES (
                    :code, :inst, :course, :gno, :level, :suffix, :form,
                    :year, :track, true, now(), now()
                )
                ON CONFLICT (code) DO UPDATE
                SET institute_id = EXCLUDED.institute_id,
                    course = EXCLUDED.course,
                    group_no = EXCLUDED.group_no,
                    level = EXCLUDED.level,
                    raw_suffix = EXCLUDED.raw_suffix,
                    form = EXCLUDED.form,
                    enrollment_year = EXCLUDED.enrollment_year,
                    track_key = EXCLUDED.track_key,
                    is_active = true,
                    updated_at = now()
                RETURNING id
                """
            ),
            {
                "code": group["code"],
                "inst": institute_id,
                "course": group["course"],
                "gno": group["group_no"],
                "level": group["level"],
                "suffix": group.get("raw_suffix"),
                "form": group.get("form"),
                "year": group.get("enrollment_year"),
                "track": group["track_key"],
            },
        ).scalar_one()
        group_id = int(row)

        if links:
            db.execute(
                text(
                    """
                    INSERT INTO group_subject_teachers
                        (group_id, subject_id, teacher_id, lesson_types, updated_at)
                    VALUES (:g, :s, :t, CAST(:types AS text[]), now())
                    ON CONFLICT (group_id, subject_id, (COALESCE(teacher_id, 0))) DO UPDATE
                    SET lesson_types = (
                            SELECT array_agg(DISTINCT item ORDER BY item)
                            FROM unnest(
                                group_subject_teachers.lesson_types || EXCLUDED.lesson_types
                            ) AS item
                        ),
                        updated_at = now()
                    """
                ),
                [
                    {
                        "g": group_id,
                        "s": int(link["subject_id"]),
                        "t": link.get("teacher_id"),
                        "types": list(link.get("lesson_types") or []),
                    }
                    for link in links
                ],
            )
    return group_id
