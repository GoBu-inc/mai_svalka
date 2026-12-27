/**
 * API-клиент закрытой веб-админки `/admin` (Трек B.5).
 *
 * Токен хранится строго в `sessionStorage` (`sd_admin_token`), передаётся
 * исключительно в заголовке `X-Admin-Token` и никогда не попадает в
 * `localStorage`, URL/query string или логи.
 */
import { API_PREFIX, ApiError, DEFAULT_TIMEOUT_MS, extractDetail, isAbortError, toQuery } from "./client";
import type {
  AddRepoResponse,
  AddSiteSourceResponse,
  AddTgSourceResponse,
  AdminOverview,
  AdminReport,
  DiscoveredApproveResponse,
  DiscoveredPageResponse,
  DiscoveredSourceItem,
  DiscoveredSummary,
  MaterialTakedownPayload,
  MaterialTakedownResponse,
  ModerationApproveResponse,
  ModerationCount,
  ModerationQueueItem,
  ModerationRejectResponse,
  ModerationStatus,
  OkResponse,
  OutboxEvent,
  OutboxFilterStatus,
  OutboxListResponse,
  OutboxRetryAllResponse,
  RepoRunResponse,
  ReportKind,
  ReportResolvePayload,
  ReportStatus,
  ScraperAlertsStatus,
  ScraperHealthResponse,
  ScraperRun,
  ScraperSource,
  ScraperSourceRunResponse,
  TakedownHashCreatePayload,
  TakedownHashCreateResponse,
  TakedownHashDeleteResponse,
  TakedownHashListResponse,
  TgDialogDisableResponse,
  TgDialogEnablePayload,
  TgDialogEnableResponse,
  TgDialogListResponse,
  TrackedRepoListResponse,
  TrackedRepoUpdatePayload,
  TrackedRepository,
} from "./types_admin";

export * from "./types_admin";

export const ADMIN_TOKEN_STORAGE_KEY = "sd_admin_token";

export class AdminAuthError extends ApiError {
  constructor(status: number, message: string) {
    super(status, message);
    this.name = "AdminAuthError";
  }
}

export function getAdminToken(): string {
  try {
    return (window.sessionStorage.getItem(ADMIN_TOKEN_STORAGE_KEY) ?? "").trim();
  } catch {
    return "";
  }
}

