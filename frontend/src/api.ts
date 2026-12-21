/**
 * Типизированный слой API (MAI Aerospace UI).
 *
 * Все запросы идут через `request<T>()`:
 *  * `credentials: 'include'` — анонимная HttpOnly-cookie `anon_token`;
 *  * строгая проверка `res.ok` + разбор FastAPI `detail` (строка | массив Pydantic);
 *  * `AbortError` пробрасывается как есть (вызывающий код его игнорирует);
 *  * любая ветка ошибки — `ApiError(status, message)`, а не «тихий» JSON `{detail}`.
 *
 * Типы повторяют backend/app/schemas.py и backend/app/schemas_knowledge.py.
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
  /** Короткое описание (Фаза 7D-1); в старых ответах может отсутствовать. */
  description: string | null;
  teacher: string;
  /** Может быть `null` в БД (материал без дисциплины) — бэкенд отдаёт `null` с фазы 4.2. */
  discipline: string | null;
  type: MaterialType | string;
  tags: string[];
  score: number;
  created_at: string;
  institute: string;
  course: number | null;
  downloads: number;
  status: MaterialStatus | string;
  /** Число чанков RAG (Фаза 10, W2-03): 0 у `ready` = без текстового слоя. */
  chunk_count?: number;
  source_kind?: string;
  page_count?: number | null;
  indexing_notice_code?: string | null;
}

/** Минимум, который нужен `MaterialCard` (материалы преподавателя приходят без тегов/института). */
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
  /** Относительный URL вида `/api/materials/download/<key>`. */
  url: string;
  /** Статус предпросмотра WebP-страниц: `none` | `pending` | `ready` | `failed`. */
  preview_status?: string;
  preview_pages?: number;
}

export interface Material {
  id: number;
  title: string;
  /** P3-3: в БД эти поля могут быть NULL — бэкенд отдаёт `null`, а не 500. */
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

/** `GET /stats` — живые счётчики стенда (главная и дерево, P1-6). */
export interface Stats {
  materials: number;
  teachers: number;
  teachers_with_profile: number;
  institutes: number;
  articles: number;
}

export interface Institute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
}

export interface Subject {
  id: number;
  canonical_name: string;
  aliases: string[];
  department_id: number | null;
}

export interface TreeInstitute extends Institute {
  departments_count: number;
  subjects_count: number;
  teachers_count: number;
  materials_count: number;
}

// --- Дерево знаний и преподаватели (Фаза 4.2) -------------------------------

export interface TreeSubject {
  id: number;
  canonical_name: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  /** Преподаватели по материалам предмета (сейчас всегда 0 — у материалов нет teacher_id). */
  teachers_count: number;
  /** Преподаватели кафедры предмета — честный счётчик для карточки уровня 2. */
  department_teachers_count: number;
  materials_count: number;
}

export interface TreeTeacher {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  institute_number: number | null;
  teaching_style: string | null;
  strictness_score: number | null;
  reviews_count: number;
  materials_count: number;
  has_profile: boolean;
}

export interface TeacherListItem {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  institute_number: number | null;
  academic_degree: string | null;
  teaching_style: string | null;
  strictness_score: number | null;
  reviews_count: number;
  has_profile: boolean;
}

export interface TeacherListPage {
  items: TeacherListItem[];
  total: number;
  page: number;
  page_size: number;
}

/** Универсальная карточка преподавателя: каталог, дерево и карточка отдают разные наборы полей. */
export interface TeacherCardData {
  id: number;
  full_name: string;
  aliases?: string[];
  department_code?: string | null;
  institute_number?: number | null;
  academic_degree?: string | null;
  reviews_count?: number;
  has_profile?: boolean;
  materials_count?: number;
}

/** Лёгкая запись для выпадающих списков (`GET /directory/teachers`). */
export interface DirectoryTeacher {
  id: number;
  full_name: string;
  department_code: string | null;
  institute_id: number | null;
  institute_number: number | null;
}

export interface DirectoryTeachersPage {
  items: DirectoryTeacher[];
  total: number;
}

export interface MaterialTab {
  type: string;
  label: string;
  count: number;
}

export interface TeacherReview {
  id: number;
  source_url: string;
  raw_text: string;
  rating: number | null;
  review_date: string | null;
  created_at: string | null;
}

