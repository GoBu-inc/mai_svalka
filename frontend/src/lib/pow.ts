/**
 * Self-hosted SHA-256 Proof-of-Work (ALTCHA-стиль, 0 внешних CDN) — Трек A.3.
 *
 * Получает задачу с `GET /api/auth/pow-challenge`, решает её через Web Crypto API
 * (`crypto.subtle.digest("SHA-256", ...)`) с чистым JS SHA-256 fallback для
 * non-HTTPS окружений (`http://192.168...`), уступая event loop каждые 2048
 * итераций, чтобы не фризить UI.
 */
import {
  API_PREFIX,
  ApiError,
  DEFAULT_TIMEOUT_MS,
  extractDetail,
  formatRateLimitMessage,
  isAbortError,
  request,
  type RequestOptions,
} from "../api/client";

export const POW_HEADER_NAME = "X-Pow-Solution";
const POW_CHALLENGE_PATH = "/auth/pow-challenge";
const YIELD_INTERVAL = 2048;
const SUBTLE_BATCH_SIZE = 64;
const DEFAULT_MAX_ITERATIONS = 25_000_000;
const MAX_SHORT_BLOCK_ITERATIONS = 99_999_999_999;
const CHALLENGE_RETRY_DELAY_MS = 300;

export interface PowChallenge {
  enabled: boolean;
  required: boolean;
  algorithm: "SHA-256";
  salt: string;
  challenge: string;
  difficulty_bits: number;
  expires_at: number;
  signature: string;
}

export interface PowSolution {
  salt: string;
  nonce: number;
  expires_at: number;
  difficulty_bits: number;
  signature: string;
}

export interface SolvePowOptions {
  signal?: AbortSignal;
  forceFallback?: boolean;
  /** Принудительный пошаговый цикл через `crypto.subtle.digest` (для тестов совместимости). */
  useSubtleLoop?: boolean;
  maxIterations?: number;
  yieldEvery?: number;
}

export interface PowHeaderOptions {
  signal?: AbortSignal;
  fetchFn?: typeof fetch;
  forceFallback?: boolean;
  timeoutMs?: number;
}

// Стандартные константы FIPS 180-4 SHA-256.
const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const SHA256_IV = new Uint32Array([
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
]);

const textEncoder = new TextEncoder();

/** Одна 64-байтная итерация сжатия FIPS 180-4 SHA-256 (общая для multi-block и hot short-block). */
function compressSha256Block(
  state: Uint32Array,
  view: DataView,
  offset: number,
  w: Uint32Array,
): void {
  for (let i = 0; i < 16; i += 1) {
    w[i] = view.getUint32(offset + i * 4, false);
  }
  for (let i = 16; i < 64; i += 1) {
    const w15 = w[i - 15];
    const s0 = ((w15 >>> 7) | (w15 << 25)) ^ ((w15 >>> 18) | (w15 << 14)) ^ (w15 >>> 3);
    const w2 = w[i - 2];
    const s1 = ((w2 >>> 17) | (w2 << 15)) ^ ((w2 >>> 19) | (w2 << 13)) ^ (w2 >>> 10);
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
  }

  let a = state[0];
  let b = state[1];
  let c = state[2];
  let d = state[3];
  let e = state[4];
  let f = state[5];
  let g = state[6];
  let h = state[7];

  for (let i = 0; i < 64; i += 1) {
    const s1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
    const ch = (e & f) ^ (~e & g);
    const temp1 = (h + s1 + ch + SHA256_K[i] + w[i]) >>> 0;
    const s0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
    const maj = (a & b) ^ (a & c) ^ (b & c);
    const temp2 = (s0 + maj) >>> 0;

    h = g;
    g = f;
    f = e;
    e = (d + temp1) >>> 0;
    d = c;
    c = b;
    b = a;
    a = (temp1 + temp2) >>> 0;
  }

  state[0] = (state[0] + a) >>> 0;
  state[1] = (state[1] + b) >>> 0;
  state[2] = (state[2] + c) >>> 0;
  state[3] = (state[3] + d) >>> 0;
  state[4] = (state[4] + e) >>> 0;
  state[5] = (state[5] + f) >>> 0;
  state[6] = (state[6] + g) >>> 0;
  state[7] = (state[7] + h) >>> 0;
}

