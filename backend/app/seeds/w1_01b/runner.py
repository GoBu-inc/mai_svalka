"""DB-раннер и откат ремонта заголовков W1-01b."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from ...config import settings
from ...services.tsvector import search_tsv_source
from .repairer import repair_title
from .rules import is_damaged_title


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def _run_rollback(backup_path: str) -> int:
    path = Path(backup_path)
    if not path.is_file():
        print(f"ERROR: файл бэкапа не найден: {backup_path}")
        return 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    engine = create_engine(_sync_db_url(), future=True)
    restored = 0
    with engine.begin() as conn:
        for item in payload.get("materials", []):
            row = conn.execute(
                text(
                    "SELECT description, discipline, teacher, content_text "
                    "FROM materials WHERE id = :id"
                ),
                {"id": item["id"]},
            ).mappings().first()
            if row is None:
                continue
            tsv_text = search_tsv_source(
                item["old_title"],
                row["description"] or "",
                row["discipline"] or "",
                row["teacher"] or "",
                row["content_text"] or "",
            )
            conn.execute(
                text(
                    "UPDATE materials "
                    "SET title = :title, search_tsv = to_tsvector('russian', :tsv_text), "
                    "updated_at = now() WHERE id = :id"
                ),
                {"id": item["id"], "title": item["old_title"], "tsv_text": tsv_text},
            )
            restored += 1
    print(f"ROLLBACK OK: восстановлено записей = {restored} из {path}")
    return 0


def _run_repair(*, apply: bool) -> int:
    engine = create_engine(_sync_db_url(), future=True)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id, m.moderation_status, m.title, m.description,
                       m.discipline, m.teacher, m.error_message, m.moderation_note,
                       m.content_text, m.updated_at,
                       s.canonical_name AS subject_name
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status IN ('approved', 'pending')
                ORDER BY m.id
                """
            )
        ).mappings().all()

        candidates: list[dict[str, Any]] = []
        for row in rows:
            reasons = is_damaged_title(row["title"])
            if not reasons:
                continue
            mid = int(row["id"])
            chunks_rows = conn.execute(
                text(
                    "SELECT left(content, 400) FROM document_chunks "
                    "WHERE material_id = :mid ORDER BY id LIMIT 2"
                ),
                {"mid": mid},
            ).scalars().all()
            queue_title = conn.execute(
                text(
                    "SELECT title FROM scraped_items_queue "
                    "WHERE material_id = :mid ORDER BY id DESC LIMIT 1"
                ),
                {"mid": mid},
            ).scalar()
            new_title, method = repair_title(
                title=row["title"] or "",
                description=row["description"] or "",
                error_message=row["error_message"] or "",
                moderation_note=row["moderation_note"] or "",
                content_text=row["content_text"] or "",
                chunks_head="\n".join(str(c or "") for c in chunks_rows),
                queue_title=str(queue_title or ""),
                subject_name=row["subject_name"] or "",
                discipline=row["discipline"] or "",
            )
            if new_title == (row["title"] or "").strip():
                continue
            remaining = is_damaged_title(new_title)
            candidates.append(
                {
                    "id": mid,
                    "moderation_status": row["moderation_status"],
                    "reasons": reasons,
                    "method": method,
                    "old_title": row["title"] or "",
                    "new_title": new_title,
                    "remaining_defects": remaining,
                    "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
                    "description": row["description"] or "",
                    "discipline": row["discipline"] or "",
                    "teacher": row["teacher"] or "",
                    "content_text_len": len(row["content_text"] or ""),
                    "content_text": row["content_text"] or "",
                }
            )

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"=== W1-01b repair titles ({mode}) ===")
    print(f"scanned={len(rows)} candidates_to_repair={len(candidates)}")
    still_damaged = [c for c in candidates if c["remaining_defects"]]
    print(f"remaining_defects_after_repair={len(still_damaged)}")

    for item in candidates:
        flag = " [WARN:" + ",".join(item["remaining_defects"]) + "]" if item["remaining_defects"] else ""
        print(
            f"  [{item['id']}] ({item['moderation_status']}, {item['method']}){flag}\n"
            f"    OLD: {item['old_title']!r}\n"
            f"    NEW: {item['new_title']!r}"
        )

    if not apply:
        return 0
    if not candidates:
        print("Нечего обновлять (0 кандидатов).")
        return 0

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/w1_01b_titles_backup_{ts}.json")
    backup_payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "count": len(candidates),
        "materials": [
            {
                "id": c["id"],
                "old_title": c["old_title"],
                "new_title": c["new_title"],
                "method": c["method"],
                "updated_at": c["updated_at"],
                "content_text_len": c["content_text_len"],
            }
            for c in candidates
        ],
    }
    backup_path.write_text(
        json.dumps(backup_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"BACKUP saved: {backup_path}")

    updated_count = 0
    with engine.begin() as conn:
        for c in candidates:
            tsv_text = search_tsv_source(
                c["new_title"],
                c["description"],
                c["discipline"],
                c["teacher"],
                c["content_text"],
            )
            conn.execute(
                text(
                    "UPDATE materials "
                    "SET title = :title, "
                    "    updated_at = now(), "
                    "    search_tsv = to_tsvector('russian', :tsv_text) "
                    "WHERE id = :id"
                ),
                {"id": c["id"], "title": c["new_title"], "tsv_text": tsv_text},
            )
            updated_count += 1

    print(f"APPLY OK: updated={updated_count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Детерминированный ремонт заголовков (W1-01b / P1-24)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="только показать замены (по умолчанию)")
    group.add_argument("--apply", action="store_true", help="применить замены с бэкапом в /tmp")
    group.add_argument("--rollback", metavar="BACKUP_JSON", help="откатить заголовки из JSON-бэкапа")
    args = parser.parse_args(argv)

    if args.rollback:
        return _run_rollback(args.rollback)
    return _run_repair(apply=bool(args.apply))