export interface TeacherCard {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  department_name: string | null;
  institute_id: number | null;
  institute_number: number | null;
  academic_degree: string | null;
  official_url: string | null;
  teaching_style: string | null;
  strictness_score: number | null;
  requirements_summary: string | null;
  exam_tips: string | null;
  reviews_count: number;
  reviews: TeacherReview[];
  tabs: MaterialTab[];
  materials_total: number;
  subject_id: number | null;
  profile_updated_at: string | null;
  /** Предметы кафедры и дисциплины материалов — чипсы под шапкой карточки. */
  subjects: string[];
}

export interface TeacherMaterialItem {
  id: number;
  title: string;
  type: string;
  type_label: string;
  discipline: string;
  course: number | null;
  semester: number | null;
  score: number;
  downloads?: number;
  created_at: string | null;
}

export interface TeacherMaterialsPage {
  items: TeacherMaterialItem[];
  total: number;
  page: number;
  page_size: number;
  tabs: MaterialTab[];
}

export interface AiTeacherRef {
  id: number;
  full_name: string;
  aliases: string[];
  /** Код кафедры (аддитивно с фазы 4.2) — чипс «Каф. 305» в ответе ИИ. */
  department_code?: string | null;
}

export interface AiArticleRef {
  id: number;
  title: string;
  url: string;
}

/** Источник ответа с id материала — ссылка на `/m/:id`. */
export interface AiSourceItem {
  id: number;
  title: string;
}

export interface AiContext {
  institute_id?: number | null;
  subject_id?: number | null;
  teacher_id?: number | null;
  material_type?: string | null;
}

/** `GET /search/ai`: `sources` (названия) + аддитивные `source_items` (с id). */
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
}

// --- Структура МАИ (Фаза 7A): институт → курс → группа → предмет --------------

/** `GET /structure/institutes` — институт реального расписания со счётчиками. */
export interface StructureInstitute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
  kind: string;
  /** И12 отсутствует в расписании — фронт его скрывает. */
  is_active_schedule: boolean;
  groups_count: number;
  courses: number[];
  subjects_count: number;
  teachers_count: number;
  materials_count: number;
}

/** Учебная группа (`М8О-202БВ-25`). */
export interface StudyGroup {
  id: number;
  code: string;
  institute_id: number | null;
  institute_number: number | null;
  course: number;
  group_no: string;
  level: string;
  form: string | null;
  enrollment_year: number | null;
  track_key: string;
}

export interface StudyGroupPage {
  items: StudyGroup[];
  total: number;
}

/** Преподаватель в контексте группы/предмета (с бейджами типов занятий). */
export interface GroupTeacherBrief {
  id: number;
  full_name: string;
  department_code: string | null;
  lesson_types: string[];
  reviews_count: number;
  has_profile: boolean;
}

export interface GroupSubjectItem {
  subject_id: number;
  canonical_name: string;
  lesson_types: string[];
  teachers_count: number;
  materials_count: number;
  teachers: GroupTeacherBrief[];
}

export interface GroupSubjectsResponse {
  group: StudyGroup;
  subjects: GroupSubjectItem[];
  teachers_total: number;
}

/** Преподаватель предмета в контексте группы (досье + кафедра). */
export interface SubjectTeacher extends GroupTeacherBrief {
  strictness_score: number | null;
  teaching_style: string | null;
  official_url: string | null;
  department_name: string | null;
  institute_number: number | null;
}

export interface MaterialBrief {
  id: number;
  title: string;
  description: string | null;
  type: string | null;
  course: number | null;
  semester: number | null;
  score: number;
  created_at: string | null;
  teacher_id: number | null;
}

export interface GroupSubjectDetail {
  group: StudyGroup;
  subject: { id: number; canonical_name: string; aliases: string[] };
  group_teachers: SubjectTeacher[];
  institute_teachers: SubjectTeacher[];
  relevant_materials: MaterialBrief[];
  other_materials_count: number;
  other_materials: MaterialBrief[];
}

// --- Анонимный профиль и избранное ------------------------------------------

export type FavoriteEntityType = "group" | "subject" | "teacher" | "material";

export interface FavoriteRef {
  entity_type: FavoriteEntityType | string;
  entity_id: number;
  created_at: string | null;
}

export interface ProfileInstitute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
}

/** `GET /me/profile` — анонимный профиль по cookie `anon_token`. */
export interface Profile {
  institute: ProfileInstitute | null;
  group: StudyGroup | null;
  course: number | null;
  favorites: FavoriteRef[];
}

