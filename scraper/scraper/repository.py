"""Слой доступа к БД для scraper.

Правило проекта: каждая функция открывает короткую сессию и закрывает её.
Сетевой I/O (HTTP, LLM) выполняется СТРОГО вне этих сессий.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .db import session
from .logging_setup import get_logger
from .models import (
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

logger = get_logger("repository")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- Источники и запуски ---

def due_sources(
    limit: int = 5,
    *,
    empty_runs_threshold: int = 10,
    quiet_days: int = 30,
    quiet_hours: int = 168,
) -> list[dict[str, Any]]:
    """Источники, которым пора обходиться (Пакет D: адаптивный интервал).

    Тихие источники (N пустых прогонов подряд или нет новых файлов > 30 дней)
    переходят на редкий интервал `quiet_hours` (по умолчанию раз в 7 дней) —
    экономия трафика, квот GitHub и Telegram.
    """
    stmt = text(
        """
        SELECT id, name, base_url, source_type, adapter_name, crawl_interval_hours,
               max_pages, allowed_domains, config_json, run_requested_at,
               etag, last_modified, last_new_item_at, empty_runs_count
        FROM web_sources
        WHERE is_active
          -- Фаза 3: Telegram-источники обслуживает tg_collector (Telethon),
          -- HTTP-краулер их не обходит НИКОГДА.
          AND source_type <> 'telegram'
          AND (run_requested_at IS NOT NULL
               OR last_crawled_at IS NULL
               OR last_crawled_at + ((
                    CASE
                      WHEN COALESCE(empty_runs_count, 0) >= :empty_threshold
                        OR (last_new_item_at IS NOT NULL
                            AND last_new_item_at < now()
                                - (CAST(:quiet_days AS integer) * interval '1 day'))
                      THEN GREATEST(crawl_interval_hours, :quiet_hours)
                      ELSE crawl_interval_hours
                    END
               ) * interval '1 hour') < now())
        ORDER BY (run_requested_at IS NOT NULL) DESC, last_crawled_at NULLS FIRST
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(
            stmt,
            {
                "lim": limit,
                "empty_threshold": max(1, int(empty_runs_threshold)),
                "quiet_days": max(1, int(quiet_days)),
                "quiet_hours": max(1, int(quiet_hours)),
            },
        ).mappings().all()
    return [dict(row) for row in rows]


def list_crawlable_sources() -> list[dict[str, Any]]:
    """Активные источники для HTTP-краулера (Telegram исключён — см. `due_sources`)."""
    with session() as db:
        rows = db.execute(
            select(web_sources)
            .where(web_sources.c.is_active.is_(True), web_sources.c.source_type != "telegram")
            .order_by(web_sources.c.name)
        ).mappings().all()
    return [dict(row) for row in rows]


def get_source(source_id: int) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(select(web_sources).where(web_sources.c.id == source_id))
            .mappings()
            .first()
        )
    return dict(row) if row else None


def list_sources() -> list[dict[str, Any]]:
    with session() as db:
        rows = db.execute(select(web_sources).order_by(web_sources.c.name)).mappings().all()
    return [dict(row) for row in rows]


def upsert_source(payload: dict[str, Any]) -> int:
    """Идемпотентный сид источника по name (обновляет конфиг, не плодит дубли)."""
    payload = dict(payload)
    payload.setdefault("created_at", _now())
    payload["updated_at"] = _now()
    stmt = pg_insert(web_sources).values(**payload)
    update_cols = {k: stmt.excluded[k] for k in payload if k not in ("name", "created_at")}
    stmt = stmt.on_conflict_do_update(index_elements=["name"], set_=update_cols)
    with session() as db:
        row = db.execute(stmt.returning(web_sources.c.id)).first()
    return int(row[0]) if row else 0


def create_run(source_id: int, trigger: str = "schedule") -> int:
    stmt = (
        pg_insert(crawl_runs)
        .values(source_id=source_id, trigger=trigger, started_at=_now(), status="running")
        .returning(crawl_runs.c.id)
    )
    with session() as db:
        row = db.execute(stmt).first()
    return int(row[0])


def finish_run(
    run_id: int,
    *,
    status: str,
    pages_scanned: int = 0,
    pages_changed: int = 0,
    items_created: int = 0,
    items_skipped: int = 0,
    error_summary: str | None = None,
) -> None:
    with session() as db:
        db.execute(
            crawl_runs.update()
            .where(crawl_runs.c.id == run_id)
            .values(
                status=status,
                finished_at=_now(),
                pages_scanned=pages_scanned,
                pages_changed=pages_changed,
                items_created=items_created,
                items_skipped=items_skipped,
                error_summary=error_summary,
            )
        )


def update_source_state(
    source_id: int,
    *,
    status: str,
    error: str | None = None,
    clear_request: bool = False,
    new_items: int | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
) -> None:
    """Обновляет состояние источника + адаптивные поля (Пакет D).

    `new_items` (если передано): `> 0` — фиксируем `last_new_item_at=now()` и
    обнуляем `empty_runs_count`; `0` — счётчик пустых прогонов +1 (основа
    адаптивного интервала опроса). `etag`/`last_modified` сохраняются для
    условных запросов (`304 Not Modified`).
    """
    now = _now()
    values: dict[str, Any] = {
        "last_crawled_at": now,
        "last_status": status,
        "last_error": (error or "")[:2000] or None,
        "updated_at": now,
    }
    if clear_request:
        values["run_requested_at"] = None
    if etag is not None:
        values["etag"] = (etag or None) and etag[:300]
    if last_modified is not None:
        values["last_modified"] = (last_modified or None) and last_modified[:100]
    with session() as db:
        if new_items is not None:
            if int(new_items) > 0:
                values["last_new_item_at"] = now
                values["empty_runs_count"] = 0
                db.execute(
                    web_sources.update().where(web_sources.c.id == source_id).values(**values)
                )
            else:
                db.execute(
                    web_sources.update()
                    .where(web_sources.c.id == source_id)
                    .values(
                        empty_runs_count=func.coalesce(web_sources.c.empty_runs_count, 0) + 1,
                        **values,
                    )
                )
        else:
            db.execute(web_sources.update().where(web_sources.c.id == source_id).values(**values))


# --- Обойдённые страницы ---

def get_page(url: str) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(select(crawled_pages).where(crawled_pages.c.url == url))
            .mappings()
            .first()
        )
    return dict(row) if row else None


def upsert_page(
    *,
    source_id: int,
    url: str,
    title: str | None,
    content_hash: str | None,
    etag: str | None,
    last_modified: str | None,
    http_status: int | None,
) -> None:
    payload = {
        "source_id": source_id,
        "url": url,
        "title": (title or None) and title[:300],
        "content_hash": content_hash,
        "etag": (etag or None) and etag[:300],
        "last_modified": (last_modified or None) and last_modified[:100],
        "http_status": http_status,
        "last_crawled_at": _now(),
    }
    stmt = pg_insert(crawled_pages).values(**payload)
    stmt = stmt.on_conflict_do_update(
        index_elements=["url"],
        set_={k: stmt.excluded[k] for k in payload if k != "url"},
    )
    with session() as db:
        db.execute(stmt)


