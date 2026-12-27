"""Фасад обратной совместимости для пакета `scraper.adapters.schedule`."""
from __future__ import annotations

from .. import repository, tls_ca
from ..logging_setup import get_logger
from ..settings import Settings
from ..ssrf import install_ssrf_pinning
from .schedule.client import (
    BLOCK_RETRIES, BLOCK_SLEEP_BASE, GROUP_FIRST_BACKOFF, GROUP_FIRST_BLOCK_ROUNDS, ScheduleBlocked, ScheduleClient,
)
from .schedule.models import (
    BASE_URL, BRANCH_MARKERS, DEFAULT_GROUP_CHECKPOINT, DEFAULT_GROUP_LOG, DEFAULT_WEEK_CHECKPOINT,
    DETAIL_URL, GROUP_RE, GROUPS_URL, GUID_RE, JUNK_SUBJECT_MARKERS, LEVEL_PREFIXES, SESSION_URL,
    STATE_DIR, TYPE_CODES, GroupCode, Pair, SyncStats, _LATIN_TO_CYR, _derive_form, _derive_level,
    _format_duration, _group_payload, _lesson_code, _load_group_checkpoint, _load_week_checkpoint,
    _save_group_checkpoint, _save_week_checkpoint, _title_if_caps, academic_year_start, append_group_log,
    format_group_progress, is_junk_subject, parse_group_code, squash, tidy_full_name,
)
from .schedule.parser import (
    FALLBACK_WEEK, PROBE_WEEK, ScheduleParser, parse_schedule_page, parse_weeks_spec, pick_probe_weeks, weeks_from_page,
)
from .schedule.syncer import (
    ScheduleStructureSyncer, _group_links, _resolve_subject, _resolve_teacher,
    sync_schedule_group_first, sync_schedule_structure, sync_schedule_weeks,
)

logger = get_logger("mai_schedule_structure")

__all__ = [
    "BASE_URL", "BLOCK_RETRIES", "BLOCK_SLEEP_BASE", "BRANCH_MARKERS", "DEFAULT_GROUP_CHECKPOINT",
    "DEFAULT_GROUP_LOG", "DEFAULT_WEEK_CHECKPOINT", "DETAIL_URL", "FALLBACK_WEEK", "GROUPS_URL",
    "GROUP_FIRST_BACKOFF", "GROUP_FIRST_BLOCK_ROUNDS", "GROUP_RE", "GUID_RE", "GroupCode",
    "JUNK_SUBJECT_MARKERS", "LEVEL_PREFIXES", "PROBE_WEEK", "Pair", "SESSION_URL", "STATE_DIR",
    "ScheduleBlocked", "ScheduleClient", "ScheduleParser", "ScheduleStructureSyncer", "Settings",
    "SyncStats", "TYPE_CODES", "academic_year_start", "append_group_log", "format_group_progress",
    "install_ssrf_pinning", "is_junk_subject", "logger", "parse_group_code", "parse_schedule_page",
    "parse_weeks_spec", "pick_probe_weeks", "repository", "squash", "sync_schedule_group_first",
    "sync_schedule_structure", "sync_schedule_weeks", "tidy_full_name", "tls_ca", "weeks_from_page",
]
