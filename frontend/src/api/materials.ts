/**
 * Методы API для материалов, поиска, ИИ-поиска, голосования, UGC, жалоб и автодополнения.
 */
import {
  AI_TIMEOUT_MS,
  API_PREFIX,
  ApiError,
  extractDetailFromText,
  request,
  toQuery,
} from "./client";
import { formatRateLimitFromHeaders } from "../lib/errorMessages";
import { isSafePublicUrl } from "../lib/urlSafety";
import { getPowHeader, POW_HEADER_NAME, requestWithPow } from "../lib/pow";
import type {
  AiQuery,
  AiSearchResponse,
  AutocompleteItem,
  AutocompleteKind,
  Material,
  MaterialPage,
  MaterialsQuery,
  MaterialVoteResult,
  MaterialVoteValue,
  ReportSubmitResult,
  SearchQuery,
  SearchResponse,
  UgcUploadResult,
  UploadOptions,
} from "./types";

export const MATERIALS_QUERY_MAX_LENGTH = 200;

export function getMaterialFilePreviewUrl(
  materialId: number,
  fileId: number,
  page: number,
): string {
  return `${API_PREFIX}/materials/${materialId}/files/${fileId}/preview/${page}`;
}

export function getDownloadUrl(fileUrl: string, forceDownload = true): string {
  if (!isSafePublicUrl(fileUrl)) return "";
  if (!forceDownload) return fileUrl;

  const [base, hash] = fileUrl.split("#");
  if (/[?&]download=/.test(base)) {
    return fileUrl;
  }
  const separator = base.includes("?") ? "&" : "?";
  const url = `${base}${separator}download=true`;
  return hash ? `${url}#${hash}` : url;
}

/** URL для служебного встроенного предпросмотра (без инкремента счётчика скачиваний). */
export function getPreviewFetchUrl(fileUrl: string): string {
  if (!isSafePublicUrl(fileUrl)) return "";
  const [base, hash] = fileUrl.split("#");
  if (/[?&]preview=/.test(base)) {
    return fileUrl;
  }
  const separator = base.includes("?") ? "&" : "?";
  const url = `${base}${separator}preview=true`;
  return hash ? `${url}#${hash}` : url;
}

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

function sendUgcXhr(
  formData: FormData,
  powHeaders: Record<string, string>,
  options: UploadOptions,
): Promise<UgcUploadResult> {
  // W4-01 (P1-31): XHR ради честного прогресса отправки (`upload.onprogress`).
  return new Promise<UgcUploadResult>((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(new DOMException("Загрузка отменена", "AbortError"));
      return;
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_PREFIX}/ugc/materials`, true);
    xhr.withCredentials = true;
    xhr.timeout = 120_000;
    xhr.setRequestHeader("Accept", "application/json");
    const powValue = powHeaders[POW_HEADER_NAME];
    if (powValue) {
      xhr.setRequestHeader(POW_HEADER_NAME, powValue);
    }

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
      const detail = extractDetailFromText(xhr.responseText, xhr.status, xhr.statusText);
      if (xhr.status === 429) {
        const retryAfter =
          typeof xhr.getResponseHeader === "function"
            ? xhr.getResponseHeader("Retry-After")
            : null;
        reject(new ApiError(429, formatRateLimitFromHeaders(retryAfter, detail)));
        return;
      }
      reject(new ApiError(xhr.status, detail));
    };

    xhr.ontimeout = () => {
      cleanup();
      reject(new ApiError(408, "Превышено время ожидания загрузки. Попробуйте ещё раз."));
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

export async function uploadUgcMaterial(
  formData: FormData,
  options: UploadOptions = {},
): Promise<UgcUploadResult> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const powHeaders = await getPowHeader({ signal: options.signal });
    try {
      return await sendUgcXhr(formData, powHeaders, options);
    } catch (error) {
      if (attempt === 0 && error instanceof ApiError && error.status === 428) {
        options.onProgress?.(0);
        continue;
      }
      throw error;
    }
  }
  throw new ApiError(428, "Требуется подтверждение защиты от спама. Повторите отправку.");
}

export function submitReport(formData: FormData, signal?: AbortSignal): Promise<ReportSubmitResult> {
  return requestWithPow<ReportSubmitResult>("/reports", {
    method: "POST",
    body: formData,
    signal,
  });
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

export function askAi(params: AiQuery, signal?: AbortSignal): Promise<AiSearchResponse> {
  return request<AiSearchResponse>(`/search/ai${toQuery({ ...params })}`, {
    signal,
    timeoutMs: AI_TIMEOUT_MS,
  });
}
