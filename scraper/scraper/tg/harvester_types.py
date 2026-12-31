"""Константы, чекпоинты, Deduper и модели контекста TG-харвестера (W5-02)."""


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

from .. import material_naming, photo_marking, pii_sanitizer, privacy, repository
from ..adapters.github_mai import (
    build_markdown,
    infer_material_type,
    is_technical_stem,
    meaningful_length,
    read_source_text,
    teacher_from_text,
)
from ..censorship import (
    ACTION_PENDING,
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    SPAM_LINKS_CATEGORY,
    check_parts,
    hard_block_subcategory,
)
from ..classify_index import (
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
)
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_utils import IMAGE_EXT, image_extension, image_problem, probe_image
from ..extract.page_grouping import group_photo_series, is_photo_item
from ..logging_setup import get_logger
from ..pipeline.materials import ingest_file
from ..settings import Settings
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


def _hv():
    from . import harvester as _mod

    return _mod



ALLOWED_EXT: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)

MIN_DOC_BYTES = 500

MAX_DOC_BYTES = 100 * 1024 * 1024

HARD_MAX_FILE_BYTES = 100 * 1024 * 1024

MIN_PHOTO_BYTES = 12 * 1024

MAX_PHOTO_BYTES = 50 * 1024 * 1024

GENERAL_TOPIC_ID = 1

MIN_GUIDE_CHARS = 1_200

MIN_TEXT_CHARS = 400

MIN_BINARY_TEXT_CHARS = 300

DEFAULT_MAX_MESSAGES = 300

CONTEXT_WINDOW = 2

CONTEXT_MAX_CHARS = 1_500

DEFAULT_CHECKPOINT_PATH = SCRAPER_ROOT / ".state" / "tg_sync_checkpoint.json"

FILE_REFERENCE_TTL_MINUTES = 45

_NON_DOC_MEDIA_ATTRS = ("video", "video_note", "voice", "sticker", "gif", "audio")

_NICK_RE = re.compile(r"(?<![\w.])@[A-Za-z0-9_]{3,64}")

_TG_LINK_RE = re.compile(
    r"(?:https?://)?(?:t(?:elegram)?\.me|telegram\.me)/\S+", re.IGNORECASE
)

_FORWARD_RE = re.compile(
    r"^[ \t]*(?:переслано\s+от|переслано|forwarded\s+from|автор|отправитель|от)\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)

_LESSON_WORD_RE = re.compile(
    r"^(?:лк|пз|лр|семинар|лекция|лекции|практика|практикум|лаб|лаба|лабы|"
    r"лабораторная|лабораторные|кр|контрольная|зачёт|зачет|экзамен|тема|темы)$",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]{3,}")

_CHAT_CAPTION_RE = re.compile(
    r"^(?:кидаю|кинул|вот|забыл(?:а)?|держи(?:те)?|смотри(?:те)?|наш[её]л(?:а)?|"
    r"делюсь|выкладываю|скинул(?:а)?|загрузил(?:а)?|кто|что|может|помогите|подскажите|"
    r"нужн[оы]|ищу|есть\s+у\s+кого)\b",
    re.IGNORECASE,
)

_TRAILING_PREPOSITION_RE = re.compile(
    r"(?:^|\s)(?:в|во|на|по|с|со|к|ко|о|об|обо|из|от|до|для|при|про|через|над|под|без|у|за|и|или|а|но)$",
    re.IGNORECASE,
)

_FILE_NAME_RE = re.compile(
    r"^[\w\s\-–—.()\[\]]+\.(?:pdf|docx?|pptx?|txt|md|tex|zip|rar|7z|djvu|ipynb)$",
    re.IGNORECASE,
)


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


class TgIndexContext:
    """Справочники для привязки: те же индексы БД, что и в GitHub-адаптере (Фаза 8)."""

    def __init__(
        self,
        *,
        subjects: list[dict[str, Any]] | None = None,
        teachers: list[dict[str, Any]] | None = None,
        groups: list[dict[str, Any]] | None = None,
    ) -> None:
        from .harvester_context import _safe

        subject_rows = subjects if subjects is not None else _safe(_hv().repository.list_subjects, [])
        teacher_rows = (
            teachers if teachers is not None else _safe(_hv().repository.teachers_surname_index, [])
        )
        group_rows = groups if groups is not None else _safe(_hv().repository.study_group_index, [])
        self.subjects = list(subject_rows or [])
        self.subject_index = SubjectIndex(self.subjects)
        self.subject_map = {
            str(item["canonical_name"]): int(item["id"])
            for item in self.subjects
            if item.get("canonical_name") and item.get("id")
        }
        self.teacher_index = TeacherIndex(list(teacher_rows or []))
        self.group_index = GroupIndex(list(group_rows or []))
        self.institute_map = _safe(_hv().repository.institute_ids_by_number, {})
        self.subject_institute_map = _safe(_hv().repository.subject_institute_ids, {})


@dataclass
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
    budget_yield: bool = False
    has_more: bool = False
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
            "budget_yield": self.budget_yield,
            "has_more": self.has_more,
            "by_channel": dict(sorted(self.by_channel.items())),
            "by_institute": dict(sorted(self.by_institute.items())),
            "by_type": dict(sorted(self.by_type.items())),
            "reject_reasons": dict(sorted(self.reject_reasons.items())),
        }
