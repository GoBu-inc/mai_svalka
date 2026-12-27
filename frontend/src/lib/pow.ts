/**
 * Self-hosted SHA-256 Proof-of-Work (Web Worker + Web Crypto + pure JS fallback).
 */
import {
  API_PREFIX, ApiError, DEFAULT_TIMEOUT_MS, extractDetail,
  formatRateLimitMessage, isAbortError, request, type RequestOptions,
} from "../api/client";
import {
  hasLeadingZeroBits, sha256Fallback, sha256Into, sha256ShortBlock,
  type PowWorkerRequest, type PowWorkerResponse,
} from "../workers/powWorker";

export { hasLeadingZeroBits, sha256Fallback };

export const POW_HEADER_NAME = "X-Pow-Solution";
const POW_CHALLENGE_PATH = "/auth/pow-challenge";
const [YIELD_INTERVAL, SUBTLE_BATCH_SIZE, DEFAULT_MAX_ITERATIONS, MAX_SHORT_BLOCK_ITERATIONS, CHALLENGE_RETRY_DELAY_MS] =
  [2048, 64, 25_000_000, 99_999_999_999, 300];
const textEncoder = new TextEncoder();

export interface PowChallenge {
  enabled: boolean; required: boolean; algorithm: "SHA-256";
  salt: string; challenge: string; difficulty_bits: number; expires_at: number; signature: string;
}
export interface PowSolution {
  salt: string; nonce: number; expires_at: number; difficulty_bits: number; signature: string;
}
export interface SolvePowOptions {
  signal?: AbortSignal; forceFallback?: boolean; useSubtleLoop?: boolean;
  maxIterations?: number; yieldEvery?: number; timeoutMs?: number;
}
export interface PowHeaderOptions {
  signal?: AbortSignal; fetchFn?: typeof fetch; forceFallback?: boolean; timeoutMs?: number;
}

const makeAbortError = (): DOMException => new DOMException("Запрос отменён", "AbortError");
const hasSubtleDigest = (): boolean =>
  typeof globalThis.crypto === "object" && globalThis.crypto !== null &&
  typeof globalThis.crypto.subtle === "object" && globalThis.crypto.subtle !== null &&
  typeof globalThis.crypto.subtle.digest === "function";

/** Вычисляет SHA-256 через Web Crypto API с автоматическим fallback на чистый JS. */
export async function sha256Bytes(input: Uint8Array, forceFallback = false): Promise<Uint8Array> {
  if (!forceFallback && hasSubtleDigest()) {
    const copy = new Uint8Array(input.byteLength);
    copy.set(input);
    return new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", copy));
  }
  return sha256Fallback(input);
}

function createEventLoopYielder() {
  if (typeof MessageChannel === "function") {
    const ch = new MessageChannel();
    return {
      yield: (sig?: AbortSignal) => sig?.aborted ? Promise.reject(makeAbortError()) : new Promise<void>((res, rej) => {
        const onAbort = () => { ch.port1.onmessage = null; rej(makeAbortError()); };
        ch.port1.onmessage = () => { ch.port1.onmessage = null; sig?.removeEventListener("abort", onAbort); res(); };
        sig?.addEventListener("abort", onAbort, { once: true });
        ch.port2.postMessage(undefined);
      }),
      close: () => { ch.port1.onmessage = null; ch.port1.close(); ch.port2.close(); },
    };
  }
  return {
    yield: (sig?: AbortSignal) => sig?.aborted ? Promise.reject(makeAbortError()) : new Promise<void>((res, rej) => {
      const t = globalThis.setTimeout(() => { sig?.removeEventListener("abort", onAbort); res(); }, 0);
      const onAbort = () => { globalThis.clearTimeout(t); rej(makeAbortError()); };
      sig?.addEventListener("abort", onAbort, { once: true });
    }),
    close: () => {},
  };
}

class WorkerInitError extends Error {}

