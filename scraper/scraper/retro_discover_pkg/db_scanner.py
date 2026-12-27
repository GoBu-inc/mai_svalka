"""Батчевое read-only сканирование БД в поисках ссылок для retro_discover."""
from __future__ import annotations

from typing import Any

from ..logging_setup import get_logger

logger = get_logger("retro_discover")


class DatabaseLinkScanner:
    """Сканирует `materials`, `scraped_items_queue`, `document_chunks` батчами."""

    @staticmethod
    def scan(*, batch_size: int = 500, max_rows: int = 20000) -> dict[str, Any]:
        from sqlalchemy import text

        from ..db import session

        report: dict[str, Any] = {
            "materials": 0,
            "queue": 0,
            "chunks": 0,
            "texts": 0,
            "error": "",
        }
        texts: list[tuple[str, str]] = []
        batch = max(50, int(batch_size))
        cap = max(batch, int(max_rows))
        try:
            with session() as db:
                last_id = 0
                scanned = 0
                while scanned < cap:
                    rows = (
                        db.execute(
                            text(
                                "SELECT id, coalesce(title, '') AS title, "
                                "coalesce(description, '') AS description FROM materials "
                                "WHERE id > :last AND "
                                "(coalesce(title, '') || ' ' || coalesce(description, '')) "
                                "~* 'https?://' ORDER BY id ASC LIMIT :lim"
                            ),
                            {"last": last_id, "lim": batch},
                        )
                        .mappings()
                        .all()
                    )
                    if not rows:
                        break
                    for row in rows:
                        last_id = int(row["id"])
                        report["materials"] += 1
                        scanned += 1
                        texts.append(
                            (f"material:{row['id']}", f"{row['title']} {row['description']}")
                        )
                    if len(rows) < batch:
                        break
                last_id = 0
                scanned = 0
                while scanned < cap:
                    rows = (
                        db.execute(
                            text(
                                "SELECT id, coalesce(title, '') AS title, "
                                "coalesce(url, '') AS url, coalesce(file_url, '') AS file_url, "
                                "left(coalesce(payload_json::text, ''), 4000) AS payload "
                                "FROM scraped_items_queue WHERE id > :last AND "
                                "(coalesce(url, '') ~* 'https?://' OR "
                                " coalesce(file_url, '') ~* 'https?://' OR "
                                " coalesce(payload_json::text, '') ~* 'https?://') "
                                "ORDER BY id ASC LIMIT :lim"
                            ),
                            {"last": last_id, "lim": batch},
                        )
                        .mappings()
                        .all()
                    )
                    if not rows:
                        break
                    for row in rows:
                        last_id = int(row["id"])
                        report["queue"] += 1
                        scanned += 1
                        texts.append(
                            (
                                f"queue:{row['id']}",
                                " ".join(
                                    str(row.get(key) or "")
                                    for key in ("title", "url", "file_url", "payload")
                                ),
                            )
                        )
                    if len(rows) < batch:
                        break
                last_material = 0
                scanned = 0
                while scanned < cap:
                    rows = (
                        db.execute(
                            text(
                                "SELECT DISTINCT ON (material_id) material_id, content "
                                "FROM document_chunks WHERE material_id > :last "
                                "AND content ~* 'https?://' "
                                "ORDER BY material_id, id LIMIT :lim"
                            ),
                            {"last": last_material, "lim": batch},
                        )
                        .mappings()
                        .all()
                    )
                    if not rows:
                        break
                    for row in rows:
                        last_material = int(row["material_id"])
                        report["chunks"] += 1
                        scanned += 1
                        texts.append((f"chunk:{row['material_id']}", str(row["content"] or "")))
                    if len(rows) < batch:
                        break
        except Exception as exc:  # noqa: BLE001 — ретро-проход не должен падать без БД
            report["error"] = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Ретро-скан БД недоступен: %s", report["error"])
        report["texts"] = len(texts)
        return {"report": report, "texts": texts}


def scan_database(*, batch_size: int = 500, max_rows: int = 20000) -> dict[str, Any]:
    """Чтение `materials`/`scraped_items_queue`/первых `document_chunks` батчами."""
    return DatabaseLinkScanner.scan(batch_size=batch_size, max_rows=max_rows)
