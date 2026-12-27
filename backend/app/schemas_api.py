"""Pydantic v2 схемы для всех JSON-роутов без ранее заданного `response_model` (W5-02 / P2-03)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .schemas import NonNegInt32, PositiveInt32
from .services.text_safety import NulSafeModel


# --- main.py (/health, /health/ready) -----------------------------------------

class HealthOut(BaseModel):
    ok: bool


class HealthReadyOut(BaseModel):
    ok: bool
    checks: dict[str, str]
    llm: dict[str, Any] | None = None


class AlertsStatusOut(BaseModel):
    outbox_pending: int = 0
    outbox_dead: int = 0
    llm_budget_blocked: bool = False
    llm_budget_reason: str | None = None
    scraper_ok: bool = True
    scraper_error: str | None = None
    pipeline_lock_age_sec: float | None = None
    telegram_lock_age_sec: float | None = None


# --- auth.py (/me, /auth/pow-challenge) ---------------------------------------

class MeOut(BaseModel):
    reputation: int


class PowChallengeOut(BaseModel):
    enabled: bool
    required: bool
    algorithm: Literal["SHA-256"] = "SHA-256"
    salt: str = ""
    challenge: str = ""
    difficulty_bits: int = 0
    expires_at: int = 0
    signature: str = ""


# --- autocomplete.py ----------------------------------------------------------

class AutocompleteItemOut(BaseModel):
    id: int
    label: str
    extra: str = ""


class AutocompleteOut(BaseModel):
    items: list[AutocompleteItemOut] = Field(default_factory=list)


class UploadPrefsOut(BaseModel):
    institute_id: int | None = None
    group_id: int | None = None
    subject_id: int | None = None
    skip_prompts: bool = False


class StatusResetOut(BaseModel):
    status: str = "reset"


# --- bot_state.py -------------------------------------------------------------

class BotStateGetOut(BaseModel):
    found: bool
    value: Any = None


class OkOut(BaseModel):
    ok: bool = True


class TelegramFileIdIn(NulSafeModel):
    telegram_file_id: str | None = Field(default=None, max_length=256)


class TelegramFileIdOut(BaseModel):
    ok: bool = True
    file_id: int
    telegram_file_id: str | None = None


# --- ingest.py ----------------------------------------------------------------

class IngestMaterialOut(BaseModel):
    material_id: int
    duplicate: bool
    files_saved: int = 0
    sha256: str | None = None
    source_url: str | None = None


class InternalReprocessOut(BaseModel):
    status: Literal["queued"] = "queued"
    material_id: int
    queued: int


class UpgradeOriginalOut(BaseModel):
    status: str
    material_id: int
    file_id: int | None = None
    ext: str = ""
    preview_status: str = "none"
    preview_pages: int = 0
    duplicate_of: int | None = None
    reindexed: bool = False
    note: str = ""


class DiscoveryAutoDecideSectionOut(BaseModel):
    skipped: bool | None = None
    reason: str | None = None
    scanned: int | None = None
    approved: int | None = None
    rejected: int | None = None
    waiting: int | None = None
    ai_calls: int | None = None
    checked: int | None = None
    disabled: int | None = None


class DiscoveryAutoDecideOut(BaseModel):
    ok: bool = True
    auto_decide: dict[str, Any] = Field(default_factory=dict)
    post_check: dict[str, Any] = Field(default_factory=dict)


class ApplicabilityRefreshMissingOut(BaseModel):
    dry_run: bool = False
    candidates_found: int = 0
    stale_non_approved_found: int = 0
    materials_refreshed: int = 0
    stale_materials_cleared: int = 0
    centroids_updated: int = 0
    rows_written: int = 0
    rows_deleted: int = 0
    kinds_counts: dict[str, int] = Field(default_factory=dict)


class LegacyBackupGcRequest(NulSafeModel):
    dry_run: bool = True
    min_age_days: int | None = Field(default=None, ge=1, le=365)
    limit: int | None = Field(default=None, ge=1, le=2000)


class LegacyBackupGcResponse(BaseModel):
    dry_run: bool = True
    min_age_days: int = 14
    limit: int = 200
    cutoff_iso: str = ""
    total_with_legacy: int = 0
    eligible_count: int = 0
    would_enqueue_delete: int = 0
    enqueued_deletes: int = 0
    cleared_rows: int = 0
    shared_active_skipped: int = 0
    shared_active_cleared: int = 0
    null_timestamp_skipped: int = 0
    fresh_skipped: int = 0
    non_clean_skipped: int = 0
    sample_ids: list[int] = Field(default_factory=list)
    shared_active_sample_ids: list[int] = Field(default_factory=list)
    skipped_disabled: bool = False
    disabled_reason: str | None = None


# --- materials.py -------------------------------------------------------------

class MaterialReprocessOut(BaseModel):
    status: Literal["ok"] = "ok"
    queued: list[str] = Field(default_factory=list)
    message: str


# --- moderation.py ------------------------------------------------------------

class ModerationFileOut(BaseModel):
    id: int
    filename: str
    size: int


class ModerationQueueItemOut(BaseModel):
    id: int
    title: str
    description: str = ""
    discipline: str = ""
    institute: str = ""
    teacher: str = ""
    type: str = "other"
    course: int | None = None
    tags: list[str] = Field(default_factory=list)
    uploader_kind: str = ""
    moderation_status: str = "pending"
    moderation_note: str | None = None
    created_at: datetime | None = None
    size: int = 0
    files: list[ModerationFileOut] = Field(default_factory=list)
    url: str = ""


class ModerationCountOut(BaseModel):
    pending: int = 0
    approved: int = 0
    rejected: int = 0


class ModerationApproveOut(BaseModel):
    status: Literal["approved"] = "approved"
    material_id: int
    url: str = ""


class ModerationRejectOut(BaseModel):
    status: Literal["rejected"] = "rejected"
    material_id: int
    removed_objects: int = 0
    removed_aux_objects: int = 0
    reason: str = ""


# --- scraper_admin.py ---------------------------------------------------------

class SourceRunOut(BaseModel):
    queued: bool
    source_id: int


class AddTgSourceOut(BaseModel):
    ok: bool
    kind: str
    value: str
    file: str = ""
    added: bool = False
    queued: bool = False
    message: str = ""


class AddSourceOut(BaseModel):
    ok: bool
    kind: str
    value: str
    source_id: int
    adapter: str | None = None
    added: bool = False
    queued: bool = False
    message: str = ""


class ScraperHealthOut(BaseModel):
    scraper: str
    details: dict[str, Any] | None = None
    error: str | None = None


# --- search.py (/search/ai) ---------------------------------------------------

class AiSourceItemOut(BaseModel):
    id: int
    title: str
    index: int | None = None


class AiTeacherRefOut(BaseModel):
    id: int
    full_name: str
    aliases: list[str] = Field(default_factory=list)
    department_code: str | None = None


class AiArticleRefOut(BaseModel):
    id: int
    title: str
    url: str


class AiDebugChunkOut(BaseModel):
    rerank_score: float
    text: str


class AiSearchOut(BaseModel):
    answer: str
    llm_provider: str | None = None
    sources: list[str] = Field(default_factory=list)
    source_items: list[AiSourceItemOut] = Field(default_factory=list)
    teachers: list[AiTeacherRefOut] = Field(default_factory=list)
    knowledge_articles: list[AiArticleRefOut] = Field(default_factory=list)
    applied_context: dict[str, Any] = Field(default_factory=dict)
    requested_context: dict[str, Any] = Field(default_factory=dict)
    context_fallback: str = "none"
    citations_valid: list[int] = Field(default_factory=list)
    citations_stripped: list[int] = Field(default_factory=list)
    debug_context: list[AiDebugChunkOut] = Field(default_factory=list)
    censored: bool | None = None


# --- threads.py (admin moderation) --------------------------------------------

class PendingThreadOut(BaseModel):
    id: int
    title: str
    category: str
    moderation_status: str
    created_at: datetime
    updated_at: datetime


class PendingPostOut(BaseModel):
    id: int
    thread_id: int
    content: str
    moderation_status: str
    created_at: datetime


class PendingForumItemsOut(BaseModel):
    threads: list[PendingThreadOut] = Field(default_factory=list)
    posts: list[PendingPostOut] = Field(default_factory=list)


class ForumModerationPostOut(BaseModel):
    status: str
    post_id: int


class ForumModerationThreadOut(BaseModel):
    status: str
    thread_id: int


# --- ugc.py -------------------------------------------------------------------

class UgcUploadOut(BaseModel):
    status: str
    material_id: int | None = None
    files_saved: int = 0
    message: str = ""
    url: str | None = None
    page_count: int | None = None
    tags: list[str] | None = None


# --- admin_takedowns.py (Трек B.4) -------------------------------------------

class TakedownHashOut(BaseModel):
    id: int
    sha256: str | None = None
    dhash: str | None = None
    reason: str
    source_report_id: int | None = None
    source_material_id: int | None = None
    original_filename: str | None = None
    added_by: str = "admin"
    created_at: datetime


class TakedownHashListOut(BaseModel):
    items: list[TakedownHashOut] = Field(default_factory=list)
    total: int = 0


class TakedownHashCreateIn(NulSafeModel):
    sha256: str | None = Field(default=None, max_length=128)
    dhash: str | None = Field(default=None, max_length=64)
    material_id: PositiveInt32 | None = None
    reason: str = Field(..., min_length=1, max_length=1000)
    source_report_id: PositiveInt32 | None = None
    original_filename: str | None = Field(default=None, max_length=255)
    added_by: str = Field(default="admin", min_length=1, max_length=128)


class TakedownHashCreateOut(BaseModel):
    id: int | None = None
    item: TakedownHashOut | None = None
    items: list[TakedownHashOut] = Field(default_factory=list)
    added: int = 0


class TakedownHashDeleteOut(BaseModel):
    deleted: bool = True
    id: int


class MaterialTakedownIn(NulSafeModel):
    reason: str = Field(..., min_length=1, max_length=1000)
    source_report_id: PositiveInt32 | None = None
    added_by: str = Field(default="admin", min_length=1, max_length=128)


class MaterialTakedownOut(BaseModel):
    material_id: int
    moderation_status: str = "rejected"
    added_hashes: int = 0
    enqueued_deletes: int = 0
    reason: str = ""
    hashes: list[TakedownHashOut] = Field(default_factory=list)


# --- admin_ops.py (Трек B.5: веб-админка /admin) -----------------------------

class AdminLlmBudgetOut(BaseModel):
    date: str = ""
    text_calls: int = 0
    vision_calls: int = 0
    yuan: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    live_calls: int = 0
    live_prompt_tokens: int = 0
    live_prompt_cache_hit_tokens: int = 0
    live_completion_tokens: int = 0
    live_yuan: float = 0.0
    max_text_calls_per_day: int = 0
    max_vision_calls_per_day: int = 0
    max_daily_yuan: float = 0.0
    cache_hit_rate: float = 0.0
    blocked: bool = False
    block_reason: str | None = None


class AdminOverviewOut(BaseModel):
    pending_moderation: int = 0
    open_reports: int = 0
    outbox_pending: int = 0
    outbox_claimed: int = 0
    outbox_dead: int = 0
    takedown_hashes_total: int = 0
    llm_budget: AdminLlmBudgetOut = Field(default_factory=AdminLlmBudgetOut)


class OutboxEventOut(BaseModel):
    id: int
    event_type: str
    status: str
    attempts: int = 0
    max_attempts: int = 8
    dedup_key: str | None = None
    last_error: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    available_at: datetime | None = None
    claimed_at: datetime | None = None
    locked_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class OutboxListOut(BaseModel):
    counts_by_status: dict[str, int] = Field(default_factory=dict)
    items: list[OutboxEventOut] = Field(default_factory=list)
    total: int = 0


class OutboxRetryAllIn(NulSafeModel):
    limit: int = Field(default=100, ge=1, le=200)


class OutboxRetryAllOut(BaseModel):
    retried: int = 0
    skipped_conflict: int = 0
    event_ids: list[int] = Field(default_factory=list)

