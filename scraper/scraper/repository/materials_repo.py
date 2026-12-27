"""Материалы, файлы, очередь `scraped_items_queue`, статьи и счётчики."""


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


def approved_staged_items(limit: int = 3) -> list[dict[str, Any]]:
    """Одобренные элементы Telegram, у которых файл лежит в staging.

    Отдельная выборка нужна, чтобы до-ингест не ждал обхода сайта
    (`ingest_approved` в crawler вызывается только в конце `run_source`).
    Учитывает `next_retry_at` экспоненциального backoff (`SCR-005`).
    """
    stmt = text(
        """
        SELECT * FROM scraped_items_queue
        WHERE moderation_status = 'approved'
          AND material_id IS NULL
          AND payload_json->>'staging_path' IS NOT NULL
          AND (
              payload_json->>'next_retry_at' IS NULL
              OR (payload_json->>'next_retry_at')::timestamptz <= now()
          )
        ORDER BY id
        LIMIT :lim
        """
    )
    with session() as db:
        rows = db.execute(stmt, {"lim": max(1, limit)}).mappings().all()
    return [dict(row) for row in rows]


def record_staged_retry(
    item_id: int,
    *,
    attempts: int,
    next_retry_at: datetime,
    note: str | None = None,
) -> None:
    """Фиксирует неудачную попытку staging-ингеста и время следующей (`SCR-005`)."""
    retry_iso = next_retry_at.astimezone(timezone.utc).isoformat()
    stmt = text(
        """
        UPDATE scraped_items_queue
        SET payload_json = COALESCE(payload_json, '{}'::jsonb)
                || jsonb_build_object(
                    'ingest_attempts', CAST(:attempts AS integer),
                    'next_retry_at', CAST(:retry_at AS text)
                ),
            moderation_note = COALESCE(:note, moderation_note),
            updated_at = now()
        WHERE id = :id
        """
    )
    with session() as db:
        db.execute(
            stmt,
            {
                "id": int(item_id),
                "attempts": max(1, int(attempts)),
                "retry_at": retry_iso,
                "note": (note or "")[:500] or None,
            },
        )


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


def duplicate_material_pairs(
    *, max_distance: int = 6, limit: int = 100
) -> dict[str, list[dict[str, Any]]]:
    """Глобальный поиск дублей: одинаковый `file_hash` и близкие dHash.

    Для `max_distance <= 6` использует 7-band SQL self-join (`b0..b6`, принцип Дирихле)
    вместо `O(N^2)` в Python; при `max_distance > 6` — fallback на полный скан.
    """
    from ..extract.image_dedup import hamming_distance

    threshold = max(0, int(max_distance))
    cap = max(1, int(limit))
    with session() as db:
        rows = db.execute(
            text(
                "SELECT file_hash, array_agg(material_id ORDER BY material_id) AS ids "
                "FROM material_files WHERE file_hash IS NOT NULL "
                "GROUP BY file_hash HAVING count(*) > 1 LIMIT :lim"
            ),
            {"lim": cap},
        ).all()
        if threshold <= 6:
            pair_rows = db.execute(
                text(
                    "SELECT a.material_id, a.phash, b.material_id, b.phash "
                    "FROM material_phashes a "
                    "JOIN material_phashes b ON a.material_id < b.material_id "
                    "WHERE a.b0 = b.b0 OR a.b1 = b.b1 OR a.b2 = b.b2 OR a.b3 = b.b3 "
                    "   OR a.b4 = b.b4 OR a.b5 = b.b5 OR a.b6 = b.b6 "
                    "ORDER BY a.material_id, b.material_id"
                )
            ).all()
            phash_rows = []
        else:
            pair_rows = []
            phash_rows = db.execute(
                text("SELECT material_id, phash FROM material_phashes ORDER BY material_id")
            ).all()
    by_hash = [
        {"file_hash": str(row[0]), "material_ids": [int(i) for i in (row[1] or [])]}
        for row in rows
    ]
    by_phash: list[dict[str, Any]] = []
    if threshold <= 6:
        for left_id, left_raw, right_id, right_raw in pair_rows:
            try:
                left_hash = int(str(left_raw), 16)
                right_hash = int(str(right_raw), 16)
            except (TypeError, ValueError):
                continue
            distance = hamming_distance(left_hash, right_hash)
            if distance <= threshold:
                by_phash.append(
                    {"left": int(left_id), "right": int(right_id), "distance": distance}
                )
                if len(by_phash) >= cap:
                    break
    else:
        entries: list[tuple[int, int]] = []
        for material_id, stored in phash_rows:
            try:
                entries.append((int(material_id), int(str(stored), 16)))
            except (TypeError, ValueError):
                continue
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


def _dhash_bands(phash: str) -> tuple[int, int, int, int, int, int, int]:
    """Разбивает 64-битный hex dHash на 7 полос (6×9 бит + 1×10 бит = 64 бита)."""
    v = int(str(phash).strip(), 16) & 0xFFFFFFFFFFFFFFFF
    return (
        (v >> 0) & 0x1FF,
        (v >> 9) & 0x1FF,
        (v >> 18) & 0x1FF,
        (v >> 27) & 0x1FF,
        (v >> 36) & 0x1FF,
        (v >> 45) & 0x1FF,
        (v >> 54) & 0x3FF,
    )


def save_material_phash(material_id: int, phash: str) -> bool:
    """Идемпотентно пишет dHash и 7 band-колонок `b0..b6` в `material_phashes`."""
    b0, b1, b2, b3, b4, b5, b6 = _dhash_bands(phash)
    stmt = text(
        "INSERT INTO material_phashes (material_id, phash, b0, b1, b2, b3, b4, b5, b6) "
        "VALUES (:mid, :ph, :b0, :b1, :b2, :b3, :b4, :b5, :b6) "
        "ON CONFLICT (material_id) DO NOTHING"
    )
    with session() as db:
        result = db.execute(
            stmt,
            {
                "mid": int(material_id),
                "ph": str(phash),
                "b0": b0,
                "b1": b1,
                "b2": b2,
                "b3": b3,
                "b4": b4,
                "b5": b5,
                "b6": b6,
            },
        )
    return bool(result.rowcount)
