/**
 * API-клиент закрытой веб-админки `/admin` (Трек B.5).
 * Токен хранится строго в `sessionStorage` (`sd_admin_token`) и передаётся в `X-Admin-Token`.
 */
import { API_PREFIX, ApiError, DEFAULT_TIMEOUT_MS, extractDetail, isAbortError, toQuery } from "./client";
import type {
  AdminOverview, AdminReport, MaterialTakedownPayload, MaterialTakedownResponse,
  ModerationApproveResponse, ModerationCount, ModerationQueueItem, ModerationRejectResponse,
  ModerationStatus, OutboxEvent, OutboxFilterStatus, OutboxListResponse, OutboxRetryAllResponse,
  ReportKind, ReportResolvePayload, ReportStatus, TakedownHashCreatePayload,
  TakedownHashCreateResponse, TakedownHashDeleteResponse, TakedownHashListResponse,
} from "./types_admin";

export * from "./types_admin";
export * from "./admin_sources";

export const ADMIN_TOKEN_STORAGE_KEY = "sd_admin_token";

export class AdminAuthError extends ApiError {
  constructor(status: number, message: string) {
    super(status, message);
    this.name = "AdminAuthError";
  }
}

export function getAdminToken(): string {
  try { return (window.sessionStorage.getItem(ADMIN_TOKEN_STORAGE_KEY) ?? "").trim(); } catch { return ""; }
}

export function setAdminToken(token: string): void {
  const cleaned = token.trim();
  try {
    if (cleaned) window.sessionStorage.setItem(ADMIN_TOKEN_STORAGE_KEY, cleaned);
    else window.sessionStorage.removeItem(ADMIN_TOKEN_STORAGE_KEY);
  } catch { /* ignore */ }
}

export function clearAdminToken(): void {
  try { window.sessionStorage.removeItem(ADMIN_TOKEN_STORAGE_KEY); } catch { /* ignore */ }
}

interface AdminFetchOptions extends Omit<RequestInit, "body"> {
  body?: BodyInit | null;
  timeoutMs?: number;
  tokenOverride?: string;
}

async function assertAdminResponseOk(res: Response, timedOut: boolean, timeoutMsg: string): Promise<void> {
  if (res.status === 401 || res.status === 403) {
    clearAdminToken();
    const detail = await extractDetail(res);
    if (timedOut) throw new ApiError(408, timeoutMsg);
    throw new AdminAuthError(res.status, detail || "Неверный или просроченный токен администратора.");
  }
  if (!res.ok) {
    const detail = await extractDetail(res);
    if (timedOut) throw new ApiError(408, timeoutMsg);
    throw new ApiError(res.status, detail);
  }
}

export async function adminFetch<T>(path: string, options: AdminFetchOptions = {}): Promise<T> {
  const { headers, timeoutMs = DEFAULT_TIMEOUT_MS, signal: externalSignal, tokenOverride, ...rest } = options;
  const token = (tokenOverride ?? getAdminToken()).trim();
  if (!token) {
    clearAdminToken();
    throw new AdminAuthError(401, "Требуется токен администратора.");
  }

  const controller = new AbortController();
  let timedOut = false;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) throw new DOMException("Запрос отменён", "AbortError");
    externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  const timer = timeoutMs > 0 ? window.setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs) : 0;

  try {
    const reqHeaders = new Headers(headers);
    if (!reqHeaders.has("Accept")) reqHeaders.set("Accept", "application/json");
    reqHeaders.set("X-Admin-Token", token);
    const res = await fetch(`${API_PREFIX}${path}`, {
      credentials: "include", ...rest, signal: controller.signal, headers: reqHeaders,
    });
    await assertAdminResponseOk(res, timedOut, "Превышено время ожидания ответа сервера.");
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (timedOut) throw new ApiError(408, "Превышено время ожидания ответа сервера.");
    if (isAbortError(error)) throw error;
    throw new ApiError(0, "Не удалось связаться с сервером.");
  } finally {
    if (timer) window.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
  }
}

