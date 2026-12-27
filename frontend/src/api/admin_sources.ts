/**
 * Методы API Центра источников и скрапера (`/admin` → Скрапер и квоты).
 */
import { adminFetch } from "./admin";
import { toQuery } from "./client";
import type {
  AddRepoResponse,
  AddSiteSourceResponse,
  AddTgSourceResponse,
  DiscoveredApproveResponse,
  DiscoveredPageResponse,
  DiscoveredSourceItem,
  DiscoveredSummary,
  OkResponse,
  RepoRunResponse,
  ScraperAlertsStatus,
  ScraperHealthResponse,
  ScraperRun,
  ScraperSource,
  ScraperSourceRunResponse,
  TgDialogDisableResponse,
  TgDialogEnablePayload,
  TgDialogEnableResponse,
  TgDialogListResponse,
  TrackedRepoListResponse,
  TrackedRepoUpdatePayload,
  TrackedRepository,
} from "./types_admin";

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
