"""Утилиты постов, цензуры, топиков и channel_ref TG-харвестера (W5-02)."""


from __future__ import annotations

import io
import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..censorship import (
    ACTION_REJECT,
    check_parts,
    hard_block_subcategory,
)
from ..extract.image_utils import IMAGE_EXT, image_extension, image_problem, probe_image
from ..logging_setup import get_logger
from .discover import (
    DEFAULT_CHATS_PATH,
    dedupe,
    load_channels_config,
    load_chat_list,
    normalize_handle,
)
from .filters import file_ext
from .harvester_types import (
    ALLOWED_EXT,
    FILE_REFERENCE_TTL_MINUTES,
    GENERAL_TOPIC_ID,
    HARD_MAX_FILE_BYTES,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    MIN_DOC_BYTES,
    MIN_PHOTO_BYTES,
)
from .types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, TgMessage

logger = get_logger("tg.harvester")


def _hv():
    from . import harvester as _mod

    return _mod


@dataclass
class TgPost:
    """Сообщение канала в терминах антишума (без Telethon-объектов)."""

    message_id: int
    text: str = ""
    kind: str = KIND_DOCUMENT
    document_name: str = ""
    document_size: int = 0
    document_id: int = 0
    document_mime: str = ""
    photo_count: int = 0
    grouped_id: int | None = None
    sender_id: int | None = None
    date: datetime | None = None
    skip_reason: str = ""
    #: Ветка форума (название топика → контекст привязки предмета и метаданные).
    topic_id: int | None = None
    topic_title: str = ""
    # Пакет D: `file_unique_id` медиа — дедуп ДО `GetFileRequest`.
    file_unique_id: str = ""
    #: Пакет D: сообщение-родитель (ответ) — контекст подтягивается автоматически.
    reply_to_msg_id: int | None = None
    #: Пакет D: источник пересылки (`fwd_from`) — «снежный ком» каналов.
    fwd_from_username: str = ""
    raw_view: Any = field(default=None, repr=False, compare=False)

    @property
    def has_document(self) -> bool:
        return bool(self.document_name)

    @property
    def is_image_document(self) -> bool:
        """Изображение, присланное файлом (`MessageMediaDocument` с `image/*`)."""
        if self.document_mime.lower().startswith("image/"):
            return True
        return file_ext(self.document_name) in IMAGE_EXT

    @property
    def mime(self) -> str:
        return self.document_mime


class TgSyncError(RuntimeError):
    """Прогон невозможен (нет каналов/сессии) — отчёт вместо трейсбека."""


def _mark_censored_queue(
    *,
    source_id: int,
    handle: str,
    chat_id: int,
    post: TgPost,
    category: str,
    fragment: str = "",
    sha256: str | None = None,
    md5: str | None = None,
    filename: str = "",
    mime: str = "",
    size: int | None = None,
) -> None:
    """Помечает отсечённое цензурой сообщение в `scraped_items_queue` как rejected."""
    from .harvester_context import _title_hint

    payload: dict[str, Any] = {
        "source_id": int(source_id),
        "item_kind": "material",
        "url": "",
        "file_url": "",
        "filename": (
            privacy.sanitize_filename(filename or post.document_name)
            or f"tg-{post.message_id}"
        )[:300],
        "mime_type": (mime or post.mime or "application/octet-stream")[:120],
        "file_size": int(size) if size is not None else int(post.document_size or 0),
        "title": (privacy.sanitize_title(_title_hint(post)) or "")[:300],
        "payload_json": {
            "source": "tg_mai",
            "channel": normalize_handle(handle),
            "tg_chat_id": int(chat_id),
            "tg_message_id": int(post.message_id),
            "tg_topic_id": post.topic_id,
            "censored": True,
            "category": category,
            "fragment": str(fragment)[:120],
        },
        "ai_classification": {
            "is_educational": False,
            "censored": category,
            "confidence": 0.0,
            "auto_approve": False,
        },
        "ai_confidence": 0.0,
        "moderation_status": "rejected",
        "moderation_note": f"censored:{category}"[:500],
    }
    if sha256:
        payload["file_sha256"] = sha256
        payload["file_md5"] = md5
    try:
        _hv().repository.insert_queue_item(payload)
    except Exception as exc:  # noqa: BLE001 — пометка очереди не должна рвать прогон
        logger.warning("Цензура: не удалось записать rejected в очередь: %s", exc)