export async function fetchAdminFileBlob(
  fileId: number,
  options: { inline?: boolean; timeoutMs?: number; signal?: AbortSignal } = {},
): Promise<{ blob: Blob; contentType: string }> {
  const token = getAdminToken();
  if (!token) {
    clearAdminToken();
    throw new AdminAuthError(401, "Требуется токен администратора.");
  }
  const timeoutMs = options.timeoutMs ?? 60_000;
  const externalSignal = options.signal;
  if (externalSignal?.aborted) throw new DOMException("Запрос отменён", "AbortError");
  const controller = new AbortController();
  let timedOut = false;
  const onExternalAbort = () => controller.abort();
  externalSignal?.addEventListener("abort", onExternalAbort, { once: true });
  const timer = timeoutMs > 0 ? window.setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs) : 0;

  try {
    const qs = options.inline ? "?inline=1" : "";
    const res = await fetch(`${API_PREFIX}/materials/files/${fileId}/download${qs}`, {
      credentials: "include", signal: controller.signal, headers: { "X-Admin-Token": token },
    });
    await assertAdminResponseOk(res, timedOut, "Превышено время ожидания загрузки файла.");
    const blob = await res.blob();
    const contentType = res.headers.get("Content-Type") ?? blob.type ?? "application/octet-stream";
    return { blob, contentType };
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (timedOut) throw new ApiError(408, "Превышено время ожидания загрузки файла.");
    if (isAbortError(error)) throw error;
    throw new ApiError(0, "Не удалось загрузить файл с сервера.");
  } finally {
    if (timer) window.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
  }
}

export function fetchAdminOverview(tokenOverride?: string, signal?: AbortSignal): Promise<AdminOverview> {
  return adminFetch<AdminOverview>("/admin/overview", { tokenOverride, signal });
}

export function fetchModerationQueue(
  status: ModerationStatus = "pending", limit = 25, offset = 0, signal?: AbortSignal,
): Promise<ModerationQueueItem[]> {
  return adminFetch<ModerationQueueItem[]>(`/moderation/queue${toQuery({ status, limit, offset })}`, { signal });
}

export function fetchModerationCount(signal?: AbortSignal): Promise<ModerationCount> {
  return adminFetch<ModerationCount>("/moderation/count", { signal });
}

export function approveModerationMaterial(materialId: number, note: string): Promise<ModerationApproveResponse> {
  const form = new FormData();
  form.set("note", note);
  return adminFetch<ModerationApproveResponse>(`/moderation/${materialId}/approve`, { method: "POST", body: form });
}

export function rejectModerationMaterial(materialId: number, reason: string): Promise<ModerationRejectResponse> {
  const form = new FormData();
  form.set("reason", reason);
  return adminFetch<ModerationRejectResponse>(`/moderation/${materialId}/reject`, { method: "POST", body: form });
}

export function fetchAdminReports(
  params: { status?: ReportStatus | ""; kind?: ReportKind | ""; limit?: number }, signal?: AbortSignal,
): Promise<AdminReport[]> {
  return adminFetch<AdminReport[]>(
    `/reports${toQuery({ status: params.status || undefined, kind: params.kind || undefined, limit: params.limit ?? 100 })}`,
    { signal },
  );
}

export function resolveAdminReport(reportId: number, payload: ReportResolvePayload): Promise<AdminReport> {
  return adminFetch<AdminReport>(`/reports/${reportId}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}

export function fetchAdminOutbox(
  params: { status?: OutboxFilterStatus; limit?: number; offset?: number }, signal?: AbortSignal,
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
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ limit }),
  });
}

export function fetchTakedownHashes(
  params: { q?: string; limit?: number; offset?: number }, signal?: AbortSignal,
): Promise<TakedownHashListResponse> {
  return adminFetch<TakedownHashListResponse>(
    `/admin/takedown-hashes${toQuery({ q: params.q || undefined, limit: params.limit ?? 25, offset: params.offset ?? 0 })}`,
    { signal },
  );
}

export function createTakedownHash(payload: TakedownHashCreatePayload): Promise<TakedownHashCreateResponse> {
  return adminFetch<TakedownHashCreateResponse>("/admin/takedown-hashes", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}

export function deleteTakedownHash(id: number): Promise<TakedownHashDeleteResponse> {
  return adminFetch<TakedownHashDeleteResponse>(`/admin/takedown-hashes/${id}`, { method: "DELETE" });
}

export function takedownMaterial(materialId: number, payload: MaterialTakedownPayload): Promise<MaterialTakedownResponse> {
  return adminFetch<MaterialTakedownResponse>(`/admin/materials/${materialId}/takedown`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}