export function setAdminToken(token: string): void {
  const cleaned = token.trim();
  try {
    if (cleaned) {
      window.sessionStorage.setItem(ADMIN_TOKEN_STORAGE_KEY, cleaned);
    } else {
      window.sessionStorage.removeItem(ADMIN_TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ограниченный контекст браузера — токен не сохраняем.
  }
}

export function clearAdminToken(): void {
  try {
    window.sessionStorage.removeItem(ADMIN_TOKEN_STORAGE_KEY);
  } catch {
    // Игнорируем ошибку доступа к storage.
  }
}

interface AdminFetchOptions extends Omit<RequestInit, "body"> {
  body?: BodyInit | null;
  timeoutMs?: number;
  tokenOverride?: string;
}

export async function adminFetch<T>(path: string, options: AdminFetchOptions = {}): Promise<T> {
  const {
    headers,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal: externalSignal,
    tokenOverride,
    ...rest
  } = options;
  const token = (tokenOverride ?? getAdminToken()).trim();
  if (!token) {
    clearAdminToken();
    throw new AdminAuthError(401, "Требуется токен администратора.");
  }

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
    const reqHeaders = new Headers(headers);
    if (!reqHeaders.has("Accept")) {
      reqHeaders.set("Accept", "application/json");
    }
    reqHeaders.set("X-Admin-Token", token);
    res = await fetch(`${API_PREFIX}${path}`, {
      credentials: "include",
      ...rest,
      signal: controller.signal,
      headers: reqHeaders,
    });
  } catch (error) {
    if (timer) window.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
    if (timedOut) {
      throw new ApiError(408, "Превышено время ожидания ответа сервера.");
    }
    if (isAbortError(error)) throw error;
    throw new ApiError(0, "Не удалось связаться с сервером.");
  }

  if (timer) window.clearTimeout(timer);
  externalSignal?.removeEventListener("abort", onExternalAbort);

  if (res.status === 401 || res.status === 403) {
    clearAdminToken();
    const detail = await extractDetail(res);
    throw new AdminAuthError(res.status, detail || "Неверный или просроченный токен администратора.");
  }
  if (!res.ok) {
    throw new ApiError(res.status, await extractDetail(res));
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function fetchAdminFileBlob(
  fileId: number,
  options: { inline?: boolean; timeoutMs?: number } = {},
): Promise<{ blob: Blob; contentType: string }> {
  const token = getAdminToken();
  if (!token) {
    clearAdminToken();
    throw new AdminAuthError(401, "Требуется токен администратора.");
  }
  const timeoutMs = options.timeoutMs ?? 60_000;
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  let res: Response;
  try {
    const qs = options.inline ? "?inline=1" : "";
    res = await fetch(`${API_PREFIX}/materials/files/${fileId}/download${qs}`, {
      credentials: "include",
      signal: controller.signal,
      headers: { "X-Admin-Token": token },
    });
  } catch (error) {
    window.clearTimeout(timer);
    if (timedOut) {
      throw new ApiError(408, "Превышено время ожидания загрузки файла.");
    }
    if (isAbortError(error)) throw error;
    throw new ApiError(0, "Не удалось загрузить файл с сервера.");
  }
  window.clearTimeout(timer);

  if (res.status === 401 || res.status === 403) {
    clearAdminToken();
    const detail = await extractDetail(res);
    throw new AdminAuthError(res.status, detail || "Неверный или просроченный токен администратора.");
  }
  if (!res.ok) {
    throw new ApiError(res.status, await extractDetail(res));
  }
  const blob = await res.blob();
  const contentType = res.headers.get("Content-Type") ?? blob.type ?? "application/octet-stream";
  return { blob, contentType };
}

export function fetchAdminOverview(tokenOverride?: string, signal?: AbortSignal): Promise<AdminOverview> {
  return adminFetch<AdminOverview>("/admin/overview", { tokenOverride, signal });
}

export function fetchModerationQueue(
  status: ModerationStatus = "pending",
  limit = 25,
  offset = 0,
  signal?: AbortSignal,
): Promise<ModerationQueueItem[]> {
  return adminFetch<ModerationQueueItem[]>(
    `/moderation/queue${toQuery({ status, limit, offset })}`,
    { signal },
  );
}

export function fetchModerationCount(signal?: AbortSignal): Promise<ModerationCount> {
  return adminFetch<ModerationCount>("/moderation/count", { signal });
}

export function approveModerationMaterial(
  materialId: number,
  note: string,
): Promise<ModerationApproveResponse> {
  const form = new FormData();
  form.set("note", note);
  return adminFetch<ModerationApproveResponse>(`/moderation/${materialId}/approve`, {
    method: "POST",
    body: form,
  });
}

export function rejectModerationMaterial(
  materialId: number,
  reason: string,
): Promise<ModerationRejectResponse> {
  const form = new FormData();
  form.set("reason", reason);
  return adminFetch<ModerationRejectResponse>(`/moderation/${materialId}/reject`, {
    method: "POST",
    body: form,
  });
}

export function fetchAdminReports(
  params: { status?: ReportStatus | ""; kind?: ReportKind | ""; limit?: number },
  signal?: AbortSignal,
): Promise<AdminReport[]> {
  return adminFetch<AdminReport[]>(
    `/reports${toQuery({ status: params.status || undefined, kind: params.kind || undefined, limit: params.limit ?? 100 })}`,
    { signal },
  );
}

export function resolveAdminReport(
  reportId: number,
  payload: ReportResolvePayload,
): Promise<AdminReport> {
  return adminFetch<AdminReport>(`/reports/${reportId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchAdminOutbox(
  params: { status?: OutboxFilterStatus; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<OutboxListResponse> {
  return adminFetch<OutboxListResponse>(
    `/admin/outbox${toQuery({ status: params.status ?? "dead", limit: params.limit ?? 50, offset: params.offset ?? 0 })}`,
    { signal },
  );
}

export function retryOutboxEvent(eventId: number): Promise<OutboxEvent> {
  return adminFetch<OutboxEvent>(`/admin/outbox/${eventId}/retry`, { method: "POST" });
}

export function retryAllDeadOutbox(limit = 100): Promise<OutboxRetryAllResponse> {
  return adminFetch<OutboxRetryAllResponse>("/admin/outbox/retry-all-dead", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ limit }),
  });
}

export function fetchTakedownHashes(
  params: { q?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<TakedownHashListResponse> {
  return adminFetch<TakedownHashListResponse>(
    `/admin/takedown-hashes${toQuery({ q: params.q || undefined, limit: params.limit ?? 25, offset: params.offset ?? 0 })}`,
    { signal },
  );
}

export function createTakedownHash(
  payload: TakedownHashCreatePayload,
): Promise<TakedownHashCreateResponse> {
  return adminFetch<TakedownHashCreateResponse>("/admin/takedown-hashes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function deleteTakedownHash(id: number): Promise<TakedownHashDeleteResponse> {
  return adminFetch<TakedownHashDeleteResponse>(`/admin/takedown-hashes/${id}`, {
    method: "DELETE",
  });
}

export function takedownMaterial(
  materialId: number,
  payload: MaterialTakedownPayload,
): Promise<MaterialTakedownResponse> {
  return adminFetch<MaterialTakedownResponse>(`/admin/materials/${materialId}/takedown`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchScraperHealth(signal?: AbortSignal): Promise<ScraperHealthResponse> {
  return adminFetch<ScraperHealthResponse>("/scraper/health", { signal });
}

export function fetchScraperAlertsStatus(signal?: AbortSignal): Promise<ScraperAlertsStatus> {
  return adminFetch<ScraperAlertsStatus>("/scraper/alerts-status", { signal });
}

export function fetchScraperSources(signal?: AbortSignal): Promise<ScraperSource[]> {
  return adminFetch<ScraperSource[]>("/scraper/sources", { signal });
}

export function fetchScraperRuns(limit = 25, signal?: AbortSignal): Promise<ScraperRun[]> {
  return adminFetch<ScraperRun[]>(`/scraper/runs${toQuery({ limit })}`, { signal });
}

export function fetchDiscoveredSummary(hours = 24, signal?: AbortSignal): Promise<DiscoveredSummary> {
  return adminFetch<DiscoveredSummary>(`/scraper/discovered/summary${toQuery({ hours })}`, {
    signal,
  });
}

export function triggerScraperSourceRun(sourceId: number): Promise<ScraperSourceRunResponse> {
  return adminFetch<ScraperSourceRunResponse>(`/scraper/sources/${sourceId}/run`, {
    method: "POST",
  });
}

export function toggleScraperSourceActive(
  sourceId: number,
  isActive: boolean,
): Promise<ScraperSource> {
  return adminFetch<ScraperSource>(`/scraper/sources/${sourceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_active: isActive }),
  });
}

export function addSiteSource(value: string): Promise<AddSiteSourceResponse> {
  return adminFetch<AddSiteSourceResponse>("/scraper/sources/add-site", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
}

export function addTgSource(value: string): Promise<AddTgSourceResponse> {
  return adminFetch<AddTgSourceResponse>("/scraper/sources/add-tg", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
}

export function fetchRepositories(
  params: {
    provider?: "all" | "github" | "gitlab";
    status?: "all" | "active" | "paused" | "error" | "pending";
    q?: string;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<TrackedRepoListResponse> {
  return adminFetch<TrackedRepoListResponse>(
    `/scraper/repositories${toQuery({
      provider: params.provider ?? "all",
      status: params.status ?? "all",
      q: params.q || undefined,
      limit: params.limit ?? 50,
      offset: params.offset ?? 0,
    })}`,
    { signal },
  );
}

export function addRepository(value: string): Promise<AddRepoResponse> {
  return adminFetch<AddRepoResponse>("/scraper/repositories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
}

export function updateRepository(
  repoId: number,
  payload: TrackedRepoUpdatePayload,
): Promise<TrackedRepository> {
  return adminFetch<TrackedRepository>(`/scraper/repositories/${repoId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function runRepository(repoId: number): Promise<RepoRunResponse> {
  return adminFetch<RepoRunResponse>(`/scraper/repositories/${repoId}/run`, {
    method: "POST",
  });
}

export function fetchDiscoveredPage(
  params: {
    status?: string;
    source_type?: string;
    q?: string;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<DiscoveredPageResponse> {
  return adminFetch<DiscoveredPageResponse>(
    `/scraper/discovered/page${toQuery({
      status: params.status ?? "candidate",
      source_type: params.source_type && params.source_type !== "all" ? params.source_type : undefined,
      q: params.q || undefined,
      limit: params.limit ?? 25,
      offset: params.offset ?? 0,
    })}`,
    { signal },
  );
}

export function approveDiscovered(itemId: number): Promise<DiscoveredApproveResponse> {
  return adminFetch<DiscoveredApproveResponse>(`/scraper/discovered/${itemId}/approve`, {
    method: "POST",
  });
}

export function rejectDiscovered(itemId: number): Promise<DiscoveredSourceItem> {
  return adminFetch<DiscoveredSourceItem>(`/scraper/discovered/${itemId}/reject`, {
    method: "POST",
  });
}

export function fetchTgDialogs(
  params: {
    q?: string;
    kind?: "all" | "channel" | "megagroup" | "group" | "forum";
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<TgDialogListResponse> {
  return adminFetch<TgDialogListResponse>(
    `/scraper/tg-dialogs${toQuery({
      q: params.q || undefined,
      kind: params.kind ?? "all",
      limit: params.limit ?? 200,
      offset: params.offset ?? 0,
    })}`,
    { signal },
  );
}

export function refreshTgDialogs(): Promise<OkResponse> {
  return adminFetch<OkResponse>("/scraper/tg-dialogs/refresh", { method: "POST" });
}

export function enableTgDialogs(payload: TgDialogEnablePayload): Promise<TgDialogEnableResponse> {
  return adminFetch<TgDialogEnableResponse>("/scraper/tg-dialogs/enable", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function disableTgDialogs(dialogIds: number[]): Promise<TgDialogDisableResponse> {
  return adminFetch<TgDialogDisableResponse>("/scraper/tg-dialogs/disable", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dialog_ids: dialogIds }),
  });
}
