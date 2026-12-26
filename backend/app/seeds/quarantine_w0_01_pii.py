"""Одноразовый идемпотентный скрипт зачистки и карантина ПДн для пакета W0-01.

Запуск в контейнере backend:
    python -m app.seeds.quarantine_w0_01_pii --dry-run
    python -m app.seeds.quarantine_w0_01_pii --apply
    python -m app.seeds.quarantine_w0_01_pii --rollback /tmp/w0_01_pii_backup_<ts>.json

Принципы безопасности:
* В stdout печатаются только ID записей, имена таблиц/полей, счётчики и коды правил
  (ни одного сырого фрагмента текста или ПДн).
* Перед `--apply` сохраняется полный JSON-снапшот изменяемых строк в `/tmp/` (вне git).
* Файлы в MinIO и строки `material_files` НЕ удаляются.
* Из Redis удаляются ТОЛЬКО ключи `ai_answer:*` через `SCAN` (`llm_budget:*` и `rl:*` не трогаются).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from ..config import settings
from ..redis_client import get_sync_cache_redis
from ..services.ai_cache import bump_ai_cache_epoch_sync
from ..services.privacy import (
    REDACTED,
    is_anonymous_material,
    is_personal_journal,
    mask_contacts,
    sanitize_student_pii,
    sanitize_text,
)
from ..services.tsvector import search_tsv_source, trim_for_tsvector

QUARANTINE_NOTE = "W0-01: карантин ПДн"
EXPLICIT_CLEAN_IDS = (2201, 2432, 2461)
EXPLICIT_QUARANTINE_IDS = (2432, 2461, 1536)
STUDENT_UPLOADER_KINDS = frozenset({"web", "bot"})

#: Подтверждённые аудитом утёкшие студенческие фамилии (регистронезависимо).
_AUDITED_LEAKED_SURNAMES_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(?:рыбоненко|рябинин[аоуы]?|мазурин[аойуы]?)(?![A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _md5_hex(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def _clean_value(value: str, *, strict_student: bool) -> str:
    if not value:
        return value
    cleaned = sanitize_text(value, strict=True) if strict_student else sanitize_student_pii(value)
    cleaned = _AUDITED_LEAKED_SURNAMES_RE.sub(REDACTED, cleaned)
    return cleaned


def _invalidate_ai_cache() -> int:
    client = get_sync_cache_redis()
    deleted = 0
    cursor = 0
    while True:
        cursor, keys = client.scan(cursor=cursor, match="ai_answer:*", count=200)
        if keys:
            deleted += int(client.delete(*keys) or 0)
        if cursor == 0:
            break
    bump_ai_cache_epoch_sync()
    return deleted


def _run_rollback(backup_path: str) -> int:
    path = Path(backup_path)
    if not path.is_file():
        print(f"ERROR: файл бэкапа не найден: {backup_path}")
        return 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    engine = create_engine(_sync_db_url(), future=True)

    restored_materials = 0
    restored_chunks = 0
    reinserted_chunks = 0
    restored_reviews = 0

    with engine.begin() as conn:
        for row in payload.get("materials", []):
            conn.execute(
                text(
                    """
                    UPDATE materials
                    SET moderation_status = :moderation_status,
                        moderation_note = :moderation_note,
                        description = :description,
                        error_message = :error_message,
                        content_text = :content_text,
                        search_tsv = to_tsvector('russian', :tsv_text),
                        updated_at = now()
                    WHERE id = :id
                    """
                ),
                {
                    "id": row["id"],
                    "moderation_status": row["moderation_status"],
                    "moderation_note": row["moderation_note"],
                    "description": row["description"],
                    "error_message": row["error_message"],
                    "content_text": row["content_text"],
                    "tsv_text": search_tsv_source(
                        row.get("title") or "",
                        row.get("description") or "",
                        row.get("discipline") or "",
                        row.get("content_text") or "",
                    ),
                },
            )
            restored_materials += 1

        # Сначала возвращаем удалённые из-за md5-конфликта чанки, потом обновляем изменённые.
        for row in payload.get("deleted_chunks", []):
            conn.execute(
                text(
                    """
                    INSERT INTO document_chunks (id, material_id, content, embedding, search_tsv)
                    VALUES (
                        :id, :material_id, :content,
                        CAST(:embedding AS vector),
                        to_tsvector('russian', :tsv_content)
                    )
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": row["id"],
                    "material_id": row["material_id"],
                    "content": row["content"],
                    "embedding": row.get("embedding"),
                    "tsv_content": trim_for_tsvector(row["content"] or ""),
                },
            )
            reinserted_chunks += 1

        for row in payload.get("chunks", []):
            conn.execute(
                text(
                    """
                    UPDATE document_chunks
                    SET content = :content,
                        search_tsv = to_tsvector('russian', :tsv_content)
                    WHERE id = :id
                    """
                ),
                {
                    "id": row["id"],
                    "content": row["content"],
                    "tsv_content": trim_for_tsvector(row["content"] or ""),
                },
            )
            restored_chunks += 1

        for row in payload.get("teacher_reviews", []):
            conn.execute(
                text(
                    "UPDATE teacher_reviews SET raw_text = :raw_text WHERE id = :id"
                ),
                {"id": row["id"], "raw_text": row["raw_text"]},
            )
            restored_reviews += 1

    print(
        json.dumps(
            {
                "mode": "rollback",
                "backup": str(path),
                "restored_materials": restored_materials,
                "restored_chunks": restored_chunks,
                "reinserted_chunks": reinserted_chunks,
                "restored_teacher_reviews": restored_reviews,
            },
            ensure_ascii=False,
        )
    )
    return 0


