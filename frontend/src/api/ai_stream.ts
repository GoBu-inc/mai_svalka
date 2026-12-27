/**
 * Потоковый SSE-клиент и парсер фреймов для `GET /search/ai/stream`.
 * Совместим с браузером и Node 20+ (только Web API и `globalThis`).
 */
import {
  AI_TIMEOUT_MS,
  API_PREFIX,
  ApiError,
  extractDetail,
  formatRateLimitMessage,
  isAbortError,
  toQuery,
} from "./client";
import type {
  AiQuery,
  AiStreamDeltaEvent,
  AiStreamDoneEvent,
  AiStreamErrorEvent,
  AiStreamHandlers,
  AiStreamMetaEvent,
} from "./types";

export interface SseFrame {
  event: string;
  data: string;
}

export interface SseParser {
  push(chunk: Uint8Array): SseFrame[];
  flush(): SseFrame[];
}

export interface AiStreamOptions {
  fetchFn?: typeof fetch;
  timeoutMs?: number;
}

function createAbortError(message = "Запрос отменён"): Error {
  if (typeof DOMException !== "undefined") {
    return new DOMException(message, "AbortError");
  }
  const error = new Error(message);
  error.name = "AbortError";
  return error;
}

function stripLeadingColonSpace(value: string): string {
  return value.startsWith(" ") ? value.slice(1) : value;
}

/**
 * Инкрементальный парсер SSE-потока с корректной склейкой чанков,
 * многобайтовых UTF-8 символов и переводов строк `\n`, `\r\n`, `\r`.
 */
export function createSseParser(): SseParser {
  const decoder = new TextDecoder("utf-8");
  let remainder = "";
  let currentEvent = "message";
  let dataLines: string[] = [];

  const emitFrame = (frames: SseFrame[]): void => {
    if (dataLines.length > 0) {
      frames.push({
        event: currentEvent || "message",
        data: dataLines.join("\n"),
      });
    }
    currentEvent = "message";
    dataLines = [];
  };

  const processLine = (rawLine: string, frames: SseFrame[]): void => {
    if (rawLine === "") {
      emitFrame(frames);
      return;
    }
    // Комментарии (keepalive и т.п.) начинаются с двоеточия.
    if (rawLine.startsWith(":")) {
      return;
    }
    const colonIdx = rawLine.indexOf(":");
    const field = colonIdx === -1 ? rawLine : rawLine.slice(0, colonIdx);
    const value = colonIdx === -1 ? "" : stripLeadingColonSpace(rawLine.slice(colonIdx + 1));

    if (field === "event") {
      currentEvent = value.trim() || "message";
    } else if (field === "data") {
      dataLines.push(value);
    }
  };

  const drainBuffer = (text: string, frames: SseFrame[], isFinal: boolean): void => {
    const combined = remainder + text;
    remainder = "";

    let lineStart = 0;
    let i = 0;
    while (i < combined.length) {
      const ch = combined.charCodeAt(i);
      if (ch === 10 /* \n */) {
        processLine(combined.slice(lineStart, i), frames);
        lineStart = i + 1;
        i += 1;
      } else if (ch === 13 /* \r */) {
        if (i + 1 >= combined.length) {
          if (isFinal) {
            processLine(combined.slice(lineStart, i), frames);
            lineStart = combined.length;
            i += 1;
          } else {
            // `\r` может быть первой половиной `\r\n` на границе чанков — ждём следующий чанк.
            break;
          }
        } else {
          processLine(combined.slice(lineStart, i), frames);
          i += combined.charCodeAt(i + 1) === 10 ? 2 : 1;
          lineStart = i;
        }
      } else {
        i += 1;
      }
    }

    if (isFinal) {
      if (lineStart < combined.length) {
        processLine(combined.slice(lineStart), frames);
      }
      emitFrame(frames);
    } else if (lineStart < combined.length) {
      remainder = combined.slice(lineStart);
    }
  };

  return {
    push(chunk: Uint8Array): SseFrame[] {
      const frames: SseFrame[] = [];
      const text = decoder.decode(chunk, { stream: true });
      drainBuffer(text, frames, false);
      return frames;
    },
    flush(): SseFrame[] {
      const frames: SseFrame[] = [];
      const tail = decoder.decode();
      drainBuffer(tail, frames, true);
      return frames;
    },
  };
}

