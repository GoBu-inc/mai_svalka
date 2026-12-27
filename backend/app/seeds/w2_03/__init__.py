"""Пакет идемпотентного бэкфилла W2-03."""
from __future__ import annotations

from .chunks import _compile_subject_matchers, _match_subject, stage_chunks
from .helpers import (
    DEFAULT_CHECKPOINT,
    DEFAULT_REPORT,
    _append_backup,
    _classify_notice,
    _clean_candidate_title,
    _compose_heuristic_title,
    _detect_source_kind,
    _extract_pages_from_tags,
    _is_good_extracted_title,
    _is_good_public_title,
    _is_noncritical_info_note,
    _load_checkpoint,
    _make_engine,
    _norm_key,
    _save_checkpoint,
    _sync_db_url,
    _title_has_legacy_marker,
)
from .rollback import rollback_from_backup, stage_reembed_sample
from .titles import stage_anomalies, stage_titles
from .vision_split import VisionSplitStage, stage_vision_split

__all__ = [
    "DEFAULT_CHECKPOINT",
    "DEFAULT_REPORT",
    "VisionSplitStage",
    "_append_backup",
    "_classify_notice",
    "_clean_candidate_title",
    "_compile_subject_matchers",
    "_compose_heuristic_title",
    "_detect_source_kind",
    "_extract_pages_from_tags",
    "_is_good_extracted_title",
    "_is_good_public_title",
    "_is_noncritical_info_note",
    "_load_checkpoint",
    "_make_engine",
    "_match_subject",
    "_norm_key",
    "_save_checkpoint",
    "_sync_db_url",
    "_title_has_legacy_marker",
    "rollback_from_backup",
    "stage_anomalies",
    "stage_chunks",
    "stage_reembed_sample",
    "stage_titles",
    "stage_vision_split",
]
