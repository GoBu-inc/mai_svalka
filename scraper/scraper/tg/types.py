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

# Типы диалогов, которые попадают в `tg-list-chats` (личные переписки — нет).
KIND_CHANNEL = "channel"
KIND_MEGAGROUP = "megagroup"
KIND_GROUP = "group"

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
    #: Пакет D: `file_unique_id` (либо стабильный id документа) — дедуп ДО скачивания.
    file_unique_id: str = ""


@dataclass(slots=True)
class TgTopic:
    """Топик форума (мегагруппы): `id` = id верхнего сообщения темы."""

    topic_id: int
    title: str = ""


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
    #: Форум (мегагруппа с топиками): id и название ветки (подставляются харвестером).
    topic_id: int | None = None
    topic_title: str = ""
    # Пакет D: `file_unique_id` медиа (документ/фото) — дедуп ДО `GetFileRequest`.
    file_unique_id: str = ""
    #: Пакет D: сообщение, на которое это является ответом (для склейки контекста).
    reply_to_msg_id: int | None = None
    #: Пакет D: автор пересылки (`fwd_from.from_name`) — «снежный ком» каналов.
    fwd_from_username: str = ""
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


@dataclass(slots=True)
class TgDialog:
    """Диалог аккаунта в терминах отчёта (только группы/каналы, без личных чатов)."""

    chat_id: int
    title: str
    kind: str
    username: str = ""
    participants: int = 0
    is_forum: bool = False

    @property
    def handle(self) -> str:
        """`@username` или пустая строка (у приватных групп ника нет)."""
        return f"@{self.username}" if self.username else ""


def entity_kind(entity: Any, *, is_group: bool = False) -> str:
    """`channel` | `megagroup` | `group` | `""` — тип диалога по атрибутам entity.

    Та же классификация, что у `tg.collector.normalized_chat_id`, но без Telethon:
    в тестах достаточно `SimpleNamespace`.
    """
    if entity is None:
        return ""
    if getattr(entity, "broadcast", False):
        return KIND_CHANNEL
    if getattr(entity, "megagroup", False):
        return KIND_MEGAGROUP
    if is_group or type(entity).__name__ in ("Chat", "ChatForbidden"):
        return KIND_GROUP
    return ""


def normalized_entity_id(entity: Any) -> int:
    """Нормализованный id (`-100…` для каналов/супергрупп, `-…` для групп)."""
    raw = int(getattr(entity, "id", 0) or 0)
    if getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False):
        return -100_000_000_0000 - raw
    if type(entity).__name__ in ("Chat", "ChatForbidden"):
        return -raw
    return raw


def dialog_view(dialog: Any) -> TgDialog | None:
    """Диалог Telethon → `TgDialog`; личная переписка (User) и прочее → None.

    Отчёт `tg-list-chats` и экспорт диалогов намеренно НЕ показывают личные
    переписки и контакты: возвращаем строго `channel` / `megagroup` / `group`.
    """
    if dialog is None or bool(getattr(dialog, "is_user", False)):
        return None
    is_channel_flag = getattr(dialog, "is_channel", None)
    is_group_flag = getattr(dialog, "is_group", None)
    if is_channel_flag is False and is_group_flag is False:
        return None
    entity = getattr(dialog, "entity", None) or getattr(dialog, "peer", None)
    if entity is None:
        return None
    if type(entity).__name__ in ("User", "UserEmpty") or bool(getattr(entity, "bot", False)):
        return None
    if (
        getattr(entity, "first_name", None) is not None
        and not getattr(entity, "broadcast", False)
        and not getattr(entity, "megagroup", False)
    ):
        return None
    kind = entity_kind(entity, is_group=bool(is_group_flag))
    if kind not in (KIND_CHANNEL, KIND_MEGAGROUP, KIND_GROUP):
        return None
    title = str(
        getattr(entity, "title", "")
        or getattr(dialog, "name", "")
        or getattr(entity, "username", "")
        or ""
    ).strip()
    username = str(getattr(entity, "username", "") or "").strip()
    return TgDialog(
        chat_id=normalized_entity_id(entity),
        title=title or username or "—",
        kind=kind,
        username=username,
        participants=int(getattr(entity, "participants_count", 0) or 0),
        is_forum=bool(getattr(entity, "forum", False)),
    )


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
        file_unique_id=str(
            getattr(doc, "file_unique_id", "") or getattr(doc, "id", "") or ""
        ),
    )


def _file_unique_id_of(message: Any, document: TgDocument | None = None) -> str:
    """`file_unique_id` медиа сообщения (документ или фото); пустая строка — нет медиа."""
    if document is not None and document.file_unique_id:
        return str(document.file_unique_id)
    photo = getattr(message, "photo", None)
    if photo is not None:
        direct = getattr(photo, "file_unique_id", "") or getattr(photo, "id", "")
        if direct:
            return str(direct)
    return ""


def reply_to_msg_id_of(message: Any) -> int | None:
    """Id сообщения, на которое дан ответ (не топик форума); None — не ответ."""
    reply = getattr(message, "reply_to", None)
    if reply is None:
        return None
    value = getattr(reply, "reply_to_msg_id", None)
    top = getattr(reply, "reply_to_top_id", None)
    if not value:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if getattr(reply, "forum_topic", False) and not top:
        # Сообщение просто лежит в ветке форума: reply_to_msg_id == id топика.
        return None
    if top and number == int(top):
        return None
    return number


def fwd_from_name_of(message: Any) -> str:
    """Имя источника пересылки (`fwd_from.from_name`) для «снежного кома»."""
    fwd = getattr(message, "fwd_from", None)
    if fwd is None:
        return ""
    return str(getattr(fwd, "from_name", "") or "").strip()[:120]


def _text_of(message: Any) -> str:
    for attr in ("message", "text"):
        value = getattr(message, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def topic_id_of(message: Any) -> int | None:
    """Id ветки форума из `message.reply_to` (None — обычный чат/не ответ в топике).

    В форуме Telethon помечает сообщения темы `reply_to.forum_topic=True`:
    `reply_to_top_id` — корень ветки (для ответов внутри темы),
    `reply_to_msg_id` — верхнее сообщение темы (для прямых постов в топик).
    """
    reply = getattr(message, "reply_to", None)
    if reply is None:
        return None
    if not (getattr(reply, "forum_topic", False) or getattr(reply, "reply_to_top_id", None)):
        return None
    value = getattr(reply, "reply_to_top_id", None) or getattr(reply, "reply_to_msg_id", None)
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def topic_view(raw: Any) -> TgTopic | None:
    """`ForumTopic` Telethon/SimpleNamespace → `TgTopic` (удалённые темы пропускаем)."""
    if raw is None:
        return None
    title = str(getattr(raw, "title", "") or "").strip()
    if not title or type(raw).__name__ == "ForumTopicDeleted":
        return None
    try:
        topic_id = int(getattr(raw, "id", 0) or 0)
    except (TypeError, ValueError):
        return None
    if topic_id <= 0:
        return None
    return TgTopic(topic_id=topic_id, title=title)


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
        topic_id=topic_id_of(message),
        reply_to_msg_id=reply_to_msg_id_of(message),
        fwd_from_username=fwd_from_name_of(message),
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
        view.file_unique_id = _file_unique_id_of(message, document)
        view.kind = KIND_DOCUMENT
        return view

    if getattr(message, "photo", None):
        view.photo_count = 1
        view.file_unique_id = _file_unique_id_of(message)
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