def _collect_and_execute(*, apply_changes: bool) -> int:
    engine = create_engine(_sync_db_url(), future=True)

    quarantine_ids: set[int] = set()
    quarantine_reasons: dict[int, list[str]] = {}
    material_updates: list[dict[str, Any]] = []
    material_backups: dict[int, dict[str, Any]] = {}
    chunk_updates: list[dict[str, Any]] = []
    chunk_deletes: list[dict[str, Any]] = []
    review_updates: list[dict[str, Any]] = []
    touched_material_ids: set[int] = set()
    material_meta: dict[int, dict[str, Any]] = {}

    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    """
                    SELECT id, title, discipline, description, error_message, content_text,
                           tags, uploader_kind, moderation_status, moderation_note
                    FROM materials
                    WHERE moderation_status = 'approved' OR id = ANY(:explicit_ids)
                    ORDER BY id
                    """
                ),
                {"explicit_ids": list(EXPLICIT_CLEAN_IDS + EXPLICIT_QUARANTINE_IDS)},
            )
            .mappings()
            .all()
        )

        for row in rows:
            mid = int(row["id"])
            tags = [str(t) for t in (row["tags"] or [])]
            uploader_kind = str(row["uploader_kind"] or "").strip().lower()
            strict_student = is_anonymous_material(tags) or uploader_kind in STUDENT_UPLOADER_KINDS
            mod_status = str(row["moderation_status"] or "")

            material_meta[mid] = {
                "title": row["title"] or "",
                "discipline": row["discipline"] or "",
                "description": row["description"] or "",
                "content_text": row["content_text"] or "",
                "strict_student": strict_student,
            }

            # Карантин: только сейчас approved материалы.
            if mod_status == "approved":
                reasons: list[str] = []
                if mid in EXPLICIT_QUARANTINE_IDS:
                    reasons.append("explicit_audit_id")
                if is_personal_journal(row["title"], row["description"], row["error_message"]):
                    reasons.append("personal_journal")
                if reasons:
                    quarantine_ids.add(mid)
                    quarantine_reasons[mid] = reasons

            # Очистка текстовых полей materials.
            old_desc = str(row["description"] or "")
            old_err = str(row["error_message"] or "")
            old_content = str(row["content_text"] or "")

            new_desc = _clean_value(old_desc, strict_student=strict_student)
            new_err = _clean_value(old_err, strict_student=strict_student)
            new_content = _clean_value(old_content, strict_student=strict_student)

            changed_fields: list[str] = []
            if new_desc != old_desc:
                changed_fields.append("description")
            if new_err != old_err:
                changed_fields.append("error_message")
            if new_content != old_content:
                changed_fields.append("content_text")

            need_quarantine = mid in quarantine_ids
            if changed_fields or need_quarantine:
                material_backups[mid] = {
                    "id": mid,
                    "title": row["title"],
                    "discipline": row["discipline"],
                    "moderation_status": row["moderation_status"],
                    "moderation_note": row["moderation_note"],
                    "description": row["description"],
                    "error_message": row["error_message"],
                    "content_text": row["content_text"],
                }
                material_meta[mid]["description"] = new_desc
                material_meta[mid]["content_text"] = new_content
                material_updates.append(
                    {
                        "id": mid,
                        "changed_fields": changed_fields,
                        "quarantine": need_quarantine,
                        "description": new_desc,
                        "error_message": None if row["error_message"] is None and new_err == "" else new_err,
                        "content_text": None if row["content_text"] is None and new_content == "" else new_content,
                    }
                )
                touched_material_ids.add(mid)

        # Чанки: проверяем все материалы из выборки.
        target_mids = list(material_meta.keys())
        if target_mids:
            chunk_rows = (
                conn.execute(
                    text(
                        """
                        SELECT id, material_id, content, CAST(embedding AS text) AS embedding
                        FROM document_chunks
                        WHERE material_id = ANY(:mids)
                        ORDER BY material_id, id
                        """
                    ),
                    {"mids": target_mids},
                )
                .mappings()
                .all()
            )
            # Группируем по material_id, чтобы отслеживать md5-коллизии внутри материала.
            by_material: dict[int, list[dict[str, Any]]] = {}
            for crow in chunk_rows:
                by_material.setdefault(int(crow["material_id"]), []).append(dict(crow))

            for mid, crows in by_material.items():
                strict_student = bool(material_meta[mid]["strict_student"])
                # Собираем уже существующие md5 (не изменяемых чанков и уже принятых новых).
                existing_md5: dict[str, int] = {}
                planned_new: dict[int, str] = {}
                for crow in crows:
                    cid = int(crow["id"])
                    old_c = str(crow["content"] or "")
                    new_c = _clean_value(old_c, strict_student=strict_student)
                    if new_c != old_c:
                        planned_new[cid] = new_c
                    else:
                        existing_md5.setdefault(_md5_hex(old_c), cid)

                if not planned_new:
                    continue

                for crow in crows:
                    cid = int(crow["id"])
                    if cid not in planned_new:
                        continue
                    old_c = str(crow["content"] or "")
                    new_c = planned_new[cid]
                    new_hash = _md5_hex(new_c)
                    if new_hash in existing_md5:
                        chunk_deletes.append(
                            {
                                "id": cid,
                                "material_id": mid,
                                "old_content": old_c,
                                "embedding": crow.get("embedding"),
                            }
                        )
                    else:
                        existing_md5[new_hash] = cid
                        chunk_updates.append(
                            {
                                "id": cid,
                                "material_id": mid,
                                "old_content": old_c,
                                "new_content": new_c,
                            }
                        )
                    touched_material_ids.add(mid)

        # Отзывы на преподавателей: только approved.
        rev_rows = (
            conn.execute(
                text(
                    """
                    SELECT id, raw_text
                    FROM teacher_reviews
                    WHERE moderation_status = 'approved'
                    ORDER BY id
                    """
                )
            )
            .mappings()
            .all()
        )
        for rrow in rev_rows:
            old_t = str(rrow["raw_text"] or "")
            new_t = mask_contacts(old_t)
            if new_t != old_t:
                review_updates.append(
                    {"id": int(rrow["id"]), "old_text": old_t, "new_text": new_t}
                )

    summary: dict[str, Any] = {
        "mode": "apply" if apply_changes else "dry-run",
        "quarantine_count": len(quarantine_ids),
        "quarantine_ids": sorted(quarantine_ids),
        "quarantine_reasons": {str(k): v for k, v in sorted(quarantine_reasons.items())},
        "materials_to_clean": sum(1 for u in material_updates if u["changed_fields"]),
        "materials_touched_total": len(touched_material_ids),
        "material_field_counts": {
            "description": sum(1 for u in material_updates if "description" in u["changed_fields"]),
            "error_message": sum(1 for u in material_updates if "error_message" in u["changed_fields"]),
            "content_text": sum(1 for u in material_updates if "content_text" in u["changed_fields"]),
        },
        "chunks_to_update": len(chunk_updates),
        "chunks_to_delete_dedup": len(chunk_deletes),
        "teacher_reviews_to_mask": len(review_updates),
    }

    if not apply_changes:
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    # Запись снапшота ДО изменений.
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_file = Path(f"/tmp/w0_01_pii_backup_{ts}.json")
    backup_payload = {
        "created_at": ts,
        "materials": list(material_backups.values()),
        "chunks": [
            {"id": c["id"], "material_id": c["material_id"], "content": c["old_content"]}
            for c in chunk_updates
        ],
        "deleted_chunks": [
            {
                "id": c["id"],
                "material_id": c["material_id"],
                "content": c["old_content"],
                "embedding": c.get("embedding"),
            }
            for c in chunk_deletes
        ],
        "teacher_reviews": [
            {"id": r["id"], "raw_text": r["old_text"]} for r in review_updates
        ],
    }
    backup_file.write_text(
        json.dumps(backup_payload, ensure_ascii=False), encoding="utf-8"
    )
    summary["backup_path"] = str(backup_file)

    with engine.begin() as conn:
        for u in material_updates:
            mid = int(u["id"])
            sets = [
                "description = :description",
                "error_message = :error_message",
                "content_text = :content_text",
                "updated_at = now()",
            ]
            params: dict[str, Any] = {
                "id": mid,
                # materials.description — NOT NULL в БД, пустая строка допустима, None — нет.
                "description": u["description"],
                "error_message": u["error_message"],
                "content_text": u["content_text"],
            }
            if u["quarantine"]:
                sets.append("moderation_status = 'pending'")
                sets.append("moderation_note = :qnote")
                params["qnote"] = QUARANTINE_NOTE
            conn.execute(
                text(f"UPDATE materials SET {', '.join(sets)} WHERE id = :id"),
                params,
            )

        for c in chunk_deletes:
            conn.execute(
                text("DELETE FROM document_chunks WHERE id = :id"),
                {"id": int(c["id"])},
            )

        for c in chunk_updates:
            conn.execute(
                text(
                    """
                    UPDATE document_chunks
                    SET content = :content,
                        search_tsv = to_tsvector('russian', :tsv_content)
                    WHERE id = :id
                    """
                ),
                {
                    "id": int(c["id"]),
                    "content": c["new_content"],
                    "tsv_content": trim_for_tsvector(c["new_content"]),
                },
            )

        # Пересчёт search_tsv для всех затронутых материалов.
        for mid in sorted(touched_material_ids):
            meta = material_meta[mid]
            conn.execute(
                text(
                    """
                    UPDATE materials
                    SET search_tsv = to_tsvector('russian', :tsv_text)
                    WHERE id = :id
                    """
                ),
                {
                    "id": mid,
                    "tsv_text": search_tsv_source(
                        meta["title"],
                        meta["description"],
                        meta["discipline"],
                        meta["content_text"],
                    ),
                },
            )

        for r in review_updates:
            conn.execute(
                text(
                    "UPDATE teacher_reviews SET raw_text = :raw_text WHERE id = :id"
                ),
                {"id": int(r["id"]), "raw_text": r["new_text"]},
            )

    summary["redis_ai_answer_deleted"] = _invalidate_ai_cache()
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="W0-01: карантин и санитизация ПДн в БД (идемпотентно)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Только отчёт (по умолчанию).")
    mode.add_argument("--apply", action="store_true", help="Применить с бэкапом в /tmp.")
    mode.add_argument("--rollback", metavar="BACKUP_JSON", help="Восстановить из JSON-снапшота.")
    args = parser.parse_args()

    if args.rollback:
        return _run_rollback(args.rollback)
    return _collect_and_execute(apply_changes=bool(args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
