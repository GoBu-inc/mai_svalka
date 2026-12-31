"""Репозиторий DNS-состояния `web_sources`: авто-заморозка NXDOMAIN и актуализация URL."""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db import session
from ..models import web_sources
from .base import _now, logger

NXDOMAIN_FREEZE_THRESHOLD = 3


def emit_nxdomain_admin_alert(
    source: dict[str, Any],
    host: str,
    *,
    failures: int,
    frozen_reason: str = "nxdomain_auto_frozen",
    replacement_url: str | None = None,
    redis_url: str = "",
) -> None:
    """Логирует и отправляет в Redis-очередь алерт администратору о заморозке источника."""
    source_id = int(source.get("id") or 0)
    name = str(source.get("name") or "")
    rep_info = f"; найдена замена: {replacement_url}" if replacement_url else "; замена не найдена"
    msg = (
        f"ADMIN ALERT: источник #{source_id} '{name}' ({host}) заморожен "
        f"({frozen_reason}) после {failures} сбоев NXDOMAIN{rep_info}"
    )
    logger.error(msg)
    if not redis_url:
        return
    try:
        import redis

        client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.5, socket_timeout=1.5)
        try:
            payload = json.dumps(
                {
                    "kind": "nxdomain_auto_frozen",
                    "source_id": source_id,
                    "name": name,
                    "host": host,
                    "failures": int(failures),
                    "frozen_reason": frozen_reason,
                    "replacement_url": replacement_url or "",
                    "message": msg,
                },
                ensure_ascii=False,
            )
            client.lpush("scraper:admin_alerts", payload)
            client.ltrim("scraper:admin_alerts", 0, 99)
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001 — алерт не должен ломать прогон
        logger.debug("Не удалось записать Redis-алерт NXDOMAIN: %s", exc)


def reset_source_dns_failures(source_id: int) -> None:
    """Сбрасывает счётчик последовательных DNS-ошибок после успешного HTTP-запроса."""
    with session() as db:
        db.execute(
            web_sources.update()
            .where(
                web_sources.c.id == int(source_id),
                func.coalesce(web_sources.c.consecutive_dns_failures, 0) != 0,
            )
            .values(consecutive_dns_failures=0, updated_at=_now())
        )


def record_source_nxdomain(
    source_id: int,
    *,
    host: str = "",
    threshold: int = NXDOMAIN_FREEZE_THRESHOLD,
) -> dict[str, Any]:
    """Инкрементирует `consecutive_dns_failures`; при >= threshold замораживает источник."""
    now = _now()
    cap = max(1, int(threshold))
    sid = int(source_id)
    with session() as db:
        row = db.execute(
            web_sources.update()
            .where(web_sources.c.id == sid)
            .values(
                consecutive_dns_failures=func.coalesce(
                    web_sources.c.consecutive_dns_failures, 0
                )
                + 1,
                updated_at=now,
            )
            .returning(web_sources.c.consecutive_dns_failures)
        ).first()
        failures = int(row[0]) if row else 0
        frozen = failures >= cap
        if frozen:
            db.execute(
                web_sources.update()
                .where(web_sources.c.id == sid)
                .values(
                    is_active=False,
                    frozen_reason="nxdomain_auto_frozen",
                    frozen_at=now,
                    last_status="failed",
                    last_error=f"nxdomain_auto_frozen: {host}"[:2000],
                    updated_at=now,
                )
            )
    return {
        "source_id": sid,
        "consecutive_dns_failures": failures,
        "frozen": frozen,
        "frozen_reason": "nxdomain_auto_frozen" if frozen else None,
    }


def upsert_replacement_web_source(
    old_source: dict[str, Any],
    replacement_url: str,
    *,
    dept_code: str = "",
) -> int | None:
    """Создаёт или реактивирует `web_sources` для найденной замены NXDOMAIN-источника."""
    clean_url = str(replacement_url or "").strip()
    if not clean_url:
        return None
    parts = urlsplit(clean_url)
    host = (parts.hostname or "").lower()
    if not parts.scheme or not host:
        return None
    base_url = f"{parts.scheme}://{parts.netloc}/"
    now = _now()

    with session() as db:
        existing_rows = db.execute(
            select(
                web_sources.c.id,
                web_sources.c.base_url,
                web_sources.c.config_json,
                web_sources.c.is_active,
            ).where(web_sources.c.base_url == clean_url)
        ).mappings().all()
        if not existing_rows:
            existing_rows = db.execute(
                text(
                    "SELECT id, base_url, config_json, is_active FROM web_sources "
                    "WHERE base_url = :base_url "
                    "AND config_json->'seed_urls' ? :seed_url "
                    "LIMIT 1"
                ),
                {"base_url": base_url, "seed_url": clean_url},
            ).mappings().all()
        if existing_rows:
            target_id = int(existing_rows[0]["id"])
            if not bool(existing_rows[0].get("is_active")):
                db.execute(
                    web_sources.update()
                    .where(web_sources.c.id == target_id)
                    .values(
                        is_active=True,
                        frozen_reason=None,
                        frozen_at=None,
                        consecutive_dns_failures=0,
                        last_status=None,
                        last_error=None,
                        updated_at=now,
                    )
                )
            return target_id

        old_cfg = dict(old_source.get("config_json") or {})
        new_cfg = {
            **old_cfg,
            "seed_urls": [clean_url],
            "keep_trailing_slash": clean_url.endswith("/"),
        }
        if dept_code and not new_cfg.get("department_code"):
            new_cfg["department_code"] = str(dept_code)

        allowed = [host]
        if host.endswith("mai.ru") and "files.mai.ru" not in allowed:
            allowed.append("files.mai.ru")
        label = dept_code or host
        old_name = str(old_source.get("name") or "МАИ — кафедра").strip()
        new_name = f"{old_name} (актуализация {label})"[:200]

        payload = {
            "name": new_name,
            "base_url": base_url[:600],
            "source_type": str(old_source.get("source_type") or "department")[:30],
            "adapter_name": str(old_source.get("adapter_name") or "universal")[:60],
            "crawl_interval_hours": int(old_source.get("crawl_interval_hours") or 336),
            "max_pages": int(old_source.get("max_pages") or 12),
            "allowed_domains": allowed,
            "config_json": new_cfg,
            "is_active": True,
            "consecutive_dns_failures": 0,
            "frozen_reason": None,
            "frozen_at": None,
            "default_institute_id": old_source.get("default_institute_id"),
            "default_subject_id": old_source.get("default_subject_id"),
            "created_at": now,
            "updated_at": now,
        }
        stmt = (
            pg_insert(web_sources)
            .values(**payload)
            .on_conflict_do_update(
                index_elements=["name"],
                set_={
                    k: stmt_val
                    for k, stmt_val in payload.items()
                    if k not in ("name", "created_at")
                },
            )
            .returning(web_sources.c.id)
        )
        row = db.execute(stmt).first()
        return int(row[0]) if row else None


__all__ = [
    "NXDOMAIN_FREEZE_THRESHOLD",
    "emit_nxdomain_admin_alert",
    "record_source_nxdomain",
    "reset_source_dns_failures",
    "upsert_replacement_web_source",
]
