"""Преподаватели, отзывы, кафедры, институты, предметы и индексы."""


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



def department_ids_by_code() -> dict[str, int]:
    with session() as db:
        rows = db.execute(text("SELECT code, id FROM departments")).all()
    return {row[0]: row[1] for row in rows}


def ensure_department(code: str | None) -> int | None:
    """Возвращает id кафедры по коду, создавая запись при необходимости.

    Нужно для институтов №11/№12: их кафедр в справочнике `departments` нет, из-за
    чего преподаватели со страниц `institutes.mai.ru` попадали бы в «без кафедры».
    Номер института выводится из кода по нумерации МАИ: `101` → 1, `1101` → 11.
    Коды «непонятного» вида (`И-11`, мусор из вёрстки) не создаются.
    """
    value = (code or "").strip().upper()
    if not re.fullmatch(r"\d{3,4}", value):
        return None
    institute_number = int(value[:1]) if len(value) == 3 else int(value[:2])
    if not (1 <= institute_number <= 12 or institute_number == 14):
        return None

    with session() as db:
        row = db.execute(
            text("SELECT id FROM departments WHERE code = :code"), {"code": value}
        ).first()
        if row:
            return int(row[0])
        institute = db.execute(
            text("SELECT id FROM institutes WHERE number = :num"), {"num": institute_number}
        ).first()
        if not institute:
            return None
        inserted = db.execute(
            text(
                """
                INSERT INTO departments (code, name, institute_id, created_at)
                VALUES (:code, :name, :inst, now())
                ON CONFLICT (code) DO NOTHING
                RETURNING id
                """
            ),
            {
                "code": value,
                "name": f"Кафедра {value}",
                "inst": int(institute[0]),
            },
        ).first()
        if inserted:
            logger.info("Создана кафедра %s (институт №%s)", value, institute_number)
            return int(inserted[0])
        row = db.execute(
            text("SELECT id FROM departments WHERE code = :code"), {"code": value}
        ).first()
    return int(row[0]) if row else None


def institute_ids_by_number() -> dict[int, int]:
    """number (1..12, 14) → id, для явной привязки материалов к институту."""
    with session() as db:
        rows = db.execute(text("SELECT number, id FROM institutes")).all()
    return {int(row[0]): int(row[1]) for row in rows}


def subject_institute_ids() -> dict[str, int]:
    """Каноническое название предмета → institute_id (через кафедру предмета).

    Нужно, когда ИИ определил предмет, но не определил институт: материал всё равно
    попадает в дерево знаний (`materials.institute_id`), а не висит без привязки.
    """
    with session() as db:
        rows = db.execute(
            text(
                "SELECT s.canonical_name, d.institute_id "
                "FROM subjects s JOIN departments d ON d.id = s.department_id "
                "WHERE d.institute_id IS NOT NULL"
            )
        ).all()
    return {str(row[0]): int(row[1]) for row in rows}


def list_subjects() -> list[dict[str, Any]]:
    """Список предметов с объединёнными алиасами (`subject_aliases` + `subjects.aliases`) и семестрами РП."""
    with session() as db:
        rows = db.execute(
            text("SELECT id, canonical_name, aliases FROM subjects ORDER BY canonical_name")
        ).mappings().all()
        alias_map: dict[int, list[str]] = {}
        try:
            alias_rows = db.execute(
                text(
                    "SELECT subject_id, alias FROM subject_aliases "
                    "ORDER BY subject_id, priority DESC, id ASC"
                )
            ).all()
            for sid, alias in alias_rows:
                alias_map.setdefault(int(sid), []).append(str(alias))
        except Exception:  # pragma: no cover - fallback если таблица ещё не заполнена
            alias_map = {}
        sps_sems: dict[int, set[int]] = {}
        sps_insts: dict[int, set[int]] = {}
        try:
            sps_rows = db.execute(
                text(
                    "SELECT sps.subject_id, sps.semesters, i.number "
                    "FROM study_program_subjects sps "
                    "JOIN study_programs sp ON sp.id = sps.program_id "
                    "LEFT JOIN institutes i ON i.id = sp.institute_id"
                )
            ).all()
            for sid, sems, inst_num in sps_rows:
                s_id = int(sid)
                if sems:
                    sps_sems.setdefault(s_id, set()).update(int(x) for x in sems)
                if inst_num is not None:
                    sps_insts.setdefault(s_id, set()).add(int(inst_num))
        except Exception:  # pragma: no cover - fallback на урезанных тестовых БД
            sps_sems, sps_insts = {}, {}

    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        sid = int(item["id"])
        merged: list[str] = []
        seen: set[str] = set()
        for val in [*(alias_map.get(sid) or []), *(item.get("aliases") or [])]:
            s_val = str(val or "").strip()
            low = s_val.lower().replace("ё", "е")
            if not s_val or low in seen:
                continue
            seen.add(low)
            merged.append(s_val)
        item["aliases"] = merged
        if sps_sems.get(sid):
            item["semesters"] = sorted(sps_sems[sid])
        if sps_insts.get(sid):
            item["institute_numbers"] = sorted(sps_insts[sid])
        out.append(item)
    return out


