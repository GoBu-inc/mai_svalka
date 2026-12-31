"""Источники `web_sources`, запуски `crawl_runs`, страницы и Telegram-курсоры."""


from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable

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
    tg_dialog_candidates,
    tracked_repositories,
    web_sources,
)
from .base import TG_SOURCE_TYPE, _UNSET, _now, logger



def due_sources(
    limit: int = 5,
    *,
    adapters: Iterable[str] | None = None,
    exclude_adapters: Iterable[str] | None = None,
    empty_runs_threshold: int = 10,
    quiet_days: int = 30,
    quiet_hours: int = 168,
) -> list[dict[str, Any]]:
    """Источники, которым пора обходиться (Пакет D: адаптивный интервал).

    Тихие источники (N пустых прогонов подряд или нет новых файлов > 30 дней)
    переходят на редкий интервал `quiet_hours` (по умолчанию раз в 7 дней) —
    экономия трафика, квот GitHub и Telegram.
    """
    include_list = [str(a).strip().lower() for a in (adapters or ()) if str(a).strip()]
    exclude_list = [str(a).strip().lower() for a in (exclude_adapters or ()) if str(a).strip()]
    extra_filters = ""
    params: dict[str, Any] = {
        "lim": limit,
        "empty_threshold": max(1, int(empty_runs_threshold)),
        "quiet_days": max(1, int(quiet_days)),
        "quiet_hours": max(1, int(quiet_hours)),
    }
    if include_list:
        extra_filters += "\n          AND lower(adapter_name) = ANY(CAST(:adapters AS text[]))"
        params["adapters"] = include_list
    if exclude_list:
        extra_filters += "\n          AND lower(adapter_name) <> ALL(CAST(:exclude_adapters AS text[]))"
        params["exclude_adapters"] = exclude_list

    stmt = text(
        f"""
        SELECT id, name, base_url, source_type, adapter_name, crawl_interval_hours,
               max_pages, allowed_domains, config_json, run_requested_at,
               etag, last_modified, last_new_item_at, empty_runs_count
        FROM web_sources
        WHERE is_active
          -- Фаза 3: Telegram-источники обслуживает tg_collector (Telethon),
          -- HTTP-краулер их не обходит НИКОГДА.
          AND source_type <> 'telegram'{extra_filters}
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
        rows = db.execute(stmt, params).mappings().all()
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
    budget_yield: bool = False,
) -> None:
    """Обновляет состояние источника + адаптивные поля (Пакет D, W5-01).

    `new_items` (если передано): `> 0` — фиксируем `last_new_item_at=now()` и
    обнуляем `empty_runs_count`; `0` — счётчик пустых прогонов +1 (кроме
    `budget_yield=True`, когда прогон прерван по бюджету тика). `etag`/
    `last_modified` сохраняются для условных запросов (`304 Not Modified`).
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
            elif budget_yield:
                # W5-01 (P1-34): уступка по бюджету тика не сжигает empty_runs_count.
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


_REPO_PROVIDERS = frozenset({"github", "gitlab"})
_TG_DIALOG_KINDS = frozenset({"channel", "megagroup", "group"})
_REPO_MUTABLE_FIELDS = frozenset(
    {
        "source_id",
        "html_url",
        "default_branch",
        "last_commit_sha",
        "etag",
        "last_status",
        "last_error",
        "files_total",
        "files_ingested",
        "pending_files_count",
        "institute_number",
        "is_seed",
        "is_active",
        "last_crawled_at",
    }
)


def _default_repo_html_url(provider: str, full_name: str) -> str:
    host = "gitlab.com" if provider == "gitlab" else "github.com"
    return f"https://{host}/{full_name.strip('/')}"


def _resolve_repo_source_id(db: Any, provider: str) -> int | None:
    if provider == "gitlab":
        sql = text(
            "SELECT id FROM web_sources "
            "WHERE adapter_name IN ('gitlab_mai', 'gitlab', 'github_mai') "
            "ORDER BY CASE adapter_name WHEN 'gitlab_mai' THEN 0 WHEN 'gitlab' THEN 1 ELSE 2 END, id "
            "LIMIT 1"
        )
    else:
        sql = text(
            "SELECT id FROM web_sources WHERE adapter_name = 'github_mai' ORDER BY id LIMIT 1"
        )
    row = db.execute(sql).first()
    return int(row[0]) if row else None


def get_tracked_repo(provider: str, full_name: str) -> dict[str, Any] | None:
    """Возвращает запись `tracked_repositories` по `(provider, lower(full_name))`."""
    prov = str(provider or "").strip().lower()
    name = str(full_name or "").strip().strip("/")
    if prov not in _REPO_PROVIDERS or not name:
        return None
    stmt = (
        select(tracked_repositories)
        .where(
            tracked_repositories.c.provider == prov,
            func.lower(tracked_repositories.c.full_name) == name.lower(),
        )
        .limit(1)
    )
    with session() as db:
        row = db.execute(stmt).mappings().first()
    return dict(row) if row else None


def list_tracked_repos(
    *,
    provider: str | None = None,
    only_active: bool = True,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Список отслеживаемых репозиториев (`github`/`gitlab`)."""
    stmt = select(tracked_repositories)
    if provider:
        prov = str(provider).strip().lower()
        if prov in _REPO_PROVIDERS:
            stmt = stmt.where(tracked_repositories.c.provider == prov)
    if only_active:
        stmt = stmt.where(tracked_repositories.c.is_active.is_(True))
    stmt = stmt.order_by(tracked_repositories.c.id).limit(max(1, int(limit)))
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [dict(row) for row in rows]


def upsert_tracked_repo_state(
    provider: str, full_name: str, **fields: Any
) -> int | None:
    """Создаёт или обновляет состояние репозитория в `tracked_repositories`."""
    prov = str(provider or "").strip().lower()
    name = str(full_name or "").strip().strip("/")
    if prov not in _REPO_PROVIDERS or not name:
        return None
    now = _now()
    clean: dict[str, Any] = {
        key: value
        for key, value in fields.items()
        if key in _REPO_MUTABLE_FIELDS and value is not _UNSET
    }
    if "last_error" in clean and clean["last_error"] is not None:
        clean["last_error"] = str(clean["last_error"])[:2000] or None
    if "last_status" in clean and clean["last_status"] is not None:
        clean["last_status"] = str(clean["last_status"])[:24]
    if "etag" in clean and clean["etag"] is not None:
        clean["etag"] = str(clean["etag"])[:300] or None

    with session() as db:
        existing = db.execute(
            select(tracked_repositories.c.id)
            .where(
                tracked_repositories.c.provider == prov,
                func.lower(tracked_repositories.c.full_name) == name.lower(),
            )
            .limit(1)
        ).first()
        if existing:
            repo_id = int(existing[0])
            if clean:
                clean["updated_at"] = now
                db.execute(
                    tracked_repositories.update()
                    .where(tracked_repositories.c.id == repo_id)
                    .values(**clean)
                )
            return repo_id

        source_id = clean.pop("source_id", None)
        if not source_id:
            source_id = _resolve_repo_source_id(db, prov)
        if not source_id:
            logger.debug("upsert_tracked_repo_state: не найден web_source для %s/%s", prov, name)
            return None
        insert_vals: dict[str, Any] = {
            "source_id": int(source_id),
            "provider": prov,
            "full_name": name[:255],
            "html_url": str(clean.pop("html_url", "") or _default_repo_html_url(prov, name))[:600],
            "files_total": int(clean.pop("files_total", 0) or 0),
            "files_ingested": int(clean.pop("files_ingested", 0) or 0),
            "pending_files_count": int(clean.pop("pending_files_count", 0) or 0),
            "is_seed": bool(clean.pop("is_seed", False)),
            "is_active": bool(clean.pop("is_active", True)),
            "created_at": now,
            "updated_at": now,
            **clean,
        }
        stmt = (
            pg_insert(tracked_repositories)
            .values(**insert_vals)
            .on_conflict_do_update(
                index_elements=[
                    tracked_repositories.c.provider,
                    func.lower(tracked_repositories.c.full_name),
                ],
                set_={
                    k: v
                    for k, v in insert_vals.items()
                    if k not in ("provider", "full_name", "created_at")
                },
            )
            .returning(tracked_repositories.c.id)
        )
        row = db.execute(stmt).first()
    return int(row[0]) if row else None


def upsert_tg_dialog_candidates(rows: list[dict[str, Any]]) -> int:
    """Массовый upsert групповых TG-диалогов в `tg_dialog_candidates` (без User)."""
    if not rows:
        return 0
    now = _now()
    saved = 0
    with session() as db:
        for raw in rows:
            kind = str(raw.get("kind") or "").strip().lower()
            if kind not in _TG_DIALOG_KINDS:
                continue
            try:
                chat_id = int(raw["tg_chat_id"])
            except (KeyError, TypeError, ValueError):
                continue
            topic_id = max(0, int(raw.get("topic_id") or 0))
            title = str(raw.get("title") or "").strip()[:300]
            if not title:
                continue
            topic_title = str(raw.get("topic_title") or "").strip()[:300] or None
            tg_username = str(raw.get("tg_username") or "").strip().lstrip("@")[:100] or None
            payload = {
                "tg_chat_id": chat_id,
                "topic_id": topic_id,
                "title": title,
                "topic_title": topic_title,
                "kind": kind,
                "tg_username": tg_username,
                "participants_count": max(0, int(raw.get("participants_count") or 0)),
                "is_forum": bool(raw.get("is_forum", False)),
                "synced_at": now,
                "created_at": now,
                "updated_at": now,
            }
            if "is_enabled" in raw:
                payload["is_enabled"] = bool(raw["is_enabled"])
            if "source_id" in raw and raw["source_id"] is not None:
                payload["source_id"] = int(raw["source_id"])
            update_cols = {
                k: payload[k]
                for k in payload
                if k not in ("tg_chat_id", "topic_id", "created_at")
            }
            stmt = (
                pg_insert(tg_dialog_candidates)
                .values(**payload)
                .on_conflict_do_update(
                    index_elements=["tg_chat_id", "topic_id"],
                    set_=update_cols,
                )
            )
            db.execute(stmt)
            saved += 1
    return saved
