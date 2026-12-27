/** Типы ответов и payload-ов закрытой веб-админки `/admin` (Трек B.5). */

export interface AdminLlmBudget {
  date: string;
  text_calls: number;
  vision_calls: number;
  yuan: number;
  prompt_tokens: number;
  completion_tokens: number;
  prompt_cache_hit_tokens: number;
  live_calls: number;
  live_prompt_tokens: number;
  live_prompt_cache_hit_tokens: number;
  live_completion_tokens: number;
  live_yuan: number;
  max_text_calls_per_day: number;
  max_vision_calls_per_day: number;
  max_daily_yuan: number;
  cache_hit_rate: number;
  blocked: boolean;
  block_reason: string | null;
}

export interface AdminOverview {
  pending_moderation: number;
  open_reports: number;
  outbox_pending: number;
  outbox_claimed: number;
  outbox_dead: number;
  takedown_hashes_total: number;
  llm_budget: AdminLlmBudget;
}

export type ModerationStatus = "pending" | "approved" | "rejected";

export interface ModerationFile {
  id: number;
  filename: string;
  size: number;
}

export interface ModerationQueueItem {
  id: number;
  title: string;
  description: string;
  discipline: string;
  institute: string;
  teacher: string;
  type: string;
  course: number | null;
  tags: string[];
  uploader_kind: string;
  moderation_status: ModerationStatus;
  moderation_note: string | null;
  created_at: string | null;
  size: number;
  files: ModerationFile[];
  url: string;
}

export interface ModerationCount {
  pending: number;
  approved: number;
  rejected: number;
}

export interface ModerationApproveResponse {
  status: "approved";
  material_id: number;
  url: string;
}

export interface ModerationRejectResponse {
  status: "rejected";
  material_id: number;
  removed_objects: number;
  removed_aux_objects: number;
  reason: string;
}

export type ReportKind = "material_report" | "bug_report";
export type ReportStatus = "open" | "auto_fixed" | "auto_quarantined" | "resolved" | "dismissed";