function solveInPowWorker(
  challenge: PowChallenge, bits: number, maxIterations: number,
  deadlineMs: number, deadlineAt: number, signal?: AbortSignal,
): Promise<PowSolution> {
  return new Promise<PowSolution>((resolve, reject) => {
    let worker: Worker;
    try { worker = new Worker(new URL("../workers/powWorker.ts", import.meta.url), { type: "module" }); }
    catch (err) { reject(new WorkerInitError(err instanceof Error ? err.message : "Worker unavailable")); return; }
    let settled = false;
    const cleanup = () => { globalThis.clearTimeout(timer); signal?.removeEventListener("abort", onAbort); worker.terminate(); };
    const onAbort = () => { if (!settled) { settled = true; cleanup(); reject(makeAbortError()); } };
    const timer = globalThis.setTimeout(() => {
      if (!settled) { settled = true; cleanup(); reject(new ApiError(408, "Превышено время ожидания проверки браузера (Proof-of-Work).")); }
    }, deadlineMs);
    signal?.addEventListener("abort", onAbort, { once: true });
    worker.onmessage = (event: MessageEvent<PowWorkerResponse>) => {
      if (settled) return;
      settled = true; cleanup();
      if (event.data.ok) resolve(event.data.solution);
      else if (event.data.code === "timeout") reject(new ApiError(408, event.data.message));
      else reject(new Error(event.data.message));
    };
    worker.onerror = () => { if (!settled) { settled = true; cleanup(); reject(new WorkerInitError("Worker error")); } };
    worker.postMessage({
      id: 1, maxIterations, deadlineAt,
      challenge: { salt: challenge.salt, difficulty_bits: bits, expires_at: challenge.expires_at, signature: challenge.signature },
    } satisfies PowWorkerRequest);
  });
}

function makePowSolution(challenge: PowChallenge, nonce: number, bits: number): PowSolution {
  return { salt: challenge.salt, nonce, expires_at: challenge.expires_at, difficulty_bits: bits, signature: challenge.signature };
}

async function solvePowAsyncLoop(
  challenge: PowChallenge, bits: number, safeMaxIterations: number, deadlineAt: number, options: SolvePowOptions,
): Promise<PowSolution> {
  const { signal, forceFallback = false, useSubtleLoop = false, yieldEvery = YIELD_INTERVAL } = options;
  const runSubtleLoop = useSubtleLoop && !forceFallback && hasSubtleDigest();
  const prefix = `${challenge.salt}:`;
  const prefixBytes = textEncoder.encode(prefix);
  const stepYield = Math.max(64, Number.isFinite(yieldEvery) ? Math.trunc(yieldEvery) : YIELD_INTERVAL);
  const useFastShortBlock = prefixBytes.length <= 44 && safeMaxIterations <= MAX_SHORT_BLOCK_ITERATIONS;
  const block = new Uint8Array(64);
  if (useFastShortBlock) block.set(prefixBytes);
  const [blockView, w, shaState, digest] = [new DataView(block.buffer), new Uint32Array(64), new Uint32Array(8), new Uint8Array(32)];
  const digestView = new DataView(digest.buffer);
  const yielder = createEventLoopYielder();
  let nonce = 0; let sinceYield = 0;
  try {
    while (nonce < safeMaxIterations) {
      if (signal?.aborted) throw makeAbortError();
      if (Date.now() >= deadlineAt) throw new ApiError(408, "Превышено время ожидания проверки браузера (Proof-of-Work).");
      if (runSubtleLoop) {
        const batchCount = Math.min(SUBTLE_BATCH_SIZE, safeMaxIterations - nonce, stepYield - sinceYield);
        const tasks: Promise<ArrayBuffer>[] = new Array<Promise<ArrayBuffer>>(batchCount);
        for (let i = 0; i < batchCount; i += 1) tasks[i] = globalThis.crypto.subtle.digest("SHA-256", textEncoder.encode(`${prefix}${nonce + i}`));
        const buffers = await Promise.all(tasks);
        for (let i = 0; i < batchCount; i += 1) {
          if (hasLeadingZeroBits(new Uint8Array(buffers[i]), bits)) return makePowSolution(challenge, nonce + i, bits);
        }
        nonce += batchCount; sinceYield += batchCount;
      } else {
        const sliceEnd = Math.min(safeMaxIterations, nonce + (stepYield - sinceYield));
        for (; nonce < sliceEnd; nonce += 1) {
          if (useFastShortBlock) sha256ShortBlock(prefixBytes, nonce, block, blockView, w, shaState, digestView);
          else sha256Into(textEncoder.encode(`${prefix}${nonce}`), digestView, w, shaState);
          if (hasLeadingZeroBits(digest, bits)) {
            const verified = await sha256Bytes(textEncoder.encode(`${prefix}${nonce}`), forceFallback);
            if (hasLeadingZeroBits(verified, bits)) return makePowSolution(challenge, nonce, bits);
          }
        }
        sinceYield = stepYield;
      }
      if (sinceYield >= stepYield) { sinceYield = 0; await yielder.yield(signal); }
    }
  } finally { yielder.close(); }
  throw new Error("Не удалось завершить проверку браузера (Proof-of-Work). Попробуйте ещё раз.");
}

