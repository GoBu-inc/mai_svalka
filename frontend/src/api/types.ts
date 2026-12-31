/**
 * Базовые типы материалов, поиска, форума, UGC и параметров запросов.
 */

export type MaterialType =
  | "lecture"
  | "lab"
  | "homework"
  | "coursework"
  | "exam"
  | "test"
  | "report"
  | "other";

export type MaterialStatus = "ready" | "processing" | "failed";

export type MaterialSort = "relevance" | "created_at" | "score" | "downloads";
export type TeacherSort = "relevance" | "name" | "reviews" | "rating";
export type TreeSubjectSort = "name" | "materials";
export type TeacherMaterialSort = "created_at" | "score" | "downloads";
export type MaterialVoteValue = -1 | 0 | 1;

export interface MaterialVoteResult {
  material_id: number;
  score: number;
  user_vote: MaterialVoteValue;
}

export interface MaterialListItem {
  id: number;
  title: string;
  description?: string | null;
  teacher: string;
  discipline: string | null;
  type: MaterialType | string;
  tags: string[];
  score: number;
  created_at: string;
  institute: string;
  course: number | null;
  downloads: number;
  status: MaterialStatus | string;
  chunk_count?: number;
  source_kind?: string;
  page_count?: number | null;
  indexing_notice_code?: string | null;
  files_count?: number;
  is_folder?: boolean;
  primary_ext?: string | null;
  code_language?: string | null;
  semester?: number | null;
  format_badges?: string[];
}

export type MaterialCardItem = Pick<MaterialListItem, "id" | "title"> &
  Partial<Omit<MaterialListItem, "id" | "title">>;

export interface MaterialPage {
  items: MaterialListItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface SearchResponse extends MaterialPage {
  message?: string | null;
}

export interface MaterialFile {
  id: number;
  filename: string;
  download_filename?: string | null;
  ext?: string | null;
  size: number;
  mime_type: string;
  url: string;
  telegram_file_id?: string | null;
  preview_status?: string;
  preview_pages?: number;
  sanitization_status?: string;
  variant_label?: string | null;
  sort_order?: number;
  code_language?: string | null;
}

export interface Material {
  id: number;
  title: string;
  description: string | null;
  discipline: string | null;
  institute: string | null;
  course: number | null;
  semester: number | null;
  teacher: string | null;
  type: MaterialType | string | null;
  tags: string[];
  score: number;
  views: number;
  downloads: number;
  created_at: string;
  institute_id: number | null;
  subject_id: number | null;
  teacher_id: number | null;
  status: MaterialStatus | string;
  error_message: string | null;
  source_kind?: string;
  source_url?: string | null;
  page_count?: number | null;
  title_source?: string;
  vision_summary?: string | null;
  chunk_count?: number;
  indexing_notice_code?: string | null;
  indexing_notice?: string | null;
  updated_at: string | null;
  user_vote?: number;
  files: MaterialFile[];
}

export interface Stats {
  materials: number;
  teachers: number;
  teachers_with_profile: number;
  institutes: number;
  articles: number;
}

export interface AiTeacherRef {
  id: number;
  full_name: string;
  aliases: string[];
  department_code?: string | null;
}

export interface AiArticleRef {
  id: number;
  title: string;
  url: string;
}

export interface AiSourceItem {
  id: number;
  title: string;
  index?: number;
}

export interface AiContext {
  institute_id?: number | null;
  subject_id?: number | null;
  teacher_id?: number | null;
  material_type?: string | null;
}

export interface AiSearchResponse {
  answer: string;
  llm_provider: string | null;
  sources: string[];
  source_items?: AiSourceItem[];
  teachers: AiTeacherRef[];
  knowledge_articles: AiArticleRef[];
  applied_context?: AiContext;
  requested_context?: AiContext;
  context_fallback?: string;
  citations_valid?: number[];
  citations_stripped?: number[];
  censored?: boolean;
}

export interface AiStreamMetaEvent {
  sources: string[];
  source_items: AiSourceItem[];
  teachers: AiTeacherRef[];
  knowledge_articles: AiArticleRef[];
  applied_context: AiContext;
  requested_context: AiContext;
  context_fallback: string;
  cached: boolean;
}

export interface AiStreamDeltaEvent {
  text: string;
}

export interface AiStreamDoneEvent {
  answer: string;
  llm_provider: string | null;
  citations_valid: number[];
  citations_stripped: number[];
}

export interface AiStreamErrorEvent {
  message: string;
}

export interface AiStreamHandlers {
  onMeta?: (event: AiStreamMetaEvent) => void;
  onDelta?: (event: AiStreamDeltaEvent) => void;
  onDone?: (event: AiStreamDoneEvent) => void;
  onError?: (error: Error) => void;
}

export interface Post {
  id: number;
  content: string;
  created_at: string;
  moderation_status?: string;
}

export interface Thread {
  id: number;
  title: string;
  category: string;
  created_at: string;
  updated_at: string;
  posts: Post[];
  posts_count?: number;
  last_post_at?: string | null;
  moderation_status?: string;
}

export interface MaterialsQuery {
  q?: string;
  status?: string;
  type?: string;
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  no_subject?: boolean;
  page?: number;
  page_size?: number;
  course?: number | string | null;
  sort?: MaterialSort;
}

export interface SearchQuery {
  discipline?: string;
  type?: string;
  course?: number | string | null;
  institute?: string;
  semester?: number | string | null;
  teacher?: string;
  page?: number;
  page_size?: number;
}

export interface AiQuery {
  q: string;
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  teacher_id?: number | string | null;
  material_type?: string;
}

export interface CreateThreadInput {
  title: string;
  category: string;
  first_post: string;
}

export type UgcStatus = "pending" | "published" | "duplicate" | "rejected";

export interface UgcUploadResult {
  status: UgcStatus;
  material_id: number | null;
  files_saved: number;
  message: string;
  url?: string | null;
  page_count?: number | null;
  tags?: string[] | null;
}

export interface ReportSubmitOptions {
  signal?: AbortSignal;
}

export interface UploadOptions {
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
}

export interface UploadPrefs {
  institute_id: number | null;
  group_id: number | null;
  subject_id: number | null;
  skip_prompts: boolean;
}

export interface ReportSubmitResult {
  id: number;
  kind: string;
  category: string;
  status: string;
  message: string;
  auto_action?: Record<string, unknown> | null;
  attachment_key?: string | null;
}

export type AutocompleteKind = "institutes" | "subjects" | "teachers" | "groups";

export interface AutocompleteItem {
  id: number;
  label: string;
  extra: string;
}

export interface TeacherReviewInput {
  rating: number;
  text: string;
}

export * from "./types_knowledge";