export interface FavoriteTeacher {
  id: number;
  full_name: string;
  department_code: string | null;
  reviews_count: number;
  has_profile: boolean;
}

export interface FavoriteSubject {
  id: number;
  canonical_name: string;
}

/** `GET /me/favorites` — развёрнутые карточки избранного. */
export interface FavoritesPayload {
  groups: StudyGroup[];
  subjects: FavoriteSubject[];
  teachers: FavoriteTeacher[];
  materials: MaterialBrief[];
}

export interface FavoriteMutationResult {
  ok: boolean;
  created?: boolean | null;
  deleted?: boolean | null;
}

export interface StructureGroupsQuery {
  q?: string;
  institute_id?: number | string | null;
  course?: number | string | null;
  level?: string | null;
  limit?: number;
}

export interface Post {
  id: number;
  content: string;
  created_at: string;
  /** Пакет C: `pending` — сообщение скрыто до проверки админом. */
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
  /** Пакет C: `pending` — ветка скрыта до проверки админом. */
  moderation_status?: string;
}

export interface MaterialsQuery {
  q?: string;
  status?: string;
  type?: string;
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  /** Только материалы института без предмета (`subject_id IS NULL`). */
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

export interface SubjectQuery {
  q?: string;
  department_code?: string;
  /** Каскад: только предметы кафедр выбранного института (и его материалов). */
  institute_id?: number | string | null;
  /** Пакет F1: только предметы, по которым есть approved-материалы (фильтр библиотеки). */
  with_materials?: boolean;
  limit?: number;
  include_id?: number | string | null;
}

export interface DirectoryTeachersQuery {
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  q?: string;
  limit?: number;
}

export interface TeacherQuery {
  q?: string;
  department_code?: string;
  institute_number?: number | string | null;
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  has_profile?: boolean;
  subject?: string;
  sort?: TeacherSort;
  page?: number;
  page_size?: number;
}

export interface TreeSubjectTeachersQuery {
  institute_id?: number | string | null;
  page?: number;
  page_size?: number;
}

export interface TeacherMaterialsQuery {
  type?: string;
  subject_id?: number | string | null;
  sort?: TeacherMaterialSort;
  page?: number;
  page_size?: number;
}

export interface CreateThreadInput {
  title: string;
  category: string;
  first_post: string;
}

/** Ошибка API с HTTP-статусом (0 — сеть недоступна). */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Отмена запроса (AbortController) — не ошибка для UI. */
export function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

const API_PREFIX = "/api";

type QueryValue = string | number | boolean | null | undefined;

function toQuery(params: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (!text) continue;
    search.set(key, text);
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

async function extractDetail(res: Response): Promise<string> {
  const fallback = res.statusText?.trim() || `Ошибка ${res.status}`;
  try {
    const payload: unknown = await res.json();
    if (payload && typeof payload === "object" && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (Array.isArray(detail)) {
        const messages = detail
          .map((item) => {
            if (item && typeof item === "object" && "msg" in item) {
              return String((item as { msg: unknown }).msg);
            }
            return String(item);
          })
          .filter((message) => message.trim().length > 0);
        if (messages.length > 0) return messages.join("; ");
      }
    }
  } catch {
    // Ответ не JSON (например, HTML-страница) — остаётся текст статуса.
  }
  return fallback;
}

export interface RequestOptions extends Omit<RequestInit, "body"> {
  body?: BodyInit | null;
  /** Таймаут запроса в миллисекундах (по умолчанию 20 с, для `/search/ai` — 120 с). */
  timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 20_000;
const AI_TIMEOUT_MS = 120_000;
const GET_RETRY_DELAY_MS = 400;

function formatRateLimitMessage(res: Response, fallbackDetail: string): string {
  const retryAfterRaw = res.headers.get("Retry-After");
  if (retryAfterRaw) {
    const seconds = Number.parseInt(retryAfterRaw.trim(), 10);
    if (Number.isFinite(seconds) && seconds > 0) {
      return `Слишком много запросов, повторите через ${seconds} сек.`;
    }
  }
  return fallbackDetail || "Слишком много запросов, повторите чуть позже.";
}

function sleep(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Запрос отменён", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Запрос отменён", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function fetchApi(path: string, options: RequestOptions = {}): Promise<Response> {
  const { headers, timeoutMs = DEFAULT_TIMEOUT_MS, signal: externalSignal, ...rest } = options;
  const method = (rest.method ?? "GET").toUpperCase();
  const isIdempotentGet = method === "GET" || method === "HEAD";
  const maxAttempts = isIdempotentGet ? 2 : 1;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const controller = new AbortController();
    let timedOut = false;

    const onExternalAbort = () => controller.abort();
    if (externalSignal) {
      if (externalSignal.aborted) {
        throw new DOMException("Запрос отменён", "AbortError");
      }
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }

    const timer =
      timeoutMs > 0
        ? window.setTimeout(() => {
            timedOut = true;
            controller.abort();
          }, timeoutMs)
        : 0;

    let res: Response;
    try {
      res = await fetch(`${API_PREFIX}${path}`, {
        credentials: "include",
        ...rest,
        signal: controller.signal,
        headers: {
          Accept: "application/json",
          ...(headers as Record<string, string> | undefined),
        },
      });
    } catch (error) {
      if (timer) window.clearTimeout(timer);
      externalSignal?.removeEventListener("abort", onExternalAbort);

      if (timedOut) {
        if (attempt < maxAttempts) {
          await sleep(GET_RETRY_DELAY_MS, externalSignal);
          continue;
        }
        throw new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз.");
      }
      if (isAbortError(error)) throw error;
      if (attempt < maxAttempts) {
        await sleep(GET_RETRY_DELAY_MS, externalSignal);
        continue;
      }
      throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
    }

    if (timer) window.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);

    if (isIdempotentGet && attempt < maxAttempts && [502, 503, 504].includes(res.status)) {
      await sleep(GET_RETRY_DELAY_MS, externalSignal);
      continue;
    }

    if (!res.ok) {
      const detail = await extractDetail(res);
      if (res.status === 429) {
        throw new ApiError(429, formatRateLimitMessage(res, detail));
      }
      throw new ApiError(res.status, detail);
    }
    return res;
  }

  throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const res = await fetchApi(path, options);
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

/** Ответ списка + `X-Total-Count` из заголовка (пагинация `/tree/subjects/{id}/teachers`). */
async function requestWithTotal<T>(
  path: string,
  options: RequestOptions = {},
): Promise<{ data: T; total: number | null }> {
  const res = await fetchApi(path, options);
  const header = res.headers.get("X-Total-Count");
  const parsed = header === null ? Number.NaN : Number(header);
  const total = Number.isFinite(parsed) ? parsed : null;
  if (res.status === 204) {
    return { data: undefined as T, total };
  }
  return { data: (await res.json()) as T, total };
}

/** URL WebP-страницы быстрого предпросмотра файла (1-based номер страницы). */
export function getMaterialFilePreviewUrl(
  materialId: number,
  fileId: number,
  page: number,
): string {
  return `${API_PREFIX}/materials/${materialId}/files/${fileId}/preview/${page}`;
}

/** Добавляет `?download=true`, чтобы backend отдал файл как вложение (`attachment`). */
export function getDownloadUrl(fileUrl: string, forceDownload = true): string {
  if (!fileUrl) return fileUrl;
  if (!forceDownload) return fileUrl;

  const [base, hash] = fileUrl.split("#");
  if (/[?&]download=/.test(base)) {
    return fileUrl;
  }
  const separator = base.includes("?") ? "&" : "?";
  const url = `${base}${separator}download=true`;
  return hash ? `${url}#${hash}` : url;
}

// --- Материалы ---------------------------------------------------------------

/** Пакет E: `GET /materials` принимает `q` не длиннее 200 символов (иначе 422). */
export const MATERIALS_QUERY_MAX_LENGTH = 200;

export function getMaterials(params: MaterialsQuery = {}, signal?: AbortSignal): Promise<MaterialPage> {
  const query =
    typeof params.q === "string" && params.q.length > MATERIALS_QUERY_MAX_LENGTH
      ? { ...params, q: params.q.slice(0, MATERIALS_QUERY_MAX_LENGTH) }
      : params;
  return request<MaterialPage>(`/materials${toQuery({ ...query })}`, { signal });
}

export function searchMaterials(
  q: string,
  params: SearchQuery = {},
  signal?: AbortSignal,
): Promise<SearchResponse> {
  return request<SearchResponse>(`/search${toQuery({ q, ...params })}`, { signal });
}

export function getMaterial(id: number, signal?: AbortSignal): Promise<Material> {
  return request<Material>(`/materials/${id}`, { signal });
}

export function voteMaterial(
  materialId: number,
  value: MaterialVoteValue,
): Promise<MaterialVoteResult> {
  return request<MaterialVoteResult>(`/materials/${materialId}/vote`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
}

// Легаси-хелпер `uploadMaterial` (`POST /materials`) удалён: Фаза 24 (аудит P0-1)
// закрыла этот роут под `X-Admin-Token`. Публичная загрузка идёт только через
// `uploadUgcMaterial` (`POST /ugc/materials`, 5 слоёв защиты + карантин).

// --- UGC: безопасная загрузка, автодополнение и «больше не спрашивать» -------

/** Итог UGC-загрузки: карантин (`pending`), публикация, дубль или отказ. */
export type UgcStatus = "pending" | "published" | "duplicate" | "rejected";

export interface UgcUploadResult {
  status: UgcStatus;
  material_id: number | null;
  files_saved: number;
  message: string;
  /** Ссылка на материал (`/m/<id>`), в т.ч. на уже существующий при дубле. */
  url?: string;
  page_count?: number;
  tags?: string[];
}

export interface UploadOptions {
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
}

function extractDetailFromText(raw: string, status: number, statusText: string): string {
  const fallback = statusText?.trim() || `Ошибка ${status}`;
  if (!raw) return fallback;
  try {
    const payload: unknown = JSON.parse(raw);
    if (payload && typeof payload === "object" && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (Array.isArray(detail)) {
        const messages = detail
          .map((item) => {
            if (item && typeof item === "object" && "msg" in item) {
              return String((item as { msg: unknown }).msg);
            }
            return String(item);
          })
          .filter((message) => message.trim().length > 0);
        if (messages.length > 0) return messages.join("; ");
      }
    }
  } catch {
    // Ответ не JSON — оставляем fallback.
  }
  return fallback;
}

export function uploadUgcMaterial(
  formData: FormData,
  options: UploadOptions = {},
): Promise<UgcUploadResult> {
  // Единый безопасный пайплайн: 5 слоёв защиты и карантинная модерация.
  // W4-01 (P1-31): XHR ради честного прогресса отправки (`upload.onprogress`).
  return new Promise<UgcUploadResult>((resolve, reject) => {
    if (options.signal?.aborted) {
      const abortErr = new DOMException("Загрузка отменена", "AbortError");
      reject(abortErr);
      return;
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_PREFIX}/ugc/materials`, true);
    xhr.withCredentials = true;
    xhr.setRequestHeader("Accept", "application/json");

    const onAbort = () => {
      xhr.abort();
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });

    const cleanup = () => {
      options.signal?.removeEventListener("abort", onAbort);
    };

    xhr.upload.onprogress = (event: ProgressEvent<EventTarget>) => {
      if (!options.onProgress) return;
      if (event.lengthComputable && event.total > 0) {
        const pct = Math.min(100, Math.max(0, Math.round((event.loaded / event.total) * 100)));
        options.onProgress(pct);
      }
    };

    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as UgcUploadResult);
        } catch {
          reject(new ApiError(xhr.status, "Некорректный ответ сервера при загрузке"));
        }
        return;
      }
      reject(new ApiError(xhr.status, extractDetailFromText(xhr.responseText, xhr.status, xhr.statusText)));
    };

    xhr.onerror = () => {
      cleanup();
      reject(new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова."));
    };

    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Загрузка отменена", "AbortError"));
    };

    xhr.send(formData);
  });
}

export interface UploadPrefs {
  institute_id: number | null;
  group_id: number | null;
  subject_id: number | null;
  skip_prompts: boolean;
}

export function getUploadPrefs(signal?: AbortSignal): Promise<UploadPrefs> {
  return request<UploadPrefs>("/me/upload-prefs", { signal });
}

export function saveUploadPrefs(prefs: Partial<UploadPrefs>): Promise<UploadPrefs> {
  return request<UploadPrefs>("/me/upload-prefs", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(prefs),
  });
}

export function resetUploadPrefs(): Promise<{ status: string }> {
  return request<{ status: string }>("/me/upload-prefs", { method: "DELETE" });
}

// --- Жалобы и баг-репорты (Фаза 16) -----------------------------------------

export interface ReportSubmitResult {
  id: number;
  kind: string;
  category: string;
  /** open | auto_fixed | auto_quarantined | resolved | dismissed */
  status: string;
  message: string;
  auto_action?: Record<string, unknown> | null;
  attachment_key?: string | null;
}

/** `POST /reports`: multipart/form-data (kind, category, description, page_url, client_meta, attachment). */
export function submitReport(formData: FormData): Promise<ReportSubmitResult> {
  return request<ReportSubmitResult>("/reports", { method: "POST", body: formData });
}

export type AutocompleteKind = "institutes" | "subjects" | "teachers" | "groups";

export interface AutocompleteItem {
  id: number;
  label: string;
  extra: string;
}

export function getAutocomplete(
  kind: AutocompleteKind,
  q: string,
  limit = 8,
  signal?: AbortSignal,
): Promise<{ items: AutocompleteItem[] }> {
  return request<{ items: AutocompleteItem[] }>(
    `/autocomplete${toQuery({ kind, q, limit })}`,
    { signal },
  );
}

// --- ИИ-поиск ---------------------------------------------------------------

export function askAi(params: AiQuery, signal?: AbortSignal): Promise<AiSearchResponse> {
  return request<AiSearchResponse>(`/search/ai${toQuery({ ...params })}`, {
    signal,
    timeoutMs: AI_TIMEOUT_MS,
  });
}

// --- Справочники ------------------------------------------------------------

/** Живые счётчики стенда (`GET /stats`): источники цифр на главной и в дереве. */
export function getStats(signal?: AbortSignal): Promise<Stats> {
  return request<Stats>("/stats", { signal });
}

export function getInstitutes(signal?: AbortSignal): Promise<Institute[]> {
  return request<Institute[]>("/directory/institutes", { signal });
}

export function getSubjects(params: SubjectQuery = {}, signal?: AbortSignal): Promise<Subject[]> {
  return request<Subject[]>(`/directory/subjects${toQuery({ ...params })}`, { signal });
}

/** Предметы + `X-Total-Count` из заголовка (для серверного поиска без `limit: 3000`). */
export function getSubjectsPage(
  params: SubjectQuery = {},
  signal?: AbortSignal,
): Promise<{ items: Subject[]; total: number | null }> {
  return requestWithTotal<Subject[]>(`/directory/subjects${toQuery({ ...params })}`, {
    signal,
  }).then(({ data, total }) => ({ items: data, total }));
}

/** Все преподаватели А–Я для выпадающих списков (`total` — для подписи «Любой (237)»). */
export function getDirectoryTeachers(
  params: DirectoryTeachersQuery = {},
  signal?: AbortSignal,
): Promise<DirectoryTeachersPage> {
  return request<DirectoryTeachersPage>(`/directory/teachers${toQuery({ ...params })}`, { signal });
}

export function getTreeInstitutes(signal?: AbortSignal): Promise<TreeInstitute[]> {
  return request<TreeInstitute[]>("/tree/institutes", { signal });
}

export function getTreeSubjects(
  instituteId: number | string,
  signal?: AbortSignal,
  params: { q?: string; sort?: TreeSubjectSort } = {},
): Promise<TreeSubject[]> {
  return request<TreeSubject[]>(
    `/tree/institutes/${instituteId}/subjects${toQuery({ ...params })}`,
    { signal },
  );
}

/** Список преподавателей предмета + `total` из `X-Total-Count` (пагинация). */
export function getTreeSubjectTeachers(
  subjectId: number | string,
  params: TreeSubjectTeachersQuery = {},
  signal?: AbortSignal,
): Promise<{ items: TreeTeacher[]; total: number | null }> {
  return requestWithTotal<TreeTeacher[]>(
    `/tree/subjects/${subjectId}/teachers${toQuery({ ...params })}`,
    { signal },
  ).then(({ data, total }) => ({ items: data, total }));
}

export function getTeacherCard(
  id: number | string,
  params: { subject_id?: number | string | null } = {},
  signal?: AbortSignal,
): Promise<TeacherCard> {
  return request<TeacherCard>(`/tree/teachers/${id}/card${toQuery({ ...params })}`, { signal });
}

export function getTeacherMaterials(
  id: number | string,
  params: TeacherMaterialsQuery = {},
  signal?: AbortSignal,
): Promise<TeacherMaterialsPage> {
  return request<TeacherMaterialsPage>(
    `/tree/teachers/${id}/materials${toQuery({ ...params })}`,
    { signal },
  );
}

// --- Преподаватели ----------------------------------------------------------

export function getTeacherList(
  params: TeacherQuery = {},
  signal?: AbortSignal,
): Promise<TeacherListPage> {
  return request<TeacherListPage>(`/teachers${toQuery({ ...params })}`, { signal });
}

/** Пакет G: новый отзыв о преподавателе (паритет с ботом из Пакета F2). */
export interface TeacherReviewInput {
  /** Оценка 1…5. */
  rating: number;
  /** Текст отзыва: 5…2000 символов (backend дополнительно цензурирует и маскирует контакты). */
  text: string;
}

export function createTeacherReview(
  teacherId: number | string,
  data: TeacherReviewInput,
): Promise<TeacherReview> {
  return request<TeacherReview>(`/teachers/${teacherId}/reviews`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rating: data.rating, text: data.text }),
  });
}

// --- Форум ------------------------------------------------------------------

export function getThreads(category?: string, signal?: AbortSignal): Promise<Thread[]> {
  const query = category ? `?category=${encodeURIComponent(category)}` : "";
  return request<Thread[]>(`/threads${query}`, { signal });
}

export function getThread(id: number, signal?: AbortSignal): Promise<Thread> {
  return request<Thread>(`/threads/${id}`, { signal });
}

export function createThread(data: CreateThreadInput): Promise<Thread> {
  return request<Thread>("/threads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function createPost(threadId: number, content: string): Promise<Post> {
  return request<Post>(`/threads/${threadId}/posts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
}

// --- Структура МАИ (Фаза 7A) -------------------------------------------------

/** Институты реального расписания (И12 отдаётся с `is_active_schedule=false`). */
export function getStructureInstitutes(signal?: AbortSignal): Promise<StructureInstitute[]> {
  return request<StructureInstitute[]>("/structure/institutes", { signal });
}

/** Поиск/список групп по институту, курсу, ступени и подстроке шифра. */
export function getStructureGroups(
  params: StructureGroupsQuery = {},
  signal?: AbortSignal,
): Promise<StudyGroupPage> {
  return request<StudyGroupPage>(`/structure/groups${toQuery({ ...params })}`, { signal });
}

/** Предметы конкретной группы: типы занятий, преподаватели, материалы. */
export function getGroupSubjects(
  groupId: number | string,
  signal?: AbortSignal,
): Promise<GroupSubjectsResponse> {
  return request<GroupSubjectsResponse>(`/structure/groups/${groupId}/subjects`, { signal });
}

/** Экран предмета в контексте группы: преподаватели, материалы, спойлеры. */
export function getGroupSubject(
  groupId: number | string,
  subjectId: number | string,
  signal?: AbortSignal,
): Promise<GroupSubjectDetail> {
  return request<GroupSubjectDetail>(
    `/structure/groups/${groupId}/subjects/${subjectId}`,
    { signal },
  );
}

// --- Анонимный профиль и избранное ------------------------------------------

/** Текущий профиль по cookie `anon_token` (институт, группа, курс, избранное). */
export function getMyProfile(signal?: AbortSignal): Promise<Profile> {
  return request<Profile>("/me/profile", { signal });
}

/** Синхронизация сессии Telegram Mini App с общим `anon_token` Telegram-бота (W4-05). */
export function authTelegramWebApp(
  initData: string,
  signal?: AbortSignal,
): Promise<{ ok: boolean; synced: boolean }> {
  return request<{ ok: boolean; synced: boolean }>("/auth/telegram-webapp", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ init_data: initData }),
    signal,
  });
}

/** Сохранить группу (институт и курс подтянутся на бэкенде). */
export function saveProfileGroup(groupId: number): Promise<Profile> {
  return request<Profile>("/me/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group_id: groupId }),
  });
}

/** Сохранить профиль вручную: институт + курс (без группы). */
export function saveProfileManual(instituteId: number, course: number): Promise<Profile> {
  return request<Profile>("/me/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ institute_id: instituteId, course }),
  });
}

/** Сбросить профиль (избранное не затрагивается). */
export function resetProfileRemote(): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>("/me/profile", { method: "DELETE" });
}

export function getFavorites(signal?: AbortSignal): Promise<FavoritesPayload> {
  return request<FavoritesPayload>("/me/favorites", { signal });
}

export function addFavorite(
  entityType: FavoriteEntityType,
  entityId: number,
): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>("/me/favorites", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entity_type: entityType, entity_id: entityId }),
  });
}

export function removeFavorite(
  entityType: FavoriteEntityType,
  entityId: number,
): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>(
    `/me/favorites/${entityType}/${entityId}`,
    { method: "DELETE" },
  );
}