/** Решает SHA-256 Proof-of-Work (в Web Worker при доступности, иначе в async JS-цикле). */
export async function solvePowChallenge(challenge: PowChallenge, options: SolvePowOptions = {}): Promise<PowSolution> {
  if (options.signal?.aborted) throw makeAbortError();
  if (!Number.isFinite(challenge.difficulty_bits) || challenge.difficulty_bits < 0 || challenge.difficulty_bits > 32) {
    throw new Error("Некорректная сложность проверки браузера (Proof-of-Work).");
  }
  const bits = Math.trunc(challenge.difficulty_bits);
  if (bits > 0 && (!challenge.salt || typeof challenge.salt !== "string")) {
    throw new Error("Некорректные параметры проверки браузера (Proof-of-Work).");
  }
  const safeMax = Number.isFinite(options.maxIterations) && (options.maxIterations ?? 0) > 0
    ? Math.trunc(options.maxIterations ?? DEFAULT_MAX_ITERATIONS) : DEFAULT_MAX_ITERATIONS;
  const remainingChallengeMs = challenge.expires_at
    ? Math.max(2_000, (challenge.expires_at - Math.floor(Date.now() / 1000) - 3) * 1000) : 15_000;
  const deadlineMs = options.timeoutMs ?? Math.min(15_000, remainingChallengeMs);
  const deadlineAt = Date.now() + Math.max(50, deadlineMs);
  if (typeof Worker === "function" && !options.useSubtleLoop && !options.forceFallback) {
    try { return await solveInPowWorker(challenge, bits, safeMax, deadlineMs, deadlineAt, options.signal); }
    catch (err) { if (!(err instanceof WorkerInitError)) throw err; }
  }
  return solvePowAsyncLoop(challenge, bits, safeMax, deadlineAt, options);
}

/** Кодирует решение PoW в base64-JSON для заголовка `X-Pow-Solution`. */
export function encodePowSolution(solution: PowSolution): string {
  const bytes = textEncoder.encode(JSON.stringify(solution));
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  return globalThis.btoa(binary);
}

function delayMs(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) { reject(makeAbortError()); return; }
    const timer = globalThis.setTimeout(() => { signal?.removeEventListener("abort", onAbort); resolve(); }, ms);
    const onAbort = () => { globalThis.clearTimeout(timer); reject(makeAbortError()); };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function mergeHeaders(base: HeadersInit | undefined, extra: Record<string, string>): Record<string, string> {
  const merged: Record<string, string> = {};
  if (base instanceof Headers) base.forEach((value, key) => { merged[key] = value; });
  else if (Array.isArray(base)) for (const [key, value] of base) merged[key] = value;
  else if (base) Object.assign(merged, base);
  return Object.assign(merged, extra);
}

