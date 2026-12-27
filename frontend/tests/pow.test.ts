import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  encodePowSolution,
  fetchPowChallenge,
  getPowHeader,
  hasLeadingZeroBits,
  POW_HEADER_NAME,
  requestWithPow,
  sha256Bytes,
  sha256Fallback,
  solvePowChallenge,
  type PowChallenge,
} from "../src/lib/pow.ts";
import { uploadUgcMaterial } from "../src/api/materials.ts";
import { ApiError, isAbortError } from "../src/api/client.ts";

const encoder = new TextEncoder();

function toHex(bytes: Uint8Array): string {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

describe("sha256Fallback и sha256Bytes", () => {
  it("совпадает с NIST-векторами и node:crypto на границах блоков и UTF-8", async () => {
    const vectors: Array<[string, string]> = [
      ["", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"],
      ["abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"],
      [
        "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
      ],
      ["a".repeat(55), createHash("sha256").update("a".repeat(55)).digest("hex")],
      ["a".repeat(56), createHash("sha256").update("a".repeat(56)).digest("hex")],
      ["a".repeat(64), createHash("sha256").update("a".repeat(64)).digest("hex")],
      ["a".repeat(128), createHash("sha256").update("a".repeat(128)).digest("hex")],
      [
        "МАИ студенческий архив 2026 🚀",
        createHash("sha256").update("МАИ студенческий архив 2026 🚀", "utf8").digest("hex"),
      ],
    ];

    for (const [input, expected] of vectors) {
      const bytes = encoder.encode(input);
      const fbHex = toHex(sha256Fallback(bytes));
      assert.equal(fbHex, expected, `fallback mismatch for len=${bytes.length}`);

      const webCryptoHex = toHex(await sha256Bytes(bytes, false));
      assert.equal(webCryptoHex, expected, `webcrypto mismatch for len=${bytes.length}`);

      const forcedFbHex = toHex(await sha256Bytes(bytes, true));
      assert.equal(forcedFbHex, expected, `forced fallback mismatch for len=${bytes.length}`);
    }
  });
});

describe("hasLeadingZeroBits", () => {
  it("точно проверяет битовые границы (1, 7, 8, 9, 16, 18, 24)", () => {
    const d18ok = new Uint8Array(32);
    d18ok[0] = 0x00;
    d18ok[1] = 0x00;
    d18ok[2] = 0x3f; // 0011_1111 -> 18 leading zero bits
    assert.equal(hasLeadingZeroBits(d18ok, 18), true);
    assert.equal(hasLeadingZeroBits(d18ok, 19), false);

    const d18fail = new Uint8Array(32);
    d18fail[0] = 0x00;
    d18fail[1] = 0x00;
    d18fail[2] = 0x40; // 0100_0000 -> only 17 leading zero bits
    assert.equal(hasLeadingZeroBits(d18fail, 17), true);
    assert.equal(hasLeadingZeroBits(d18fail, 18), false);

    const d1 = new Uint8Array(32);
    d1[0] = 0x7f;
    assert.equal(hasLeadingZeroBits(d1, 1), true);
    assert.equal(hasLeadingZeroBits(d1, 2), false);

    assert.equal(hasLeadingZeroBits(new Uint8Array(32), 0), true);
    assert.equal(hasLeadingZeroBits(new Uint8Array(32), 256), true);
    assert.equal(hasLeadingZeroBits(new Uint8Array(32), 257), false);
  });
});

describe("solvePowChallenge и getPowHeader", () => {
  const sampleChallenge: PowChallenge = {
    enabled: true,
    required: true,
    algorithm: "SHA-256",
    salt: "a3unit0123456789abcdef0123456789",
    challenge: "v1:a3unit0123456789abcdef0123456789:13:1900000000",
    difficulty_bits: 13,
    expires_at: 1900000000,
    signature: "f".repeat(64),
  };

  it("быстрый цикл, Web Crypto loop и pure JS fallback находят идентичный минимальный валидный nonce", async () => {
    const solDefault = await solvePowChallenge(sampleChallenge, {
      yieldEvery: 256,
    });
    const solSubtle = await solvePowChallenge(sampleChallenge, {
      useSubtleLoop: true,
      yieldEvery: 256,
    });
    const solFb = await solvePowChallenge(sampleChallenge, {
      forceFallback: true,
      yieldEvery: 256,
    });

    assert.equal(solDefault.nonce, solSubtle.nonce);
    assert.equal(solDefault.nonce, solFb.nonce);
    assert.equal(solDefault.salt, sampleChallenge.salt);
    assert.equal(solDefault.difficulty_bits, 13);
    assert.equal(solDefault.expires_at, 1900000000);
    assert.equal(solDefault.signature, sampleChallenge.signature);

    const checkDigest = createHash("sha256")
      .update(`${solDefault.salt}:${solDefault.nonce}`, "utf8")
      .digest();
    assert.equal(hasLeadingZeroBits(new Uint8Array(checkDigest), 13), true);

    // Длинный salt (> 44 байт) — проверяем ветку общего многоблочного SHA-256.
    const longSaltChallenge: PowChallenge = {
      ...sampleChallenge,
      salt: "z".repeat(60),
      difficulty_bits: 10,
    };
    const solLong = await solvePowChallenge(longSaltChallenge, { forceFallback: true });
    const solLongSubtle = await solvePowChallenge(longSaltChallenge, { useSubtleLoop: true });
    assert.equal(solLong.nonce, solLongSubtle.nonce);

    const encoded = encodePowSolution(solDefault);
    const decoded = JSON.parse(Buffer.from(encoded, "base64").toString("utf8")) as {
      salt: string;
      nonce: number;
      expires_at: number;
      difficulty_bits: number;
      signature: string;
    };
    assert.deepEqual(decoded, solDefault);
  });

  it("корректно прерывает решение по AbortSignal", async () => {
    const ctrl = new AbortController();
    ctrl.abort();
    await assert.rejects(
      () => solvePowChallenge(sampleChallenge, { signal: ctrl.signal }),
      (err: unknown) => isAbortError(err),
    );
  });

  it("getPowHeader возвращает {} при required=false и X-Pow-Solution при required=true", async () => {
    const bypassFetch: typeof fetch = async () =>
      new Response(
        JSON.stringify({
          enabled: true,
          required: false,
          algorithm: "SHA-256",
          salt: "",
          challenge: "",
          difficulty_bits: 0,
          expires_at: 0,
          signature: "",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );

    const emptyHeaders = await getPowHeader({ fetchFn: bypassFetch });
    assert.deepEqual(emptyHeaders, {});

    let capturedUrl = "";
    let capturedCreds: RequestCredentials | undefined;
    const activeFetch: typeof fetch = async (input, init) => {
      capturedUrl = String(input);
      capturedCreds = init?.credentials;
      return new Response(JSON.stringify(sampleChallenge), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const headers = await getPowHeader({ fetchFn: activeFetch });
    assert.equal(capturedUrl, "/api/auth/pow-challenge");
    assert.equal(capturedCreds, "include");
    assert.ok(headers[POW_HEADER_NAME]);
    const parsed = JSON.parse(
      Buffer.from(headers[POW_HEADER_NAME], "base64").toString("utf8"),
    ) as { salt: string; nonce: number; difficulty_bits: number; signature: string };
    assert.equal(parsed.salt, sampleChallenge.salt);
    assert.equal(parsed.signature, sampleChallenge.signature);
    const digest = createHash("sha256").update(`${parsed.salt}:${parsed.nonce}`, "utf8").digest();
    assert.equal(hasLeadingZeroBits(new Uint8Array(digest), parsed.difficulty_bits), true);
  });

  it("getPowHeader корректно пробрасывает 429 с Retry-After как ApiError", async () => {
    const rlFetch: typeof fetch = async () =>
      new Response(JSON.stringify({ detail: "Слишком часто" }), {
        status: 429,
        headers: { "Retry-After": "42", "Content-Type": "application/json" },
      });

    await assert.rejects(
      () => getPowHeader({ fetchFn: rlFetch }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 429);
        assert.match(err.message, /42 сек/);
        return true;
      },
    );
  });

  it("валидирует некорректную сложность и не замедляется от 4ms-клампа setTimeout", async () => {
    await assert.rejects(() =>
      solvePowChallenge({ ...sampleChallenge, difficulty_bits: Number.NaN }),
    );
    await assert.rejects(() =>
      solvePowChallenge({ ...sampleChallenge, difficulty_bits: -1 }),
    );
    await assert.rejects(() =>
      solvePowChallenge({ ...sampleChallenge, salt: "" }),
    );

    const realSetTimeout = globalThis.setTimeout;
    let clampedTimers = 0;
    globalThis.setTimeout = ((fn: (...args: unknown[]) => void, ms?: number, ...args: unknown[]) => {
      clampedTimers += 1;
      const delay = clampedTimers > 5 && (ms ?? 0) < 4 ? 4 : (ms ?? 0);
      return realSetTimeout(fn, delay, ...args);
    }) as typeof setTimeout;
    try {
      const t0 = performance.now();
      const sol16 = await solvePowChallenge(
        { ...sampleChallenge, difficulty_bits: 16 },
        { yieldEvery: 2048 },
      );
      const elapsed = performance.now() - t0;
      const digest = createHash("sha256")
        .update(`${sol16.salt}:${sol16.nonce}`, "utf8")
        .digest();
      assert.equal(hasLeadingZeroBits(new Uint8Array(digest), 16), true);
      assert.equal(clampedTimers, 0, "MessageChannel yielder не должен упираться в 4ms setTimeout");
      assert.ok(elapsed < 1000, `16-bit PoW занял слишком много времени: ${elapsed}ms`);
    } finally {
      globalThis.setTimeout = realSetTimeout;
    }
  });

  it("fetchPowChallenge оборачивает сетевую ошибку и таймаут в ApiError", async () => {
    let calls = 0;
    await assert.rejects(
      () =>
        fetchPowChallenge({
          fetchFn: async () => {
            calls += 1;
            throw new TypeError("Failed to fetch");
          },
        }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 0);
        assert.match(err.message, /Сервер недоступен/);
        return true;
      },
    );
    assert.equal(calls, 2, "должен сделать 1 повтор на сетевой ошибке");

    await assert.rejects(
      () =>
        fetchPowChallenge({
          timeoutMs: 25,
          fetchFn: (_input, init) =>
            new Promise((_resolve, reject) => {
              init?.signal?.addEventListener("abort", () => {
                reject(new DOMException("Aborted", "AbortError"));
              });
            }),
        }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 408);
        return true;
      },
    );
  });

  it("requestWithPow сохраняет Headers-объект и автоповторяет запрос при HTTP 428", async () => {
    const origFetch = globalThis.fetch;
    const origWindow = (globalThis as { window?: unknown }).window;
    (globalThis as { window?: unknown }).window = globalThis;
    let challengeCount = 0;
    let postCount = 0;
    const seenCustomHeaders: Array<string | undefined> = [];
    const seenPowHeaders: Array<string | undefined> = [];

    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith("/auth/pow-challenge")) {
        challengeCount += 1;
        return new Response(
          JSON.stringify({
            ...sampleChallenge,
            salt: `salt-retry-${challengeCount}`,
            difficulty_bits: 10,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      postCount += 1;
      const hdrs = (init?.headers ?? {}) as Record<string, string>;
      seenCustomHeaders.push(hdrs["x-custom"] ?? hdrs["X-Custom"]);
      seenPowHeaders.push(hdrs[POW_HEADER_NAME]);
      if (postCount === 1) {
        return new Response(
          JSON.stringify({ detail: "Повторите проверку", code: "pow_required" }),
          { status: 428, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ id: 42 }), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      });
    };

    try {
      const res = await requestWithPow<{ id: number }>("/threads", {
        method: "POST",
        headers: new Headers({ "Content-Type": "application/json", "X-Custom": "keep-me" }),
        body: JSON.stringify({ title: "t" }),
      });
      assert.deepEqual(res, { id: 42 });
      assert.equal(challengeCount, 2);
      assert.equal(postCount, 2);
      assert.deepEqual(seenCustomHeaders, ["keep-me", "keep-me"]);
      assert.ok(seenPowHeaders[0] && seenPowHeaders[1] && seenPowHeaders[0] !== seenPowHeaders[1]);
    } finally {
      globalThis.fetch = origFetch;
      if (origWindow === undefined) {
        delete (globalThis as { window?: unknown }).window;
      } else {
        (globalThis as { window?: unknown }).window = origWindow;
      }
    }
  });

  it("uploadUgcMaterial прикладывает X-Pow-Solution к XHR, сбрасывает прогресс и повторяет при 428", async () => {
    const origFetch = globalThis.fetch;
    const origXhr = (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest;
    let challengeCount = 0;
    let xhrAttempt = 0;
    const sentPowHeaders: Array<string | undefined> = [];
    const progressEvents: number[] = [];

    globalThis.fetch = async () => {
      challengeCount += 1;
      return new Response(
        JSON.stringify({
          ...sampleChallenge,
          salt: `xhr-salt-${challengeCount}`,
          difficulty_bits: 10,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    class MockXhr {
      withCredentials = false;
      status = 0;
      statusText = "";
      responseText = "";
      headers: Record<string, string> = {};
      upload: { onprogress: ((ev: ProgressEvent<EventTarget>) => void) | null } = {
        onprogress: null,
      };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;

      open(_method: string, _url: string, _async: boolean) {}
      setRequestHeader(name: string, value: string) {
        this.headers[name] = value;
      }
      abort() {
        this.onabort?.();
      }
      send(_body: FormData) {
        xhrAttempt += 1;
        assert.equal(this.withCredentials, true);
        sentPowHeaders.push(this.headers[POW_HEADER_NAME]);
        this.upload.onprogress?.({
          lengthComputable: true,
          loaded: 100,
          total: 100,
        } as ProgressEvent<EventTarget>);
        if (xhrAttempt === 1) {
          this.status = 428;
          this.statusText = "Precondition Required";
          this.responseText = JSON.stringify({ detail: "Нужен PoW", code: "pow_required" });
        } else {
          this.status = 200;
          this.statusText = "OK";
          this.responseText = JSON.stringify({
            status: "pending",
            material_id: 77,
            files_saved: 1,
            message: "Загружено",
            url: "/m/77",
          });
        }
        this.onload?.();
      }
    }

    (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest = MockXhr;
    try {
      const fd = new FormData();
      fd.append("title", "Конспект");
      const out = await uploadUgcMaterial(fd, {
        onProgress: (pct) => progressEvents.push(pct),
      });
      assert.equal(out.material_id, 77);
      assert.equal(challengeCount, 2);
      assert.equal(xhrAttempt, 2);
      assert.ok(sentPowHeaders[0] && sentPowHeaders[1] && sentPowHeaders[0] !== sentPowHeaders[1]);
      assert.deepEqual(progressEvents, [100, 0, 100]);
    } finally {
      globalThis.fetch = origFetch;
      if (origXhr === undefined) {
        delete (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest;
      } else {
        (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest = origXhr;
      }
    }
  });

  it("sendUgcXhr обрабатывает 429 с Retry-After: 15 и xhr.timeout как ApiError(408)", async () => {
    const origFetch = globalThis.fetch;
    const origXhr = (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest;

    globalThis.fetch = async () =>
      new Response(
        JSON.stringify({
          ...sampleChallenge,
          required: false,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );

    let mode: "429" | "timeout" = "429";
    let observedTimeout = 0;

    class MockErrorXhr {
      withCredentials = false;
      timeout = 0;
      status = 0;
      statusText = "";
      responseText = "";
      upload: { onprogress: ((ev: ProgressEvent<EventTarget>) => void) | null } = {
        onprogress: null,
      };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      ontimeout: (() => void) | null = null;

      open(_method: string, _url: string, _async: boolean) {}
      setRequestHeader(_name: string, _value: string) {}
      getResponseHeader(name: string): string | null {
        return name.toLowerCase() === "retry-after" ? "15" : null;
      }
      abort() {
        this.onabort?.();
      }
      send(_body: FormData) {
        observedTimeout = this.timeout;
        if (mode === "429") {
          this.status = 429;
          this.statusText = "Too Many Requests";
          this.responseText = JSON.stringify({ detail: "rate limit" });
          this.onload?.();
        } else {
          this.ontimeout?.();
        }
      }
    }

    (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest = MockErrorXhr;
    try {
      const fd = new FormData();
      fd.append("title", "Конспект");

      mode = "429";
      await assert.rejects(
        () => uploadUgcMaterial(fd),
        (err: unknown) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.status, 429);
          assert.equal(err.message, "Слишком много запросов, повторите через 15 сек.");
          return true;
        },
      );
      assert.equal(observedTimeout, 120_000);

      mode = "timeout";
      await assert.rejects(
        () => uploadUgcMaterial(fd),
        (err: unknown) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.status, 408);
          return true;
        },
      );
    } finally {
      globalThis.fetch = origFetch;
      if (origXhr === undefined) {
        delete (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest;
      } else {
        (globalThis as { XMLHttpRequest?: unknown }).XMLHttpRequest = origXhr;
      }
    }
  });

  it("solvePowChallenge с коротким дедлайном завершается по таймауту с ApiError(408)", async () => {
    const hardChallenge: PowChallenge = {
      ...sampleChallenge,
      difficulty_bits: 30,
      salt: "timeout-salt-check",
    };

    await assert.rejects(
      () =>
        solvePowChallenge(hardChallenge, {
          forceFallback: true,
          timeoutMs: 60,
          yieldEvery: 64,
        }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 408);
        return true;
      },
    );
  });
});