# --- Дедупликация файлов и очередь модерации ---

def find_existing_file(
    sha256: str | None,
    md5: str | None,
    original_sha256: str | None = None,
) -> int | None:
    """Возвращает material_id, если такой файл уже загружен в библиотеку (вкл. `original_sha256`)."""
    hashes = [h for h in (sha256, md5, original_sha256) if h]
    if not hashes:
        return None
    with session() as db:
        row = db.execute(
            select(material_files.c.material_id)
            .where(
                or_(
                    material_files.c.file_hash.in_(hashes),
                    material_files.c.original_sha256.in_(hashes),
                )
            )
            .limit(1)
        ).first()
    return int(row[0]) if row else None


def find_existing_file_by_original_sha(original_sha256: str | None) -> int | None:
    """Дедуп ДО скачивания/редакции по `material_files.original_sha256` (W2-02a)."""
    if not original_sha256:
        return None
    with session() as db:
        row = db.execute(
            select(material_files.c.material_id)
            .where(material_files.c.original_sha256 == original_sha256)
            .limit(1)
        ).first()
    return int(row[0]) if row else None


def find_queue_by_sha(sha256: str) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(
                select(scraped_items_queue).where(scraped_items_queue.c.file_sha256 == sha256)
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def insert_queue_item(payload: dict[str, Any]) -> int | None:
    """Идемпотентно добавляет элемент в очередь по file_sha256 (частичный unique index)."""
    payload = dict(payload)
    payload.setdefault("created_at", _now())
    payload["updated_at"] = _now()
    stmt = pg_insert(scraped_items_queue).values(**payload)
    if payload.get("file_sha256"):
        # uq_queue_sha — частичный индекс, поэтому повторяем его предикат в index_where.
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["file_sha256"],
            index_where=text("file_sha256 IS NOT NULL"),
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    with session() as db:
        row = db.execute(stmt.returning(scraped_items_queue.c.id)).first()
    return int(row[0]) if row else None


def approved_items(limit: int = 5) -> list[dict[str, Any]]:
    """Одобренные, но ещё не отправленные в библиотеку элементы."""
    stmt = (
        select(scraped_items_queue)
        .where(
            scraped_items_queue.c.moderation_status == "approved",
            scraped_items_queue.c.material_id.is_(None),
        )
        .order_by(scraped_items_queue.c.id)
        .limit(limit)
    )
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [dict(row) for row in rows]


def mark_item_ingested(item_id: int, material_id: int | None, note: str | None = None) -> None:
    with session() as db:
        db.execute(
            scraped_items_queue.update()
            .where(scraped_items_queue.c.id == item_id)
            .values(material_id=material_id, moderation_note=note, updated_at=_now())
        )


# --- M-1: разбор «зависших» pending вне Telegram ------------------------------

def pending_queue_items(
    *,
    hide_source_types: tuple[str, ...] = ("telegram",),
    limit: int = 100,
) -> list[dict[str, Any]]:
    """`pending`-элементы очереди, кроме указанных типов источников (M-1).

    Телеграм-очередь обрабатывается ботом вручную, а `github`/`web`/`department`
    копились мёртвым грузом (19 записей с 2026-12-11). Команда `queue-pending`
    показывает их и позволяет массово одобрить/отклонить по детерминированным
    правилам.
    """
    sql = text(
        """
        SELECT q.id, q.title, q.filename, q.url, q.ai_confidence, q.created_at,
               q.ai_classification, s.source_type, s.name AS source_name
        FROM scraped_items_queue q
        JOIN web_sources s ON s.id = q.source_id
        WHERE q.moderation_status = 'pending'
          AND s.source_type <> ALL(:hidden)
        ORDER BY q.id
        LIMIT :limit
        """
    )
    with session() as db:
        rows = (
            db.execute(
                sql, {"hidden": list(hide_source_types), "limit": int(limit)}
            ).mappings().all()
        )
    return [dict(row) for row in rows]


def set_moderation_status(item_id: int, status: str, note: str | None = None) -> None:
    """Ставит `approved`/`rejected` вне Telegram-очереди (M-1)."""
    with session() as db:
        db.execute(
            scraped_items_queue.update()
            .where(scraped_items_queue.c.id == item_id)
            .values(
                moderation_status=status,
                moderation_note=note,
                reviewed_at=_now(),
                updated_at=_now(),
            )
        )


# --- Статьи ---

def upsert_article(
    *,
    source_id: int | None,
    url: str,
    title: str,
    category: str,
    content_md: str,
    content_hash: str,
) -> bool:
    """True — статья создана/обновлена, False — контент не изменился."""
    payload = {
        "source_id": source_id,
        "url": url,
        "title": title[:300],
        "category": category[:40],
        "content_md": content_md,
        "content_hash": content_hash,
        "updated_at": _now(),
    }
    stmt = pg_insert(knowledge_articles).values(created_at=_now(), **payload)
    stmt = stmt.on_conflict_do_update(
        index_elements=["url"],
        set_={k: stmt.excluded[k] for k in payload if k != "url"},
        where=knowledge_articles.c.content_hash != stmt.excluded.content_hash,
    ).returning(knowledge_articles.c.id)
    with session() as db:
        row = db.execute(stmt).first()
        if not row:
            return False
        db.execute(
            text(
                "UPDATE knowledge_articles "
                "SET search_tsv = to_tsvector('russian', left(coalesce(title,'') || ' ' || content_md, 200000)) "
                "WHERE id = :id"
            ),
            {"id": row[0]},
        )
    return True


# --- Справочники ---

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
    if not 1 <= institute_number <= 12:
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
    """number (1..12) → id, для явной привязки материалов к институту."""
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
    """Список предметов с объединёнными алиасами из `subject_aliases` и legacy `subjects.aliases`."""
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
        out.append(item)
    return out


# --- Преподаватели и отзывы ---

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



# --- Telegram-источники (Фаза 3) ---

TG_SOURCE_TYPE = "telegram"
_UNSET: Any = object()


def tg_sources(only_active: bool = True, limit: int = 100) -> list[dict[str, Any]]:
    """Источники Telegram-сборщика (все или только активные)."""
    stmt = select(web_sources).where(web_sources.c.source_type == TG_SOURCE_TYPE)
    if only_active:
        stmt = stmt.where(web_sources.c.is_active.is_(True))
    stmt = stmt.order_by(web_sources.c.name).limit(limit)
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [dict(row) for row in rows]


def get_tg_source(source_id: int) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(
                select(web_sources).where(
                    web_sources.c.id == source_id,
                    web_sources.c.source_type == TG_SOURCE_TYPE,
                )
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def update_tg_source_state(
    source_id: int,
    *,
    tg_chat_id: int | None = None,
    title: str | None = None,
    last_message_id: int | None = None,
    history_limit: int | None = None,
    status: str | None = None,
    error: Any = _UNSET,
    synced: bool = True,
) -> None:
    """Обновляет состояние Telegram-источника (курсор, статус, ошибку).

    `last_message_id` двигается только вперёд (GREATEST) — повторный бэкфилл
    не должен откатывать курсор.
    """
    values: dict[str, Any] = {"updated_at": _now()}
    if tg_chat_id:
        values["tg_chat_id"] = int(tg_chat_id)
    if title:
        values["name"] = title[:200]
    if history_limit:
        values["history_limit"] = int(history_limit)
    if status:
        values["last_status"] = status[:20]
    if error is not _UNSET:
        values["last_error"] = ((error or "")[:2000]) or None
    if synced:
        values["last_sync_at"] = _now()

    with session() as db:
        if last_message_id:
            db.execute(
                web_sources.update()
                .where(web_sources.c.id == source_id)
                .values(
                    last_message_id=func.greatest(
                        func.coalesce(web_sources.c.last_message_id, 0), int(last_message_id)
                    ),
                    **values,
                )
            )
        else:
            db.execute(web_sources.update().where(web_sources.c.id == source_id).values(**values))


def tg_message_seen(chat_id: int, message_id: int) -> bool:
    """Сообщение уже обрабатывалось (идемпотентность `(chat_id, message_id)`)."""
    with session() as db:
        row = db.execute(
            select(telegram_messages.c.id)
            .where(
                telegram_messages.c.chat_id == int(chat_id),
                telegram_messages.c.message_id == int(message_id),
            )
            .limit(1)
        ).first()
    return row is not None


def record_tg_message(payload: dict[str, Any]) -> int | None:
    """Помечает сообщение обработанным. None — уже было (дубль)."""
    data = dict(payload)
    data.setdefault("processed_at", _now())
    stmt = (
        pg_insert(telegram_messages)
        .values(**data)
        .on_conflict_do_nothing(index_elements=["chat_id", "message_id"])
        .returning(telegram_messages.c.id)
    )
    with session() as db:
        row = db.execute(stmt).first()
    return int(row[0]) if row else None


def approved_staged_items(limit: int = 3) -> list[dict[str, Any]]:
    """Одобренные элементы Telegram, у которых файл лежит в staging.

    Отдельная выборка нужна, чтобы до-ингест не ждал обхода сайта
    (`ingest_approved` в crawler вызывается только в конце `run_source`).
    """
    stmt = text(
        """
        SELECT * FROM scraped_items_queue
        WHERE moderation_status = 'approved'
          AND material_id IS NULL
          AND payload_json->>'staging_path' IS NOT NULL
        ORDER BY id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": max(1, limit)}).mappings().all()
    return [dict(row) for row in rows]


def mark_item_failed(item_id: int, note: str) -> None:
    """Элемент очереди не может быть до-ингестнут (например, staging-файл истёк)."""
    with session() as db:
        db.execute(
            scraped_items_queue.update()
            .where(scraped_items_queue.c.id == item_id)
            .values(
                moderation_status="failed",
                moderation_note=(note or "")[:2000],
                updated_at=_now(),
            )
        )


# --- Диагностика ---


def find_queue_by_blob_sha(blob_sha: str | None) -> bool:
    """Git blob SHA уже встречался (Фаза 8): одинаковые PDF/методички из разных реп.

    GitHub отдаёт `sha` блоба в дереве репозитория — он одинаков для идентичного
    содержимого, поэтому дедуп работает ещё до скачивания файла.
    """
    if not blob_sha:
        return False
    with session() as db:
        row = db.execute(
            text(
                "SELECT 1 FROM scraped_items_queue "
                "WHERE payload_json->>'blob_sha' = :s LIMIT 1"
            ),
            {"s": str(blob_sha)},
        ).first()
    return row is not None


def find_queue_by_url(url: str | None) -> bool:
    """Этот `source_url` уже обрабатывался (дедуп по URL файла)."""
    if not url:
        return False
    with session() as db:
        row = db.execute(
            text("SELECT 1 FROM scraped_items_queue WHERE url = :u LIMIT 1"),
            {"u": str(url)[:1000]},
        ).first()
    return row is not None


def find_queue_by_unique_id(file_unique_id: str | None) -> bool:
    """Пакет D: Telegram `file_unique_id` уже в очереди/библиотеке (дедуп до скачивания)."""
    value = str(file_unique_id or "").strip()
    if not value:
        return False
    with session() as db:
        row = db.execute(
            text("SELECT 1 FROM scraped_items_queue WHERE file_unique_id = :u LIMIT 1"),
            {"u": value[:128]},
        ).first()
    return row is not None


# --- Пакет D: единая очередь находок `discovered_sources` ---------------------


def get_discovered_source(identifier: str) -> dict[str, Any] | None:
    """Кандидат по нормализованному `identifier` (любой статус, включая rejected)."""
    value = str(identifier or "").strip()
    if not value:
        return None
    with session() as db:
        row = (
            db.execute(
                select(discovered_sources).where(discovered_sources.c.identifier == value[:600])
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def get_discovered_source_by_id(item_id: int) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(select(discovered_sources).where(discovered_sources.c.id == int(item_id)))
            .mappings()
            .first()
        )
    return dict(row) if row else None


def list_discovered_sources(status: str = "candidate", limit: int = 20) -> list[dict[str, Any]]:
    """Кандидаты `score DESC, created_at DESC` (как в API)."""
    stmt = select(discovered_sources)
    if status and status.lower() != "all":
        stmt = stmt.where(discovered_sources.c.status == status.lower())
    stmt = stmt.order_by(
        discovered_sources.c.score.desc(), discovered_sources.c.created_at.desc()
    ).limit(max(1, int(limit)))
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [dict(row) for row in rows]


def insert_discovered_source(payload: dict[str, Any]) -> tuple[int, bool]:
    """Идемпотентно добавляет кандидата с дедупом по `identifier`.

    Возвращает `(id, created)`:
    * новый кандидат → `(id, True)`;
    * существующий `candidate` → обновляем превью/score, `(id, False)`;
    * существующий `approved`/`rejected` → `(id, False)` без изменений
      (rejected = постоянный чёрный список, скрапер больше не предлагает).
    """
    data = dict(payload)
    identifier = str(data.get("identifier") or "").strip()[:600]
    if not identifier:
        return 0, False
    source_type = str(data.get("source_type") or "").strip().lower()
    if source_type not in {"telegram", "github", "website", "cloud_folder"}:
        return 0, False
    score = max(0, min(100, int(data.get("score") or 0)))
    preview_meta = data.get("preview_meta") or {}
    stmt = text(
        """
        INSERT INTO discovered_sources
            (source_type, identifier, title, url, discovered_from, preview_meta, score, status, created_at)
        VALUES
            (:source_type, :identifier, :title, :url, :discovered_from,
             CAST(:preview_meta AS jsonb), :score, 'candidate', :created_at)
        ON CONFLICT (identifier) DO UPDATE SET
            title = EXCLUDED.title,
            url = EXCLUDED.url,
            discovered_from = EXCLUDED.discovered_from,
            preview_meta = EXCLUDED.preview_meta,
            score = GREATEST(discovered_sources.score, EXCLUDED.score)
        WHERE discovered_sources.status = 'candidate'
        RETURNING id, (xmax = 0) AS inserted
        """
    )
    params = {
        "source_type": source_type,
        "identifier": identifier,
        "title": (data.get("title") or None) and str(data.get("title"))[:300],
        "url": (data.get("url") or None) and str(data.get("url"))[:1000],
        "discovered_from": (data.get("discovered_from") or None)
        and str(data.get("discovered_from"))[:1000],
        "preview_meta": json.dumps(preview_meta, ensure_ascii=False, default=str),
        "score": score,
        "created_at": data.get("created_at") or _now(),
    }
    with session() as db:
        row = db.execute(stmt, params).first()
    if row is not None:
        return int(row[0]), bool(row[1])
    existing = get_discovered_source(identifier)
    return (int(existing["id"]), False) if existing else (0, False)


def decide_discovered_source(
    item_id: int, status: str, decided_by: str = "scraper"
) -> dict[str, Any] | None:
    """Переводит кандидата в `approved`/`rejected` (rejected = чёрный список)."""
    value = str(status or "").strip().lower()
    if value not in {"approved", "rejected", "candidate"}:
        return None
    with session() as db:
        db.execute(
            discovered_sources.update()
            .where(discovered_sources.c.id == int(item_id))
            .values(
                status=value,
                decided_at=_now() if value != "candidate" else None,
                decided_by=(decided_by or "")[:100] or None,
            )
        )
    return get_discovered_source_by_id(item_id)


def count_new_discovered_sources(hours: int = 24) -> int:
    """Число новых `candidate` за окно (для тихого дайджеста)."""
    with session() as db:
        row = db.execute(
            text(
                "SELECT count(*) FROM discovered_sources "
                "WHERE status = 'candidate' AND created_at >= now() - "
                "(CAST(:hours AS integer) * interval '1 hour')"
            ),
            {"hours": max(1, int(hours))},
        ).first()
    return int(row[0] or 0) if row else 0


def discovered_identifiers_by_status(status: str) -> set[str]:
    """`identifier` всех записей в статусе (например, `rejected` — чёрный список)."""
    with session() as db:
        rows = db.execute(
            select(discovered_sources.c.identifier).where(
                discovered_sources.c.status == str(status).lower()
            )
        ).all()
    return {str(row[0]) for row in rows if row and row[0]}


def known_source_identifiers() -> set[str]:
    """Уже подключённые источники (каналы/репозитории/сайты) — для снежного кома.

    Возвращает нормализованные ключи: `@handle`, `owner/repo`, `https://host/…`.
    """
    known: set[str] = set()
    try:
        sources = list_sources()
    except Exception as exc:  # noqa: BLE001 — дедуп снежного кома не критичен
        logger.debug("known_source_identifiers недоступен: %s", exc)
        return known
    for source in sources or []:
        source_type = str(source.get("source_type") or "").lower()
        config = source.get("config_json") or {}
        chat_ref = str(source.get("chat_ref") or "").strip().lower()
        if source_type == "telegram":
            if chat_ref:
                known.add(chat_ref if chat_ref.startswith("-") else f"@{chat_ref.lstrip('@')}")
            base_url = str(source.get("base_url") or "").lower()
            if "t.me/" in base_url:
                handle = base_url.rsplit("t.me/", 1)[-1].strip("/")
                if handle:
                    known.add(f"@{handle.lstrip('@')}")
        if str(source.get("adapter_name") or "").lower() == "github_mai":
            for repo in config.get("seed_repos") or []:
                value = str(repo or "").strip().strip("/").lower()
                if "/" in value:
                    known.add("/".join(value.split("/")[:2]))
        base_url = str(source.get("base_url") or "").strip().lower().rstrip("/")
        if base_url:
            known.add(base_url)
        for seed in config.get("seed_urls") or []:
            value = str(seed or "").strip().lower().rstrip("/")
            if value:
                known.add(value)
    return known


def material_counts_by_institute() -> dict[int, int]:
    """`institute_id` → число материалов: бонус скоринга для «пустых» институтов."""
    with session() as db:
        rows = db.execute(
            text(
                "SELECT institute_id, count(*) FROM materials "
                "WHERE institute_id IS NOT NULL GROUP BY institute_id"
            )
        ).all()
    return {int(row[0]): int(row[1]) for row in rows}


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


def count_processing_materials() -> int:
    """Сколько файлов `worker` индексирует прямо сейчас (контроль нагрузки на RAM)."""
    with session() as db:
        return int(
            db.execute(
                text("SELECT count(*) FROM materials WHERE status = 'processing'")
            ).scalar_one()
            or 0
        )


def health_counters() -> dict[str, int]:
    """Счётчики для /health scraper (один запрос)."""
    stmt = text(
        """
        SELECT
            (SELECT count(*) FROM web_sources WHERE is_active AND source_type <> 'telegram')
                AS sources_active,
            -- Пакет F1: TG-источники создаются `ensure_tg_source` с is_active=false
            -- (чтобы фоновый tg_collector их не брал), но AUTO TG SYNC их реально
            -- обходит по `tg_chat_id` — метрика должна это честно отражать.
            (SELECT count(*) FROM web_sources
                WHERE source_type = 'telegram' AND (is_active OR tg_chat_id IS NOT NULL))
                AS tg_sources_active,
            (SELECT count(*) FROM scraped_items_queue WHERE moderation_status = 'pending')
                AS queue_pending,
            (SELECT count(*) FROM scraped_items_queue WHERE moderation_status = 'pending'
                AND notified_at IS NULL) AS queue_pending_new,
            (SELECT count(*) FROM teachers) AS teachers
        """
    )
    with session() as db:
        row = db.execute(stmt).mappings().one()
    return dict(row)


def global_counters() -> dict[str, int]:
    """Сводка по всей базе (для ночного прогона и итогового отчёта)."""
    stmt = text(
        """
        SELECT
            (SELECT count(*) FROM teachers) AS teachers,
            (SELECT count(*) FROM teachers WHERE reviews_count > 0) AS teachers_with_reviews,
            (SELECT count(*) FROM teachers WHERE profile_updated_at IS NOT NULL)
                AS teachers_with_profile,
            (SELECT count(*) FROM teachers
                WHERE subjects_json IS NOT NULL AND subjects_json <> '[]'::jsonb)
                AS teachers_with_subjects,
            (SELECT count(*) FROM teacher_reviews WHERE moderation_status = 'approved') AS reviews,
            (SELECT count(*) FROM materials) AS materials,
            (SELECT count(*) FROM materials WHERE status = 'ready') AS materials_ready,
            (SELECT count(*) FROM knowledge_articles) AS articles
        """
    )
    with session() as db:
        row = db.execute(stmt).mappings().one()
    return {key: int(value or 0) for key, value in dict(row).items()}


def coverage_by_institute() -> list[dict[str, Any]]:
    """Покрытие по институтам №1–12: кафедры/преподаватели/отзывы/досье/материалы."""
    stmt = text(
        """
        SELECT i.number AS number,
               i.name AS name,
               (SELECT count(*) FROM departments d WHERE d.institute_id = i.id)
                   AS departments,
               (SELECT count(*) FROM teachers t JOIN departments d ON d.id = t.department_id
                    WHERE d.institute_id = i.id) AS teachers,
               (SELECT count(*) FROM teachers t JOIN departments d ON d.id = t.department_id
                    WHERE d.institute_id = i.id AND t.reviews_count > 0) AS with_reviews,
               (SELECT count(*) FROM teachers t JOIN departments d ON d.id = t.department_id
                    WHERE d.institute_id = i.id AND t.profile_updated_at IS NOT NULL)
                   AS with_profile,
               (SELECT COALESCE(sum(t.reviews_count), 0)
                    FROM teachers t JOIN departments d ON d.id = t.department_id
                    WHERE d.institute_id = i.id) AS reviews,
               (SELECT count(*) FROM materials m WHERE m.institute_id = i.id) AS materials
        FROM institutes i
        ORDER BY i.number
        """
    )
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [{key: value for key, value in dict(row).items()} for row in rows]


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


# --- Фаза 7A: структура расписания МАИ ---------------------------------------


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


def upsert_schedule_subject(canonical_name: str) -> tuple[int, bool]:
    """Найти предмет по имени/алиасу или создать новый. Возвращает (id, created)."""
    name = " ".join((canonical_name or "").split())[:200]
    if not name:
        raise ValueError("Пустое название предмета")
    with session() as db:
        row = db.execute(
            text(
                "SELECT id FROM subjects WHERE lower(canonical_name) = lower(:n) LIMIT 1"
            ),
            {"n": name},
        ).first()
        if row:
            return int(row[0]), False
        # Алиасы: «матан», «матанализ» → существующий предмет с материалами.
        row = db.execute(
            text(
                """
                SELECT s.id
                FROM subjects s, jsonb_array_elements_text(s.aliases) AS alias
                WHERE lower(alias) = lower(:n)
                ORDER BY s.id
                LIMIT 1
                """
            ),
            {"n": name},
        ).first()
        if row:
            return int(row[0]), False
        inserted = db.execute(
            text(
                """
                INSERT INTO subjects (canonical_name, aliases, created_at)
                VALUES (:n, '[]'::jsonb, now())
                ON CONFLICT (canonical_name) DO NOTHING
                RETURNING id
                """
            ),
            {"n": name},
        ).first()
        if inserted:
            logger.info("Новый предмет из расписания: %s", name)
            return int(inserted[0]), True
        row = db.execute(
            text("SELECT id FROM subjects WHERE canonical_name = :n"), {"n": name}
        ).first()
    if row is None:
        raise RuntimeError(f"Не удалось создать предмет {name!r}")
    return int(row[0]), False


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
    from .teachers.normalize import normalize_fio

    parts = normalize_fio(full_name)
    if parts is None:
        return None, "invalid"

    with session() as db:
        if guid:
            row = db.execute(
                text("SELECT id FROM teachers WHERE schedule_guid = CAST(:g AS uuid)"),
                {"g": guid},
            ).first()
            if row:
                return int(row[0]), "guid"

        rows = db.execute(
            text("SELECT id FROM teachers WHERE normalized_name = :n"),
            {"n": parts.normalized_name},
        ).all()
        if len(rows) == 1:
            teacher_id = int(rows[0][0])
            if guid:
                db.execute(
                    text(
                        """
                        UPDATE teachers
                        SET schedule_guid = CAST(:g AS uuid),
                            official_url = COALESCE(official_url, :url),
                            updated_at = now()
                        WHERE id = :id
                        """
                    ),
                    {"g": guid, "url": official_url, "id": teacher_id},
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
                ON CONFLICT DO NOTHING
                RETURNING id
                """
            ),
            {
                "fn": parts.full_name,
                "sn": parts.surname,
                "norm": parts.normalized_name,
                "g": guid,
                "url": official_url,
            },
        ).first()
        if inserted:
            logger.info("Новый преподаватель из расписания: %s", parts.full_name)
            return int(inserted[0]), "created"

        # Параллельный/повторный конфликт: ищем, что уже есть.
        if guid:
            row = db.execute(
                text(
                    "SELECT id FROM teachers WHERE normalized_name = :n "
                    "AND schedule_guid = CAST(:g AS uuid)"
                ),
                {"n": parts.normalized_name, "g": guid},
            )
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






# --- Фаза 14: автоструктурирование («самохил», `autonomous_maintenance`) -------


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
    """Заполняет ТОЛЬКО пустые поля дерева (существующие привязки не перезаписываются)."""
    stmt = text(
        """
        WITH before AS (
            SELECT id, institute_id, subject_id, teacher_id
            FROM materials WHERE id = :id
        )
        UPDATE materials AS m
        SET institute_id = COALESCE(m.institute_id, :institute_id),
            subject_id = COALESCE(m.subject_id, :subject_id),
            teacher_id = COALESCE(m.teacher_id, :teacher_id)
        FROM before b
        WHERE m.id = b.id
        RETURNING
            (b.institute_id IS NULL AND m.institute_id IS NOT NULL) AS set_institute,
            (b.subject_id IS NULL AND m.subject_id IS NOT NULL) AS set_subject,
            (b.teacher_id IS NULL AND m.teacher_id IS NOT NULL) AS set_teacher
        """
    )
    with session() as db:
        row = db.execute(
            stmt,
            {
                "id": material_id,
                "institute_id": institute_id,
                "subject_id": subject_id,
                "teacher_id": teacher_id,
            },
        ).mappings().first()
    if not row:
        return {"institute": False, "subject": False, "teacher": False}
    return {
        "institute": bool(row["set_institute"]),
        "subject": bool(row["set_subject"]),
        "teacher": bool(row["set_teacher"]),
    }




def count_materials_with_contacts() -> int:
    """Сколько материалов содержит контакты в `title`/`description`."""
    from .pii_sanitizer import SQL_CONTACT_PATTERN

    stmt = text(
        "SELECT count(*) FROM materials "
        "WHERE title ~* :pat OR coalesce(description, '') ~* :pat"
    )
    with session() as db:
        return int(db.execute(stmt, {"pat": SQL_CONTACT_PATTERN}).scalar_one() or 0)


def materials_with_contacts(limit: int = 0) -> list[dict[str, Any]]:
    """Материалы с контактами в публичных полях."""
    from .pii_sanitizer import SQL_CONTACT_PATTERN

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


#: Фаза 23 (P1-5): признаки ПДн студента в заголовке `anonymous-source`:
#: латинская фамилия после маркера ЛР/КП (`LR5 Esmedlyaev`, `lab5 lyabina`),
#: короткий шифр группы (`409B`) и «номер + латинские слова» (`12 Sorokin Proto`).
#: Нужен, чтобы массовая зачистка не трогала обычные английские названия
#: («Educational system in Finland»).
ANONYMOUS_TITLE_PII_PATTERN = (
    r"(?:lr|lab|kp|kr)[ _-]*\d{0,3}[ _-]+[a-z]{4,}"
    r"|(?:^|[^0-9a-z])[0-9]{3}[a-z](?:[^0-9a-z]|$)"
    r"|^[[:space:]]*[0-9]{1,3}[[:space:]]+[a-z]{4,}"
    r"|esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin"
)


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
    from .pii_sanitizer import SQL_CONTACT_PATTERN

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
    from .pii_sanitizer import SQL_CONTACT_PATTERN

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


def storage_keys() -> set[str]:
    """Все ключи объектов MinIO, на которые ссылается БД."""
    with session() as db:
        rows = db.execute(
            text(
                "SELECT storage_key FROM material_files "
                "WHERE coalesce(storage_key, '') <> ''"
            )
        ).all()
    return {str(row[0]) for row in rows}


def count_stale_processing(hours: int = 1) -> int:
    """Сколько материалов зависло в `processing` дольше N часов (read-only)."""
    stmt = text(
        "SELECT count(*) FROM materials "
        "WHERE status = 'processing' "
        "AND updated_at < now() - make_interval(hours => :hours)"
    )
    with session() as db:
        return int(db.execute(stmt, {"hours": max(1, int(hours))}).scalar_one() or 0)


def reset_stale_processing(hours: int = 1) -> list[int]:
    """`processing` старше N часов → `failed` (статуса `pending` в схеме нет).

    Зависшая запись блокирует очередь индексации (`max_processing=3`) и мешает
    новым заливкам; честный `failed` с причиной разблокирует сбор, а материал
    можно переиндексировать из UI.
    """
    stmt = text(
        """
        UPDATE materials
        SET status = 'failed',
            error_message = 'processing timeout: больше ' || :hours || ' ч без обновления',
            updated_at = now()
        WHERE status = 'processing'
          AND updated_at < now() - make_interval(hours => :hours)
        RETURNING id
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"hours": max(1, int(hours))}).all()
    return [int(row[0]) for row in rows]


# --- Фаза 23 (P1-1): watchdog зависших `processing` ------------------------------

#: Сколько минут без обновления считаем «зависанием» (Celery visibility_timeout=900).
STUCK_PROCESSING_MINUTES = 15


def stuck_processing_materials(
    *,
    minutes: int = STUCK_PROCESSING_MINUTES,
    max_retries: int = 3,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Материалы в `processing` дольше N минут, у которых ещё есть попытки."""
    stmt = text(
        """
        SELECT m.id, m.heal_retry_count, m.updated_at
        FROM materials m
        WHERE m.status = 'processing'
          AND m.updated_at < now() - make_interval(mins => :minutes)
          AND m.heal_retry_count < :max_retries
        ORDER BY m.updated_at ASC, m.id ASC
        LIMIT :lim
        """
    )
    with session() as db:
        rows = (
            db.execute(
                stmt,
                {
                    "minutes": max(1, int(minutes)),
                    "max_retries": int(max_retries),
                    "lim": max(1, int(limit)),
                },
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def fail_exhausted_stuck_processing(
    *,
    minutes: int = STUCK_PROCESSING_MINUTES,
    max_retries: int = 3,
) -> list[int]:
    """`processing` дольше N минут и попытки исчерпаны → `failed` с причиной."""
    stmt = text(
        """
        UPDATE materials
        SET status = 'failed',
            error_message = 'processing watchdog: попытки переобработки исчерпаны ('
                || :minutes || ' мин без обновления)',
            updated_at = now()
        WHERE status = 'processing'
          AND updated_at < now() - make_interval(mins => :minutes)
          AND heal_retry_count >= :max_retries
        RETURNING id
        """
    )
    with session() as db:
        rows = db.execute(
            stmt, {"minutes": max(1, int(minutes)), "max_retries": int(max_retries)}
        ).all()
    return [int(row[0]) for row in rows]


#: W0-02b: префиксы принудительного карантина (синхронно с `worker._is_locked_quarantine`
#: + вариант `auto_quarantine:`). Такие `pending`-материалы не гоняются на холостой `/reprocess`.
LOCKED_QUARANTINE_NOTE_PREFIXES: tuple[str, ...] = (
    "W0-01:",
    "AI Vision: карантин ПДн",
    "auto-quarantine:",
    "auto_quarantine:",
    "Карантин ",
)


def ugc_pending_audit_candidates(limit: int = 15) -> list[dict[str, Any]]:
    """Пакет F1: UGC-материалы (web/bot) в `pending`, ждущие AI-аудита воркером.

    Воркер переводит их в `approved`/`rejected` при следующей обработке
    (файлы уже в MinIO, текст извлекается заново). Нужен для дозачистки на
    следующий день после исчерпания дневного лимита LLM.
    """
    stmt = text(
        """
        SELECT m.id, m.title, m.updated_at
        FROM materials m
        WHERE m.moderation_status = 'pending'
          AND m.status = 'ready'
          AND m.uploader_kind IN ('web', 'bot')
          AND COALESCE(m.heal_retry_count, 0) < 3
          AND EXISTS (SELECT 1 FROM material_files f WHERE f.material_id = m.id)
          -- W0-02b: не выбираем принудительный карантин ПДн и авто-карантин жалоб.
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'W0-01:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'AI Vision: карантин ПДн%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto-quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto\\_quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'Карантин %'
          -- Пакет I: `tags` — varchar[], литеральный массив — text[]; без явного
          -- приведения оператор `&&` не существует (character varying[] && text[]).
          AND NOT (COALESCE(m.tags, ARRAY[]::varchar[])::text[]
                   && ARRAY['photo-material', 'scan-material']::text[])
        ORDER BY COALESCE(m.updated_at, m.created_at) ASC, m.id ASC
        LIMIT :lim
        """
    )
    with session() as db:
        rows = (
            db.execute(stmt, {"lim": max(1, int(limit))}).mappings().all()
        )
    return [dict(row) for row in rows]


# --- Пакет I: полная повторная ревизия базы (soak `autoheal --mode recheck-all`) --


def materials_title_recheck(limit: int = 0) -> list[dict[str, Any]]:
    """Материалы `approved`/`pending` (`ready`) для детерминированной проверки заголовков.

    Пакет I: в отличие от `autoheal_candidates` (только «грязные»/новые записи)
    возвращает всю базу — переименование/пометка `needs-rename` по `title_quality`
    не тратит LLM-квоту и безопасно для повторного прогона.
    """
    stmt = text(
        """
        SELECT m.id, m.title, m.description, m.discipline
        FROM materials m
        WHERE m.status = 'ready'
          AND m.moderation_status IN ('approved', 'pending')
        ORDER BY m.id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = (
            db.execute(stmt, {"lim": int(limit) if limit else 1_000_000})
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def update_material_title(material_id: int, title: str) -> bool:
    """Точечное переименование (`clean_broken_title`); `search_tsv` пересчитает триггер БД."""
    stmt = text(
        """
        UPDATE materials
        SET title = :title,
            updated_at = now()
        WHERE id = :id
        """
    )
    with session() as db:
        result = db.execute(
            stmt, {"id": int(material_id), "title": str(title or "")[:300]}
        )
    return bool(result.rowcount)


# --- Фаза 16: жалобы на материалы (ночной разбор `--only reports`) ---------------


def open_report_rows(limit: int = 20) -> list[dict[str, Any]]:
    """Открытые жалобы `wrong_meta`/`trash` с контекстом материала (только чтение)."""
    stmt = text(
        """
        SELECT r.id AS report_id, r.category, r.description AS report_description,
               m.id AS material_id, m.title, m.description, m.discipline,
               m.teacher, m.type, m.moderation_status, m.moderation_note,
               (SELECT count(*) FROM document_chunks c WHERE c.material_id = m.id)
                   AS chunk_count
        FROM user_reports r
        LEFT JOIN materials m ON m.id = r.material_id
        WHERE r.status = 'open'
          AND r.kind = 'material_report'
          AND r.category IN ('wrong_meta', 'trash')
        ORDER BY r.created_at ASC, r.id ASC
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": max(1, int(limit))}).mappings().all()
    return [dict(row) for row in rows]


def quarantine_material_for_report(
    material_id: int, note: str
) -> dict[str, Any] | None:
    """Мягкий карантин (`pending`) — файл в MinIO остаётся, старые значения возвращаются."""
    with session() as db:
        row = (
            db.execute(
                text(
                    "SELECT moderation_status, moderation_note, moderated_at "
                    "FROM materials WHERE id = :id FOR UPDATE"
                ),
                {"id": int(material_id)},
            )
        ).mappings().first()
        if not row:
            return None
        db.execute(
            text(
                "UPDATE materials SET moderation_status = 'pending', "
                "moderation_note = :note, moderated_at = now() WHERE id = :id"
            ),
            {"id": int(material_id), "note": str(note)[:500]},
        )
    return {
        "old_moderation_status": row.get("moderation_status"),
        "old_moderation_note": row.get("moderation_note"),
        "old_moderated_at": row.get("moderated_at"),
    }


_MATERIAL_META_FIELDS = frozenset(
    {"title", "description", "discipline", "teacher", "type", "subject_id"}
)


def update_material_meta_fields(
    material_id: int, fields: dict[str, Any]
) -> dict[str, Any] | None:
    """Точечная правка метаданных (только высокоуверенный wrong_meta) + old_values."""
    clean = {
        key: value
        for key, value in (fields or {}).items()
        if key in _MATERIAL_META_FIELDS and value is not None
    }
    if not clean:
        return None
    with session() as db:
        row = (
            db.execute(
                text(
                    "SELECT title, description, discipline, teacher, type, subject_id "
                    "FROM materials WHERE id = :id FOR UPDATE"
                ),
                {"id": int(material_id)},
            )
        ).mappings().first()
        if not row:
            return None
        changes: dict[str, Any] = {}
        for key, value in clean.items():
            old = row.get(key)
            if str(old or "") == str(value or ""):
                continue
            changes[key] = {"old": old, "new": value}
        if not changes:
            return {"changes": {}}
        assignments = ", ".join(f"{key} = :{key}" for key in changes)
        params: dict[str, Any] = {"id": int(material_id)}
        for key, change in changes.items():
            params[key] = change["new"]
        db.execute(
            text(f"UPDATE materials SET {assignments} WHERE id = :id"),
            params,
        )
    return {"changes": changes}


def set_report_status(
    report_id: int,
    status: str,
    *,
    note: str | None = None,
    auto_log: dict[str, Any] | None = None,
) -> bool:
    """Обновляет статус жалобы и (опционально) `auto_action_log`/комментарий."""
    import json as _json

    payload = _json.dumps(auto_log, ensure_ascii=False, default=str) if auto_log is not None else None
    stmt = text(
        """
        UPDATE user_reports
        SET status = :status,
            resolution_note = COALESCE(:note, resolution_note),
            auto_action_log = CASE WHEN CAST(:log AS text) IS NULL
                                   THEN auto_action_log
                                   ELSE CAST(:log AS jsonb) END,
            updated_at = now()
        WHERE id = :id
        """
    )
    with session() as db:
        result = db.execute(
            stmt,
            {
                "id": int(report_id),
                "status": str(status),
                "note": note,
                "log": payload,
            },
        )
    return result.rowcount > 0


# --- Фаза 18: двухуровневый инкрементальный автохил -----------------------------

AUTOHEAL_MAX_RETRIES = 3
AUTOHEAL_CONFIDENCE_THRESHOLD = 0.7

#: Быстрый санитар: ТОЛЬКО грязные/новые записи. Чисто размеченные материалы
#: (`subject_id NOT NULL`, `markup_quality='clean'`, `status='ready'`, нет жалоб и
#: низкой уверенности) выборка не возвращает — LLM повторно не гоняется.
AUTOHEAL_FAST_CANDIDATES_SQL = """
SELECT m.id, m.title, m.description, m.discipline, m.teacher,
       m.institute_id, m.subject_id, m.teacher_id,
       m.status, m.markup_quality, m.heal_retry_count,
       m.uploader_kind, m.moderation_status,
       EXISTS (
           SELECT 1 FROM user_reports r
           WHERE r.material_id = m.id AND r.status IN ('open', 'auto_quarantined')
       ) AS has_open_report,
       (
           SELECT max(q.ai_confidence) FROM scraped_items_queue q
           WHERE q.material_id = m.id
       ) AS ai_confidence
FROM materials m
WHERE m.heal_retry_count < :max_retries
  AND (
      m.subject_id IS NULL
      OR m.status = 'failed'
      OR m.markup_quality = 'dirty'
      OR (m.markup_quality = 'unknown' AND m.created_at > now() - interval '24 hours')
      OR EXISTS (
          SELECT 1 FROM user_reports r
          WHERE r.material_id = m.id AND r.status IN ('open', 'auto_quarantined')
      )
      OR EXISTS (
          SELECT 1 FROM scraped_items_queue q
          WHERE q.material_id = m.id
            AND q.ai_confidence IS NOT NULL
            AND q.ai_confidence < :confidence_threshold
      )
  )
ORDER BY m.id
LIMIT :lim
"""


def autoheal_candidates(
    limit: int = 25,
    *,
    max_retries: int = AUTOHEAL_MAX_RETRIES,
    confidence_threshold: float = AUTOHEAL_CONFIDENCE_THRESHOLD,
) -> list[dict[str, Any]]:
    """Грязные/новые материалы для быстрого санитаря (`heal_retry_count < 3`)."""
    with session() as db:
        rows = (
            db.execute(
                text(AUTOHEAL_FAST_CANDIDATES_SQL),
                {
                    "lim": max(1, int(limit)),
                    "max_retries": int(max_retries),
                    "confidence_threshold": float(confidence_threshold),
                },
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


#: Фаза 23 (P0-3/P2-2): маркер «запись уже прошла новый Stage-1 Vision-гейт».
#: Воркер ставит `moderation_note = 'AI Vision: …'` и для `approved`
#: (`AI Vision: учебный материал (…)`), и для PDF-«обложек» в `pending`
#: (`AI Vision: первые страницы PDF …`). Наличие маркера исключает повторную
#: выборку Vision-аудитом — бесконечного цикла переобработки нет.
VISION_NOTE_PREFIX = "AI Vision:%"
#: Шаблонные scraper-заголовки фото/сканов (`Конспект [Фото]`,
#: `Документ [Скан, 7 стр.]`, `Лабораторная работа (PDF) [Фото]`).
VISION_TEMPLATE_TITLE_PATTERN = r"\[(фото|скан)(,[^]]*)?\]\s*$"

#: W2-03: после разводки `[Vision: ...]` из `error_message` в `vision_summary`/`vision_meta`
#: единственным источником правды о прохождении Vision служит `m.vision_meta IS NOT NULL`
#: (а для `pending`/шаблонных `title` — дополнительно `m.moderation_note NOT LIKE 'AI Vision:%'`).
VISION_AUDIT_CANDIDATES_SQL = """
SELECT m.id, m.title, m.moderation_status, m.uploader_kind,
       CASE
           WHEN m.moderation_status = 'pending' THEN 0
           WHEN m.vision_meta IS NULL THEN 1
           ELSE 2
       END AS priority
FROM materials m
WHERE m.status = 'ready'
  AND EXISTS (
      SELECT 1 FROM material_files f WHERE f.material_id = m.id
  )
  AND (
      (
          m.moderation_status = 'pending'
          AND m.uploader_kind = 'scraper'
          AND m.vision_meta IS NULL
          AND COALESCE(m.moderation_note, '') NOT LIKE 'AI Vision:%'
          -- W0-02b: не выбираем принудительный карантин ПДн и авто-карантин жалоб.
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'W0-01:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'AI Vision: карантин ПДн%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto-quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto\\_quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'Карантин %'
      )
      OR (
          m.moderation_status = 'approved'
          AND (
              m.source_kind IN ('photo', 'scan', 'handwritten')
              OR m.tags::text[] @> ARRAY['photo-material']
              OR m.tags::text[] @> ARRAY['scan-material']
          )
          AND (
              m.vision_meta IS NULL
              OR (
                  COALESCE(m.moderation_note, '') NOT LIKE 'AI Vision:%'
                  AND m.title ~* '\\[(фото|скан)(,[^]]*)?\\]\\s*$'
              )
          )
      )
  )
ORDER BY CASE WHEN m.moderation_status = 'pending' THEN 0 ELSE 1 END,
         CASE WHEN m.vision_meta IS NULL THEN 0 ELSE 1 END,
         m.id
LIMIT :lim
"""


def vision_audit_candidates(limit: int = 60) -> list[dict[str, Any]]:
    """Кандидаты Vision-аудита: `pending` scraper → approved без Vision → старые с шаблонным title."""
    with session() as db:
        rows = (
            db.execute(
                text(VISION_AUDIT_CANDIDATES_SQL),
                {"lim": max(1, int(limit))},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def materials_autoheal_state(material_ids: list[int]) -> list[dict[str, Any]]:
    """Состояние материалов после попытки автохила (для `markup_quality`)."""
    if not material_ids:
        return []
    stmt = text(
        """
        SELECT m.id, m.status, m.subject_id,
               m.markup_quality, m.heal_retry_count,
               EXISTS (
                   SELECT 1 FROM user_reports r
                   WHERE r.material_id = m.id AND r.status IN ('open', 'auto_quarantined')
               ) AS has_open_report,
               (
                   SELECT max(q.ai_confidence) FROM scraped_items_queue q
                   WHERE q.material_id = m.id
               ) AS ai_confidence
        FROM materials m
        WHERE m.id = ANY(:ids)
        ORDER BY m.id
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"ids": [int(i) for i in material_ids]}).mappings().all()
    return [dict(row) for row in rows]


def increment_heal_retry(material_ids: list[int]) -> int:
    """Увеличивает `heal_retry_count` (не больше 3 — CHECK в БД)."""
    if not material_ids:
        return 0
    stmt = text(
        "UPDATE materials SET heal_retry_count = LEAST(heal_retry_count + 1, :cap) "
        "WHERE id = ANY(:ids)"
    )
    with session() as db:
        result = db.execute(
            stmt, {"ids": [int(i) for i in material_ids], "cap": AUTOHEAL_MAX_RETRIES}
        )
    return int(result.rowcount or 0)


def set_markup_quality(material_ids: list[int], quality: str) -> int:
    """Ставит `markup_quality` (`clean` | `dirty`)."""
    value = str(quality or "").strip().lower()
    if not material_ids or value not in {"clean", "dirty", "unknown"}:
        return 0
    stmt = text("UPDATE materials SET markup_quality = :q WHERE id = ANY(:ids)")
    with session() as db:
        result = db.execute(stmt, {"q": value, "ids": [int(i) for i in material_ids]})
    return int(result.rowcount or 0)


def duplicate_material_pairs(
    *, max_distance: int = 6, limit: int = 100
) -> dict[str, list[dict[str, Any]]]:
    """Глобальный поиск дублей: одинаковый `file_hash` и близкие dHash."""
    from .extract.image_dedup import hamming_distance

    with session() as db:
        rows = db.execute(
            text(
                "SELECT file_hash, array_agg(material_id ORDER BY material_id) AS ids "
                "FROM material_files WHERE file_hash IS NOT NULL "
                "GROUP BY file_hash HAVING count(*) > 1 LIMIT :lim"
            ),
            {"lim": max(1, int(limit))},
        ).all()
        phash_rows = db.execute(
            text("SELECT material_id, phash FROM material_phashes ORDER BY material_id")
        ).all()
    by_hash = [
        {"file_hash": str(row[0]), "material_ids": [int(i) for i in (row[1] or [])]}
        for row in rows
    ]
    entries: list[tuple[int, int]] = []
    for material_id, stored in phash_rows:
        try:
            entries.append((int(material_id), int(str(stored), 16)))
        except (TypeError, ValueError):
            continue
    by_phash: list[dict[str, Any]] = []
    threshold = max(0, int(max_distance))
    cap = max(1, int(limit))
    for index, (left_id, left_hash) in enumerate(entries):
        for right_id, right_hash in entries[index + 1 :]:
            distance = hamming_distance(left_hash, right_hash)
            if distance <= threshold:
                by_phash.append(
                    {"left": left_id, "right": right_id, "distance": distance}
                )
                if len(by_phash) >= cap:
                    break
        if len(by_phash) >= cap:
            break
    return {"by_file_hash": by_hash, "by_phash": by_phash}


# --- Фаза 18: backfill dHash старых фото ---------------------------------------


def photo_materials_missing_phash(limit: int = 0) -> list[dict[str, Any]]:
    """Фото/сканы без записи в `material_phashes` (+ первый файл материала)."""
    stmt = text(
        """
        SELECT m.id, m.title, f.storage_key, f.filename, f.mime_type
        FROM materials m
        JOIN LATERAL (
            SELECT storage_key, filename, mime_type
            FROM material_files mf
            WHERE mf.material_id = m.id
            ORDER BY mf.id
            LIMIT 1
        ) f ON TRUE
        WHERE (m.tags::text[] @> ARRAY['photo-material']
               OR m.tags::text[] @> ARRAY['scan-material'])
          AND NOT EXISTS (
              SELECT 1 FROM material_phashes p WHERE p.material_id = m.id
          )
        ORDER BY m.id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(
            stmt, {"lim": int(limit) if limit else 1_000_000}
        ).mappings().all()
    return [dict(row) for row in rows]


def save_material_phash(material_id: int, phash: str) -> bool:
    """Идемпотентно пишет dHash в `material_phashes` (ON CONFLICT DO NOTHING)."""
    stmt = text(
        "INSERT INTO material_phashes (material_id, phash) VALUES (:mid, :ph) "
        "ON CONFLICT (material_id) DO NOTHING"
    )
    with session() as db:
        result = db.execute(stmt, {"mid": int(material_id), "ph": str(phash)})
    return bool(result.rowcount)