/** Запрашивает PoW-задачу с `GET /api/auth/pow-challenge` (таймаут, 1 retry на 502/503/504). */
export async function fetchPowChallenge(options: PowHeaderOptions = {}): Promise<PowChallenge> {
  const fetchFn = options.fetchFn ?? globalThis.fetch;
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const externalSignal = options.signal;
  for (let attempt = 1; attempt <= 2; attempt += 1) {
    const controller = new AbortController();
    let timedOut = false;
    const onExternalAbort = () => controller.abort();
    if (externalSignal) {
      if (externalSignal.aborted) throw makeAbortError();
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
    const timer = timeoutMs > 0 ? globalThis.setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs) : 0;
    let shouldRetry = false;
    try {
      const res = await fetchFn(`${API_PREFIX}${POW_CHALLENGE_PATH}`, {
        method: "GET", credentials: "include", cache: "no-store",
        signal: controller.signal, headers: { Accept: "application/json" },
      });
      if (attempt < 2 && (res.status === 502 || res.status === 503 || res.status === 504)) {
        shouldRetry = true;
      } else if (!res.ok) {
        const detail = await extractDetail(res);
        if (res.status === 429) throw new ApiError(429, formatRateLimitMessage(res, detail));
        throw new ApiError(res.status, detail);
      } else {
        let payload: PowChallenge;
        try { payload = (await res.json()) as PowChallenge; } catch (parseErr) {
          if (timedOut || isAbortError(parseErr)) throw parseErr;
          throw new ApiError(502, "Некорректный ответ проверки браузера. Повторите отправку.");
        }
        if (payload.enabled && payload.required && (!payload.salt || !payload.signature || !Number.isFinite(payload.difficulty_bits) || payload.difficulty_bits <= 0)) {
          throw new ApiError(502, "Некорректные параметры проверки браузера. Повторите отправку.");
        }
        return payload;
      }
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (timedOut) { if (attempt < 2) shouldRetry = true; else throw new ApiError(408, "Превышено время ожидания проверки браузера. Попробуйте ещё раз."); }
      else if (isAbortError(error)) throw error;
      else if (attempt < 2) shouldRetry = true;
      else throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
    } finally {
      if (timer) globalThis.clearTimeout(timer);
      externalSignal?.removeEventListener("abort", onExternalAbort);
    }
    if (shouldRetry) await delayMs(CHALLENGE_RETRY_DELAY_MS, externalSignal);
  }
  throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
}

/** Возвращает `{ "X-Pow-Solution": ... }` при `required: true` или `{}`. */
export async function getPowHeader(options: PowHeaderOptions = {}): Promise<Record<string, string>> {
  const challenge = await fetchPowChallenge(options);
  if (!challenge.enabled || !challenge.required) return {};
  const solution = await solvePowChallenge(challenge, { signal: options.signal, forceFallback: options.forceFallback, timeoutMs: options.timeoutMs });
  return { [POW_HEADER_NAME]: encodePowSolution(solution) };
}

/** Выполняет write-запрос с автоматическим PoW и одноразовым повтором при HTTP 428. */
export async function requestWithPow<T>(path: string, options: RequestOptions = {}): Promise<T> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const powHeaders = await getPowHeader({ signal: options.signal ?? undefined, timeoutMs: options.timeoutMs });
    try {
      return await request<T>(path, { ...options, headers: mergeHeaders(options.headers, powHeaders) });
    } catch (error) {
      if (attempt === 0 && error instanceof ApiError && error.status === 428) continue;
      throw error;
    }
  }
  throw new ApiError(428, "Требуется подтверждение защиты от спама. Повторите отправку.");
}