function parseJsonPayload<T>(raw: string): T {
  return JSON.parse(raw) as T;
}

function extractStreamErrorMessage(raw: string): string {
  const fallback = "Не удалось завершить генерацию ответа. Попробуйте повторить запрос.";
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  try {
    const parsed = parseJsonPayload<Partial<AiStreamErrorEvent>>(trimmed);
    if (parsed && typeof parsed.message === "string" && parsed.message.trim()) {
      return parsed.message.trim();
    }
  } catch {
    return trimmed;
  }
  return fallback;
}

function normalizeMetaPayload(raw: Partial<AiStreamMetaEvent>): AiStreamMetaEvent {
  return {
    sources: Array.isArray(raw.sources) ? raw.sources : [],
    source_items: Array.isArray(raw.source_items) ? raw.source_items : [],
    teachers: Array.isArray(raw.teachers) ? raw.teachers : [],
    knowledge_articles: Array.isArray(raw.knowledge_articles) ? raw.knowledge_articles : [],
    applied_context: raw.applied_context && typeof raw.applied_context === "object"
      ? raw.applied_context
      : {},
    requested_context: raw.requested_context && typeof raw.requested_context === "object"
      ? raw.requested_context
      : {},
    context_fallback: typeof raw.context_fallback === "string" ? raw.context_fallback : "none",
    cached: Boolean(raw.cached),
  };
}

function normalizeDonePayload(raw: Partial<AiStreamDoneEvent>): AiStreamDoneEvent {
  return {
    answer: typeof raw.answer === "string" ? raw.answer : "",
    llm_provider: typeof raw.llm_provider === "string" ? raw.llm_provider : null,
    citations_valid: Array.isArray(raw.citations_valid) ? raw.citations_valid : [],
    citations_stripped: Array.isArray(raw.citations_stripped) ? raw.citations_stripped : [],
  };
}

/**
 * Потоковый запрос к `GET /api/search/ai/stream`.
 * Ошибки до старта стрима (429/422/5xx/сеть/таймаут) и `AbortError` пробрасываются исключением;
 * ошибки внутри уже открытого SSE-потока передаются в `handlers.onError` (либо пробрасываются,
 * если `onError` не задан).
 */
