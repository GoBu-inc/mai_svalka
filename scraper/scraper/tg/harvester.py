"""Промышленный сбор учебных материалов из утверждённых Telegram-каналов МАИ.

Конвейер повторяет стандарт Фазы 8 (`adapters/github_mai.py`) — антишум,
автопривязка к БД, дедупликация и анонимизация — но источником служат документы
и длинные учебные тексты каналов, утверждённых вручную в `seed/tg_channels.yaml`.

Жёсткий антишум:

* документы только разрешённых форматов (`.pdf`, `.docx`, `.doc`, `.pptx`, `.md`,
  `.tex`, `.txt`, `.djvu`, `.ipynb`), размер 500 Б … `TG_MAX_FILE_MB` (50 МБ);
* длинные текстовые гайды/конспекты ≥ 1 200 символов с учебными маркерами
  (билеты, формулы, вопросы к экзамену, разбор задач);
* голосовые, стикеры, мемы, картинки без контекста, реклама и короткие
  объявления игнорируются;
* контекст для привязки предмета/курса/преподавателя — подпись к файлу плюс
  ±2 соседних сообщения того же автора/ветки.

Анонимность: `@username`, `t.me/...`, имена отправителей/пересланных и ФИО
студентов вычищаются (`privacy.sanitize_text(strict=True)` + `strip_identities`);
в публичные поля (`title`, `description`, чанки) они не попадают никогда.

Дедупликация: `(channel_id, message_id)`, `document_id`, `sha256` содержимого.
Чекпоинт — `scraper/.state/tg_sync_checkpoint.json` (`last_msg_id` по каналам),
запись атомарная (`tmp` + `os.replace`).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import material_naming, pii_sanitizer, privacy, repository
from ..censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    SPAM_LINKS_CATEGORY,
    check_parts,
    hard_block_subcategory,
)
from ..adapters.github_mai import (
    build_markdown,
    infer_material_type,
    is_technical_stem,
    meaningful_length,
    read_source_text,
    teacher_from_text,
)
from ..classify_index import (
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
)
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_utils import (
    IMAGE_EXT,
    image_extension,
    image_problem,
    probe_image,
)
from ..extract.page_grouping import group_photo_series, is_photo_item
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from .. import photo_marking
from . import staging
from .discover import (
    DEFAULT_CHATS_PATH,
    SCRAPER_ROOT,
    dedupe,
    load_channels_config,
    load_chat_list,
    normalize_handle,
)
from .filters import file_ext
from .merge import page_count as pdf_page_count
from .merge import photos_to_pdf
from .signals import is_advertisement, looks_like_edu_text
from .types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, TgMessage

logger = get_logger("tg.harvester")

#: Форматы документов (Фаза 8 → 9A).
ALLOWED_EXT: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)
MIN_DOC_BYTES = 500
#: Дефолтный лимит файла (согласован с backend MAX_UPLOAD_MB=100). В боевом режиме
#: берётся из `TG_MAX_FILE_MB` (`settings.tg_max_file_bytes`).
MAX_DOC_BYTES = 100 * 1024 * 1024
#: Жёсткий предохранитель: больше 100 МБ не берём даже по env (скачивание стримится
#: на диск, но тяжёлый PDF всё равно не должен перегружать worker/OCR).
HARD_MAX_FILE_BYTES = 100 * 1024 * 1024
#: Минимум для фото-страницы: аватарки/иконки/превью меньше.
MIN_PHOTO_BYTES = 12 * 1024
MAX_PHOTO_BYTES = 50 * 1024 * 1024
#: Идентификатор основной (General) темы форума: у сообщений без `reply_to` в форуме.
GENERAL_TOPIC_ID = 1
#: Длинный текстовый конспект/билет без файла.
MIN_GUIDE_CHARS = 1_200
#: Минимум осмысленного текста после обезличивания (как в Фазе 8).
MIN_TEXT_CHARS = 400
MIN_BINARY_TEXT_CHARS = 300
#: Сколько сообщений на канал брать за прогон по умолчанию.
DEFAULT_MAX_MESSAGES = 300
#: ±N соседних сообщений как контекст для привязки предмета.
CONTEXT_WINDOW = 2
CONTEXT_MAX_CHARS = 1_500
#: Чекпоинт прогона: `last_msg_id` по каналам + просмотренные документы.
DEFAULT_CHECKPOINT_PATH = SCRAPER_ROOT / ".state" / "tg_sync_checkpoint.json"
#: `file_reference` медиа в Telegram живёт ~1 час: если с момента чтения пачки
#: прошло больше 45 минут — перечитываем сообщения перед скачиванием, иначе
#: старые фото падают с «The file reference has expired».
FILE_REFERENCE_TTL_MINUTES = 45


class TgSyncError(RuntimeError):
    """Прогон невозможен (нет каналов/сессии) — отчёт вместо трейсбека."""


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


def channel_ref_target(ref: str) -> str:
    """Ключ чекпоинта/отчёта (`name`/`-100…`) → аргумент `resolve_chat`."""
    return ref if str(ref).startswith("-") else f"@{ref}"


def resolved_chats_path(
    settings: Any = None, chats_path: str | Path | None = None
) -> Path:
    """Путь к локальному списку приватных чатов (`--chats-file` → `TG_CHATS_FILE` → `.state`)."""
    if chats_path:
        return Path(chats_path)
    configured = str(getattr(settings, "tg_chats_file", "") or "").strip()
    return Path(configured) if configured else DEFAULT_CHATS_PATH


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


def clean_topic_title(raw: str, handle: str = "") -> str:
    """Название топика для контекста/метаданных: без ников, ссылок и контактов.

    Не используем `anonymize_text(strict=True)`: он вырезает «одиночную фамилию»
    из короткой строки и портил учебные названия веток («Матанчик 2 сем» → «2 сем»).
    """
    value = strip_identities(str(raw or ""), handle)
    value = pii_sanitizer.mask_contacts(value)
    value = privacy.fix_mojibake(value)
    return re.sub(r"\s+", " ", value).strip()[:160]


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



@dataclass(slots=True)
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
        repository.insert_queue_item(payload)
    except Exception as exc:  # noqa: BLE001 — пометка очереди не должна рвать прогон
        logger.warning("Цензура: не удалось записать rejected в очередь: %s", exc)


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


def select_post(
    post: TgPost,
    *,
    last_msg_id: int = 0,
    min_guide_chars: int = MIN_GUIDE_CHARS,
    max_doc_bytes: int | None = None,
    max_photo_bytes: int | None = None,
) -> tuple[bool, str, str]:
    """Решение по сообщению: `(принять, причина, вид: document|guide|"")`.

    Флуд, голосовые, стикеры, мемы, реклама и короткие объявления отсекаются до
    скачивания — это и антибан, и защита RAM `scraper` (512 MiB).
    """
    if int(post.message_id) <= int(last_msg_id or 0):
        return False, "already_synced", ""
    if post.skip_reason:
        return False, post.skip_reason, ""
    doc_limit = max(1, min(int(max_doc_bytes or MAX_DOC_BYTES), HARD_MAX_FILE_BYTES))
    photo_limit = max(1, min(int(max_photo_bytes or MAX_PHOTO_BYTES), HARD_MAX_FILE_BYTES))
    # Фото/альбомы и изображения-документы: не требуем текста, но режем рекламу
    # в подписи и заведомо мелкие файлы (аватарки/иконки/стикеры отсекает слой).
    if is_photo_item(post):
        if post.text.strip() and is_advertisement(post.text):
            return False, "advertisement", ""
        if post.has_document:
            size = int(post.document_size or 0)
            if 0 < size < MIN_PHOTO_BYTES:
                return False, "tiny_image", ""
            if size > photo_limit:
                return False, "image_too_large", ""
        return True, "", "photo"
    if post.has_document:
        ok, reason = document_check(
            post.document_name, post.document_size, max_bytes=doc_limit
        )
        return (True, "", "document") if ok else (False, reason, "")
    text = post.text.strip()
    if not text:
        return False, "empty", ""
    if is_advertisement(text):
        return False, "advertisement", ""
    if len(text) < int(min_guide_chars):
        return False, "short_text", ""
    if not looks_like_edu_text(text, min_markers=2, min_chars=min_guide_chars):
        return False, "not_educational_text", ""
    return True, "", "guide"


def build_context(
    posts: list[TgPost],
    index: int,
    *,
    window: int = CONTEXT_WINDOW,
    max_chars: int = CONTEXT_MAX_CHARS,
    time_window_minutes: int = 5,
) -> str:
    """Подпись файла + `reply_to` + ±`window` соседних сообщений того же автора/ветки.

    Пакет D: контекст склеивается вокруг файла, даже если подпись короткая
    (`IMG_1234.jpg`, `лаба.pdf`): добавляется текст сообщения, на которое дан
    ответ (`reply_to_msg_id`), и до `window` соседних текстовых сообщений того
    же автора в окне ±`time_window_minutes` минут (в той же ветке/топике).
    """
    if not posts or index < 0 or index >= len(posts):
        return ""
    head = posts[index]
    parts: list[str] = [head.text] if head.text.strip() else []

    def _add(text: str) -> None:
        value = str(text or "").strip()
        if value and value not in parts:
            parts.append(value)

    def _same_branch(neighbour: TgPost) -> bool:
        if head.topic_id and neighbour.topic_id and neighbour.topic_id != head.topic_id:
            return False
        if head.sender_id and neighbour.sender_id and neighbour.sender_id != head.sender_id:
            return False
        if head.date is not None and neighbour.date is not None:
            try:
                delta = abs((head.date - neighbour.date).total_seconds())
            except TypeError:  # naive vs aware datetime
                delta = 0
            if time_window_minutes and delta > max(1, int(time_window_minutes)) * 60:
                return False
        return True

    if head.reply_to_msg_id:
        for candidate in posts:
            if int(candidate.message_id) == int(head.reply_to_msg_id):
                _add(candidate.text)
                break
    for offset in range(1, max(1, int(window)) + 1):
        for neighbour_index in (index - offset, index + offset):
            if neighbour_index < 0 or neighbour_index >= len(posts):
                continue
            neighbour = posts[neighbour_index]
            if head.grouped_id and neighbour.grouped_id != head.grouped_id:
                continue
            if not _same_branch(neighbour):
                continue
            _add(neighbour.text)
    return "\n".join(parts)[: int(max_chars)]


#: Виды медиа, которые не качаем (отдельная метрика `skipped_non_doc_media`).
_NON_DOC_MEDIA_ATTRS = ("video", "video_note", "voice", "sticker", "gif", "audio")


def non_doc_media_kind(post: TgPost) -> str:
    """Вид отсеянного медиа (`video|voice|sticker|gif|video_note|audio`) или `""`."""
    reason = str(post.skip_reason or "").lower()
    for attr in _NON_DOC_MEDIA_ATTRS:
        if attr in reason:
            return attr
    mime = str(post.document_mime or "").lower()
    if mime.startswith("video/") or post.document_name.lower().endswith((".mp4", ".mkv", ".mov", ".avi")):
        return "video"
    if mime.startswith("audio/") or post.document_name.lower().endswith(
        (".mp3", ".ogg", ".oga", ".opus", ".m4a", ".wav")
    ):
        return "voice"
    if mime == "image/gif" or post.document_name.lower().endswith(".gif"):
        return "gif"
    return ""


#: Ники, ссылки Telegram и строки «Переслано от …» — в публичные поля нельзя.
_NICK_RE = re.compile(r"(?<![\w.])@[A-Za-z0-9_]{3,64}")
_TG_LINK_RE = re.compile(
    r"(?:https?://)?(?:t(?:elegram)?\.me|telegram\.me)/\S+", re.IGNORECASE
)
_FORWARD_RE = re.compile(
    r"^[ \t]*(?:переслано\s+от|переслано|forwarded\s+from|автор|отправитель|от)\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


def strip_identities(text: str, *handles: str) -> str:
    """Убирает `@ник`, `t.me/...` (включая собственный канал) и «Переслано от»."""
    value = str(text or "")
    for handle in handles:
        name = normalize_handle(handle)
        if not name:
            continue
        value = re.sub(rf"(?<![\w.])@{re.escape(name)}\b", " ", value, flags=re.IGNORECASE)
        value = re.sub(
            rf"t(?:elegram)?\.me/{re.escape(name)}\b", " ", value, flags=re.IGNORECASE
        )
    value = _TG_LINK_RE.sub(" ", value)
    value = _NICK_RE.sub(" ", value)
    value = _FORWARD_RE.sub(" ", value)
    return value


def anonymize_text(text: str, *handles: str) -> str:
    """Полная зачистка: ники/ссылки/пересылки + `privacy.sanitize_text(strict=True)`."""
    cleaned = privacy.sanitize_text(strip_identities(text, *handles), strict=True)
    cleaned = strip_identities(cleaned, *handles)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


class Deduper:
    """Дедупликация по `(channel_id, message_id)`, `document_id` и `sha256`."""

    def __init__(
        self,
        messages: list[str] | None = None,
        documents: list[str] | None = None,
        hashes: list[str] | None = None,
        unique_ids: list[str] | None = None,
    ) -> None:
        self.messages: set[str] = {str(item) for item in messages or []}
        self.documents: set[str] = {str(item) for item in documents or []}
        self.hashes: set[str] = {str(item) for item in hashes or []}
        # Пакет D: Telegram `file_unique_id` — дедуп ДО скачивания.
        self.unique_ids: set[str] = {str(item) for item in unique_ids or []}

    @staticmethod
    def _key(channel_id: int | str, value: int | str) -> str:
        return f"{channel_id}:{value}"

    def message_seen(self, channel_id: int | str, message_id: int) -> bool:
        return self._key(channel_id, int(message_id)) in self.messages

    def mark_message(self, channel_id: int | str, message_id: int) -> None:
        self.messages.add(self._key(channel_id, int(message_id)))

    def document_seen(self, channel_id: int | str, document_id: int) -> bool:
        return bool(document_id) and self._key(channel_id, int(document_id)) in self.documents

    def mark_document(self, channel_id: int | str, document_id: int) -> None:
        if document_id:
            self.documents.add(self._key(channel_id, int(document_id)))

    def unique_seen(self, channel_id: int | str, file_unique_id: str) -> bool:
        """`file_unique_id` уже встречался в этом канале (или глобально)."""
        value = str(file_unique_id or "").strip()
        if not value:
            return False
        return self._key(channel_id, value) in self.unique_ids or value in self.unique_ids

    def mark_unique(self, channel_id: int | str, file_unique_id: str) -> None:
        value = str(file_unique_id or "").strip()
        if value:
            self.unique_ids.add(self._key(channel_id, value))
            self.unique_ids.add(value)

    def hash_seen(self, sha256: str) -> bool:
        return bool(sha256) and str(sha256) in self.hashes

    def mark_hash(self, sha256: str) -> None:
        if sha256:
            self.hashes.add(str(sha256))

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "messages": sorted(self.messages),
            "documents": sorted(self.documents),
            "hashes": sorted(self.hashes),
            "unique_ids": sorted(self.unique_ids),
        }


def empty_checkpoint() -> dict[str, Any]:
    """Пустой чекпоинт: `channels[handle] = {last_msg_id, ingested, documents[]}`."""
    return {"version": 1, "updated_at": 0, "channels": {}}


def load_checkpoint(path: str | Path | None = None) -> dict[str, Any]:
    """Читает JSON-чекпоинт; отсутствующий/битый файл → пустое состояние."""
    target = Path(path) if path else DEFAULT_CHECKPOINT_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_checkpoint()
    if not isinstance(data, dict) or not isinstance(data.get("channels"), dict):
        return empty_checkpoint()
    state = empty_checkpoint()
    state["updated_at"] = float(data.get("updated_at") or 0)
    for handle, item in data["channels"].items():
        if isinstance(item, dict):
            state["channels"][str(handle)] = {
                "last_msg_id": int(item.get("last_msg_id") or 0),
                "ingested": int(item.get("ingested") or 0),
                "documents": [int(doc) for doc in item.get("documents") or []],
                "hashes": [str(value) for value in item.get("hashes") or []],
                "unique_ids": [str(value) for value in item.get("unique_ids") or []],
                "updated_at": float(item.get("updated_at") or 0),
            }
    return state


def save_checkpoint(state: dict[str, Any], path: str | Path | None = None) -> Path:
    """Атомарная запись чекпоинта (`tmp` + `os.replace`): обрыв не портит прогресс."""
    target = Path(path) if path else DEFAULT_CHECKPOINT_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(state)
    payload["version"] = int(state.get("version") or 1)
    payload["updated_at"] = time.time()
    tmp_path = Path(f"{target}.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp_path, target)
    return target


def checkpoint_last_id(state: dict[str, Any], handle: str) -> int:
    """`last_msg_id` канала: с него продолжается инкрементальный сбор (`--resume`)."""
    entry = (state.get("channels") or {}).get(normalize_handle(handle) or str(handle)) or {}
    try:
        return int(entry.get("last_msg_id") or 0)
    except (TypeError, ValueError):
        return 0


def checkpoint_mark(
    state: dict[str, Any],
    handle: str,
    *,
    last_msg_id: int | None = None,
    ingested: int = 0,
    document_ids: list[int] | None = None,
    hashes: list[str] | None = None,
    unique_ids: list[str] | None = None,
) -> None:
    """Обновляет позицию канала: `last_msg_id`, счётчик, документы и sha256."""
    name = normalize_handle(handle) or str(handle)
    channels = state.setdefault("channels", {})
    entry = channels.setdefault(
        name,
        {
            "last_msg_id": 0,
            "ingested": 0,
            "documents": [],
            "hashes": [],
            "unique_ids": [],
            "updated_at": 0,
        },
    )
    if last_msg_id is not None:
        entry["last_msg_id"] = max(int(entry.get("last_msg_id") or 0), int(last_msg_id))
    entry["ingested"] = int(entry.get("ingested") or 0) + int(ingested)
    if document_ids:
        known = {int(item) for item in entry.get("documents") or []}
        merged = sorted(known | {int(item) for item in document_ids if item})
        # Держим последние 5000 id: чекпоинт не должен расти бесконечно.
        entry["documents"] = merged[-5000:]
    if hashes:
        known_hashes = {str(item) for item in entry.get("hashes") or []}
        merged_hashes = sorted(known_hashes | {str(item) for item in hashes if item})
        entry["hashes"] = merged_hashes[-5000:]
    if unique_ids:
        known_unique = {str(item) for item in entry.get("unique_ids") or []}
        merged_unique = sorted(known_unique | {str(item) for item in unique_ids if item})
        entry["unique_ids"] = merged_unique[-5000:]
    entry["updated_at"] = time.time()


def deduper_from_checkpoint(state: dict[str, Any]) -> Deduper:
    """Восстанавливает дедупер из чекпоинта (документы, sha256 и `file_unique_id`)."""
    documents: list[str] = []
    hashes: list[str] = []
    unique_ids: list[str] = []
    for handle, entry in (state.get("channels") or {}).items():
        if not isinstance(entry, dict):
            continue
        channel = normalize_handle(handle) or str(handle)
        for document_id in entry.get("documents") or []:
            if document_id:
                documents.append(Deduper._key(channel, int(document_id)))
        for value in entry.get("hashes") or []:
            if value:
                hashes.append(str(value))
        for value in entry.get("unique_ids") or []:
            if value:
                unique_ids.append(Deduper._key(channel, str(value)))
                unique_ids.append(str(value))
    return Deduper(documents=documents, hashes=hashes, unique_ids=unique_ids)


def binding_from_context(
    ctx: Any,
    *,
    text: str,
    handle: str = "",
    filename: str = "",
    topic_title: str = "",
) -> dict[str, Any]:
    """Автопривязка: институт, курс, предмет, преподаватель, тип материала.

    Контекст = название топика форума + подпись к файлу + соседние сообщения
    (`build_context`). Индексы те же, что в Фазе 8
    (`SubjectIndex`/`TeacherIndex`/`GroupIndex`).
    """
    haystack = f"{handle} {topic_title} {text} {filename}".strip()
    group_index = getattr(ctx, "group_index", None)
    subject_index = getattr(ctx, "subject_index", None)

    institute_number = detect_institute_number(haystack, group_index=group_index)
    course = detect_course(haystack, group_index=group_index)
    subject_id: int | None = None
    subject_name = ""
    subject_status = "none"
    if subject_index:
        subject_id, subject_name, subject_status = subject_index.match(filename, handle)
        if not subject_name and topic_title:
            # Название ветки форума («3 дифуры лк», «Общая физика 2 сем») — сильный
            # сигнал предмета; короткие алиасы («матан», «физика») допустимы.
            subject_id, subject_name, subject_status = subject_index.match(
                topic_title, min_len=4
            )
        if not subject_name:
            # Из текста берём только длинные названия (≥6): короткие дают ложняк.
            subject_id, subject_name, subject_status = subject_index.match(
                text[:1500], min_len=6
            )
    if not institute_number and subject_name:
        subject_institute_map = getattr(ctx, "subject_institute_map", {}) or {}
        institute_id = subject_institute_map.get(subject_name)
        if institute_id:
            inverse = {
                value: key for key, value in (getattr(ctx, "institute_map", {}) or {}).items()
            }
            institute_number = inverse.get(int(institute_id))

    teacher_raw = teacher_from_text(text)
    teacher_name = teacher_raw
    teacher_id: int | None = None
    teacher_index = getattr(ctx, "teacher_index", None)
    if teacher_index and teacher_raw:
        teacher_id, resolved_name = teacher_index.resolve(teacher_raw, institute_number)
        # Однофамильцев без контекста института не привязываем.
        teacher_name = resolved_name

    material_type = infer_material_type(filename or handle, "", text[:2000])
    return {
        "institute_number": institute_number,
        "course": course,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "subject_status": subject_status,
        "teacher_id": teacher_id,
        "teacher_name": teacher_name,
        "material_type": material_type,
    }


def _safe(loader: Any, default: Any) -> Any:
    """Справочник БД не должен ронять прогон (например, при недоступной БД)."""
    try:
        return loader()
    except Exception as exc:  # noqa: BLE001 — деградация до пустого индекса
        logger.warning(
            "Не удалось загрузить справочник %s: %s", getattr(loader, "__name__", loader), exc
        )
        return default


class TgIndexContext:
    """Справочники для привязки: те же индексы БД, что и в GitHub-адаптере (Фаза 8)."""

    def __init__(
        self,
        *,
        subjects: list[dict[str, Any]] | None = None,
        teachers: list[dict[str, Any]] | None = None,
        groups: list[dict[str, Any]] | None = None,
    ) -> None:
        subject_rows = subjects if subjects is not None else _safe(repository.list_subjects, [])
        teacher_rows = (
            teachers if teachers is not None else _safe(repository.teachers_surname_index, [])
        )
        group_rows = groups if groups is not None else _safe(repository.study_group_index, [])
        self.subjects = list(subject_rows or [])
        self.subject_index = SubjectIndex(self.subjects)
        self.subject_map = {
            str(item["canonical_name"]): int(item["id"])
            for item in self.subjects
            if item.get("canonical_name") and item.get("id")
        }
        self.teacher_index = TeacherIndex(list(teacher_rows or []))
        self.group_index = GroupIndex(list(group_rows or []))
        self.institute_map = _safe(repository.institute_ids_by_number, {})
        self.subject_institute_map = _safe(repository.subject_institute_ids, {})


@dataclass(slots=True)
class SyncStats:
    """Воронка прогона: каналы → сообщения → документы → очередь → библиотека."""

    channels_total: int = 0
    channels_done: int = 0
    topics_seen: int = 0
    messages_scanned: int = 0
    documents_seen: int = 0
    documents_selected: int = 0
    guides_selected: int = 0
    photos_selected: int = 0
    photo_groups: int = 0
    photo_pages: int = 0
    scans_selected: int = 0
    items_created: int = 0
    files_ingested: int = 0
    deduped: int = 0
    # Пакет D: экономия трафика — дедуп по `file_unique_id` до GetFileRequest
    # и отсев стикеров/кружков/голосовых/GIF/видео без скачивания.
    skipped_dup_unique_id: int = 0
    skipped_non_doc_media: int = 0
    skipped: int = 0
    ingest_failures: int = 0
    errors: int = 0
    by_channel: dict[str, int] = field(default_factory=dict)
    by_institute: dict[int, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)
    reject_reasons: dict[str, int] = field(default_factory=dict)

    def reject(self, reason: str) -> None:
        self.reject_reasons[reason] = self.reject_reasons.get(reason, 0) + 1

    def count_ingested(
        self, handle: str, institute_number: int | None, material_type: str
    ) -> None:
        self.files_ingested += 1
        key = normalize_handle(handle) or str(handle)
        self.by_channel[key] = self.by_channel.get(key, 0) + 1
        if institute_number:
            number = int(institute_number)
            self.by_institute[number] = self.by_institute.get(number, 0) + 1
        label = str(material_type or "other")
        self.by_type[label] = self.by_type.get(label, 0) + 1

    def report(self) -> dict[str, Any]:
        return {
            "channels_total": self.channels_total,
            "channels_done": self.channels_done,
            "topics_seen": self.topics_seen,
            "messages_scanned": self.messages_scanned,
            "documents_seen": self.documents_seen,
            "documents_selected": self.documents_selected,
            "guides_selected": self.guides_selected,
            "photos_selected": self.photos_selected,
            "photo_groups": self.photo_groups,
            "photo_pages": self.photo_pages,
            "scans_selected": self.scans_selected,
            "items_created": self.items_created,
            "files_ingested": self.files_ingested,
            "deduped": self.deduped,
            "skipped_dup_unique_id": self.skipped_dup_unique_id,
            "skipped_non_doc_media": self.skipped_non_doc_media,
            "skipped": self.skipped,
            "ingest_failures": self.ingest_failures,
            "errors": self.errors,
            "by_channel": dict(sorted(self.by_channel.items())),
            "by_institute": dict(sorted(self.by_institute.items())),
            "by_type": dict(sorted(self.by_type.items())),
            "reject_reasons": dict(sorted(self.reject_reasons.items())),
        }


def _mime_for(extension: str) -> str:
    """MIME по расширению (для загрузки в staging и письма в библиотеку)."""
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".ipynb": "application/x-ipynb+json",
        ".doc": "application/msword",
    }.get(extension, "text/plain")


def ensure_tg_source(handle: str, title: str = "", *, chat_id: int | None = None) -> int:
    """`web_sources.id` для канала: очередь модерации требует существующий source_id.

    Источник создаётся один раз (`is_active=false`): фоновый `tg_collector` его не
    подхватит, а карточки модерации останутся привязанными к каналу. Для приватных
    чатов (числовой `chat_id` без `@username`) `name` = только название чата —
    числовой id не попадает в публичную подпись источника, `base_url` пустой.
    """
    name = normalize_handle(handle)
    key = name or str(handle)
    for source in repository.list_sources() or []:
        if str(source.get("source_type") or "").lower() != "telegram":
            continue
        if normalize_channel_ref(source.get("chat_ref") or "") == key:
            return int(source["id"])
    # Публичный канал подписывается `@handle`, приватный чат — только названием.
    label = f"@{name}" if name else title.strip()
    return int(
        repository.upsert_source(
            {
                "name": (f"TG: {label}".strip())[:200],
                "base_url": f"https://t.me/{name}" if name else "",
                "source_type": "telegram",
                "adapter_name": "telethon",
                "crawl_interval_hours": 168,
                "max_pages": 1,
                "allowed_domains": [],
                "config_json": {"tg_mai_harvester": True},
                "is_active": False,
                "chat_ref": f"@{name}" if name else key,
                "tg_chat_id": int(chat_id or 0) or None,
                "history_limit": DEFAULT_MAX_MESSAGES,
            }
        )
    )


_LESSON_WORD_RE = re.compile(
    r"^(?:лк|пз|лр|семинар|лекция|лекции|практика|практикум|лаб|лаба|лабы|"
    r"лабораторная|лабораторные|кр|контрольная|зачёт|зачет|экзамен|тема|темы)$",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]{3,}")

#: Подписи-болтовня в учебных чатах — темой материала они не являются (M-3).
_CHAT_CAPTION_RE = re.compile(
    r"^(?:кидаю|кинул|вот|забыл(?:а)?|держи(?:те)?|смотри(?:те)?|наш[её]л(?:а)?|"
    r"делюсь|выкладываю|скинул(?:а)?|загрузил(?:а)?|кто|что|может|помогите|подскажите|"
    r"нужн[оы]|ищу|есть\s+у\s+кого)\b",
    re.IGNORECASE,
)
#: Обрыв заголовка на предлоге/союзе: «… амплитуд токов) в».
_TRAILING_PREPOSITION_RE = re.compile(
    r"(?:^|\s)(?:в|во|на|по|с|со|к|ко|о|об|обо|из|от|до|для|при|про|через|над|под|без|у|за|и|или|а|но)$",
    re.IGNORECASE,
)
#: Голое имя файла («Тема 1.pdf», `lab2.docx`) — не заголовок.
_FILE_NAME_RE = re.compile(
    r"^[\w\s\-–—.()\[\]]+\.(?:pdf|docx?|pptx?|txt|md|tex|zip|rar|7z|djvu|ipynb)$",
    re.IGNORECASE,
)


def _title_hint(post: TgPost) -> str:
    """Первая осмысленная строка подписи: кандидат в заголовок (после зачистки).

    Строки-служебки без темы (`ЛК // // 21.10.26 //`, `Тема 1.pdf`, только даты)
    заголовком не считаются: иначе материал получает бессмысленное имя. Такие
    подписи уступают авто-неймингу из предмета/типа файла.

    M-3 (аудит Фазы 10): дополнительно отсекаются чат-болтовня («Кидаю образец…»,
    «вот заново…», «забыл кое что…»), голые имена файлов, заголовки, оборванные
    на предлоге («… амплитуд токов) в»); требуется минимум 3 содержательных слова.
    """
    for line in str(post.text or "").splitlines():
        text = line.strip(" #*—–-•·")
        if len(text) < 8:
            continue
        if _CHAT_CAPTION_RE.match(text):
            continue
        if _FILE_NAME_RE.match(text):
            continue
        if _TRAILING_PREPOSITION_RE.search(text):
            continue
        tokens = [token for token in re.split(r"[^\w]+", text) if token]
        words = [
            token
            for token in tokens
            if _WORD_RE.search(token) and not _LESSON_WORD_RE.match(token)
        ]
        if len(words) < 3:
            continue
        return text[:200]
    return ""


def material_type_from_caption(material_type: str, post: TgPost) -> str:
    """M-3: маркеры «ЛК»/«лекц» в подписи делают материал лекцией.

    Контекст чата часто не даёт типа, и материал оставался `other`. Правило
    применяется только к `other` — явно распознанный тип не переопределяется.
    """
    if str(material_type or "other") != "other":
        return material_type
    hint_source = f"{_title_hint(post)} {post.text or ''}"
    if re.search(r"(?:\bлк\b|лекц)", hint_source, re.IGNORECASE):
        return "lecture"
    return "other"


def _publish(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    data: bytes,
    filename: str,
    source_id: int,
    stats: SyncStats,
) -> str:
    """Общий финал: текст → обезличивание → привязка → очередь → библиотека.

    Возвращает `ingested` | `skipped` | `failed`. Блокирующая функция: вызывается
    через `asyncio.to_thread`, чтобы не держать event loop Telethon.
    """
    extension = file_ext(filename)
    try:
        raw_text = read_source_text(data, extension)
    except Exception as exc:  # noqa: BLE001 — битый PDF/DOCX/скан не рвёт прогон
        stats.reject("unreadable_file")
        logger.info("Пропуск %s: %s", filename, type(exc).__name__)
        return "skipped"

    clean_text = anonymize_text(raw_text, handle)
    minimum = (
        MIN_TEXT_CHARS
        if extension in {".md", ".txt", ".tex", ".ipynb"}
        else MIN_BINARY_TEXT_CHARS
    )
    useful = meaningful_length(clean_text)
    if useful < minimum:
        # PDF-скан без текстового слоя и изображения НЕ отбрасываем: файл
        # сохраняем, а OCR выполнит worker. Раньше здесь стоял `empty_or_scan` —
        # из-за него терялись сканы билетов и фото-конспекты.
        if extension == ".pdf":
            stats.scans_selected += 1
            try:
                pages = max(1, int(pdf_page_count(data)))
            except Exception:  # noqa: BLE001 — битый PDF всё равно отдадим в OCR
                pages = 1
            return _publish_file(
                ctx,
                settings,
                handle=handle,
                chat_id=chat_id,
                post=post,
                context_text=context_text,
                data=data,
                filename=filename,
                mime="application/pdf",
                source_id=source_id,
                stats=stats,
                photo_kind="scan",
                page_count=pages,
            )
        if extension in IMAGE_EXT:
            try:
                pdf_bytes = photos_to_pdf([data], max_pages=1, title="")
            except Exception as exc:  # noqa: BLE001 — битое изображение
                stats.reject("unreadable_image")
                logger.info("Пропуск %s: %s", filename, type(exc).__name__)
                return "skipped"
            stats.photos_selected += 1
            stats.photo_groups += 1
            stats.photo_pages += 1
            stem = filename.rsplit(".", 1)[0] or f"photo-{post.message_id}"
            return _publish_file(
                ctx,
                settings,
                handle=handle,
                chat_id=chat_id,
                post=post,
                context_text=context_text,
                data=pdf_bytes,
                filename=f"{stem}.pdf",
                mime="application/pdf",
                source_id=source_id,
                stats=stats,
                photo_kind="photo",
                page_count=1,
            )
        stats.reject("empty_or_scan")
        logger.info("Пропуск %s: мало текста (%s симв.)", filename, useful)
        return "skipped"

    binding = binding_from_context(
        ctx,
        text=f"{context_text}\n{_title_hint(post)}".strip(),
        handle=handle,
        filename=filename,
        topic_title=post.topic_title,
    )
    material_type = str(binding["material_type"] or "other")
    # M-3: маркеры «ЛК» / «лекц» в подписи/заголовке делают материал лекцией,
    # даже если контекст чата не дал типа (раньше тип оставался `other`).
    material_type = material_type_from_caption(material_type, post)
    title_candidate = privacy.sanitize_title(_title_hint(post))
    if (
        not title_candidate
        or material_naming.is_generic_title(title_candidate)
        or is_technical_stem(title_candidate)
    ):
        title_candidate = ""
    title_value, _description = material_naming.clean_material_fields(
        title=title_candidate,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        material_type=material_type,
        filename=filename,
        course=binding["course"],
        content_text=clean_text,
    )
    # Публичный заголовок: без ников, ссылок, ФИО и шифра группы.
    title_value = privacy.sanitize_title(title_value)

    # W2-02a (P1-14): для богатых форматов (PDF/DOCX/PPTX/XLSX/IPYNB/TEX) шлём оригинал
    # в `quarantine-raw/` под BinarySanitizer; в `.md` упаковываем только подлинные .md/.txt.
    keep_original = extension not in {".md", ".txt"}
    raw_sha256 = hashlib.sha256(data).hexdigest()
    slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
    slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
    if keep_original:
        payload = data
        payload_mime = {
            ".pdf": "application/pdf",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".ipynb": "application/x-ipynb+json",
            ".tex": "application/x-tex",
            ".doc": "application/msword",
        }.get(extension, "application/octet-stream")
        payload_filename = f"{slug or 'Учебный_материал'}{extension}"
    else:
        payload = build_markdown(title_value, clean_text)
        payload_mime = "text/markdown"
        payload_filename = f"{slug or 'Учебный_материал'}.md"
    sha256 = hashlib.sha256(payload).hexdigest()
    md5 = hashlib.md5(payload).hexdigest()
    # Пакет C / W0-02b (P0-06): цензура подписи/заголовка/имени и тела документа
    # (raw_text нужен для ловли t.me/+invite до их вырезания anonymize_text).
    censor_verdict = check_parts(post.text, title_value, filename)
    body_verdict = check_parts(raw_text[:50000], clean_text[:50000])
    meta_rejected = censor_verdict.action == ACTION_REJECT
    body_rejected = (
        body_verdict.action == ACTION_REJECT
        or PROFANITY_CATEGORY in body_verdict.categories
    )
    if meta_rejected or body_rejected:
        reject_verdict = censor_verdict if meta_rejected else body_verdict
        category = hard_block_subcategory(reject_verdict)
        fragment = reject_verdict.matches[0].fragment if reject_verdict.matches else ""
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск @%s/%s (%s: %r)",
            handle,
            post.message_id,
            category,
            str(fragment)[:60],
        )
        _mark_censored_queue(
            source_id=int(source_id),
            handle=handle,
            chat_id=int(chat_id),
            post=post,
            category=category,
            fragment=fragment,
            sha256=sha256,
            md5=md5,
            filename=payload_filename,
            mime=payload_mime,
            size=len(payload),
        )
        return "skipped"
    _find_orig = getattr(repository, "find_existing_file_by_original_sha", None)
    dup_orig = bool(raw_sha256 and callable(_find_orig) and _find_orig(raw_sha256))
    if dup_orig or repository.find_existing_file(sha256, md5) or repository.find_queue_by_sha(sha256):
        stats.deduped += 1
        stats.reject("duplicate_content")
        return "skipped"

    pending_links = (
        body_verdict.action == ACTION_PENDING
        or SPAM_LINKS_CATEGORY in body_verdict.categories
        or censor_verdict.action == ACTION_PENDING
        or SPAM_LINKS_CATEGORY in censor_verdict.categories
    )
    auto_approve = not pending_links
    public_handle = normalize_handle(handle)
    # Приватные чаты (id без @username) не оставляют ссылок на личные чаты в БД.
    source_url = (
        f"https://t.me/{public_handle}/{int(post.message_id)}" if public_handle else ""
    )

    classification = {
        "is_educational": True,
        "confidence": 0.9,
        "material_type": material_type,
        "db_type": material_type,
        "canonical_subject": binding["subject_name"] or "new_subject",
        "clean_title": title_value,
        "auto_approve": auto_approve,
        "source_kind": "telegram",
        "deterministic": True,
    }
    if pending_links:
        classification["censored_pending"] = "spam_links"
    payload_json: dict[str, Any] = {
        "source": "tg_mai",
        "channel": normalize_handle(handle),
        "tg_chat_id": int(chat_id),
        "tg_message_id": int(post.message_id),
        "tg_file_unique_id": str(post.file_unique_id or ""),
        "tg_document_id": int(post.document_id),
        "tg_topic_id": post.topic_id,
        "tg_topic_title": post.topic_title[:160],
        "original_filename": privacy.sanitize_filename(filename),
        "material_type": material_type,
        "institute_number": binding["institute_number"],
        "course": binding["course"],
        "subject_id": binding["subject_id"],
        "subject_status": binding["subject_status"],
        "teacher_id": binding["teacher_id"],
    }
    if pending_links:
        # Сохраняем payload в staging для возможной ручной модерации.
        try:
            base = staging.root(settings)
            _incoming, tmp_dir = staging.ensure_dirs(base)
            tmp_file = tmp_dir / f"pending-{int(chat_id)}-{int(post.message_id)}-{sha256[:8]}.md"
            tmp_file.write_bytes(payload)
            _stored, relative = staging.store_file(base, sha256, payload_filename, tmp_file)
            payload_json["staging_path"] = relative
        except Exception as exc:  # noqa: BLE001 — staging best-effort
            logger.debug("Цензура pending: не удалось сохранить staging-файл: %s", exc)
    moderation_status = "approved" if auto_approve else "pending"
    moderation_note = (
        "deterministic anti-noise (tg_mai)"
        if auto_approve
        else "censored:spam_links (требуется проверка)"
    )
    item_id = repository.insert_queue_item(
        {
            "source_id": int(source_id),
            "item_kind": "material",
            # TG-источник анонимный: ссылок на канал/сообщение в очереди нет.
            "url": "",
            "file_url": "",
            "filename": payload_filename[:300],
            "mime_type": payload_mime,
            "file_size": len(payload),
            "file_sha256": sha256,
            "file_md5": md5,
            "file_unique_id": (post.file_unique_id or None) and str(post.file_unique_id)[:128],
            "title": title_value[:300],
            "payload_json": payload_json,
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": moderation_status,
            "moderation_note": moderation_note,
        }
    )
    if item_id is None:
        stats.deduped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1
    if not auto_approve:
        stats.reject("censored_pending:spam_links")
        logger.info(
            "Цензура: @%s/%s отправлен в карантин pending (spam_links в теле)",
            handle,
            post.message_id,
        )
        return "pending"

    wait_for_worker_slot(settings)
    institute_number = binding["institute_number"]
    result = ingest_file(
        settings,
        fileobj=io.BytesIO(payload),
        filename=payload_filename,
        mime=payload_mime,
        title=title_value,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        institute=f"Институт №{institute_number}" if institute_number else "",
        course=binding["course"],
        teacher=str(binding["teacher_name"] or ""),
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=(getattr(ctx, "institute_map", {}) or {}).get(int(institute_number or 0)),
        subject_id=(
            binding["subject_id"]
            or (getattr(ctx, "subject_map", {}) or {}).get(binding["subject_name"] or "")
        ),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        original_sha256=raw_sha256,
        quarantine_raw=keep_original,
    )
    if result and result.get("material_id"):
        repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested from telegram"
        )
        stats.count_ingested(handle, institute_number, material_type)
        return "ingested"
    if result and result.get("censored"):
        reason = str(result.get("reason") or "censored")[:500]
        stats.skipped += 1
        stats.reject(reason)
        try:
            repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            repository.mark_item_ingested(int(item_id), None, reason)
        return "skipped"
    stats.ingest_failures += 1
    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


def _publish_file(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    data: bytes,
    filename: str,
    mime: str,
    source_id: int,
    stats: SyncStats,
    photo_kind: str = "photo",
    page_count: int = 1,
    part: int = 0,
) -> str:
    """Отправляет фото-PDF/скан в библиотеку без текстового слоя (OCR сделает worker).

    Раньше `_publish()` отбрасывал такие файлы как `empty_or_scan` — из-за этого
    фото-конспекты не попадали в библиотеку. Здесь текст не требуется: файл
    сохраняется, а распознавание идёт в `worker` (tesseract, rus+eng).
    """
    pages = max(1, int(page_count or 1))
    sha256 = hashlib.sha256(data).hexdigest()
    md5 = hashlib.md5(data).hexdigest()
    if repository.find_existing_file(sha256, md5) or repository.find_queue_by_sha(sha256):
        stats.deduped += 1
        stats.reject("duplicate_photo")
        return "skipped"

    binding = binding_from_context(
        ctx,
        text=f"{context_text}\n{_title_hint(post)}".strip(),
        handle=handle,
        filename=filename,
        topic_title=post.topic_title,
    )
    material_type = str(binding["material_type"] or "other")
    material_type = material_type_from_caption(material_type, post)
    title_candidate = privacy.sanitize_title(_title_hint(post))
    if (
        not title_candidate
        or material_naming.is_generic_title(title_candidate)
        or is_technical_stem(title_candidate)
    ):
        title_candidate = ""
    title_value, description = material_naming.clean_material_fields(
        title=title_candidate,
        description=privacy.neutral_description(),
        discipline=str(binding["subject_name"] or ""),
        material_type=material_type,
        filename=filename,
        course=binding["course"],
        content_text="",
    )
    title_value = photo_marking.mark_title(
        privacy.sanitize_title(title_value),
        pages,
        kind=photo_kind,
        part=part,
    )
    description = photo_marking.ensure_description(
        description, pages, kind=photo_kind, ocr=True
    )

    slug = re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)
    slug = re.sub(r"[\s\-]+", "_", slug).strip("_")[:80]
    payload_filename = f"{slug or 'Фотоматериал'}.pdf"
    # Пакет C: цензура подписи/имени до отправки в библиотеку.
    censor_verdict = check_parts(post.text, title_value, filename)
    if censor_verdict.action == ACTION_REJECT:
        category = hard_block_subcategory(censor_verdict)
        fragment = censor_verdict.matches[0].fragment if censor_verdict.matches else ""
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск фото @%s/%s (%s: %r)",
            handle,
            post.message_id,
            category,
            str(fragment)[:60],
        )
        _mark_censored_queue(
            source_id=int(source_id),
            handle=handle,
            chat_id=int(chat_id),
            post=post,
            category=category,
            fragment=fragment,
            sha256=sha256,
            md5=md5,
            filename=filename,
            mime=mime or "application/pdf",
            size=len(data),
        )
        return "skipped"
    public_handle = normalize_handle(handle)
    source_url = (
        f"https://t.me/{public_handle}/{int(post.message_id)}" if public_handle else ""
    )
    classification = {
        "is_educational": True,
        "confidence": 0.9,
        "material_type": material_type,
        "db_type": material_type,
        "canonical_subject": binding["subject_name"] or "new_subject",
        "clean_title": title_value,
        "auto_approve": True,
        "source_kind": "telegram",
        "deterministic": True,
        "material_kind": "scan" if photo_kind == "scan" else "photo",
    }
    # __PHOTO_PUBLISH_TAIL__
    item_id = repository.insert_queue_item(
        {
            "source_id": int(source_id),
            "item_kind": "material",
            # TG-источник анонимный: ссылок на канал/сообщение в очереди нет.
            "url": "",
            "file_url": "",
            "filename": payload_filename[:300],
            "mime_type": (mime or "application/pdf")[:120],
            "file_size": len(data),
            "file_sha256": sha256,
            "file_md5": md5,
            "file_unique_id": (post.file_unique_id or None) and str(post.file_unique_id)[:128],
            "title": title_value[:300],
            "payload_json": {
                "source": "tg_mai",
                "channel": normalize_handle(handle),
                "tg_chat_id": int(chat_id),
                "tg_message_id": int(post.message_id),
                "tg_grouped_id": post.grouped_id,
                "tg_file_unique_id": str(post.file_unique_id or ""),
                "tg_document_id": int(post.document_id),
                "tg_topic_id": post.topic_id,
                "tg_topic_title": post.topic_title[:160],
                "original_filename": privacy.sanitize_filename(
                    post.document_name or filename
                ),
                "material_type": material_type,
                "material_kind": "scan" if photo_kind == "scan" else "photo",
                "page_count": pages,
                "part": int(part or 0),
                "institute_number": binding["institute_number"],
                "course": binding["course"],
                "subject_id": binding["subject_id"],
                "subject_status": binding["subject_status"],
                "teacher_id": binding["teacher_id"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": "approved",
            "moderation_note": "deterministic anti-noise (tg_mai photo)",
        }
    )
    if item_id is None:
        stats.deduped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1

    wait_for_worker_slot(settings)
    institute_number = binding["institute_number"]
    result = ingest_file(
        settings,
        fileobj=io.BytesIO(data),
        filename=payload_filename,
        mime=mime or "application/pdf",
        title=title_value,
        description=description,
        discipline=str(binding["subject_name"] or ""),
        institute=f"Институт №{institute_number}" if institute_number else "",
        course=binding["course"],
        teacher=str(binding["teacher_name"] or ""),
        db_type=material_type,
        source_url="",
        sha256=sha256,
        institute_id=(getattr(ctx, "institute_map", {}) or {}).get(
            int(institute_number or 0)
        ),
        subject_id=(
            binding["subject_id"]
            or (getattr(ctx, "subject_map", {}) or {}).get(binding["subject_name"] or "")
        ),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        tags=photo_marking.photo_tags(pages, kind=photo_kind),
        original_sha256=sha256,
        quarantine_raw=True,
    )
    if result and result.get("material_id"):
        repository.mark_item_ingested(
            int(item_id), int(result["material_id"]), "ingested from telegram (photo)"
        )
        stats.count_ingested(handle, institute_number, material_type)
        return "ingested"
    if result and result.get("censored"):
        reason = str(result.get("reason") or "censored")[:500]
        stats.skipped += 1
        stats.reject(reason)
        try:
            repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            repository.mark_item_ingested(int(item_id), None, reason)
        return "skipped"
    stats.ingest_failures += 1
    repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


async def _process_document(
    ctx: Any,
    settings: Settings,
    gateway: Any,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
    entity: Any = None,
) -> str:
    """Скачивает документ **один раз** во временный staging и отдаёт в `_publish`."""
    view = post.raw_view
    if view is None:
        stats.reject("no_raw_message")
        return "skipped"
    # Пакет C: предфильтр до `GetFileRequest` (в т.ч. при прямом вызове).
    blocked = censor_post(post)
    if blocked is not None:
        category, fragment = blocked
        stats.skipped += 1
        stats.reject(f"censored:{category}")
        logger.info(
            "Цензура: пропуск @%s/%s (%s: %r)",
            handle,
            post.message_id,
            category,
            str(fragment)[:60],
        )
        return "skipped"
    extension = file_ext(post.document_name)
    safe_name = privacy.sanitize_filename(post.document_name) or f"Учебный_материал{extension}"
    if not file_ext(safe_name):
        safe_name = f"{safe_name}{extension}"
    base = staging.root(settings)
    _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, base)
    tmp_path = tmp_dir / f"tg-{chat_id}-{post.message_id}{extension}"
    max_bytes = max(
        1, min(int(getattr(settings, "tg_max_file_bytes", MAX_DOC_BYTES)), HARD_MAX_FILE_BYTES)
    )
    try:
        downloaded_size = await gateway.download_document(
            view, tmp_path, entity=entity, album_ids=[int(post.message_id)]
        )
        if int(downloaded_size or 0) > max_bytes:
            # Защита от OOM: даже если Telegram не сообщил размер в метаданных,
            # слишком большой файл не читаем в память и не заливаем в backend.
            stats.reject("file_too_large")
            logger.info(
                "Пропуск %s: файл %s МБ > лимита %s МБ",
                post.document_name,
                round(int(downloaded_size) / (1024 * 1024), 1),
                round(max_bytes / (1024 * 1024), 1),
            )
            return "skipped"
        data = await asyncio.to_thread(tmp_path.read_bytes)
    except Exception as exc:  # noqa: BLE001 — один файл не рвёт канал
        stats.errors += 1
        stats.reject(f"download_{type(exc).__name__}")
        logger.info("Не удалось скачать %s: %s", post.document_name, exc)
        return "failed"
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return await asyncio.to_thread(
        _publish,
        ctx,
        settings,
        handle=handle,
        chat_id=chat_id,
        post=post,
        context_text=context_text,
        data=data,
        filename=safe_name,
        source_id=source_id,
        stats=stats,
    )


async def _process_guide(
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
) -> str:
    """Длинный учебный текст без файла: обезличивается и уходит как `.md`."""
    filename = f"Учебный_материал_{int(post.message_id)}.md"
    return await asyncio.to_thread(
        _publish,
        ctx,
        settings,
        handle=handle,
        chat_id=chat_id,
        post=post,
        context_text=context_text,
        data=str(post.text or "").encode("utf-8"),
        filename=filename,
        source_id=source_id,
        stats=stats,
    )


async def _process_photo_unit(
    ctx: Any,
    settings: Settings,
    gateway: Any,
    *,
    handle: str,
    chat_id: int,
    posts: list[TgPost],
    context_text: str,
    source_id: int,
    stats: SyncStats,
    phash: PerceptualIndex | None = None,
    entity: Any = None,
) -> str:
    """Фото/альбом/серия → один (или несколько) многостраничных PDF-«монолитов».

    Скачиваем по одной странице (RAM не растёт на 40 фото), отсекаем мелкие
    превью и перцептивные дубли, склеиваем `photos_to_pdf` в порядке сообщений.
    """
    if not posts:
        return "skipped"
    base = staging.root(settings)
    _incoming, tmp_dir = await asyncio.to_thread(staging.ensure_dirs, base)
    album_ids = [int(item.message_id) for item in posts if int(item.message_id or 0)]
    pages: list[tuple[bytes, TgPost]] = []
    skipped = 0
    for index, post in enumerate(posts):
        view = post.raw_view
        if view is None:
            skipped += 1
            stats.reject("no_raw_message")
            continue
        suffix = ".jpg"
        if post.has_document:
            suffix = image_extension(post.document_name) or ".jpg"
        page_path = tmp_dir / f"ph-{chat_id}-{post.message_id}-{index}{suffix}"
        try:
            if post.has_document:
                await gateway.download_document(
                    view, page_path, entity=entity, album_ids=album_ids
                )
            else:
                await gateway.download_photo(
                    view, page_path, entity=entity, album_ids=album_ids
                )
            data = await asyncio.to_thread(page_path.read_bytes)
        except Exception as exc:  # noqa: BLE001 — одна страница не рвёт серию
            stats.errors += 1
            stats.reject(f"download_{type(exc).__name__}")
            logger.info("Не удалось скачать фото %s: %s", post.message_id, exc)
            continue
        finally:
            try:
                page_path.unlink(missing_ok=True)
            except OSError:
                pass

        if len(data) < max(MIN_PHOTO_BYTES, int(settings.image_min_bytes)):
            stats.reject("tiny_image")
            skipped += 1
            continue
        _info, problem = image_problem(data, min_side=settings.tg_photo_min_side)
        if problem:
            stats.reject(problem)
            skipped += 1
            continue
        if phash is not None:
            digest = dhash_from_bytes(data)
            if digest is not None and phash.is_duplicate(digest):
                stats.deduped += 1
                stats.reject("duplicate_photo_phash")
                continue
            phash.add(digest)
        pages.append((data, post))

    if not pages:
        stats.reject("no_usable_photos")
        return "skipped"

    stats.photos_selected += len(pages)
    limit = max(1, int(settings.tg_max_photo_pages))
    chunks = [pages[index : index + limit] for index in range(0, len(pages), limit)]
    outcomes: list[str] = []
    for part, chunk in enumerate(chunks, start=1):
        head = chunk[0][1]
        captions = "\n".join(item[1].text for item in chunk if item[1].text.strip())
        title_post = replace(head, text=captions) if captions else head
        title_hint = (
            privacy.sanitize_title(_title_hint(title_post))[:120]
            or f"Фото {head.message_id}"
        )
        try:
            pdf_bytes = await asyncio.to_thread(
                photos_to_pdf,
                [item[0] for item in chunk],
                max_pages=len(chunk),
                title=title_hint,
            )
        except Exception as exc:  # noqa: BLE001 — битые страницы не рвут канал
            stats.errors += 1
            stats.reject("merge_failed")
            logger.info("Не удалось склеить фото-конспект %s: %s", head.message_id, exc)
            continue
        stats.photo_groups += 1
        stats.photo_pages += len(chunk)
        filename = f"Фотоматериал_{head.message_id}.pdf"
        outcome = await asyncio.to_thread(
            _publish_file,
            ctx,
            settings,
            handle=handle,
            chat_id=chat_id,
            post=title_post,
            context_text=context_text,
            data=pdf_bytes,
            filename=filename,
            mime="application/pdf",
            source_id=source_id,
            stats=stats,
            photo_kind="photo",
            page_count=len(chunk),
            part=part if len(chunks) > 1 else 0,
        )
        outcomes.append(outcome)
        await asyncio.sleep(max(0.2, float(settings.tg_delay_min) / 3))

    if "ingested" in outcomes:
        return "ingested"
    if "failed" in outcomes:
        return "failed"
    return "skipped" if skipped or outcomes else "skipped"


async def sync_tg_channels(
    settings: Settings,
    *,
    channels: list[str] | None = None,
    dry_run: bool = False,
    max_messages: int = DEFAULT_MAX_MESSAGES,
    max_files: int = 0,
    max_per_channel: int = 0,
    resume: bool = True,
    config_path: str | Path | None = None,
    checkpoint_path: str | Path | None = None,
    chats_path: str | Path | None = None,
) -> dict[str, Any]:
    """Сбор материалов из утверждённых каналов (`approved` + `tg_chats.txt` или `--channels`).

    `dry_run=True` — только фильтры и счётчики: **ни одного скачивания** и ни одной
    записи в БД (проверка правил антишума на живом канале).
    `resume=True` — продолжаем с `last_msg_id` чекпоинта; история читается
    от старых к новым (`reverse=True`), поэтому лимит сообщений не «перепрыгивает»
    непросмотренный хвост, а приостанавливается до следующего прогона.
    """
    chats_file = resolved_chats_path(settings, chats_path)
    refs = collect_channel_refs(
        channels, config_path=config_path, chats_path=chats_file
    )
    checkpoint_target = Path(checkpoint_path) if checkpoint_path else DEFAULT_CHECKPOINT_PATH
    report: dict[str, Any] = {
        "ready": False,
        "dry_run": bool(dry_run),
        "problems": settings.tg_auth_problems(),
        "channels": refs,
        "chats_file": str(chats_file),
        "checkpoint": str(checkpoint_target),
        "stats": {},
        "error": "",
    }
    if report["problems"]:
        return report
    if not refs:
        report["error"] = (
            "нет утверждённых каналов: добавьте @handle в `approved` "
            "(seed/tg_channels.yaml), числовые id в `.state/tg_chats.txt` "
            "или укажите --channels @a,@b,-100…"
        )
        return report

    # Чекпоинт всегда загружаем целиком (другие каналы не теряются при --fresh);
    # `resume=False` просто начинает каждый канал с min_id=0.
    state = load_checkpoint(checkpoint_target)
    deduper = deduper_from_checkpoint(state)
    stats = SyncStats(channels_total=len(refs))
    max_file_bytes = max(
        1, min(int(settings.tg_max_file_bytes), HARD_MAX_FILE_BYTES)
    )
    ctx = await asyncio.to_thread(TgIndexContext)

    from .collector import entity_title, normalized_chat_id  # без Telethon-импортов
    from .telethon import TelegramGateway

    budget = int(max_files) if max_files and int(max_files) > 0 else 0
    per_channel_limit = (
        int(max_per_channel) if max_per_channel and int(max_per_channel) > 0 else 0
    )
    try:
        phash: PerceptualIndex | None = PerceptualIndex(
            settings.image_hash_path,
            max_distance=settings.image_phash_distance,
        )
    except Exception as exc:  # noqa: BLE001 — дедуп-индекс не должен рвать прогон
        logger.warning("Перцептивный индекс недоступен (%s) — дедуп по sha256", exc)
        phash = None
    try:
        async with TelegramGateway(settings) as gateway:
            for handle in refs:
                target = channel_ref_target(handle)
                try:
                    entity = await gateway.resolve_chat(target)
                except Exception as exc:  # noqa: BLE001 — один канал не рвёт прогон
                    logger.warning("Канал %s недоступен: %s", target, exc)
                    stats.errors += 1
                    stats.reject("channel_unavailable")
                    continue

                chat_id = normalized_chat_id(entity)
                title = entity_title(entity) or handle
                source_id = 0
                if not dry_run:
                    source_id = await asyncio.to_thread(ensure_tg_source, handle, title, chat_id=chat_id)

                is_forum = bool(getattr(entity, "forum", False))
                topics: list[Any] = []
                if is_forum:
                    try:
                        topics = list(await gateway.fetch_topics(entity) or [])
                    except Exception as exc:  # noqa: BLE001 — названия веток не критичны
                        logger.warning("Форум %s: не удалось получить топики: %s", handle, exc)
                        topics = []
                    stats.topics_seen += len(topics)

                last_id = 0 if not resume else checkpoint_last_id(state, handle)
                try:
                    messages = await gateway.fetch_history(
                        entity,
                        limit=int(max_messages),
                        min_id=last_id,
                        reverse=True,
                    )
                except Exception as exc:  # noqa: BLE001 — один чат не рвёт прогон
                    logger.warning("Канал %s: история недоступна: %s", target, exc)
                    stats.errors += 1
                    stats.reject("history_unavailable")
                    continue
                stats.messages_scanned += len(messages)
                posts = [post_from_view(item) for item in messages]
                # `file_reference` медиа живёт ~1 час: помним, когда прочитали пачку,
                # чтобы проактивно перечитать старые сообщения перед скачиванием.
                views_fetched_at = time.monotonic()
                if is_forum:
                    attach_topic_titles(posts, topics, handle=handle)
                logger.info(
                    "Канал %s%s: сообщений %s (с id > %s), топиков %s",
                    "@" if not str(handle).startswith("-") else "",
                    handle,
                    len(posts),
                    last_id,
                    len(topics) if is_forum else "—",
                )

                accepted_here = 0
                ingested_here = 0
                new_documents: list[int] = []
                new_unique_ids: list[str] = []
                stop_channel = False
                # Последний id, который реально обработан/отфильтрован. При обрыве
                # по бюджету чекпоинт НЕ перепрыгивает необработанные сообщения.
                processed_last_id = int(last_id or 0)

                def _mark_processed(unit_items: list[TgPost]) -> None:
                    nonlocal processed_last_id
                    if unit_items:
                        processed_last_id = max(
                            processed_last_id, max(int(item.message_id) for item in unit_items)
                        )

                # Альбомы (`grouped_id`) + серии подряд идущих фото одного автора
                # в окне 10–15 минут → один монолитный фото-конспект.
                units = group_photo_series(
                    posts,
                    window_minutes=settings.tg_photo_series_minutes,
                    max_pages=settings.tg_max_photo_pages,
                )
                index_of = {post.message_id: index for index, post in enumerate(posts)}
                for unit in units:
                    head = unit[0]
                    take, reason, kind = select_post(
                        head,
                        last_msg_id=last_id,
                        max_doc_bytes=max_file_bytes,
                        max_photo_bytes=max_file_bytes,
                    )
                    if not take:
                        stats.skipped += 1
                        stats.reject(reason)
                        # Пакет D: стикеры/голосовые/кружки/GIF/видео отсеиваются
                        # без `GetFileRequest` — отдельная метрика экономии.
                        media_kind = non_doc_media_kind(head)
                        if media_kind:
                            stats.skipped_non_doc_media += 1
                            stats.reject(f"non_doc_media:{media_kind}")
                        _mark_processed(unit)
                        continue
                    if kind == "photo" and any(
                        item.text.strip() and is_advertisement(item.text) for item in unit
                    ):
                        stats.skipped += 1
                        stats.reject("advertisement")
                        _mark_processed(unit)
                        continue
                    # Пакет C (Контур 3): предфильтр запрещёнки/спама ДО скачивания
                    # (`GetFileRequest`) и до `/internal/ingest/material`.
                    blocked = censor_unit(unit)
                    if blocked is not None:
                        category, fragment = blocked
                        stats.skipped += 1
                        stats.reject(f"censored:{category}")
                        logger.info(
                            "Цензура: пропуск @%s/%s (%s: %r)",
                            handle,
                            head.message_id,
                            category,
                            str(fragment)[:60],
                        )
                        if not dry_run:
                            await asyncio.to_thread(
                                _mark_censored_queue,
                                source_id=int(source_id),
                                handle=handle,
                                chat_id=int(chat_id),
                                post=head,
                                category=category,
                                fragment=fragment,
                            )
                        _mark_processed(unit)
                        continue
                    if any(
                        deduper.message_seen(chat_id, item.message_id) for item in unit
                    ):
                        stats.deduped += 1
                        stats.reject("duplicate_message")
                        _mark_processed(unit)
                        continue
                    if kind == "document" and deduper.document_seen(
                        chat_id, head.document_id
                    ):
                        stats.deduped += 1
                        stats.reject("duplicate_document")
                        _mark_processed(unit)
                        continue
                    # Пакет D: дедуп по Telegram `file_unique_id` ДО скачивания —
                    # тот же файл из пересылки не тратит трафик и не качается.
                    unit_unique_id = next(
                        (str(item.file_unique_id) for item in unit if item.file_unique_id), ""
                    )
                    if unit_unique_id:
                        seen_here = any(
                            deduper.unique_seen(chat_id, item.file_unique_id)
                            for item in unit
                            if item.file_unique_id
                        )
                        db_seen = False
                        if not seen_here and not dry_run:
                            try:
                                db_seen = bool(
                                    await asyncio.to_thread(
                                        repository.find_queue_by_unique_id, unit_unique_id
                                    )
                                )
                            except Exception as exc:  # noqa: BLE001 — дедуп не рвёт канал
                                logger.debug("find_queue_by_unique_id недоступен: %s", exc)
                        if seen_here or db_seen:
                            stats.deduped += 1
                            stats.skipped_dup_unique_id += 1
                            stats.reject("duplicate_unique_id")
                            _mark_processed(unit)
                            continue
                    if kind == "photo":
                        if dry_run:
                            stats.photos_selected += len(unit)
                            stats.photo_groups += 1
                            stats.photo_pages += len(unit)
                    elif kind == "document":
                        stats.documents_seen += 1
                        stats.documents_selected += 1
                    else:
                        stats.guides_selected += 1

                    for item in unit:
                        deduper.mark_message(chat_id, item.message_id)
                        if item.file_unique_id:
                            deduper.mark_unique(chat_id, item.file_unique_id)
                            new_unique_ids.append(str(item.file_unique_id))
                    if dry_run:
                        for item in unit:
                            deduper.mark_document(chat_id, item.document_id)
                        _mark_processed(unit)
                        continue
                    if per_channel_limit and accepted_here >= per_channel_limit:
                        stop_channel = True
                        break
                    if budget and stats.files_ingested >= budget:
                        stop_channel = True
                        break
                    # Долгий обход (>45 мин с чтения истории): перечитываем сообщения
                    # пачки, иначе Telegram отклонит старый `file_reference`.
                    if needs_reference_refresh(views_fetched_at):
                        refreshed = await refresh_post_views(gateway, entity, unit)
                        views_fetched_at = time.monotonic()
                        if refreshed:
                            logger.info(
                                "Канал @%s: освежено сообщений %s (file_reference)",
                                handle,
                                refreshed,
                            )

                    context_text = build_context(
                        posts, index_of.get(head.message_id, 0)
                    )
                    captions = "\n".join(
                        item.text for item in unit if item.text.strip()
                    )
                    topic_line = f"Ветка: {head.topic_title}" if head.topic_title else ""
                    # Название топика — первым: оно точнее всего задаёт предмет
                    # («3 дифуры лк», «Общая физика 2 сем», «3 электротехника…»).
                    context_text = "\n".join(
                        part for part in (topic_line, captions, context_text) if part
                    ).strip()
                    try:
                        if kind == "photo":
                            outcome = await _process_photo_unit(
                                ctx,
                                settings,
                                gateway,
                                handle=handle,
                                chat_id=chat_id,
                                posts=unit,
                                context_text=context_text,
                                source_id=source_id,
                                stats=stats,
                                phash=phash,
                                entity=entity,
                            )
                        elif kind == "document":
                            outcome = await _process_document(
                                ctx,
                                settings,
                                gateway,
                                handle=handle,
                                chat_id=chat_id,
                                post=head,
                                context_text=context_text,
                                source_id=source_id,
                                stats=stats,
                                entity=entity,
                            )
                        else:
                            outcome = await _process_guide(
                                ctx,
                                settings,
                                handle=handle,
                                chat_id=chat_id,
                                post=head,
                                context_text=context_text,
                                source_id=source_id,
                                stats=stats,
                            )
                    except Exception:  # noqa: BLE001 — материал не рвёт канал
                        stats.errors += 1
                        stats.reject("process_error")
                        logger.exception(
                            "Ошибка обработки @%s/%s", handle, head.message_id
                        )
                        _mark_processed(unit)
                        continue

                    if outcome == "ingested":
                        accepted_here += 1
                        ingested_here += 1
                        for item in unit:
                            deduper.mark_document(chat_id, item.document_id)
                            if item.document_id:
                                new_documents.append(int(item.document_id))
                    _mark_processed(unit)

                last_message_id = max(processed_last_id, int(last_id or 0))
                checkpoint_mark(
                    state,
                    handle,
                    last_msg_id=last_message_id,
                    ingested=ingested_here,
                    document_ids=new_documents,
                    unique_ids=new_unique_ids,
                )
                if not dry_run:
                    await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
                # Пакет D: «снежный ком» — упоминания/t.me/пересылки → discovered_sources.
                if not dry_run and posts:
                    try:
                        from .. import discovery

                        proposed = await asyncio.to_thread(
                            discovery.scan_tg_posts,
                            posts,
                            source_handle=handle,
                            dry_run=False,
                        )
                        if proposed:
                            logger.info(
                                "Снежный ком @%s: новых кандидатов-каналов %s",
                                handle,
                                len(proposed),
                            )
                    except Exception as exc:  # noqa: BLE001 — снежный ком не рвёт канал
                        logger.debug("Снежный ком @%s недоступен: %s", handle, exc)
                stats.channels_done += 1
                logger.info(
                    "Канал @%s: залито %s, пропущено %s%s",
                    handle,
                    ingested_here,
                    stats.skipped,
                    " (лимит канала/бюджет)" if stop_channel else "",
                )
                if budget and stats.files_ingested >= budget:
                    logger.info("Бюджет файлов исчерпан (%s) — прогон завершён", budget)
                    break
    except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Сбор из Telegram-каналов упал")
    finally:
        if not dry_run:
            try:
                await asyncio.to_thread(save_checkpoint, state, checkpoint_target)
            except Exception as exc:  # noqa: BLE001 — чекпоинт не должен маскировать ошибку
                logger.warning("Не удалось сохранить чекпоинт: %s", exc)
        if phash is not None:
            try:
                await asyncio.to_thread(phash.save)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось сохранить индекс dHash: %s", exc)

    report["stats"] = stats.report()
    report["ready"] = True
    return report
