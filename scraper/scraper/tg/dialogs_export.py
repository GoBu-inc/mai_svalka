"""Безопасный экспорт групповых Telegram-диалогов в «Центр источников» (Решение B).

Инварианты:
* выполняется строго в `scraper` под `telegram.lock` (`TelegramGateway`);
* личные переписки 1-на-1 (`User`) отбрасываются на уровне `dialog_view()` и
  явным фильтром `kind in ("channel", "megagroup", "group")`;
* HTTP-отправка на `POST /internal/scraper/tg-dialogs` идёт ПОСЛЕ
  освобождения `telegram.lock`.
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable

import httpx

from ..logging_setup import get_logger
from ..settings import Settings
from .telethon import TelegramGateway
from .types import KIND_CHANNEL, KIND_GROUP, KIND_MEGAGROUP, TgDialog

logger = get_logger("tg.dialogs_export")

ALLOWED_DIALOG_KINDS = frozenset({KIND_CHANNEL, KIND_MEGAGROUP, KIND_GROUP})
MAX_TOPICS_PER_CHAT = 50
MAX_EXPORT_DIALOGS = 2000


def _tg_dialogs_url(settings: Settings) -> str:
    ingest_url = str(getattr(settings, "ingest_url", "") or "").strip()
    if "/internal/" in ingest_url:
        base = ingest_url.rsplit("/internal/", 1)[0]
    else:
        base = ingest_url.rstrip("/")
    return f"{base}/internal/scraper/tg-dialogs"


def _build_dialog_payload(
    dialog: TgDialog,
    *,
    topic_id: int = 0,
    topic_title: str | None = None,
) -> dict[str, Any]:
    title = str(dialog.title or dialog.username or dialog.chat_id).strip() or str(dialog.chat_id)
    username = str(dialog.username or "").strip().lstrip("@")
    clean_topic_title = str(topic_title or "").strip()[:300] or None
    return {
        "tg_chat_id": int(dialog.chat_id),
        "topic_id": max(0, int(topic_id)),
        "title": title[:300],
        "topic_title": clean_topic_title,
        "kind": dialog.kind,
        "tg_username": username[:100] if username else None,
        "participants_count": max(0, int(dialog.participants or 0)),
        "is_forum": bool(dialog.is_forum),
    }


def _post_dialogs(
    settings: Settings,
    dialogs: list[dict[str, Any]],
    *,
    http_client: httpx.Client | None = None,
) -> tuple[int, dict[str, Any] | str]:
    url = _tg_dialogs_url(settings)
    headers = {"X-Ingest-Token": str(getattr(settings, "ingest_token", "") or "")}
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=30.0)
    try:
        response = client.post(url, json={"dialogs": dialogs}, headers=headers)
        try:
            body: dict[str, Any] | str = response.json()
        except ValueError:
            body = response.text[:300]
        return int(response.status_code), body
    finally:
        if owns_client:
            client.close()


async def export_tg_dialogs(
    settings: Settings,
    *,
    limit: int = 0,
    max_topics_per_chat: int = MAX_TOPICS_PER_CHAT,
    gateway_factory: Callable[[], Any] | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Собирает групповые диалоги/топики под `telegram.lock` и пушит в backend."""
    problems = settings.tg_auth_problems()
    if problems:
        return {
            "ready": False,
            "ok": False,
            "problems": problems,
            "exported": 0,
            "error": "; ".join(problems),
        }

    dialogs: list[dict[str, Any]] = []
    chats_count = 0
    topics_count = 0

    gateway = gateway_factory() if gateway_factory is not None else TelegramGateway(settings)
    async with gateway:
        entries = await gateway.list_dialogs_with_entities(limit=limit)
        for dialog, entity in entries:
            if len(dialogs) >= MAX_EXPORT_DIALOGS:
                break
            if dialog.kind not in ALLOWED_DIALOG_KINDS:
                continue
            chats_count += 1
            dialogs.append(_build_dialog_payload(dialog, topic_id=0, topic_title=None))
            if dialog.is_forum and entity is not None and len(dialogs) < MAX_EXPORT_DIALOGS:
                try:
                    topics = await gateway.fetch_topics(
                        entity, limit=max(1, int(max_topics_per_chat))
                    )
                except Exception as exc:  # noqa: BLE001 — сбой форума не роняет экспорт
                    logger.warning(
                        "tg_dialogs_export: не удалось получить топики %s: %s",
                        dialog.chat_id,
                        exc,
                    )
                    topics = []
                for topic in topics or []:
                    if len(dialogs) >= MAX_EXPORT_DIALOGS:
                        break
                    tid = int(getattr(topic, "topic_id", 0) or 0)
                    if tid <= 0:
                        continue
                    topics_count += 1
                    dialogs.append(
                        _build_dialog_payload(
                            dialog,
                            topic_id=tid,
                            topic_title=getattr(topic, "title", ""),
                        )
                    )

    # Важно: telegram.lock уже освобождён к моменту HTTP-вызова.
    try:
        status_code, body = await asyncio.to_thread(
            _post_dialogs, settings, dialogs, http_client=http_client
        )
    except httpx.HTTPError as exc:
        logger.warning("tg_dialogs_export: HTTP-ошибка отправки: %s", exc)
        return {
            "ready": True,
            "ok": False,
            "exported": len(dialogs),
            "chats": chats_count,
            "topics": topics_count,
            "error": f"{type(exc).__name__}: {exc}",
        }

    ok = 200 <= status_code < 400
    if not ok:
        logger.warning("tg_dialogs_export: backend вернул HTTP %s (%s)", status_code, body)
    else:
        logger.info(
            "tg_dialogs_export: отправлено %s записей (чатов=%s, топиков=%s)",
            len(dialogs),
            chats_count,
            topics_count,
        )
    return {
        "ready": True,
        "ok": ok,
        "exported": len(dialogs),
        "chats": chats_count,
        "topics": topics_count,
        "status_code": status_code,
        "response": body,
        "error": "" if ok else f"HTTP {status_code}",
    }


__all__ = [
    "ALLOWED_DIALOG_KINDS",
    "MAX_EXPORT_DIALOGS",
    "MAX_TOPICS_PER_CHAT",
    "export_tg_dialogs",
]
