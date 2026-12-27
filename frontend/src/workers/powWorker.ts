/**
 * Web Worker и чистый FIPS 180-4 SHA-256 для фонового решения Proof-of-Work.
 */

export interface PowWorkerChallenge {
  salt: string;
  difficulty_bits: number;
  expires_at: number;
  signature: string;
}

export interface PowWorkerSolution {
  salt: string;
  nonce: number;
  expires_at: number;
  difficulty_bits: number;
  signature: string;
}

export interface PowWorkerRequest {
  id: number;
  challenge: PowWorkerChallenge;
  maxIterations?: number;
  deadlineAt?: number;
}

export type PowWorkerResponse =
  | { id: number; ok: true; solution: PowWorkerSolution }
  | { id: number; ok: false; code: "timeout" | "error"; message: string };

const YIELD_CHECK_INTERVAL = 2048;
const DEFAULT_MAX_ITERATIONS = 25_000_000;
const MAX_SHORT_BLOCK_ITERATIONS = 99_999_999_999;
const textEncoder = new TextEncoder();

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

export function compressSha256Block(state: Uint32Array, view: DataView, offset: number, w: Uint32Array): void {
  for (let i = 0; i < 16; i += 1) w[i] = view.getUint32(offset + i * 4, false);
  for (let i = 16; i < 64; i += 1) {
    const w15 = w[i - 15];
    const s0 = ((w15 >>> 7) | (w15 << 25)) ^ ((w15 >>> 18) | (w15 << 14)) ^ (w15 >>> 3);
    const w2 = w[i - 2];
    const s1 = ((w2 >>> 17) | (w2 << 15)) ^ ((w2 >>> 19) | (w2 << 13)) ^ (w2 >>> 10);
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
  }
  let [a, b, c, d, e, f, g, h] = [state[0], state[1], state[2], state[3], state[4], state[5], state[6], state[7]];
  for (let i = 0; i < 64; i += 1) {
    const s1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
    const ch = (e & f) ^ (~e & g);
    const temp1 = (h + s1 + ch + SHA256_K[i] + w[i]) >>> 0;
    const s0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
    const maj = (a & b) ^ (a & c) ^ (b & c);
    const temp2 = (s0 + maj) >>> 0;
    h = g; g = f; f = e; e = (d + temp1) >>> 0;
    d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
  }
  state[0] = (state[0] + a) >>> 0; state[1] = (state[1] + b) >>> 0;
  state[2] = (state[2] + c) >>> 0; state[3] = (state[3] + d) >>> 0;
  state[4] = (state[4] + e) >>> 0; state[5] = (state[5] + f) >>> 0;
  state[6] = (state[6] + g) >>> 0; state[7] = (state[7] + h) >>> 0;
}

export function sha256Into(input: Uint8Array, outView: DataView, w: Uint32Array, state: Uint32Array): void {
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
  for (let offset = 0; offset < paddedLen; offset += 64) compressSha256Block(state, view, offset, w);
  for (let i = 0; i < 8; i += 1) outView.setUint32(i * 4, state[i], false);
}

export function sha256Fallback(input: Uint8Array): Uint8Array {
  const out = new Uint8Array(32);
  sha256Into(input, new DataView(out.buffer), new Uint32Array(64), new Uint32Array(8));
  return out;
}

export function sha256ShortBlock(
  prefixBytes: Uint8Array, nonce: number, block: Uint8Array,
  blockView: DataView, w: Uint32Array, state: Uint32Array, outView: DataView,
): void {
  let len = prefixBytes.length;
  if (nonce === 0) {
    block[len] = 48;
    len += 1;
  } else {
    let n = nonce;
    let digits = 0;
    for (let tmp = n; tmp > 0; tmp = Math.floor(tmp / 10)) digits += 1;
    for (let pos = len + digits - 1; pos >= len; pos -= 1) {
      block[pos] = 48 + (n % 10);
      n = Math.floor(n / 10);
    }
    len += digits;
  }
  block[len] = 0x80;
  for (let i = len + 1; i < 56; i += 1) block[i] = 0;
  blockView.setUint32(56, 0, false);
  blockView.setUint32(60, len * 8, false);
  state.set(SHA256_IV);
  compressSha256Block(state, blockView, 0, w);
  for (let i = 0; i < 8; i += 1) outView.setUint32(i * 4, state[i], false);
}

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

export class PowTimeoutError extends Error {
  constructor(message = "Превышено время ожидания проверки браузера (Proof-of-Work).") {
    super(message);
    this.name = "PowTimeoutError";
  }
}

export function solvePowSync(
  challenge: PowWorkerChallenge,
  options: { maxIterations?: number; deadlineAt?: number } = {},
): PowWorkerSolution {
  const bits = Math.trunc(challenge.difficulty_bits);
  const safeMax =
    Number.isFinite(options.maxIterations) && (options.maxIterations ?? 0) > 0
      ? Math.trunc(options.maxIterations ?? DEFAULT_MAX_ITERATIONS)
      : DEFAULT_MAX_ITERATIONS;
  const deadlineAt = options.deadlineAt ?? 0;
  const prefix = `${challenge.salt}:`;
  const prefixBytes = textEncoder.encode(prefix);
  const useFastShortBlock = prefixBytes.length <= 44 && safeMax <= MAX_SHORT_BLOCK_ITERATIONS;
  const block = new Uint8Array(64);
  if (useFastShortBlock) block.set(prefixBytes);
  const blockView = new DataView(block.buffer);
  const w = new Uint32Array(64);
  const state = new Uint32Array(8);
  const digest = new Uint8Array(32);
  const digestView = new DataView(digest.buffer);

  for (let nonce = 0; nonce < safeMax; nonce += 1) {
    if (deadlineAt > 0 && nonce > 0 && nonce % YIELD_CHECK_INTERVAL === 0 && Date.now() >= deadlineAt) {
      throw new PowTimeoutError();
    }
    if (useFastShortBlock) {
      sha256ShortBlock(prefixBytes, nonce, block, blockView, w, state, digestView);
    } else {
      sha256Into(textEncoder.encode(`${prefix}${nonce}`), digestView, w, state);
    }
    if (hasLeadingZeroBits(digest, bits)) {
      return {
        salt: challenge.salt,
        nonce,
        expires_at: challenge.expires_at,
        difficulty_bits: bits,
        signature: challenge.signature,
      };
    }
  }
  throw new Error("Не удалось завершить проверку браузера (Proof-of-Work). Попробуйте ещё раз.");
}

if (typeof window === "undefined" && typeof self !== "undefined" && typeof self.postMessage === "function") {
  self.onmessage = (event: MessageEvent<PowWorkerRequest>) => {
    const { id, challenge, maxIterations, deadlineAt } = event.data;
    try {
      const solution = solvePowSync(challenge, { maxIterations, deadlineAt });
      self.postMessage({ id, ok: true, solution } satisfies PowWorkerResponse);
    } catch (error) {
      const isTimeout = error instanceof PowTimeoutError;
      const message = error instanceof Error ? error.message : "Не удалось завершить проверку браузера (Proof-of-Work).";
      self.postMessage({ id, ok: false, code: isTimeout ? "timeout" : "error", message } satisfies PowWorkerResponse);
    }
  };
}