function writeSha256State(state: Uint32Array, outView: DataView): void {
  for (let i = 0; i < 8; i += 1) {
    outView.setUint32(i * 4, state[i], false);
  }
}

/**
 * Внутренняя функция SHA-256 с переиспользованием буферов `state`/`w` (без лишних
 * аллокаций в цикле PoW — ~150–300 мс для 18 бит вместо ~6–7 с при вызове Promise
 * `crypto.subtle.digest` на каждую итерацию).
 */
function sha256Into(
  input: Uint8Array,
  outView: DataView,
  w: Uint32Array,
  state: Uint32Array,
): void {
  const len = input.length;
  const bitLen = len * 8;
  const paddedLen = Math.ceil((len + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLen);
  padded.set(input);
  padded[len] = 0x80;

  const view = new DataView(padded.buffer);
  view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  view.setUint32(paddedLen - 4, bitLen >>> 0, false);

  state.set(SHA256_IV);
  for (let offset = 0; offset < paddedLen; offset += 64) {
    compressSha256Block(state, view, offset, w);
  }
  writeSha256State(state, outView);
}

/**
 * Чистый JS SHA-256 (FIPS 180-4) без внешних зависимостей.
 * Используется как fallback, если `crypto.subtle` недоступен (например, non-HTTPS LAN).
 */
export function sha256Fallback(input: Uint8Array): Uint8Array {
  const out = new Uint8Array(32);
  sha256Into(input, new DataView(out.buffer), new Uint32Array(64), new Uint32Array(8));
  return out;
}

/**
 * Быстрая одноблочная SHA-256 для коротких ASCII-строк `salt:nonce` (<= 55 байт)
 * без промежуточных аллокаций внутри цикла PoW.
 */
function sha256ShortBlock(
  prefixBytes: Uint8Array,
  nonce: number,
  block: Uint8Array,
  blockView: DataView,
  w: Uint32Array,
  state: Uint32Array,
  outView: DataView,
): void {
  let len = prefixBytes.length;
  if (nonce === 0) {
    block[len] = 48;
    len += 1;
  } else {
    let n = nonce;
    let digits = 0;
    let tmp = n;
    while (tmp > 0) {
      digits += 1;
      tmp = Math.floor(tmp / 10);
    }
    for (let pos = len + digits - 1; pos >= len; pos -= 1) {
      block[pos] = 48 + (n % 10);
      n = Math.floor(n / 10);
    }
    len += digits;
  }

  block[len] = 0x80;
  for (let i = len + 1; i < 56; i += 1) {
    block[i] = 0;
  }
  blockView.setUint32(56, 0, false);
  blockView.setUint32(60, len * 8, false);

  state.set(SHA256_IV);
  compressSha256Block(state, blockView, 0, w);
  writeSha256State(state, outView);
}

function hasSubtleDigest(): boolean {
  return (
    typeof globalThis.crypto === "object" &&
    globalThis.crypto !== null &&
    typeof globalThis.crypto.subtle === "object" &&
    globalThis.crypto.subtle !== null &&
    typeof globalThis.crypto.subtle.digest === "function"
  );
}

/** Вычисляет SHA-256 через Web Crypto API с автоматическим fallback на чистый JS. */
export async function sha256Bytes(
  input: Uint8Array,
  forceFallback = false,
): Promise<Uint8Array> {
  if (!forceFallback && hasSubtleDigest()) {
    const copy = new Uint8Array(input.byteLength);
    copy.set(input);
    const buffer = await globalThis.crypto.subtle.digest("SHA-256", copy);
    return new Uint8Array(buffer);
  }
  return sha256Fallback(input);
}

/** Проверяет наличие не менее `difficultyBits` ведущих нулевых бит в хэше. */
export function hasLeadingZeroBits(digest: Uint8Array, difficultyBits: number): boolean {
  if (difficultyBits <= 0) return true;
  if (difficultyBits > digest.length * 8) return false;
  const fullBytes = difficultyBits >> 3;
  const remBits = difficultyBits & 7;
  for (let i = 0; i < fullBytes; i += 1) {
    if (digest[i] !== 0) return false;
  }
  if (remBits > 0) {
    const mask = (0xff << (8 - remBits)) & 0xff;
    if ((digest[fullBytes] & mask) !== 0) return false;
  }
  return true;
}

function makeAbortError(): DOMException {
  return new DOMException("Запрос отменён", "AbortError");
}

interface EventLoopYielder {
  yield(signal?: AbortSignal): Promise<void>;
  close(): void;
}

/**
 * Макротаск-уступка event loop без 4ms-клампа вложенных `setTimeout(..., 0)`
 * в браузерах (HTML Standard §8.6): использует `MessageChannel`, с fallback на
 * `setTimeout(..., 0)`. Закрывает порты в `close()`, не оставляя открытых дескрипторов.
 */
function createEventLoopYielder(): EventLoopYielder {
  if (typeof MessageChannel === "function") {
    const channel = new MessageChannel();
    return {
      yield(signal?: AbortSignal): Promise<void> {
        if (signal?.aborted) {
          return Promise.reject(makeAbortError());
        }
        return new Promise<void>((resolve, reject) => {
          const onAbort = () => {
            channel.port1.onmessage = null;
            reject(makeAbortError());
          };
          channel.port1.onmessage = () => {
            channel.port1.onmessage = null;
            signal?.removeEventListener("abort", onAbort);
            resolve();
          };
          signal?.addEventListener("abort", onAbort, { once: true });
          channel.port2.postMessage(undefined);
        });
      },
      close(): void {
        channel.port1.onmessage = null;
        channel.port1.close();
        channel.port2.close();
      },
    };
  }
  return {
    yield(signal?: AbortSignal): Promise<void> {
      if (signal?.aborted) {
        return Promise.reject(makeAbortError());
      }
      return new Promise<void>((resolve, reject) => {
        const timer = globalThis.setTimeout(() => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        }, 0);
        const onAbort = () => {
          globalThis.clearTimeout(timer);
          reject(makeAbortError());
        };
        signal?.addEventListener("abort", onAbort, { once: true });
      });
    },
    close(): void {
      // Нечего освобождать для setTimeout-фолбэка.
    },
  };
}

