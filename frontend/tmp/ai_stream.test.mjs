// tests/ai_stream.test.ts
import { describe, it } from "node:test";
import assert from "node:assert/strict";

// src/api/client.ts
var ApiError = class extends Error {
  status;
  constructor(status, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
};
function isAbortError(error) {
  return typeof error === "object" && error !== null && "name" in error && error.name === "AbortError";
}
var API_PREFIX = "/api";
var AI_TIMEOUT_MS = 12e4;
function toQuery(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === void 0 || value === null) continue;
    const text = String(value).trim();
    if (!text) continue;
    search.set(key, text);
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}
function extractDetailFromText(raw, status, statusText) {
  const fallback = statusText?.trim() || `\u041E\u0448\u0438\u0431\u043A\u0430 ${status}`;
  if (!raw) return fallback;
  try {
    const payload = JSON.parse(raw);
    if (payload && typeof payload === "object" && "detail" in payload) {
      const detail = payload.detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (detail && typeof detail === "object" && !Array.isArray(detail)) {
        const nested = detail;
        if (typeof nested.detail === "string" && nested.detail.trim()) return nested.detail;
        if (typeof nested.message === "string" && nested.message.trim()) return nested.message;
      }
      if (Array.isArray(detail)) {
        const messages = detail.map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            return String(item.msg);
          }
          return String(item);
        }).filter((message) => message.trim().length > 0);
        if (messages.length > 0) return messages.join("; ");
      }
    }
  } catch {
  }
  return fallback;
}
async function extractDetail(res) {
  try {
    return extractDetailFromText(await res.text(), res.status, res.statusText);
  } catch {
    return res.statusText?.trim() || `\u041E\u0448\u0438\u0431\u043A\u0430 ${res.status}`;
  }
}
function formatRateLimitMessage(res, fallbackDetail) {
  const retryAfterRaw = res.headers.get("Retry-After");
  if (retryAfterRaw) {
    const seconds = Number.parseInt(retryAfterRaw.trim(), 10);
    if (Number.isFinite(seconds) && seconds > 0) {
      return `\u0421\u043B\u0438\u0448\u043A\u043E\u043C \u043C\u043D\u043E\u0433\u043E \u0437\u0430\u043F\u0440\u043E\u0441\u043E\u0432, \u043F\u043E\u0432\u0442\u043E\u0440\u0438\u0442\u0435 \u0447\u0435\u0440\u0435\u0437 ${seconds} \u0441\u0435\u043A.`;
    }
  }
  return fallbackDetail || "\u0421\u043B\u0438\u0448\u043A\u043E\u043C \u043C\u043D\u043E\u0433\u043E \u0437\u0430\u043F\u0440\u043E\u0441\u043E\u0432, \u043F\u043E\u0432\u0442\u043E\u0440\u0438\u0442\u0435 \u0447\u0443\u0442\u044C \u043F\u043E\u0437\u0436\u0435.";
}