export interface AdminReport {
  id: number;
  kind: ReportKind;
  material_id: number | null;
  material_title: string | null;
  category: string;
  description: string;
  page_url: string | null;
  client_meta: Record<string, unknown> | null;
  attachment_key: string | null;
  reporter_key: string | null;
  status: ReportStatus;
  resolution_note: string | null;
  auto_action_log: Record<string, unknown> | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ReportResolvePayload {
  status: "resolved" | "dismissed";
  resolution_note: string;
  restore_material: boolean;
  delete_material: boolean;
  quarantine_material: boolean;
  add_to_takedown_hashes: boolean;
}

export type OutboxStatus = "pending" | "claimed" | "done" | "dead";
export type OutboxFilterStatus = "all" | OutboxStatus;

export interface OutboxEvent {
  id: number;
  event_type: string;
  status: OutboxStatus;
  attempts: number;
  max_attempts: number;
  dedup_key: string | null;
  last_error: string | null;
  payload: Record<string, unknown>;
  available_at: string | null;
  claimed_at: string | null;
  locked_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface OutboxListResponse {
  counts_by_status: Record<string, number>;
  items: OutboxEvent[];
  total: number;
}

export interface OutboxRetryAllResponse {
  retried: number;
  skipped_conflict: number;
  event_ids: number[];
}

export interface TakedownHashItem {
  id: number;
  sha256: string | null;
  dhash: string | null;
  reason: string;
  source_report_id: number | null;
  source_material_id: number | null;
  original_filename: string | null;
  added_by: string;
  created_at: string;
}

export interface TakedownHashListResponse {
  items: TakedownHashItem[];
  total: number;
}

export interface TakedownHashCreatePayload {
  sha256?: string | null;
  dhash?: string | null;
  material_id?: number | null;
  reason: string;
  source_report_id?: number | null;
  original_filename?: string | null;
  added_by?: string;
}

export interface TakedownHashCreateResponse {
  id: number | null;
  item: TakedownHashItem | null;
  items: TakedownHashItem[];
  added: number;
}

export interface TakedownHashDeleteResponse {
  deleted: boolean;
  id: number;
}

export interface MaterialTakedownPayload {
  reason: string;
  source_report_id?: number | null;
  added_by?: string;
}

export interface MaterialTakedownResponse {
  material_id: number;
  moderation_status: string;
  added_hashes: number;
  enqueued_deletes: number;
  reason: string;
  hashes: TakedownHashItem[];
}

export interface ScraperHealthDetails {
  ok?: boolean;
  db?: boolean;
  started_at?: string | null;
  last_tick?: string | null;
  last_error?: string | null;
  sources_active?: number;
  tg_sources_active?: number;
  queue_pending?: number;
  teachers?: number;
  last_tg_sync_at?: string | null;
  last_full_sync_at?: string | null;
  last_full_sync_status?: string | null;
  last_autoheal_fast_at?: string | null;
  last_autoheal_deep_at?: string | null;
  last_discovery_at?: string | null;
  last_discovery_status?: string | null;
  web_discovery_cooldown_until?: string | null;
  pipeline_held?: boolean;
  telegram_held?: boolean;
  pipeline_lock_age_sec?: number | null;
  telegram_lock_age_sec?: number | null;
}

export interface ScraperHealthResponse {
  scraper: string;
  details?: ScraperHealthDetails | null;
  error?: string | null;
}

export interface ScraperAlertsStatus {
  outbox_pending: number;
  outbox_dead: number;
  llm_budget_blocked: boolean;
  llm_budget_reason: string | null;
  scraper_ok: boolean;
  scraper_error: string | null;
  pipeline_lock_age_sec: number | null;
  telegram_lock_age_sec: number | null;
}

export interface ScraperSource {
  id: number;
  name: string;
  base_url: string;
  source_type: string;
  adapter_name: string;
  crawl_interval_hours: number;
  max_pages: number;
  is_active: boolean;
  last_crawled_at: string | null;
  last_status: string | null;
  last_error: string | null;
  run_requested_at: string | null;
  chat_ref?: string | null;
  tg_chat_id?: number | null;
  default_institute_id?: number | null;
  default_subject_id?: number | null;
  last_sync_at?: string | null;
  display_title?: string | null;
  tg_username?: string | null;
  tg_topic_id?: number | null;
  tg_link?: string | null;
  items_collected?: number;
  materials_published?: number;
}

export interface ScraperRun {
  id: number;
  source_id: number;
  trigger: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  pages_scanned: number;
  pages_changed: number;
  items_created: number;
  items_skipped: number;
  error_summary: string | null;
}

export interface ScraperSourceRunResponse {
  queued: boolean;
  source_id: number;
}

export interface AddTgSourceResponse {
  ok: boolean;
  kind: string;
  value: string;
  file: string;
  added: boolean;
  queued: boolean;
  message: string;
}

export interface AddSiteSourceResponse {
  ok: boolean;
  kind: string;
  value: string;
  source_id: number;
  adapter?: string | null;
  added: boolean;
  queued: boolean;
  message: string;
}

export type RepoProvider = "github" | "gitlab";

export interface TrackedRepository {
  id: number;
  source_id: number;
  provider: RepoProvider;
  full_name: string;
  html_url: string;
  default_branch: string | null;
  last_commit_sha: string | null;
  last_status: string | null;
  last_error: string | null;
  files_total: number;
  files_ingested: number;
  pending_files_count: number;
  materials_published: number;
  institute_number: number | null;
  is_seed: boolean;
  is_active: boolean;
  last_crawled_at: string | null;
}

export interface TrackedRepoListResponse {
  items: TrackedRepository[];
  total: number;
  counts: Record<string, number>;
}

export interface TrackedRepoUpdatePayload {
  is_active?: boolean;
  reset_status?: boolean;
}

export interface AddRepoResponse {
  ok: boolean;
  provider: RepoProvider;
  full_name: string;
  repository: TrackedRepository;
  added: boolean;
  queued: boolean;
  message: string;
}

export interface RepoRunResponse {
  queued: boolean;
  repo_id: number;
  provider: string;
  full_name: string;
}

export type DiscoveredSourceType =
  | "telegram"
  | "github"
  | "gitlab"
  | "website"
  | "cloud_folder";
export type DiscoveredStatus = "candidate" | "approved" | "rejected";

export interface DiscoveredSourceItem {
  id: number;
  source_type: string;
  identifier: string;
  title: string | null;
  url: string | null;
  discovered_from: string | null;
  preview_meta: Record<string, unknown>;
  score: number;
  status: string;
  created_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
}

export interface DiscoveredPageResponse {
  items: DiscoveredSourceItem[];
  total: number;
  counts_by_status: Record<string, number>;
}

export interface DiscoveredApproveResponse {
  source: DiscoveredSourceItem;
  registered: Record<string, unknown>;
}

export interface DiscoveredSummary {
  new_candidates: number;
  total_candidates: number;
  auto_approved: number;
  auto_rejected: number;
  hours: number;
}

export type TgDialogKind = "channel" | "megagroup" | "group";

export interface TgDialogCandidate {
  id: number;
  tg_chat_id: number;
  topic_id: number;
  title: string;
  topic_title: string | null;
  kind: TgDialogKind;
  tg_username: string | null;
  tg_link: string | null;
  participants_count: number;
  is_forum: boolean;
  is_enabled: boolean;
  source_id: number | null;
  synced_at: string | null;
}

export interface TgDialogListResponse {
  items: TgDialogCandidate[];
  total: number;
  last_synced_at: string | null;
  refresh_queued: boolean;
}

export interface TgDialogEnablePayload {
  dialog_ids: number[];
  default_institute_id?: number | null;
  trigger_sync?: boolean;
}

export interface TgDialogEnableResponse {
  ok: boolean;
  enabled: number;
  queued: number;
  source_ids: number[];
}

export interface TgDialogDisableResponse {
  ok: boolean;
  disabled: number;
}

export interface OkResponse {
  ok: boolean;
}