def teacher_candidates(surname: str, normalized_name: str, limit: int = 25) -> list[dict[str, Any]]:
    """Кандидаты для Entity Resolution. Использует ix_teachers_surname и
    ix_teachers_normalized_pattern (без Seq Scan по `%...%`).
    """
    stmt = text(
        """
        SELECT id, full_name, surname, normalized_name, department_id, academic_degree,
               official_url, subjects_json, bio_raw, reviews_count, reviews_hash
        FROM teachers
        WHERE surname = :surname OR normalized_name LIKE :prefix
        ORDER BY (surname = :surname) DESC, reviews_count DESC
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(
            stmt, {"surname": surname, "prefix": f"{normalized_name}%", "lim": limit}
        ).mappings().all()
    return [dict(row) for row in rows]


def get_teacher(teacher_id: int) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(
                text(
                    """
                    SELECT t.*, d.code AS department_code
                    FROM teachers t
                    LEFT JOIN departments d ON d.id = t.department_id
                    WHERE t.id = :id
                    """
                ),
                {"id": teacher_id},
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def insert_teacher(payload: dict[str, Any]) -> int:
    payload = dict(payload)
    payload.setdefault("reviews_count", 0)
    payload.setdefault("created_at", _now())
    payload["updated_at"] = _now()
    stmt = pg_insert(teachers).values(**payload).returning(teachers.c.id)
    with session() as db:
        row = db.execute(stmt).first()
    return int(row[0])


def update_teacher_fields(teacher_id: int, payload: dict[str, Any]) -> None:
    if not payload:
        return
    values = dict(payload)
    values["updated_at"] = _now()
    with session() as db:
        db.execute(teachers.update().where(teachers.c.id == teacher_id).values(**values))


def upsert_review(payload: dict[str, Any]) -> bool:
    """Вставляет отзыв; True — новый, False — дубль по review_hash или (teacher_id, norm_text)."""
    payload = dict(payload)
    payload.setdefault("created_at", _now())
    tid = payload.get("teacher_id")
    raw_text = str(payload.get("raw_text") or "")
    norm_text = " ".join(raw_text.strip().lower().replace("ё", "е").split())
    with session() as db:
        if tid is not None and norm_text:
            dup = db.execute(
                text(
                    "SELECT 1 FROM teacher_reviews "
                    "WHERE teacher_id = :tid "
                    "  AND regexp_replace(lower(replace(btrim(raw_text), 'ё', 'е')), '\\s+', ' ', 'g') = :nt "
                    "LIMIT 1"
                ),
                {"tid": int(tid), "nt": norm_text},
            ).first()
            if dup is not None:
                return False
        stmt = (
            pg_insert(teacher_reviews)
            .values(**payload)
            .on_conflict_do_nothing(index_elements=["review_hash"])
            .returning(teacher_reviews.c.id)
        )
        row = db.execute(stmt).first()
    return row is not None


def refresh_review_stats(teacher_id: int) -> tuple[int, str]:
    """Пересчитывает reviews_count и reviews_hash (md5 от набора review_hash).

    Всё считается одним SQL-запросом — без чтения отзывов в Python.
    """
    stmt = text(
        """
        UPDATE teachers t
        SET reviews_count = COALESCE(r.cnt, 0),
            reviews_hash = r.calc,
            updated_at = now()
        FROM (
            SELECT count(*) AS cnt,
                   md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
            FROM teacher_reviews
            WHERE teacher_id = :tid
              AND moderation_status = 'approved'
        ) r
        WHERE t.id = :tid
        RETURNING t.reviews_count, t.reviews_hash
        """
    )
    with session() as db:
        row = db.execute(stmt, {"tid": teacher_id}).first()
    if not row:
        return 0, ""
    return int(row[0] or 0), (row[1] or "")


def teacher_reviews_text(teacher_id: int, limit: int = 25) -> list[dict[str, Any]]:
    with session() as db:
        rows = db.execute(
            text(
                "SELECT raw_text, rating, review_date FROM teacher_reviews "
                "WHERE teacher_id = :tid AND moderation_status = 'approved' "
                "ORDER BY review_date DESC NULLS LAST, id DESC LIMIT :lim"
            ),
            {"tid": teacher_id, "lim": limit},
        ).mappings().all()
    return [dict(row) for row in rows]


def teachers_needing_profile(
    min_reviews: int,
    limit: int = 2,
    *,
    force: bool = False,
    only_missing_subjects: bool = False,
    min_new_reviews: int = 3,
) -> list[int]:
    """Преподаватели, у которых отзывов достаточно, а хэш досье устарел (один SQL).

    Фаза 19: троттлинг `DOSSIER_MIN_NEW_REVIEWS` — фоновый пересчёт досье только
    при >= N новых отзывов с прошлой генерации (или досье нет при >= N отзывов).
    `force=True` / `only_missing_subjects=True` — ручные точечные режимы без троттлинга.
    """
    stale = "" if force else "AND (t.profile_updated_at IS NULL OR t.reviews_hash IS DISTINCT FROM r.calc)"
    missing_subjects = (
        "AND (t.subjects_json IS NULL OR t.subjects_json = '[]'::jsonb)"
        if only_missing_subjects
        else ""
    )
    throttle = ""
    if not force and not only_missing_subjects:
        throttle = (
            "AND (t.profile_updated_at IS NULL OR ("
            "SELECT count(*) FROM teacher_reviews tr WHERE tr.teacher_id = t.id "
            "AND tr.moderation_status = 'approved' "
            "AND COALESCE(tr.created_at, (tr.review_date::timestamp AT TIME ZONE 'UTC')) "
            "> t.profile_updated_at) >= :min_new_reviews)"
        )
    stmt = text(
        f"""
        SELECT t.id
        FROM teachers t
        LEFT JOIN (
            SELECT teacher_id,
                   count(*) AS cnt,
                   md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
            FROM teacher_reviews
            WHERE moderation_status = 'approved'
            GROUP BY teacher_id
        ) r ON r.teacher_id = t.id
        WHERE COALESCE(r.cnt, 0) >= :min_reviews
          {stale}
          {missing_subjects}
          {throttle}
        ORDER BY COALESCE(r.cnt, 0) DESC, t.id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = (
            db.execute(
                stmt,
                {
                    "min_reviews": min_reviews,
                    "lim": limit,
                    "min_new_reviews": max(1, int(min_new_reviews or 3)),
                },
            )
            .scalars()
            .all()
        )
    return [int(r) for r in rows]


def save_profile(teacher_id: int, fields: dict[str, Any], reviews_hash: str) -> None:
    """Сохраняет досье; прозвища и предметы мёржатся (ручные правки не затираются)."""
    values = dict(fields)
    nicknames = values.pop("nicknames", None)
    subjects = values.pop("subjects", None)
    values.update(reviews_hash=reviews_hash, profile_updated_at=_now(), updated_at=_now())
    with session() as db:
        db.execute(teachers.update().where(teachers.c.id == teacher_id).values(**values))
        if nicknames:
            # union с существующими алиасами + явный updated_at (сброс кэшей /search/ai).
            db.execute(
                text(
                    """
                    UPDATE teachers
                    SET aliases = (
                            SELECT COALESCE(jsonb_agg(DISTINCT value), '[]'::jsonb)
                            FROM jsonb_array_elements_text(
                                aliases || CAST(:new_aliases AS jsonb)
                            ) AS value
                        ),
                        updated_at = now()
                    WHERE id = :tid
                    """
                ),
                {"tid": teacher_id, "new_aliases": json.dumps(list(nicknames), ensure_ascii=False)},
            )
        if subjects:
            # union с существующими дисциплинами (cap 50, как в resolver).
            db.execute(
                text(
                    """
                    UPDATE teachers
                    SET subjects_json = (
                            SELECT COALESCE(jsonb_agg(DISTINCT value), '[]'::jsonb)
                            FROM jsonb_array_elements_text(
                                COALESCE(subjects_json, '[]'::jsonb)
                                || CAST(:new_subjects AS jsonb)
                            ) AS value
                        ),
                        updated_at = now()
                    WHERE id = :tid
                    """
                ),
                {"tid": teacher_id, "new_subjects": json.dumps(list(subjects), ensure_ascii=False)},
            )


def teachers_surname_index() -> list[dict[str, Any]]:
    """Компактный индекс преподавателей для однозначной привязки автора.

    Отдаёт фамилию, нормализованное ФИО и номер института (через кафедру).
    `None` в номере — преподаватель без кафедры: привязывать по одной фамилии
    его нельзя (риск однофамильца).
    """
    with session() as db:
        rows = db.execute(
            text(
                "SELECT t.id, t.surname, t.normalized_name, i.number AS institute_number "
                "FROM teachers t "
                "LEFT JOIN departments d ON d.id = t.department_id "
                "LEFT JOIN institutes i ON i.id = d.institute_id "
                "WHERE t.surname IS NOT NULL AND t.surname <> ''"
            )
        ).mappings().all()
    return [dict(row) for row in rows]


def study_group_index() -> list[dict[str, Any]]:
    """Компактный индекс групп МАИ: шифр → институт и курс (Фаза 8)."""
    with session() as db:
        rows = db.execute(
            text(
                "SELECT g.code, g.course, g.institute_id, i.number "
                "FROM study_groups g LEFT JOIN institutes i ON i.id = g.institute_id "
                "WHERE g.is_active"
            )
        ).mappings().all()
    return [dict(row) for row in rows]


def count_teachers_needing_profile(
    min_reviews: int,
    *,
    force: bool = False,
    only_missing_subjects: bool = False,
    min_new_reviews: int = 3,
) -> int:
    """Сколько досье предстоит пересчитать (тот же фильтр, что в `teachers_needing_profile`)."""
    stale = "" if force else "AND (t.profile_updated_at IS NULL OR t.reviews_hash IS DISTINCT FROM r.calc)"
    missing_subjects = (
        "AND (t.subjects_json IS NULL OR t.subjects_json = '[]'::jsonb)"
        if only_missing_subjects
        else ""
    )
    throttle = ""
    if not force and not only_missing_subjects:
        throttle = (
            "AND (t.profile_updated_at IS NULL OR ("
            "SELECT count(*) FROM teacher_reviews tr WHERE tr.teacher_id = t.id "
            "AND tr.moderation_status = 'approved' "
            "AND COALESCE(tr.created_at, (tr.review_date::timestamp AT TIME ZONE 'UTC')) "
            "> t.profile_updated_at) >= :min_new_reviews)"
        )
    stmt = text(
        f"""
        SELECT count(*)
        FROM teachers t
        LEFT JOIN (
            SELECT teacher_id,
                   count(*) AS cnt,
                   md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
            FROM teacher_reviews
            WHERE moderation_status = 'approved'
            GROUP BY teacher_id
        ) r ON r.teacher_id = t.id
        WHERE COALESCE(r.cnt, 0) >= :min_reviews
          {stale}
          {missing_subjects}
          {throttle}
        """
    )
    with session() as db:
        return int(
            db.execute(
                stmt,
                {
                    "min_reviews": min_reviews,
                    "min_new_reviews": max(1, int(min_new_reviews or 3)),
                },
            ).scalar_one()
            or 0
        )


def dossier_candidates(scan_limit: int = 200) -> list[dict[str, Any]]:
    """Преподаватели с привязанными материалами и датой последнего материала.

    Решение «нужно ли пересобрать досье» принимает `maintenance.needs_dossier` —
    так правило покрыто юнит-тестами без похода в БД.
    """
    stmt = text(
        """
        SELECT t.id, t.full_name, count(m.id) AS materials_count,
               max(m.updated_at) AS last_material_at, t.profile_updated_at,
               (SELECT count(*) FROM teacher_reviews r
                WHERE r.teacher_id = t.id AND r.moderation_status = 'approved') AS reviews_count,
               (SELECT count(*) FROM teacher_reviews r WHERE r.teacher_id = t.id
                  AND r.moderation_status = 'approved'
                  AND (t.profile_updated_at IS NULL
                       OR COALESCE(r.created_at, (r.review_date::timestamp AT TIME ZONE 'UTC'))
                          > t.profile_updated_at)
               ) AS new_reviews_count
        FROM teachers t
        JOIN materials m ON m.teacher_id = t.id
        GROUP BY t.id, t.full_name, t.profile_updated_at
        ORDER BY (t.profile_updated_at IS NULL) DESC, max(m.updated_at) DESC, t.id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": max(1, int(scan_limit))}).mappings().all()
    return [dict(row) for row in rows]
