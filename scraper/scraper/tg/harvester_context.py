"""Отбор постов, контекст ±2, анонимизация и автопривязка TG-харвестера (W5-02)."""


from __future__ import annotations

import io
import json
import os
import re
import time
from datetime import datetime
from typing import Any

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..adapters.github_mai import (
    infer_material_type,
    teacher_from_text,
)
from ..classify_index import (
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
)
from ..extract.page_grouping import group_photo_series, is_photo_item
from ..logging_setup import get_logger
from .cloud.detect import detect_cloud_links
from .discover import (
    normalize_handle,
)
from .harvester_types import (
    ALLOWED_EXT,
    CONTEXT_MAX_CHARS,
    CONTEXT_WINDOW,
    DEFAULT_CHECKPOINT_PATH,
    DEFAULT_MAX_MESSAGES,
    FILE_REFERENCE_TTL_MINUTES,
    GENERAL_TOPIC_ID,
    HARD_MAX_FILE_BYTES,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    MIN_BINARY_TEXT_CHARS,
    MIN_DOC_BYTES,
    MIN_GUIDE_CHARS,
    MIN_PHOTO_BYTES,
    MIN_TEXT_CHARS,
    Deduper,
    SyncStats,
    TgIndexContext,
    _CHAT_CAPTION_RE,
    _FILE_NAME_RE,
    _FORWARD_RE,
    _LESSON_WORD_RE,
    _NICK_RE,
    _NON_DOC_MEDIA_ATTRS,
    _TG_LINK_RE,
    _TRAILING_PREPOSITION_RE,
    _WORD_RE,
    checkpoint_last_id,
    checkpoint_mark,
    deduper_from_checkpoint,
    empty_checkpoint,
    load_checkpoint,
    save_checkpoint,
)
from .signals import is_advertisement, looks_like_edu_text

logger = get_logger("tg.harvester")

from .harvester_posts import (
    TgPost,
    TgSyncError,
    _mark_censored_queue,
    attach_topic_titles,
    censor_post,
    censor_unit,
    channel_ref_target,
    clean_topic_title,
    collect_channel_refs,
    document_check,
    needs_reference_refresh,
    normalize_channel_ref,
    post_from_view,
    refresh_post_views,
    resolved_chats_path,
)


def _hv():
    from . import harvester as _mod

    return _mod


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
    if detect_cloud_links(text, limit=3):
        return True, "", "cloud"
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
    """Полная зачистка: ники/ссылки/пересылки + `privacy.sanitize_text(strict=True, body_mode=True)`."""
    cleaned = privacy.sanitize_text(strip_identities(text, *handles), strict=True, body_mode=True)
    cleaned = strip_identities(cleaned, *handles)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


_TG_SUBJECT_ABBRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("иикг", ("инженерная и компьютерная графика", "инженерная графика")),
    ("тау", ("теория автоматического управления",)),
    ("тоэ", ("теоретические основы электротехники",)),
    ("сопр", ("сопротивление материалов",)),
    ("тмм", ("теория машин и механизмов",)),
    ("тфкп", ("теория функций комплексного переменного",)),
    ("умф", ("уравнения математической физики",)),
    ("лааг", ("линейная алгебра и аналитическая геометрия",)),
    ("твимс", ("теория вероятностей и математическая статистика",)),
    ("аисд", ("алгоритмы и обработка данных", "алгоритмы и структуры данных")),
    (
        "ооп",
        (
            "объектно-ориентированное программирование",
            "объектно ориентированное программирование",
        ),
    ),
    ("эвм", ("организация эвм", "архитектура эвм")),
)


def _match_subject_abbr(
    ctx: Any, *texts: str | None
) -> tuple[int | None, str, str]:
    """Ищет частые учебные аббревиатуры МАИ (ИиКГ, ТАУ, ТОЭ…) в контексте."""
    haystack = " ".join(str(t or "") for t in texts if t).lower().replace("ё", "е")
    if not haystack.strip():
        return None, "", "none"
    subject_index = getattr(ctx, "subject_index", None)
    subject_map = getattr(ctx, "subject_map", None) or {}
    norm_map = {
        str(name).strip().lower().replace("ё", "е"): (int(sid), str(name))
        for name, sid in subject_map.items()
        if sid
    }
    for abbr, expansions in _TG_SUBJECT_ABBRS:
        if not re.search(rf"(?<![0-9a-zа-яё]){re.escape(abbr)}(?![0-9a-zа-яё])", haystack):
            continue
        for candidate in expansions:
            if candidate in norm_map:
                sid, cname = norm_map[candidate]
                return sid, cname, "abbr"
            if subject_index:
                sid, cname, status = subject_index.match(candidate, min_len=4)
                if cname:
                    return sid, cname, status
    return None, "", "none"


