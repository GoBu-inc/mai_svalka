"""Адаптер студенческих учебных архивов МАИ на GitHub — фасад (W5-02 / P2-02)."""
from __future__ import annotations

import gc
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx

from .. import censorship, material_naming, photo_marking, privacy, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..ai.material_type_hint import infer_type_from_title
from ..extract.attachments import AttachmentError, download_attachment
from ..extract.image_dedup import PerceptualIndex, dhash_from_bytes
from ..extract.image_filters import filter_github_images, is_noise_image_path
from ..extract.image_utils import IMAGE_EXT, image_problem, order_image_items
from ..extract.page_grouping import ImageGroup, group_images_by_dir
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file, wait_for_worker_slot
from ..settings import Settings
from ..ssrf import SsrfError, assert_public_url
from ..tg.merge import photos_to_pdf
from ..classify_index import (  # noqa: F401 — реэкспорт для совместимости
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
    dominant_institute,
)
from .base import BaseSiteAdapter

logger = get_logger("adapter.github_mai")


def _gm():
    from . import github_mai as _mod

    return _mod

from .github_consts import *  # noqa: F403
from .github_consts import (
    _THEMATIC_QUERIES,
    _GROUP_CODE_QUERIES,
    _STRONG_MAI_RE,
    _GROUP_CODE_RE,
    _STRONG_SLUG_RE,
    _WEAK_MAI_RE,
    _EDU_MARKER_RE,
    _FALSE_POSITIVE_RE,
    _NON_EDU_REPO_RE,
    _CYRILLIC_RE,
    _TEACHER_LABEL_RE,
    _A_NS,
    _TECHNICAL_STEM_RE,
    _PLAIN_TEXT_EXTS,
)

from .github_api import (
    _strip_auth_header,
    HarvestStats,
    GithubApi,
    load_cache,
    save_cache,
    raw_url,
)
from .github_scoring import (
    _is_readme_path,
    skip_path,
    select_files,
    repo_full_name,
    mai_evidence,
    looks_like_mai,
    has_cyrillic,
    name_has_mai,
    decode_plain,
    pptx_text,
    notebook_text,
    _printable_runs,
    legacy_doc_text,
    read_source_text,
    teacher_from_text,
    build_markdown,
    is_technical_stem,
    title_from_path,
    infer_material_type,
    meaningful_length,
    looks_like_toc,
    resolve_binding,
    _safe_call,
    _safe_index,
    repo_score,
)
from .github_ingest import (
    _RunContext,
    _skip_files,
    _mime_for,
    _deterministic_classification,
    _process_file,
    _process_image_group,
)
from .github_plan import (
    PlanEntry,
    _parse_iso,
    collect_repo_rows,
    collect_repos,
    load_checkpoint,
    save_checkpoint,
    build_plan,
    run_github_source,
)


class GithubMaiAdapter(BaseSiteAdapter):
    """Заглушка интерфейса: обход идёт не по HTML, а через GitHub API.

    Класс нужен, чтобы источник с `adapter_name: github_mai` проходил общий
    реестр адаптеров; работу выполняет `run_github_source`.
    """

    name = "github_mai"

    def seed_urls(self) -> list[str]:
        return []