/**
 * Решает SHA-256 Proof-of-Work в фоне, отдавая управление event loop каждые `yieldEvery`
 * итераций (по умолчанию 2048), чтобы интерфейс оставался отзывчивым.
 */
export async function solvePowChallenge(
  challenge: PowChallenge,
  options: SolvePowOptions = {},
): Promise<PowSolution> {
  const {
    signal,
    forceFallback = false,
    useSubtleLoop = false,
    maxIterations = DEFAULT_MAX_ITERATIONS,
    yieldEvery = YIELD_INTERVAL,
  } = options;

  if (signal?.aborted) {
    throw makeAbortError();
  }

  if (
    !Number.isFinite(challenge.difficulty_bits) ||
    challenge.difficulty_bits < 0 ||
    challenge.difficulty_bits > 32
  ) {
    throw new Error("Некорректная сложность проверки браузера (Proof-of-Work).");
  }
  const bits = Math.trunc(challenge.difficulty_bits);
  if (bits > 0 && (!challenge.salt || typeof challenge.salt !== "string")) {
    throw new Error("Некорректные параметры проверки браузера (Proof-of-Work).");
  }
  const safeMaxIterations =
    Number.isFinite(maxIterations) && maxIterations > 0
      ? Math.trunc(maxIterations)
      : DEFAULT_MAX_ITERATIONS;
  const runSubtleLoop = useSubtleLoop && !forceFallback && hasSubtleDigest();
  const prefix = `${challenge.salt}:`;
  const prefixBytes = textEncoder.encode(prefix);
  const stepYield = Math.max(64, Number.isFinite(yieldEvery) ? Math.trunc(yieldEvery) : YIELD_INTERVAL);
  const useFastShortBlock =
    prefixBytes.length <= 44 && safeMaxIterations <= MAX_SHORT_BLOCK_ITERATIONS;

  const block = new Uint8Array(64);
  if (useFastShortBlock) {
    block.set(prefixBytes);
  }
  const blockView = new DataView(block.buffer);
  const w = new Uint32Array(64);
  const shaState = new Uint32Array(8);
  const digest = new Uint8Array(32);
  const digestView = new DataView(digest.buffer);
  const yielder = createEventLoopYielder();

  let nonce = 0;
  let sinceYield = 0;

  try {
    while (nonce < safeMaxIterations) {
      if (signal?.aborted) {
        throw makeAbortError();
      }

      if (runSubtleLoop) {
        const batchCount = Math.min(
          SUBTLE_BATCH_SIZE,
          safeMaxIterations - nonce,
          stepYield - sinceYield,
        );
        const tasks: Promise<ArrayBuffer>[] = new Array<Promise<ArrayBuffer>>(batchCount);
        for (let i = 0; i < batchCount; i += 1) {
          const bytes = textEncoder.encode(`${prefix}${nonce + i}`);
          tasks[i] = globalThis.crypto.subtle.digest("SHA-256", bytes);
        }
        const buffers = await Promise.all(tasks);
        for (let i = 0; i < batchCount; i += 1) {
          if (hasLeadingZeroBits(new Uint8Array(buffers[i]), bits)) {
            return {
              salt: challenge.salt,
              nonce: nonce + i,
              expires_at: challenge.expires_at,
              difficulty_bits: bits,
              signature: challenge.signature,
            };
          }
        }
        nonce += batchCount;
        sinceYield += batchCount;
      } else {
        const sliceEnd = Math.min(safeMaxIterations, nonce + (stepYield - sinceYield));
        for (; nonce < sliceEnd; nonce += 1) {
          if (useFastShortBlock) {
            sha256ShortBlock(prefixBytes, nonce, block, blockView, w, shaState, digestView);
          } else {
            sha256Into(textEncoder.encode(`${prefix}${nonce}`), digestView, w, shaState);
          }
          if (hasLeadingZeroBits(digest, bits)) {
            // Финальная верификация найденного решения через Web Crypto API (если доступен).
            const verified = await sha256Bytes(
              textEncoder.encode(`${prefix}${nonce}`),
              forceFallback,
            );
            if (hasLeadingZeroBits(verified, bits)) {
              return {
                salt: challenge.salt,
                nonce,
                expires_at: challenge.expires_at,
                difficulty_bits: bits,
                signature: challenge.signature,
              };
            }
          }
        }
        sinceYield = stepYield;
      }

      if (sinceYield >= stepYield) {
        sinceYield = 0;
        await yielder.yield(signal);
      }
    }
  } finally {
    yielder.close();
  }

  throw new Error("Не удалось завершить проверку браузера (Proof-of-Work). Попробуйте ещё раз.");
}