def attach_topic_titles(
    posts: list[TgPost],
    topics: dict[int, str] | list[Any],
    *,
    handle: str = "",
    default_topic_id: int = GENERAL_TOPIC_ID,
) -> None:
    """Проставляет `topic_id`/`topic_title` сообщениям форума по карте топиков.

    У сообщений основной (General) ветки `reply_to` отсутствует — им назначается
    `default_topic_id` (1), если такая ветка есть в карте или форум использует её.
    """
    if isinstance(topics, dict):
        title_map = {int(key): str(value) for key, value in topics.items()}
    else:
        title_map = {
            int(getattr(item, "topic_id", 0) or 0): str(getattr(item, "title", "") or "")
            for item in topics or []
            if getattr(item, "topic_id", None)
        }
    if not title_map:
        return
    fallback = default_topic_id if default_topic_id in title_map else None
    for post in posts:
        topic_id = post.topic_id if post.topic_id else fallback
        post.topic_id = int(topic_id) if topic_id else None
        raw_title = title_map.get(int(topic_id), "") if topic_id else ""
        post.topic_title = clean_topic_title(raw_title, handle)


def censor_post(post: TgPost) -> tuple[str, str] | None:
    """Пакет C: предфильтр запрещённого контента по тексту/подписи/имени файла.

    Возвращает `(категория, фрагмент)` при жёстком блоке/мате и `None`, если
    сообщение допустимо. Вызывается ДО `GetFileRequest` (скачивания) и до
    `/internal/ingest/material` — экономит трафик и квоту DeepSeek Vision.
    """
    parts = [post.text, post.document_name, post.topic_title]
    if not any(str(part or "").strip() for part in parts):
        return None
    verdict = check_parts(*parts)
    if verdict.action != ACTION_REJECT:
        return None
    category = hard_block_subcategory(verdict)
    fragment = verdict.matches[0].fragment if verdict.matches else ""
    return category, fragment


def censor_unit(unit: list[TgPost]) -> tuple[str, str] | None:
    """Предфильтр по всем сообщениям юнита (альбом/серия фото)."""
    for item in unit:
        blocked = censor_post(item)
        if blocked is not None:
            return blocked
    return None


def channel_ref_target(ref: str) -> str:
    """Ключ чекпоинта/отчёта (`name`/`-100…`) → аргумент `resolve_chat`."""
    return ref if str(ref).startswith("-") else f"@{ref}"


def clean_topic_title(raw: str, handle: str = "") -> str:
    """Название топика для контекста/метаданных: без ников, ссылок и контактов.

    Не используем `anonymize_text(strict=True)`: он вырезает «одиночную фамилию»
    из короткой строки и портил учебные названия веток («Матанчик 2 сем» → «2 сем»).
    """
    from .harvester_context import strip_identities

    value = strip_identities(str(raw or ""), handle)
    value = pii_sanitizer.mask_contacts(value)
    value = privacy.fix_mojibake(value)
    return re.sub(r"\s+", " ", value).strip()[:160]


def collect_channel_refs(
    channels: list[str] | None = None,
    *,
    config_path: str | Path | None = None,
    chats_path: str | Path | None = None,
) -> list[str]:
    """Каналы для сбора: `--channels` или `approved` (YAML) + `tg_chats.txt`.

    Без явного `--channels` читаются ОБА источника: публичные каналы из `approved`
    и числовые id приватных учебных чатов/форумов из локального gitignored-файла.
    """
    explicit = [item for item in (channels or []) if str(item or "").strip()]
    if explicit:
        raw_channels = explicit
    else:
        config = load_channels_config(config_path)
        raw_channels = [*list(config.get("approved") or []), *load_chat_list(chats_path)]
    return dedupe(
        [ref for ref in (normalize_channel_ref(item) for item in raw_channels) if ref]
    )


def document_check(
    name: str, size: int, *, max_bytes: int = MAX_DOC_BYTES
) -> tuple[bool, str]:
    """`(можно брать, причина отказа)`: расширение и размер документа."""
    ext = file_ext(name)
    if ext not in ALLOWED_EXT:
        return False, f"extension_not_allowed:{ext or 'unknown'}"
    if int(size or 0) < MIN_DOC_BYTES:
        return False, "tiny_file"
    limit = max(1, min(int(max_bytes or MAX_DOC_BYTES), HARD_MAX_FILE_BYTES))
    if int(size or 0) > limit:
        return False, "file_too_large"
    return True, ""


