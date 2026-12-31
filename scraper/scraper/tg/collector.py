"""Режимы работы Telegram-сборщика: разовый бэкфилл, фоновый listener, probe.

* `sync_source` — разовый проход по истории (`--limit`), курсор двигается после
  каждой группы сообщений;
* `listen` — обработка новых сообщений в реальном времени (+ FlushLoop для
  фото-альбомов, которые приходят отдельными событиями);
* `probe` — проверка настроек и резолв чатов без скачивания файлов;
* `wait_mode` — поведение сервиса, когда ключи ещё не заполнены: не падаем,
  а ждём настройки.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from .. import repository, tls_ca
from ..logging_setup import get_logger
from ..settings import Settings
from ..ssrf import install_ssrf_pinning
from . import staging
from .albums import AlbumAccumulator
from .pipeline import MessageResult, TgPipeline, STATUS_INGESTED, STATUS_QUEUED
from .telethon import TelegramGateway, TelegramReadOnlyError
from .types import TgMessage, group_consecutive, message_view

logger = get_logger("tg.collector")

FLUSH_INTERVAL = 0.5


def normalized_chat_id(entity: Any) -> int:
    """Нормализованный id чата (`-100…` для каналов, `-…` для групп)."""
    raw = int(getattr(entity, "id", 0) or 0)
    if getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False):
        return -100_000_000_0000 - raw
    if type(entity).__name__ in ("Chat", "ChatForbidden"):
        return -raw
    return raw


def entity_title(entity: Any) -> str:
    return str(getattr(entity, "title", "") or getattr(entity, "username", "") or "")


def entity_username(entity: Any) -> str:
    return str(getattr(entity, "username", "") or "")


def _count(stats: dict[str, int], result: MessageResult) -> None:
    stats["processed"] += 1
    if result.status == STATUS_INGESTED:
        stats["ingested"] += 1
    elif result.status == STATUS_QUEUED:
        stats["queued"] += 1
    elif result.status == "duplicate":
        stats["duplicate"] += 1
    elif result.status == "rejected":
        stats["rejected"] += 1
    else:
        stats["skipped"] += 1


def empty_stats(source_id: int) -> dict[str, int]:
    return {
        "source_id": source_id,
        "processed": 0,
        "ingested": 0,
        "queued": 0,
        "rejected": 0,
        "duplicate": 0,
        "skipped": 0,
        "errors": 0,
    }


async def sync_source(
    settings: Settings,
    source: dict[str, Any],
    *,
    gateway: TelegramGateway,
    pipeline: TgPipeline | None = None,
    http: httpx.Client | None = None,
    limit: int | None = None,
) -> dict[str, int]:
    """Разовый проход по истории чата (самый частый ручной сценарий)."""
    source_id = int(source["id"])
    stats = empty_stats(source_id)
    history_limit = max(1, int(limit or source.get("history_limit") or settings.tg_history_limit))
    chat_ref = str(source.get("chat_ref") or source.get("tg_chat_id") or "")

    entity = await gateway.resolve_chat(chat_ref)
    chat_id = normalized_chat_id(entity)
    title = entity_title(entity) or str(source.get("name") or chat_ref)
    cursor = int(source.get("last_message_id") or 0)

    await asyncio.to_thread(
        repository.update_tg_source_state,
        source_id,
        tg_chat_id=chat_id,
        title=title,
        history_limit=history_limit,
        status="running",
        error="",
    )
    logger.info(
        "TG sync '%s': чат=%s, курсор=%s, лимит=%s", title, chat_id, cursor, history_limit
    )

    current = dict(source)
    current.update({"tg_chat_id": chat_id, "name": title})
    pipe = pipeline or TgPipeline(settings, current, downloader=gateway, http=http)

    last_id = cursor
    consecutive_errors = 0
    #: H-8 / ADP-009: id сообщений, на которых обработка упала. При ошибке
    #: продолжаем к следующей группе (до 3 ошибок подряд), но курсор
    #: `last_message_id` поднимаем только по непрерывному префиксу ДО `min(failed_ids)`.
    failed_ids: list[int] = []
    try:
        messages = await gateway.fetch_history(entity, limit=history_limit, min_id=cursor)
        logger.info("TG sync '%s': получено сообщений %s", title, len(messages))
        for group in group_consecutive(messages):
            group_ids = [int(item.message_id) for item in group]
            try:
                result = await pipe.process(group)
                _count(stats, result)
            except TelegramReadOnlyError as exc:
                logger.warning("TG sync: %s", exc)
                stats["errors"] += 1
                failed_ids.extend(group_ids)
                break
            except Exception:  # noqa: BLE001 — одна группа не рвёт проход (до 3 подряд)
                logger.exception("TG sync: ошибка обработки сообщения")
                stats["errors"] += 1
                failed_ids.extend(group_ids)
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    break
                continue
            consecutive_errors = 0
            if not failed_ids or max(group_ids) < min(failed_ids):
                next_id = max(last_id, max(group_ids))
                if next_id > last_id:
                    last_id = next_id
                    await asyncio.to_thread(
                        repository.update_tg_source_state,
                        source_id,
                        last_message_id=last_id,
                        synced=False,
                    )
    except Exception as exc:  # noqa: BLE001 — фиксируем и не роняем сервис
        logger.exception("TG sync '%s' упал", title)
        stats["errors"] += 1
        await asyncio.to_thread(
            repository.update_tg_source_state,
            source_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        return stats

    status = "ok" if stats["errors"] == 0 else "partial"
    if stats["errors"] and failed_ids:
        error_note = f"errors: {stats['errors']}, failed_ids: {failed_ids[:20]}"
    elif stats["errors"]:
        error_note = f"errors: {stats['errors']}"
    else:
        error_note = None
    await asyncio.to_thread(
        repository.update_tg_source_state,
        source_id,
        last_message_id=last_id,
        status=status,
        error=None if not error_note else error_note[:500],
    )
    removed = await asyncio.to_thread(
        staging.cleanup, staging.root(settings), settings.tg_staging_max_mb * 1024 * 1024
    )
    if removed:
        logger.info("Staging: удалено %s старых файлов (LRU)", removed)
    logger.info(
        "TG sync '%s' завершён: обработано=%s, ingest=%s, очередь=%s, дубли=%s, пропущено=%s",
        title,
        stats["processed"],
        stats["ingested"],
        stats["queued"],
        stats["duplicate"],
        stats["skipped"],
    )
    return stats


async def sync_all(
    settings: Settings,
    *,
    limit: int | None = None,
    source_id: int | None = None,
) -> list[dict[str, int]]:
    """Разовый проход по всем активным Telegram-источникам (или по одному)."""
    sources = await asyncio.to_thread(repository.tg_sources, True)
    if source_id:
        sources = [item for item in sources if int(item["id"]) == int(source_id)]
    if not sources:
        logger.warning("Нет активных Telegram-источников (web_sources.source_type='telegram')")
        return []

    results: list[dict[str, int]] = []
    http = install_ssrf_pinning(
        httpx.Client(
            timeout=settings.http_timeout,
            follow_redirects=False,
            verify=tls_ca.verify_value(None, settings_verify=bool(settings.verify_ssl)),
        ),
        allow_local=bool(getattr(settings, "allow_local_domains", False)),
    )
    try:
        async with TelegramGateway(settings) as gateway:
            for source in sources:
                results.append(
                    await sync_source(settings, source, gateway=gateway, http=http, limit=limit)
                )
    finally:
        http.close()
    return results


async def probe(settings: Settings, *, source_id: int | None = None) -> dict[str, Any]:
    """Проверка настроек и резолв чатов БЕЗ скачивания файлов."""
    report: dict[str, Any] = {
        "ready": settings.tg_ready,
        "proxy": bool(settings.tg_proxy),
        "staging_dir": settings.tg_staging_dir,
        "problems": settings.tg_config_problems(),
        "sources": [],
    }
    if not settings.tg_ready:
        return report

    sources = await asyncio.to_thread(repository.tg_sources, False)
    if source_id:
        sources = [item for item in sources if int(item["id"]) == int(source_id)]

    async with TelegramGateway(settings) as gateway:
        for source in sources:
            item: dict[str, Any] = {
                "id": int(source["id"]),
                "name": source.get("name"),
                "chat_ref": source.get("chat_ref"),
                "is_active": bool(source.get("is_active")),
                "last_message_id": source.get("last_message_id"),
            }
            try:
                entity = await gateway.resolve_chat(
                    str(source.get("chat_ref") or source.get("tg_chat_id") or "")
                )
                item.update(
                    {
                        "ok": True,
                        "title": entity_title(entity),
                        "username": entity_username(entity),
                        "tg_chat_id": normalized_chat_id(entity),
                    }
                )
            except Exception as exc:  # noqa: BLE001 — отчёт, а не падение
                item.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            report["sources"].append(item)
    return report


def wait_mode(settings: Settings, *, interval: float = 60.0, max_wait: float | None = None) -> int:
    """Без ключей не падаем: пишем понятную причину и ждём настройки."""
    problems = settings.tg_config_problems()
    logger.warning(
        "Telegram-сборщик ждёт настройки: %s", "; ".join(problems) if problems else "—"
    )
    waited = 0.0
    while True:
        if max_wait is not None and waited >= max_wait:
            return 0
        step = min(interval, 5.0) if max_wait is not None else interval
        time.sleep(step)
        waited += step
        if settings.tg_ready:
            logger.info("Настройки появились — перезапустите сервис tg_collector")
            return 0


async def listen(settings: Settings) -> None:
    """Фоновый listener новых сообщений (сервис `tg_collector`)."""
    from telethon import events

    sources = await asyncio.to_thread(repository.tg_sources, True)
    if not sources:
        logger.warning("Слушать нечего: нет активных Telegram-источников")
        return

    http = install_ssrf_pinning(
        httpx.Client(
            timeout=settings.http_timeout,
            follow_redirects=False,
            verify=tls_ca.verify_value(None, settings_verify=bool(settings.verify_ssl)),
        ),
        allow_local=bool(getattr(settings, "allow_local_domains", False)),
    )
    accumulator = AlbumAccumulator(settings.tg_album_wait)
    by_chat: dict[int, tuple[dict[str, Any], TgPipeline]] = {}

    try:
        async with TelegramGateway(settings, receive_updates=True) as gateway:
            for source in sources:
                chat_ref = str(source.get("chat_ref") or source.get("tg_chat_id") or "")
                try:
                    entity = await gateway.resolve_chat(chat_ref)
                except Exception as exc:  # noqa: BLE001 — один чат не должен ломать сервис
                    logger.warning("Не удалось резолвить '%s': %s", chat_ref, exc)
                    await asyncio.to_thread(
                        repository.update_tg_source_state,
                        int(source["id"]),
                        status="failed",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    continue

                chat_id = normalized_chat_id(entity)
                title = entity_title(entity) or str(source.get("name") or chat_ref)
                current = dict(source)
                current.update({"tg_chat_id": chat_id, "name": title})
                by_chat[chat_id] = (
                    current,
                    TgPipeline(settings, current, downloader=gateway, http=http),
                )
                await asyncio.to_thread(
                    repository.update_tg_source_state,
                    int(source["id"]),
                    tg_chat_id=chat_id,
                    title=title,
                    status="listening",
                    error="",
                )
                logger.info("Слушаю чат '%s' (%s)", title, chat_id)

            async def dispatch(group: list[TgMessage]) -> None:
                pair = by_chat.get(group[0].chat_id)
                if pair is None:
                    return
                _source, pipeline = pair
                try:
                    result = await pipeline.process(group)
                    logger.info(
                        "Новое сообщение %s: %s (%s)",
                        group[0].url,
                        result.status,
                        result.reason or "-",
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Ошибка обработки нового сообщения %s", group[0].url)

            @gateway.client.on(events.NewMessage())
            async def on_new_message(event: Any) -> None:  # noqa: ANN401
                raw = getattr(event, "message", None)
                if raw is None:
                    return
                view = message_view(raw)
                pair = by_chat.get(view.chat_id)
                if pair is None:
                    return
                view.chat_title = str(pair[0].get("name") or "")
                for group in accumulator.add(view):
                    await dispatch(group)

            async def flush_loop() -> None:
                while True:
                    await asyncio.sleep(FLUSH_INTERVAL)
                    for group in accumulator.pop_ready():
                        await dispatch(group)

            flusher = asyncio.create_task(flush_loop())
            try:
                await gateway.client.run_until_disconnected()
            finally:
                flusher.cancel()
                for group in accumulator.drain():
                    await dispatch(group)
    finally:
        http.close()


__all__ = [
    "empty_stats",
    "entity_title",
    "entity_username",
    "listen",
    "normalized_chat_id",
    "probe",
    "sync_all",
    "sync_source",
    "wait_mode",
]