def _subject_name_by_id(ctx: Any, subject_id: int) -> str:
    subject_map = getattr(ctx, "subject_map", None) or {}
    for name, sid in subject_map.items():
        if sid and int(sid) == int(subject_id):
            return str(name)
    for item in getattr(ctx, "subjects", None) or []:
        if item.get("id") and int(item["id"]) == int(subject_id):
            return str(item.get("canonical_name") or "")
    return ""


def binding_from_context(
    ctx: Any,
    *,
    text: str,
    handle: str = "",
    filename: str = "",
    topic_title: str = "",
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
) -> dict[str, Any]:
    """Автопривязка: институт, курс, предмет, преподаватель, тип материала.

    Контекст = название топика форума + подпись к файлу + соседние сообщения
    (`build_context`). Учитывает аббревиатуры МАИ (`ИиКГ`, `ТАУ`, `ТОЭ`…) и
    дефолтные поля источника (`default_institute_id`, `default_subject_id`).
    """
    if default_institute_id is None:
        default_institute_id = getattr(ctx, "default_institute_id", None)
    if default_subject_id is None:
        default_subject_id = getattr(ctx, "default_subject_id", None)
    haystack = f"{handle} {topic_title} {text} {filename}".strip()
    group_index = getattr(ctx, "group_index", None)
    subject_index = getattr(ctx, "subject_index", None)
    institute_map = getattr(ctx, "institute_map", None) or {}

    institute_number = detect_institute_number(haystack, group_index=group_index)
    course = detect_course(haystack, group_index=group_index)
    subject_id: int | None = None
    subject_name = ""
    subject_status = "none"
    if subject_index:
        subject_id, subject_name, subject_status = subject_index.match(filename, handle)
        if not subject_name and topic_title:
            subject_id, subject_name, subject_status = subject_index.match(
                topic_title, min_len=4
            )
        if not subject_name:
            subject_id, subject_name, subject_status = subject_index.match(
                text[:1500], min_len=6
            )
    if not subject_name:
        subject_id, subject_name, subject_status = _match_subject_abbr(
            ctx, filename, topic_title, text[:1500]
        )
    if not subject_id and default_subject_id:
        subject_id = int(default_subject_id)
        if not subject_name:
            subject_name = _subject_name_by_id(ctx, subject_id)
            if subject_name:
                subject_status = "default_source"
    if not institute_number and subject_name:
        subject_institute_map = getattr(ctx, "subject_institute_map", {}) or {}
        institute_id = subject_institute_map.get(subject_name)
        if institute_id:
            inverse = {value: key for key, value in institute_map.items()}
            institute_number = inverse.get(int(institute_id))
    if not institute_number and default_institute_id:
        inverse = {int(value): int(key) for key, value in institute_map.items() if value}
        institute_number = inverse.get(int(default_institute_id))

    resolved_institute_id = (
        institute_map.get(int(institute_number)) if institute_number else None
    )
    if not resolved_institute_id and default_institute_id:
        resolved_institute_id = int(default_institute_id)

    teacher_raw = teacher_from_text(text)
    teacher_name = teacher_raw
    teacher_id: int | None = None
    teacher_index = getattr(ctx, "teacher_index", None)
    if teacher_index and teacher_raw:
        teacher_id, resolved_name = teacher_index.resolve(teacher_raw, institute_number)
        teacher_name = resolved_name

    material_type = infer_material_type(filename or handle, "", text[:2000])
    return {
        "institute_number": institute_number,
        "institute_id": resolved_institute_id,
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


def ensure_tg_source(handle: str, title: str = "", *, chat_id: int | None = None) -> int:
    """`web_sources.id` для канала: очередь модерации требует существующий source_id.

    Источник создаётся один раз (`is_active=false`): фоновый `tg_collector` его не
    подхватит, а карточки модерации останутся привязанными к каналу. Для приватных
    чатов (числовой `chat_id` без `@username`) `name` = только название чата —
    числовой id не попадает в публичную подпись источника, `base_url` пустой.
    """
    name = normalize_handle(handle)
    key = name or str(handle)
    for source in _hv().repository.list_sources() or []:
        if str(source.get("source_type") or "").lower() != "telegram":
            continue
        if normalize_channel_ref(source.get("chat_ref") or "") == key:
            return int(source["id"])
    # Публичный канал подписывается `@handle`, приватный чат — только названием.
    label = f"@{name}" if name else title.strip()
    return int(
        _hv().repository.upsert_source(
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