def needs_reference_refresh(
    fetched_at: float | None,
    *,
    now: float | None = None,
    ttl_minutes: int = FILE_REFERENCE_TTL_MINUTES,
) -> bool:
    """Пора ли освежить сообщения: с чтения пачки прошло > `ttl_minutes`."""
    if fetched_at is None:
        return False
    current = time.monotonic() if now is None else float(now)
    return (current - float(fetched_at)) >= max(1, int(ttl_minutes)) * 60


def normalize_channel_ref(value: str) -> str:
    """`@name` / `t.me/name` → `name`; числовой `chat_id` (`-100…`) → сам id.

    Учебные чаты МАИ часто приватные (без `@username`): для них разрешён запуск
    точечно по id из `tg-list-chats` (`--channels=-100…`). Инвайт-ссылки
    по-прежнему запрещены: `resolve_chat` отбросит их с `TelegramReadOnlyError`.
    """
    raw = str(value or "").strip()
    handle = normalize_handle(raw)
    if handle:
        return handle
    if re.fullmatch(r"-?\d{5,}", raw):
        return raw
    return ""


def post_from_view(view: TgMessage) -> TgPost:
    """`TgMessage` (адаптер Telethon) → `TgPost` для чистых правил антишума."""
    document = view.document
    return TgPost(
        message_id=int(view.message_id),
        text=str(view.text or ""),
        kind=str(view.kind or KIND_DOCUMENT),
        document_name=str(getattr(document, "name", "") or "") if document else "",
        document_size=int(getattr(document, "size", 0) or 0) if document else 0,
        document_id=int(getattr(document, "document_id", 0) or 0) if document else 0,
        document_mime=str(getattr(document, "mime", "") or "") if document else "",
        photo_count=int(getattr(view, "photo_count", 0) or 0),
        grouped_id=view.grouped_id,
        sender_id=int(getattr(view.raw, "sender_id", 0) or 0) or None,
        date=getattr(view, "date", None),
        skip_reason=str(view.skip_reason or ""),
        topic_id=getattr(view, "topic_id", None),
        topic_title=str(getattr(view, "topic_title", "") or ""),
        file_unique_id=str(getattr(view, "file_unique_id", "") or ""),
        reply_to_msg_id=getattr(view, "reply_to_msg_id", None),
        fwd_from_username=str(getattr(view, "fwd_from_username", "") or ""),
        raw_view=view,
    )


async def refresh_post_views(gateway: Any, entity: Any, posts: list[TgPost]) -> int:
    """Проактивно перечитывает сообщения пачки (свежий `file_reference`).

    Обновляет `raw_view.raw` у постов на месте; ошибки освежения не рвут прогон
    (загрузка сама повторит попытку через `TelegramGateway._download`).
    """
    ids = [int(post.message_id) for post in posts if int(post.message_id or 0)]
    if not ids or entity is None:
        return 0
    refresh = getattr(gateway, "refresh_messages", None)
    if refresh is None:
        return 0
    try:
        fresh = await refresh(entity, ids)
    except Exception as exc:  # noqa: BLE001 — освежение не должно рвать канал
        logger.warning("Не удалось освежить сообщения (%s шт.): %s", len(ids), exc)
        return 0
    by_id = {
        int(getattr(item, "id", 0) or 0): item
        for item in (fresh or [])
        if item is not None
    }
    updated = 0
    for post in posts:
        raw = by_id.get(int(post.message_id))
        view = post.raw_view
        if raw is None or view is None:
            continue
        try:
            view.raw = raw
        except Exception:  # noqa: BLE001 — неизменяемая обёртка
            continue
        updated += 1
    return updated


def resolved_chats_path(
    settings: Any = None, chats_path: str | Path | None = None
) -> Path:
    """Путь к локальному списку приватных чатов (`--chats-file` → `TG_CHATS_FILE` → `.state`)."""
    if chats_path:
        return Path(chats_path)
    configured = str(getattr(settings, "tg_chats_file", "") or "").strip()
    return Path(configured) if configured else DEFAULT_CHATS_PATH
