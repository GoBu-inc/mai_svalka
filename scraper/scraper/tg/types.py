"""Нормализованное представление сообщения Telegram.

Telethon-объекты сюда не проникают: `message_view()` читает атрибуты через
`getattr`, поэтому в тестах достаточно `types.SimpleNamespace`. Благодаря этому
все проверки работают без `TG_API_ID` и без сети.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

KIND_DOCUMENT = "document"
KIND_ALBUM = "album"
KIND_PHOTO = "photo"
KIND_TEXT = "text"
KIND_OTHER = "other"

# Медиа, которое НЕ скачиваем: видео/кружки/стикеры/голосовые/опросы/гео.
# Это и антибан, и защита от гигантских файлов.
SKIP_MEDIA_ATTRS = (
    "video",
    "video_note",
    "voice",
    "sticker",
    "gif",
    "audio",
    "poll",
    "geo",
    "contact",
    "dice",
)


@dataclass(slots=True)
class TgDocument:
    """Документ сообщения (то, что реально качаем)."""

    name: str
    size: int
    mime: str = "application/octet-stream"
    #: `document.id` в Telegram: ключ дедупликации «тот же файл в другом посте».
    document_id: int = 0


@dataclass(slots=True)
class TgMessage:
    """Сообщение Telegram в терминах сборщика."""

    chat_id: int
    chat_title: str
    message_id: int
    text: str = ""
    grouped_id: int | None = None
    date: datetime | None = None
    kind: str = KIND_OTHER
    document: TgDocument | None = None
    photo_count: int = 0
    skip_reason: str = ""
    chat_username: str = ""
    # Исходный объект (Telethon Message) — нужен только для скачивания медиа.
    raw: Any = field(default=None, repr=False, compare=False)

    @property
    def url(self) -> str:
        """Публичная ссылка на сообщение (для поля `url` в очереди)."""
        if self.chat_username:
            username = self.chat_username.lstrip("@")
            return f"https://t.me/{username}/{self.message_id}"
        internal = str(self.chat_id).replace("-100", "", 1).lstrip("-")
        return f"https://t.me/c/{internal}/{self.message_id}"

    @property
    def has_file(self) -> bool:
        return self.kind in (KIND_DOCUMENT, KIND_PHOTO, KIND_ALBUM)


def _chat_id_of(message: Any) -> int:
    direct = getattr(message, "chat_id", None)
    if direct:
        return int(direct)
    peer = getattr(message, "peer_id", None)
    if peer is None:
        return 0
    for attr in ("channel_id", "chat_id", "user_id"):
        value = getattr(peer, attr, None)
        if value:
            channel = attr == "channel_id"
            return -1000000000000 - int(value) if channel else int(value)
    return 0


def _document_of(message: Any) -> TgDocument | None:
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    name = ""
    for attribute in getattr(doc, "attributes", None) or []:
        candidate = getattr(attribute, "file_name", None)
        if candidate:
            name = str(candidate)
            break
    return TgDocument(
        name=name or "",
        size=int(getattr(doc, "size", 0) or 0),
        mime=str(getattr(doc, "mime_type", "") or ""),
        document_id=int(getattr(doc, "id", 0) or 0),
    )


def _text_of(message: Any) -> str:
    for attr in ("message", "text"):
        value = getattr(message, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def message_view(
    message: Any,
    *,
    chat_title: str = "",
    chat_username: str = "",
) -> TgMessage:
    """Приводит объект сообщения (Telethon или SimpleNamespace) к `TgMessage`."""
    grouped_id = getattr(message, "grouped_id", None)
    view = TgMessage(
        chat_id=_chat_id_of(message),
        chat_title=chat_title,
        message_id=int(getattr(message, "id", 0) or 0),
        text=_text_of(message),
        grouped_id=int(grouped_id) if grouped_id else None,
        date=getattr(message, "date", None),
        chat_username=chat_username,
        raw=message,
    )

    for attr in SKIP_MEDIA_ATTRS:
        if getattr(message, attr, None):
            view.kind = KIND_OTHER
            view.skip_reason = f"media skipped: {attr}"
            return view

    document = _document_of(message)
    if document is not None:
        view.document = document
        view.kind = KIND_DOCUMENT
        return view

    if getattr(message, "photo", None):
        view.photo_count = 1
        view.kind = KIND_ALBUM if view.grouped_id else KIND_PHOTO
        return view

    if view.text:
        view.kind = KIND_TEXT
        return view

    view.kind = KIND_OTHER
    view.skip_reason = view.skip_reason or "no content"
    return view


def group_consecutive(messages: list[TgMessage]) -> list[list[TgMessage]]:
    """Группирует подряд идущие сообщения с одинаковым `grouped_id` (бэкфилл).

    В истории Telegram части одного альбома идут подряд, поэтому буферизация
    по таймауту для истории не нужна — достаточно склейки по `grouped_id`.
    """
    groups: list[list[TgMessage]] = []
    current: list[TgMessage] = []
    current_gid: int | None = None

    for message in sorted(messages, key=lambda item: item.message_id):
        if message.grouped_id and message.grouped_id == current_gid:
            current.append(message)
            continue
        if current:
            groups.append(current)
        current = [message]
        current_gid = message.grouped_id if message.grouped_id else None

    if current:
        groups.append(current)
    return groups
