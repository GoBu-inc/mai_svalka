/**
 * Базовый HTTP-клиент API (`request`, `requestWithTotal`, `ApiError`, таймауты и retry).
 */
import { formatRateLimitFromHeaders } from "../lib/errorMessages";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

export const API_PREFIX = "/api";
export const DEFAULT_TIMEOUT_MS = 20_000;
export const AI_TIMEOUT_MS = 120_000;
const GET_RETRY_DELAY_MS = 400;

export type QueryValue = string | number | boolean | null | undefined;

export function toQuery(params: Record<string, QueryValue>): string {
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

export function extractDetailFromText(raw: string, status: number, statusText: string): string {
  const fallback = statusText?.trim() || `Ошибка ${status}`;
  if (!raw) return fallback;
  try {
    const payload: unknown = JSON.parse(raw);
    if (payload && typeof payload === "object" && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (detail && typeof detail === "object" && !Array.isArray(detail)) {
        const nested = detail as { detail?: unknown; message?: unknown };
        if (typeof nested.detail === "string" && nested.detail.trim()) return nested.detail;
        if (typeof nested.message === "string" && nested.message.trim()) return nested.message;
      }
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

export async function extractDetail(res: Response): Promise<string> {
  try {
    return extractDetailFromText(await res.text(), res.status, res.statusText);
  } catch {
    return res.statusText?.trim() || `Ошибка ${res.status}`;
  }
}

export interface RequestOptions extends Omit<RequestInit, "body"> {
  body?: BodyInit | null;
  timeoutMs?: number;
}

export function formatRateLimitMessage(res: Response, fallbackDetail: string): string {
  return formatRateLimitFromHeaders(res.headers.get("Retry-After"), fallbackDetail);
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

export async function fetchApi(path: string, options: RequestOptions = {}): Promise<Response> {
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
    let shouldRetry = false;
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
      if (isIdempotentGet && attempt < maxAttempts && [502, 503, 504].includes(res.status)) {
        shouldRetry = true;
      } else if (!res.ok) {
        const detail = await extractDetail(res);
        if (timedOut) {
          if (attempt < maxAttempts) {
            shouldRetry = true;
          } else {
            throw new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз.");
          }
        } else if (res.status === 429) {
          throw new ApiError(429, formatRateLimitMessage(res, detail));
        } else {
          throw new ApiError(res.status, detail);
        }
      } else {
        return res;
      }
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (timedOut) {
        if (attempt < maxAttempts) {
          shouldRetry = true;
        } else {
          throw new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз.");
        }
      } else if (isAbortError(error)) {
        throw error;
      } else if (attempt < maxAttempts) {
        shouldRetry = true;
      } else {
        throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
      }
    } finally {
      if (timer) window.clearTimeout(timer);
      externalSignal?.removeEventListener("abort", onExternalAbort);
    }

    if (shouldRetry) {
      await sleep(GET_RETRY_DELAY_MS, externalSignal);
      continue;
    }
  }

  throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const res = await fetchApi(path, options);
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function requestWithTotal<T>(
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