/** Кодирует решение PoW в base64-JSON для заголовка `X-Pow-Solution`. */
export function encodePowSolution(solution: PowSolution): string {
  const bytes = textEncoder.encode(JSON.stringify(solution));
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return globalThis.btoa(binary);
}

function delayMs(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(makeAbortError());
      return;
    }
    const timer = globalThis.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      globalThis.clearTimeout(timer);
      reject(makeAbortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function mergeHeaders(
  base: HeadersInit | undefined,
  extra: Record<string, string>,
): Record<string, string> {
  const merged: Record<string, string> = {};
  if (base instanceof Headers) {
    base.forEach((value, key) => {
      merged[key] = value;
    });
  } else if (Array.isArray(base)) {
    for (const [key, value] of base) {
      merged[key] = value;
    }
  } else if (base) {
    Object.assign(merged, base);
  }
  Object.assign(merged, extra);
  return merged;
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
      if (externalSignal.aborted) {
        throw makeAbortError();
      }
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }

    const timer =
      timeoutMs > 0
        ? globalThis.setTimeout(() => {
            timedOut = true;
            controller.abort();
          }, timeoutMs)
        : 0;

    let res: Response;
    try {
      res = await fetchFn(`${API_PREFIX}${POW_CHALLENGE_PATH}`, {
        method: "GET",
        credentials: "include",
        cache: "no-store",
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
    } catch (error) {
      if (timer) globalThis.clearTimeout(timer);
      externalSignal?.removeEventListener("abort", onExternalAbort);

      if (timedOut) {
        if (attempt < 2) {
          await delayMs(CHALLENGE_RETRY_DELAY_MS, externalSignal);
          continue;
        }
        throw new ApiError(408, "Превышено время ожидания проверки браузера. Попробуйте ещё раз.");
      }
      if (isAbortError(error)) {
        throw error;
      }
      if (attempt < 2) {
        await delayMs(CHALLENGE_RETRY_DELAY_MS, externalSignal);
        continue;
      }
      throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
    }

    if (timer) globalThis.clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);

    if (attempt < 2 && (res.status === 502 || res.status === 503 || res.status === 504)) {
      await delayMs(CHALLENGE_RETRY_DELAY_MS, externalSignal);
      continue;
    }

    if (!res.ok) {
      const detail = await extractDetail(res);
      if (res.status === 429) {
        throw new ApiError(429, formatRateLimitMessage(res, detail));
      }
      throw new ApiError(res.status, detail);
    }

    let payload: PowChallenge;
    try {
      payload = (await res.json()) as PowChallenge;
    } catch {
      throw new ApiError(502, "Некорректный ответ проверки браузера. Повторите отправку.");
    }
    if (
      payload.enabled &&
      payload.required &&
      (!payload.salt ||
        !payload.signature ||
        !Number.isFinite(payload.difficulty_bits) ||
        payload.difficulty_bits <= 0)
    ) {
      throw new ApiError(502, "Некорректные параметры проверки браузера. Повторите отправку.");
    }
    return payload;
  }

  throw new ApiError(0, "Сервер недоступен. Проверьте соединение и попробуйте снова.");
}

