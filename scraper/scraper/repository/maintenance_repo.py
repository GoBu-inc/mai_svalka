"""Самоисцеление, сторожа обработки, Vision-аудит, жалобы и ключи MinIO."""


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



TG_SOURCE_TYPE = "telegram"

_UNSET: Any = object()

ANONYMOUS_TITLE_PII_PATTERN = (
    r"(?:lr|lab|kp|kr)[ _-]*\d{0,3}[ _-]+[a-z]{4,}"
    r"|(?:^|[^0-9a-z])[0-9]{3}[a-z](?:[^0-9a-z]|$)"
    r"|^[[:space:]]*[0-9]{1,3}[[:space:]]+[a-z]{4,}"
    r"|esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin"
)

STUCK_PROCESSING_MINUTES = 15

LOCKED_QUARANTINE_NOTE_PREFIXES: tuple[str, ...] = (
    "W0-01:",
    "AI Vision: карантин ПДн",
    "auto-quarantine:",
    "auto_quarantine:",
    "Карантин ",
    "reports maintenance:",
)

_MATERIAL_META_FIELDS = frozenset(
    {"title", "description", "discipline", "teacher", "type", "subject_id"}
)

AUTOHEAL_MAX_RETRIES = 3

AUTOHEAL_CONFIDENCE_THRESHOLD = 0.7

AUTOHEAL_FAST_CANDIDATES_SQL = """
SELECT m.id, m.title, m.description, m.discipline, m.teacher,
       m.institute_id, m.subject_id, m.teacher_id,
       m.status, m.markup_quality, m.heal_retry_count,
       m.uploader_kind, m.moderation_status,
       EXISTS (
           SELECT 1 FROM material_files f WHERE f.material_id = m.id
       ) AS has_files,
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
  AND m.moderation_status <> 'rejected'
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

VISION_NOTE_PREFIX = "AI Vision:%"

VISION_TEMPLATE_TITLE_PATTERN = r"\[(фото|скан)(,[^]]*)?\]\s*$"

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
          -- W0-02b / SCR-004: не выбираем принудительный карантин ПДн и авто-карантин жалоб.
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'W0-01:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'AI Vision: карантин ПДн%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto-quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto\\_quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'Карантин %'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'reports maintenance:%'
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


def storage_keys() -> set[str]:
    """Все активные ключи объектов MinIO, на которые ссылается БД (вкл. бэкапы и превью)."""
    keys: set[str] = set()
    with session() as db:
        file_rows = db.execute(
            text(
                "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                "FROM material_files"
            )
        ).all()
        report_rows = db.execute(
            text(
                "SELECT attachment_key FROM user_reports "
                "WHERE coalesce(attachment_key, '') <> ''"
            )
        ).all()
    for fid, skey, rkey, lkey, pages in file_rows:
        for val in (skey, rkey, lkey):
            if val:
                keys.add(str(val))
        try:
            page_cnt = int(pages or 0)
        except (TypeError, ValueError):
            page_cnt = 0
        if fid is not None and page_cnt > 0:
            for page_no in range(1, page_cnt + 1):
                keys.add(f"preview/{int(fid)}/p{page_no}.webp")
    for (akey,) in report_rows:
        if akey:
            keys.add(str(akey))
    return keys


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
          -- W0-02b / SCR-004: не выбираем принудительный карантин ПДн и авто-карантин жалоб.
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'W0-01:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'AI Vision: карантин ПДн%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto-quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'auto\\_quarantine:%'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'Карантин %'
          AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'reports maintenance:%'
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


def open_report_rows(limit: int = 20) -> list[dict[str, Any]]:
    """Открытые жалобы `wrong_meta`/`trash` с контекстом материала (только чтение)."""
    stmt = text(
        """
        SELECT r.id AS report_id, r.category, r.description AS report_description,
               m.id AS material_id, m.title, m.description, m.discipline,
               m.subject_id, m.teacher, m.type, m.moderation_status, m.moderation_note,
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
    """Мягкий карантин (`pending`) — файл в MinIO остаётся, applicability очищается."""
    with session() as db:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:id)"),
            {"id": int(material_id)},
        )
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
        db.execute(
            text("DELETE FROM material_applicability WHERE material_id = :id"),
            {"id": int(material_id)},
        )
    return {
        "old_moderation_status": row.get("moderation_status"),
        "old_moderation_note": row.get("moderation_note"),
        "old_moderated_at": row.get("moderated_at"),
    }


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


def material_has_files(material_id: int) -> bool:
    """True, если у материала есть хотя бы один файл в `material_files`."""
    stmt = text("SELECT EXISTS (SELECT 1 FROM material_files WHERE material_id = :id)")
    with session() as db:
        return bool(db.execute(stmt, {"id": int(material_id)}).scalar_one())


def heal_sync_clean_states(material_ids: list[int]) -> int:
    """Переводит `markup_quality='clean'` без сжигания `heal_retry_count` и без LLM."""
    ids = [int(i) for i in material_ids if i]
    if not ids:
        return 0
    stmt = text(
        "UPDATE materials SET markup_quality = 'clean' "
        "WHERE id = ANY(:ids) AND COALESCE(markup_quality, '') <> 'clean'"
    )
    with session() as db:
        result = db.execute(stmt, {"ids": ids})
    return int(result.rowcount or 0)
