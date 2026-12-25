"""Промышленный сбор материалов из TG-каналов МАИ — фасад (W5-02 / P2-02)."""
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
from ..pipeline.materials import ingest_file, wait_for_worker_slot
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

from .harvester_types import (
    ALLOWED_EXT,
    MIN_DOC_BYTES,
    MAX_DOC_BYTES,
    HARD_MAX_FILE_BYTES,
    MIN_PHOTO_BYTES,
    MAX_PHOTO_BYTES,
    GENERAL_TOPIC_ID,
    MIN_GUIDE_CHARS,
    MIN_TEXT_CHARS,
    MIN_BINARY_TEXT_CHARS,
    DEFAULT_MAX_MESSAGES,
    CONTEXT_WINDOW,
    CONTEXT_MAX_CHARS,
    DEFAULT_CHECKPOINT_PATH,
    FILE_REFERENCE_TTL_MINUTES,
    _NON_DOC_MEDIA_ATTRS,
    _NICK_RE,
    _TG_LINK_RE,
    _FORWARD_RE,
    _LESSON_WORD_RE,
    _WORD_RE,
    _CHAT_CAPTION_RE,
    _TRAILING_PREPOSITION_RE,
    _FILE_NAME_RE,
    Deduper,
    empty_checkpoint,
    load_checkpoint,
    save_checkpoint,
    checkpoint_last_id,
    checkpoint_mark,
    deduper_from_checkpoint,
    TgIndexContext,
    SyncStats,
)
from .harvester_context import (
    select_post,
    build_context,
    non_doc_media_kind,
    strip_identities,
    anonymize_text,
    binding_from_context,
    _safe,
    ensure_tg_source,
    _title_hint,
    material_type_from_caption,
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
from .harvester_publish import (
    _mime_for,
    _publish,
    _publish_file,
)
from .harvester_media import (
    _process_document,
    _process_guide,
    _process_photo_unit,
    _download_document_to_tmp,
    _download_photo_unit_to_tmp,
    _process_photo_files,
)
from .harvester_sync import sync_tg_channels