export async function askAiStream(
  params: AiQuery,
  handlers: AiStreamHandlers,
  signal?: AbortSignal,
  options: AiStreamOptions = {},
): Promise<void> {
  if (signal?.aborted) {
    throw createAbortError();
  }

  const fetchImpl = options.fetchFn ?? fetch;
  const timeoutMs = options.timeoutMs ?? AI_TIMEOUT_MS;
  const controller = new AbortController();
  let timedOut = false;
  let timerId: ReturnType<typeof globalThis.setTimeout> | null = null;

  const clearTimer = (): void => {
    if (timerId !== null) {
      globalThis.clearTimeout(timerId);
      timerId = null;
    }
  };

  const resetTimer = (): void => {
    clearTimer();
    if (timeoutMs > 0) {
      timerId = globalThis.setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, timeoutMs);
    }
  };

  const onExternalAbort = (): void => {
    controller.abort();
  };
  signal?.addEventListener("abort", onExternalAbort, { once: true });
  resetTimer();

  const url = `${API_PREFIX}/search/ai/stream${toQuery({ ...params })}`;
  let res: Response;
  try {
    res = await fetchImpl(url, {
      method: "GET",
      credentials: "include",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal,
    });
  } catch (error) {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    if (timedOut) {
      throw new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз.");
    }
    if (isAbortError(error) || signal?.aborted) {
      throw createAbortError();
    }
    throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
  }

  if (!res.ok) {
    let detail = "";
    try {
      detail = await extractDetail(res);
    } finally {
      clearTimer();
      signal?.removeEventListener("abort", onExternalAbort);
    }
    if (timedOut) {
      throw new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз.");
    }
    if (res.status === 429) {
      throw new ApiError(429, formatRateLimitMessage(res, detail));
    }
    throw new ApiError(res.status, detail);
  }

  let errorReported = false;
  const reportStreamError = (error: Error): void => {
    if (errorReported) return;
    errorReported = true;
    if (handlers.onError) {
      handlers.onError(error);
      return;
    }
    throw error;
  };

  if (!res.body) {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    reportStreamError(new ApiError(0, "Пустой поток ответа от сервера."));
    return;
  }

  const reader = res.body.getReader();
  const parser = createSseParser();
  let receivedDone = false;

  const cancelReaderOnAbort = (): void => {
    void reader.cancel().catch(() => undefined);
  };
  signal?.addEventListener("abort", cancelReaderOnAbort, { once: true });

  interface DispatchResult {
    stop: boolean;
    streamError?: ApiError;
  }

  const dispatchFrames = (frames: SseFrame[]): DispatchResult => {
    for (const frame of frames) {
      if (signal?.aborted) {
        return { stop: false };
      }
      if (frame.event === "meta") {
        let parsed: Partial<AiStreamMetaEvent>;
        try {
          parsed = parseJsonPayload<Partial<AiStreamMetaEvent>>(frame.data);
        } catch {
          return {
            stop: true,
            streamError: new ApiError(502, "Повреждённый фрагмент ответа от сервера. Повторите запрос."),
          };
        }
        handlers.onMeta?.(normalizeMetaPayload(parsed));
      } else if (frame.event === "delta") {
        let delta: Partial<AiStreamDeltaEvent>;
        try {
          delta = parseJsonPayload<Partial<AiStreamDeltaEvent>>(frame.data);
        } catch {
          return {
            stop: true,
            streamError: new ApiError(502, "Повреждённый фрагмент ответа от сервера. Повторите запрос."),
          };
        }
        if (typeof delta.text === "string" && delta.text.length > 0) {
          handlers.onDelta?.({ text: delta.text });
        }
      } else if (frame.event === "done") {
        let parsedDone: Partial<AiStreamDoneEvent>;
        try {
          parsedDone = parseJsonPayload<Partial<AiStreamDoneEvent>>(frame.data);
        } catch {
          return {
            stop: true,
            streamError: new ApiError(502, "Повреждённый фрагмент ответа от сервера. Повторите запрос."),
          };
        }
        const done = normalizeDonePayload(parsedDone);
        receivedDone = true;
        handlers.onDone?.(done);
        return { stop: true };
      } else if (frame.event === "error") {
        const message = extractStreamErrorMessage(frame.data);
        return { stop: true, streamError: new ApiError(502, message) };
      }
    }
    return { stop: false };
  };

  try {
    resetTimer();
    while (true) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => undefined);
        throw createAbortError();
      }
      const { value, done } = await reader.read();
      if (signal?.aborted) {
        await reader.cancel().catch(() => undefined);
        throw createAbortError();
      }
      if (done) {
        break;
      }
      resetTimer();
      if (value && value.byteLength > 0) {
        const result = dispatchFrames(parser.push(value));
        if (signal?.aborted) {
          await reader.cancel().catch(() => undefined);
          throw createAbortError();
        }
        if (result.stop) {
          await reader.cancel().catch(() => undefined);
          if (result.streamError) {
            reportStreamError(result.streamError);
          }
          return;
        }
      }
    }

    const tailFrames = parser.flush();
    if (tailFrames.length > 0) {
      const result = dispatchFrames(tailFrames);
      if (signal?.aborted) {
        throw createAbortError();
      }
      if (result.stop) {
        await reader.cancel().catch(() => undefined);
        if (result.streamError) {
          reportStreamError(result.streamError);
        }
        return;
      }
    }

    if (!receivedDone && !errorReported && !signal?.aborted) {
      reportStreamError(new ApiError(0, "Соединение прервано до завершения ответа."));
    }
  } catch (error) {
    if (timedOut) {
      reportStreamError(
        new ApiError(408, "Превышено время ожидания ответа сервера. Попробуйте ещё раз."),
      );
      return;
    }
    if (signal?.aborted || isAbortError(error)) {
      await reader.cancel().catch(() => undefined);
      throw createAbortError();
    }
    if (errorReported) {
      if (!handlers.onError) throw error;
      return;
    }
    reportStreamError(new ApiError(0, "Соединение прервано до завершения ответа."));
  } finally {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    signal?.removeEventListener("abort", cancelReaderOnAbort);
    reader.releaseLock();
  }
}