/**
 * Возвращает `{ "X-Pow-Solution": ... }`, если сервер требует PoW (`required: true`),
 * либо пустой объект `{}` при `required: false` (0 задержки для `verified_tg` и dev).
 */
export async function getPowHeader(
  options: PowHeaderOptions = {},
): Promise<Record<string, string>> {
  const challenge = await fetchPowChallenge(options);
  if (!challenge.enabled || !challenge.required) {
    return {};
  }
  const solution = await solvePowChallenge(challenge, {
    signal: options.signal,
    forceFallback: options.forceFallback,
  });
  return { [POW_HEADER_NAME]: encodePowSolution(solution) };
}

/** Выполняет write-запрос с автоматическим PoW и одноразовым повтором при HTTP 428. */
export async function requestWithPow<T>(path: string, options: RequestOptions = {}): Promise<T> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const powHeaders = await getPowHeader({
      signal: options.signal ?? undefined,
      timeoutMs: options.timeoutMs,
    });
    try {
      return await request<T>(path, {
        ...options,
        headers: mergeHeaders(options.headers, powHeaders),
      });
    } catch (error) {
      if (attempt === 0 && error instanceof ApiError && error.status === 428) {
        continue;
      }
      throw error;
    }
  }
  throw new ApiError(428, "Требуется подтверждение защиты от спама. Повторите отправку.");
}