// src/api/ai_stream.ts
function createAbortError(message = "\u0417\u0430\u043F\u0440\u043E\u0441 \u043E\u0442\u043C\u0435\u043D\u0451\u043D") {
  if (typeof DOMException !== "undefined") {
    return new DOMException(message, "AbortError");
  }
  const error = new Error(message);
  error.name = "AbortError";
  return error;
}
function stripLeadingColonSpace(value) {
  return value.startsWith(" ") ? value.slice(1) : value;
}
function createSseParser() {
  const decoder = new TextDecoder("utf-8");
  let remainder = "";
  let currentEvent = "message";
  let dataLines = [];
  const emitFrame = (frames) => {
    if (dataLines.length > 0) {
      frames.push({
        event: currentEvent || "message",
        data: dataLines.join("\n")
      });
    }
    currentEvent = "message";
    dataLines = [];
  };
  const processLine = (rawLine, frames) => {
    if (rawLine === "") {
      emitFrame(frames);
      return;
    }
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
  const drainBuffer = (text, frames, isFinal) => {
    const combined = remainder + text;
    remainder = "";
    let lineStart = 0;
    let i = 0;
    while (i < combined.length) {
      const ch = combined.charCodeAt(i);
      if (ch === 10) {
        processLine(combined.slice(lineStart, i), frames);
        lineStart = i + 1;
        i += 1;
      } else if (ch === 13) {
        if (i + 1 >= combined.length) {
          if (isFinal) {
            processLine(combined.slice(lineStart, i), frames);
            lineStart = combined.length;
            i += 1;
          } else {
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
    push(chunk) {
      const frames = [];
      const text = decoder.decode(chunk, { stream: true });
      drainBuffer(text, frames, false);
      return frames;
    },
    flush() {
      const frames = [];
      const tail = decoder.decode();
      drainBuffer(tail, frames, true);
      return frames;
    }
  };
}
function parseJsonPayload(raw) {
  return JSON.parse(raw);
}
function extractStreamErrorMessage(raw) {
  const fallback = "\u041D\u0435 \u0443\u0434\u0430\u043B\u043E\u0441\u044C \u0437\u0430\u0432\u0435\u0440\u0448\u0438\u0442\u044C \u0433\u0435\u043D\u0435\u0440\u0430\u0446\u0438\u044E \u043E\u0442\u0432\u0435\u0442\u0430. \u041F\u043E\u043F\u0440\u043E\u0431\u0443\u0439\u0442\u0435 \u043F\u043E\u0432\u0442\u043E\u0440\u0438\u0442\u044C \u0437\u0430\u043F\u0440\u043E\u0441.";
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  try {
    const parsed = parseJsonPayload(trimmed);
    if (parsed && typeof parsed.message === "string" && parsed.message.trim()) {
      return parsed.message.trim();
    }
  } catch {
    return trimmed;
  }
  return fallback;
}
function normalizeMetaPayload(raw) {
  return {
    sources: Array.isArray(raw.sources) ? raw.sources : [],
    source_items: Array.isArray(raw.source_items) ? raw.source_items : [],
    teachers: Array.isArray(raw.teachers) ? raw.teachers : [],
    knowledge_articles: Array.isArray(raw.knowledge_articles) ? raw.knowledge_articles : [],
    applied_context: raw.applied_context && typeof raw.applied_context === "object" ? raw.applied_context : {},
    requested_context: raw.requested_context && typeof raw.requested_context === "object" ? raw.requested_context : {},
    context_fallback: typeof raw.context_fallback === "string" ? raw.context_fallback : "none",
    cached: Boolean(raw.cached)
  };
}
function normalizeDonePayload(raw) {
  return {
    answer: typeof raw.answer === "string" ? raw.answer : "",
    llm_provider: typeof raw.llm_provider === "string" ? raw.llm_provider : null,
    citations_valid: Array.isArray(raw.citations_valid) ? raw.citations_valid : [],
    citations_stripped: Array.isArray(raw.citations_stripped) ? raw.citations_stripped : []
  };
}
async function askAiStream(params, handlers, signal, options = {}) {
  if (signal?.aborted) {
    throw createAbortError();
  }
  const fetchImpl = options.fetchFn ?? fetch;
  const timeoutMs = options.timeoutMs ?? AI_TIMEOUT_MS;
  const controller = new AbortController();
  let timedOut = false;
  let timerId = null;
  const clearTimer = () => {
    if (timerId !== null) {
      globalThis.clearTimeout(timerId);
      timerId = null;
    }
  };
  const resetTimer = () => {
    clearTimer();
    if (timeoutMs > 0) {
      timerId = globalThis.setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, timeoutMs);
    }
  };
  const onExternalAbort = () => {
    controller.abort();
  };
  signal?.addEventListener("abort", onExternalAbort, { once: true });
  resetTimer();
  const url = `${API_PREFIX}/search/ai/stream${toQuery({ ...params })}`;
  let res;
  try {
    res = await fetchImpl(url, {
      method: "GET",
      credentials: "include",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal
    });
  } catch (error) {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    if (timedOut) {
      throw new ApiError(408, "\u041F\u0440\u0435\u0432\u044B\u0448\u0435\u043D\u043E \u0432\u0440\u0435\u043C\u044F \u043E\u0436\u0438\u0434\u0430\u043D\u0438\u044F \u043E\u0442\u0432\u0435\u0442\u0430 \u0441\u0435\u0440\u0432\u0435\u0440\u0430. \u041F\u043E\u043F\u0440\u043E\u0431\u0443\u0439\u0442\u0435 \u0435\u0449\u0451 \u0440\u0430\u0437.");
    }
    if (isAbortError(error) || signal?.aborted) {
      throw createAbortError();
    }
    throw new ApiError(0, "\u0421\u0435\u0440\u0432\u0435\u0440 \u043D\u0435\u0434\u043E\u0441\u0442\u0443\u043F\u0435\u043D. \u041F\u0440\u043E\u0432\u0435\u0440\u044C\u0442\u0435 \u0441\u043E\u0435\u0434\u0438\u043D\u0435\u043D\u0438\u0435 \u0438 \u043F\u043E\u043F\u0440\u043E\u0431\u0443\u0439\u0442\u0435 \u0441\u043D\u043E\u0432\u0430.");
  }
  if (!res.ok) {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    const detail = await extractDetail(res);
    if (res.status === 429) {
      throw new ApiError(429, formatRateLimitMessage(res, detail));
    }
    throw new ApiError(res.status, detail);
  }
  let errorReported = false;
  const reportStreamError = (error) => {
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
    reportStreamError(new ApiError(0, "\u041F\u0443\u0441\u0442\u043E\u0439 \u043F\u043E\u0442\u043E\u043A \u043E\u0442\u0432\u0435\u0442\u0430 \u043E\u0442 \u0441\u0435\u0440\u0432\u0435\u0440\u0430."));
    return;
  }
  const reader = res.body.getReader();
  const parser = createSseParser();
  let receivedDone = false;
  const cancelReaderOnAbort = () => {
    void reader.cancel().catch(() => void 0);
  };
  signal?.addEventListener("abort", cancelReaderOnAbort, { once: true });
  const dispatchFrames = (frames) => {
    for (const frame of frames) {
      if (signal?.aborted) {
        return false;
      }
      if (frame.event === "meta") {
        const meta = normalizeMetaPayload(parseJsonPayload(frame.data));
        handlers.onMeta?.(meta);
      } else if (frame.event === "delta") {
        const delta = parseJsonPayload(frame.data);
        if (typeof delta.text === "string" && delta.text.length > 0) {
          handlers.onDelta?.({ text: delta.text });
        }
      } else if (frame.event === "done") {
        const done = normalizeDonePayload(parseJsonPayload(frame.data));
        receivedDone = true;
        handlers.onDone?.(done);
        return true;
      } else if (frame.event === "error") {
        const message = extractStreamErrorMessage(frame.data);
        reportStreamError(new ApiError(502, message));
        return true;
      }
    }
    return false;
  };
  try {
    resetTimer();
    while (true) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => void 0);
        throw createAbortError();
      }
      const { value, done } = await reader.read();
      if (signal?.aborted) {
        await reader.cancel().catch(() => void 0);
        throw createAbortError();
      }
      if (done) {
        break;
      }
      resetTimer();
      if (value && value.byteLength > 0) {
        const shouldStop = dispatchFrames(parser.push(value));
        if (signal?.aborted) {
          await reader.cancel().catch(() => void 0);
          throw createAbortError();
        }
        if (shouldStop) {
          await reader.cancel().catch(() => void 0);
          return;
        }
      }
    }
    const tailFrames = parser.flush();
    if (tailFrames.length > 0) {
      const shouldStop = dispatchFrames(tailFrames);
      if (signal?.aborted) {
        throw createAbortError();
      }
      if (shouldStop) return;
    }
    if (!receivedDone && !errorReported && !signal?.aborted) {
      reportStreamError(new ApiError(0, "\u0421\u043E\u0435\u0434\u0438\u043D\u0435\u043D\u0438\u0435 \u043F\u0440\u0435\u0440\u0432\u0430\u043D\u043E \u0434\u043E \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043D\u0438\u044F \u043E\u0442\u0432\u0435\u0442\u0430."));
    }
  } catch (error) {
    if (timedOut) {
      reportStreamError(
        new ApiError(408, "\u041F\u0440\u0435\u0432\u044B\u0448\u0435\u043D\u043E \u0432\u0440\u0435\u043C\u044F \u043E\u0436\u0438\u0434\u0430\u043D\u0438\u044F \u043E\u0442\u0432\u0435\u0442\u0430 \u0441\u0435\u0440\u0432\u0435\u0440\u0430. \u041F\u043E\u043F\u0440\u043E\u0431\u0443\u0439\u0442\u0435 \u0435\u0449\u0451 \u0440\u0430\u0437.")
      );
      return;
    }
    if (signal?.aborted || isAbortError(error)) {
      await reader.cancel().catch(() => void 0);
      throw createAbortError();
    }
    if (errorReported) {
      return;
    }
    reportStreamError(new ApiError(0, "\u0421\u043E\u0435\u0434\u0438\u043D\u0435\u043D\u0438\u0435 \u043F\u0440\u0435\u0440\u0432\u0430\u043D\u043E \u0434\u043E \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043D\u0438\u044F \u043E\u0442\u0432\u0435\u0442\u0430."));
  } finally {
    clearTimer();
    signal?.removeEventListener("abort", onExternalAbort);
    signal?.removeEventListener("abort", cancelReaderOnAbort);
    reader.releaseLock();
  }
}

// tests/ai_stream.test.ts
var encoder = new TextEncoder();
function makeChunkedStream(chunks) {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    }
  });
}
function makeSseResponse(chunks, init = {}) {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "text/event-stream; charset=utf-8");
  }
  return new Response(makeChunkedStream(chunks), {
    status: init.status ?? 200,
    statusText: init.statusText ?? "OK",
    headers
  });
}
function splitBytesBySizes(bytes, sizes) {
  const out = [];
  let offset = 0;
  let idx = 0;
  while (offset < bytes.length) {
    const step = sizes[idx % sizes.length];
    out.push(bytes.slice(offset, offset + step));
    offset += step;
    idx += 1;
  }
  return out;
}
describe("createSseParser", () => {
  it("\u0441\u043A\u043B\u0435\u0438\u0432\u0430\u0435\u0442 \u0447\u0430\u043D\u043A\u0438, \u0440\u0430\u0437\u043E\u0440\u0432\u0430\u043D\u043D\u044B\u0435 \u043F\u043E\u0441\u0435\u0440\u0435\u0434\u0438\u043D\u0435 \u0441\u0442\u0440\u043E\u043A \u0438 \u0440\u0430\u0437\u0434\u0435\u043B\u0438\u0442\u0435\u043B\u0435\u0439 \\n\\n / \\r\\n\\r\\n", () => {
    const payloadLf = 'event: meta\ndata: {"cached":false}\n\nevent: delta\ndata: {"text":"ok"}\n\n';
    const payloadCrlf = 'event: done\r\ndata: {"answer":"ok","citations_valid":[1],"citations_stripped":[]}\r\n\r\n';
    const fullBytes = encoder.encode(payloadLf + payloadCrlf);
    const parser = createSseParser();
    const frames = [];
    for (const chunk of splitBytesBySizes(fullBytes, [1, 2, 1, 3])) {
      frames.push(...parser.push(chunk));
    }
    frames.push(...parser.flush());
    assert.equal(frames.length, 3);
    assert.deepEqual(frames[0], { event: "meta", data: '{"cached":false}' });
    assert.deepEqual(frames[1], { event: "delta", data: '{"text":"ok"}' });
    assert.deepEqual(frames[2], {
      event: "done",
      data: '{"answer":"ok","citations_valid":[1],"citations_stripped":[]}'
    });
  });
  it("\u043A\u043E\u0440\u0440\u0435\u043A\u0442\u043D\u043E \u0434\u0435\u043A\u043E\u0434\u0438\u0440\u0443\u0435\u0442 \u043C\u043D\u043E\u0433\u043E\u0431\u0430\u0439\u0442\u043E\u0432\u044B\u0439 UTF-8 (\u043A\u0438\u0440\u0438\u043B\u043B\u0438\u0446\u0430 \u0438 \u044D\u043C\u043E\u0434\u0437\u0438) \u043D\u0430 \u0433\u0440\u0430\u043D\u0438\u0446\u0435 \u0431\u0443\u0444\u0435\u0440\u0430", () => {
    const text = "\u041F\u0440\u0438\u0432\u0435\u0442, \u041C\u0410\u0418! \u{1F680}\u{1F393} \u041F\u0440\u043E\u0432\u0435\u0440\u043A\u0430 \u0440\u0430\u0437\u0440\u044B\u0432\u0430 UTF-8.";
    const raw = `event: delta
data: ${JSON.stringify({ text })}

`;
    const bytes = encoder.encode(raw);
    const parser = createSseParser();
    const frames = [];
    for (let i = 0; i < bytes.length; i += 1) {
      frames.push(...parser.push(bytes.slice(i, i + 1)));
    }
    frames.push(...parser.flush());
    assert.equal(frames.length, 1);
    const parsed = JSON.parse(frames[0].data);
    assert.equal(parsed.text, text);
    assert.equal(parsed.text.includes("\uFFFD"), false);
  });
  it("\u043F\u043E\u0434\u0434\u0435\u0440\u0436\u0438\u0432\u0430\u0435\u0442 \u043C\u043D\u043E\u0433\u043E\u0441\u0442\u0440\u043E\u0447\u043D\u044B\u0439 data: \u0438 \u0438\u0433\u043D\u043E\u0440\u0438\u0440\u0443\u0435\u0442 SSE-\u043A\u043E\u043C\u043C\u0435\u043D\u0442\u0430\u0440\u0438\u0438", () => {
    const raw = [
      ": keepalive comment",
      "event: custom",
      "data: \u043F\u0435\u0440\u0432\u0430\u044F \u0441\u0442\u0440\u043E\u043A\u0430",
      "data: \u0432\u0442\u043E\u0440\u0430\u044F \u0441\u0442\u0440\u043E\u043A\u0430",
      "",
      ": \u0435\u0449\u0451 \u043A\u043E\u043C\u043C\u0435\u043D\u0442\u0430\u0440\u0438\u0439",
      "data: \u0431\u0435\u0437 event",
      "",
      ""
    ].join("\n");
    const parser = createSseParser();
    const frames = [...parser.push(encoder.encode(raw)), ...parser.flush()];
    assert.equal(frames.length, 2);
    assert.deepEqual(frames[0], {
      event: "custom",
      data: "\u043F\u0435\u0440\u0432\u0430\u044F \u0441\u0442\u0440\u043E\u043A\u0430\n\u0432\u0442\u043E\u0440\u0430\u044F \u0441\u0442\u0440\u043E\u043A\u0430"
    });
    assert.deepEqual(frames[1], { event: "message", data: "\u0431\u0435\u0437 event" });
  });
});
describe("askAiStream", () => {
  it("\u043E\u0431\u0440\u0430\u0431\u0430\u0442\u044B\u0432\u0430\u0435\u0442 \u0446\u0438\u043A\u043B meta -> delta -> done \u0441 \u043F\u0440\u0430\u0432\u0438\u043B\u044C\u043D\u044B\u043C\u0438 \u0437\u0430\u0433\u043E\u043B\u043E\u0432\u043A\u0430\u043C\u0438 \u0438 \u043F\u0430\u0440\u0430\u043C\u0435\u0442\u0440\u0430\u043C\u0438", async () => {
    const order = [];
    let gotMeta = null;
    const deltas = [];
    let gotDone = null;
    let capturedUrl = "";
    let capturedInit;
    const metaPayload = {
      sources: ["\u041B\u0435\u043A\u0446\u0438\u044F \u043F\u043E \u0411\u0414"],
      source_items: [{ id: 55, title: "\u041B\u0435\u043A\u0446\u0438\u044F \u043F\u043E \u0411\u0414", index: 1 }],
      teachers: [{ id: 42, full_name: "\u0410\u0444\u043E\u043D\u0438\u043D \u0410.\u0410.", aliases: [], department_code: "806" }],
      knowledge_articles: [{ id: 2, title: "\u041F\u0435\u0440\u0435\u0441\u0434\u0430\u0447\u0430", url: "https://mai.ru/retake" }],
      applied_context: { institute_id: 3 },
      requested_context: { institute_id: 3 },
      context_fallback: "none",
      cached: false
    };
    const sseText = [
      `event: meta
data: ${JSON.stringify(metaPayload)}

`,
      `event: delta
data: ${JSON.stringify({ text: "\u0424\u0430\u043A\u0442 [1] " })}

`,
      `event: delta
data: ${JSON.stringify({ text: "\u0438 \u0444\u0435\u0439\u043A [99]." })}

`,
      `event: done
data: ${JSON.stringify({
        answer: "\u0424\u0430\u043A\u0442 [1].",
        llm_provider: "deepseek",
        citations_valid: [1],
        citations_stripped: [99]
      })}

`
    ].join("");
    const mockFetch = async (input, init) => {
      capturedUrl = String(input);
      capturedInit = init;
      return makeSseResponse(splitBytesBySizes(encoder.encode(sseText), [17, 23, 11]));
    };
    await askAiStream(
      { q: "\u0427\u0442\u043E \u0442\u0430\u043A\u043E\u0435 3\u041D\u0424?", institute_id: 3 },
      {
        onMeta: (m) => {
          order.push("meta");
          gotMeta = m;
        },
        onDelta: (d) => {
          order.push("delta");
          deltas.push(d.text);
        },
        onDone: (d) => {
          order.push("done");
          gotDone = d;
        },
        onError: (err) => {
          throw err;
        }
      },
      void 0,
      { fetchFn: mockFetch }
    );
    assert.equal(capturedUrl, "/api/search/ai/stream?q=%D0%A7%D1%82%D0%BE+%D1%82%D0%B0%D0%BA%D0%BE%D0%B5+3%D0%9D%D0%A4%3F&institute_id=3");
    assert.equal(capturedInit?.credentials, "include");
    assert.equal(capturedInit?.method, "GET");
    assert.equal(capturedInit?.headers?.Accept, "text/event-stream");
    assert.deepEqual(order, ["meta", "delta", "delta", "done"]);
    assert.deepEqual(gotMeta?.source_items, [{ id: 55, title: "\u041B\u0435\u043A\u0446\u0438\u044F \u043F\u043E \u0411\u0414", index: 1 }]);
    assert.equal(deltas.join(""), "\u0424\u0430\u043A\u0442 [1] \u0438 \u0444\u0435\u0439\u043A [99].");
    assert.equal(gotDone?.answer, "\u0424\u0430\u043A\u0442 [1].");
    assert.deepEqual(gotDone?.citations_valid, [1]);
    assert.deepEqual(gotDone?.citations_stripped, [99]);
  });
  it("\u043F\u0435\u0440\u0435\u0434\u0430\u0451\u0442 \u0441\u0435\u0440\u0432\u0435\u0440\u043D\u043E\u0435 \u0441\u043E\u0431\u044B\u0442\u0438\u0435 error \u0432 onError \u043F\u043E\u0441\u043B\u0435 \u0447\u0430\u0441\u0442\u0438\u0447\u043D\u043E\u0433\u043E \u043E\u0442\u0432\u0435\u0442\u0430", async () => {
    const deltas = [];
    let gotError = null;
    const sseText = [
      'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
      'event: delta\ndata: {"text":"\u0427\u0430\u0441\u0442\u0438\u0447\u043D\u044B\u0439 \u043E\u0442\u0432\u0435\u0442"}\n\n',
      'event: error\ndata: {"message":"\u0421\u0431\u043E\u0439 \u0433\u0435\u043D\u0435\u0440\u0430\u0446\u0438\u0438 \u043D\u0430 \u0441\u0435\u0440\u0432\u0435\u0440\u0435"}\n\n'
    ].join("");
    const mockFetch = async () => makeSseResponse([encoder.encode(sseText)]);
    await askAiStream(
      { q: "\u0442\u0435\u0441\u0442 \u043E\u0448\u0438\u0431\u043A\u0438" },
      {
        onDelta: (d) => deltas.push(d.text),
        onError: (err) => {
          gotError = err;
        }
      },
      void 0,
      { fetchFn: mockFetch }
    );
    assert.deepEqual(deltas, ["\u0427\u0430\u0441\u0442\u0438\u0447\u043D\u044B\u0439 \u043E\u0442\u0432\u0435\u0442"]);
    assert.ok(gotError instanceof ApiError);
    assert.equal(gotError.message, "\u0421\u0431\u043E\u0439 \u0433\u0435\u043D\u0435\u0440\u0430\u0446\u0438\u0438 \u043D\u0430 \u0441\u0435\u0440\u0432\u0435\u0440\u0435");
  });
  it("\u0432\u044B\u0437\u044B\u0432\u0430\u0435\u0442 onError \u043F\u0440\u0438 \u043D\u0435\u043E\u0436\u0438\u0434\u0430\u043D\u043D\u043E\u043C \u043E\u0431\u0440\u044B\u0432\u0435 \u0441\u0442\u0440\u0438\u043C\u0430 \u0431\u0435\u0437 done", async () => {
    const deltas = [];
    let gotError = null;
    const sseText = [
      'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
      'event: delta\ndata: {"text":"\u041E\u0431\u0440\u044B\u0432 \u043F\u043E\u0441\u0440\u0435\u0434\u0438"}\n\n'
    ].join("");
    const mockFetch = async () => makeSseResponse([encoder.encode(sseText)]);
    await askAiStream(
      { q: "\u0442\u0435\u0441\u0442 \u043E\u0431\u0440\u044B\u0432\u0430" },
      {
        onDelta: (d) => deltas.push(d.text),
        onError: (err) => {
          gotError = err;
        }
      },
      void 0,
      { fetchFn: mockFetch }
    );
    assert.deepEqual(deltas, ["\u041E\u0431\u0440\u044B\u0432 \u043F\u043E\u0441\u0440\u0435\u0434\u0438"]);
    assert.ok(gotError instanceof ApiError);
    assert.match(gotError.message, /прервано/i);
  });
  it("\u043E\u0431\u0440\u0430\u0431\u0430\u0442\u044B\u0432\u0430\u0435\u0442 429 Retry-After, 422 \u0438 500 \u0434\u043E \u0447\u0442\u0435\u043D\u0438\u044F \u0441\u0442\u0440\u0438\u043C\u0430", async () => {
    const fetch429 = async () => new Response(JSON.stringify({ detail: "rate limit" }), {
      status: 429,
      headers: { "Retry-After": "47" }
    });
    await assert.rejects(
      () => askAiStream({ q: "\u043B\u0438\u043C\u0438\u0442" }, {}, void 0, { fetchFn: fetch429 }),
      (err) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 429);
        assert.equal(err.message, "\u0421\u043B\u0438\u0448\u043A\u043E\u043C \u043C\u043D\u043E\u0433\u043E \u0437\u0430\u043F\u0440\u043E\u0441\u043E\u0432, \u043F\u043E\u0432\u0442\u043E\u0440\u0438\u0442\u0435 \u0447\u0435\u0440\u0435\u0437 47 \u0441\u0435\u043A.");
        return true;
      }
    );
    const fetch422 = async () => new Response(JSON.stringify({ detail: [{ msg: "String should have at least 2 characters" }] }), {
      status: 422
    });
    await assert.rejects(
      () => askAiStream({ q: "a" }, {}, void 0, { fetchFn: fetch422 }),
      (err) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 422);
        assert.match(err.message, /at least 2 characters/);
        return true;
      }
    );
    const fetch500 = async () => new Response(JSON.stringify({ detail: "\u0412\u043D\u0443\u0442\u0440\u0435\u043D\u043D\u044F\u044F \u043E\u0448\u0438\u0431\u043A\u0430" }), { status: 500 });
    await assert.rejects(
      () => askAiStream({ q: "\u0441\u0431\u043E\u0439" }, {}, void 0, { fetchFn: fetch500 }),
      (err) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 500);
        assert.equal(err.message, "\u0412\u043D\u0443\u0442\u0440\u0435\u043D\u043D\u044F\u044F \u043E\u0448\u0438\u0431\u043A\u0430");
        return true;
      }
    );
  });
  it("\u043A\u043E\u0440\u0440\u0435\u043A\u0442\u043D\u043E \u043E\u0442\u0440\u0430\u0431\u0430\u0442\u044B\u0432\u0430\u0435\u0442 \u043F\u0440\u0435\u0434-\u043E\u0442\u043C\u0435\u043D\u0451\u043D\u043D\u044B\u0439 AbortSignal \u0438 \u043E\u0442\u043C\u0435\u043D\u0443 \u043F\u043E\u0441\u0435\u0440\u0435\u0434\u0438\u043D\u0435 \u0441\u0442\u0440\u0438\u043C\u0430", async () => {
    let fetchCalled = false;
    const preAborted = new AbortController();
    preAborted.abort();
    await assert.rejects(
      () => askAiStream(
        { q: "\u043E\u0442\u043C\u0435\u043D\u0430 \u0437\u0430\u0440\u0430\u043D\u0435\u0435" },
        {},
        preAborted.signal,
        {
          fetchFn: async () => {
            fetchCalled = true;
            return makeSseResponse([]);
          }
        }
      ),
      (err) => isAbortError(err)
    );
    assert.equal(fetchCalled, false);
    const midController = new AbortController();
    const deltas = [];
    let errorCalled = false;
    const mockFetch = async () => {
      const stream = new ReadableStream({
        start(ctrl) {
          ctrl.enqueue(
            encoder.encode(
              'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n'
            )
          );
          ctrl.enqueue(encoder.encode('event: delta\ndata: {"text":"\u041D\u0430\u0447\u0430\u043B\u043E"}\n\n'));
        }
      });
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" }
      });
    };
    await assert.rejects(
      () => askAiStream(
        { q: "\u043E\u0442\u043C\u0435\u043D\u0430 \u0432 \u043F\u0440\u043E\u0446\u0435\u0441\u0441\u0435" },
        {
          onDelta: (d) => {
            deltas.push(d.text);
            midController.abort();
          },
          onError: () => {
            errorCalled = true;
          }
        },
        midController.signal,
        { fetchFn: mockFetch }
      ),
      (err) => isAbortError(err)
    );
    assert.deepEqual(deltas, ["\u041D\u0430\u0447\u0430\u043B\u043E"]);
    assert.equal(errorCalled, false);
  });
});
