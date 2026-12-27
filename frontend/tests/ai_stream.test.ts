import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { askAiStream, createSseParser } from "../src/api/ai_stream.ts";
import { ApiError, isAbortError } from "../src/api/client.ts";
import type { AiStreamDoneEvent, AiStreamMetaEvent } from "../src/api/types.ts";

const encoder = new TextEncoder();

function makeChunkedStream(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
}

function makeSseResponse(
  chunks: Uint8Array[],
  init: ResponseInit = {},
): Response {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "text/event-stream; charset=utf-8");
  }
  return new Response(makeChunkedStream(chunks), {
    status: init.status ?? 200,
    statusText: init.statusText ?? "OK",
    headers,
  });
}

function splitBytesBySizes(bytes: Uint8Array, sizes: number[]): Uint8Array[] {
  const out: Uint8Array[] = [];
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
  it("склеивает чанки, разорванные посередине строк и разделителей \\n\\n / \\r\\n\\r\\n", () => {
    const payloadLf = 'event: meta\ndata: {"cached":false}\n\nevent: delta\ndata: {"text":"ok"}\n\n';
    const payloadCrlf = 'event: done\r\ndata: {"answer":"ok","citations_valid":[1],"citations_stripped":[]}\r\n\r\n';
    const fullBytes = encoder.encode(payloadLf + payloadCrlf);

    // Режем на 1-байтовые и 2-байтовые кусочки — каждый \r\n и заголовок гарантированно рвутся.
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
      data: '{"answer":"ok","citations_valid":[1],"citations_stripped":[]}',
    });
  });

  it("корректно декодирует многобайтовый UTF-8 (кириллица и эмодзи) на границе буфера", () => {
    const text = "Привет, МАИ! 🚀🎓 Проверка разрыва UTF-8.";
    const raw = `event: delta\ndata: ${JSON.stringify({ text })}\n\n`;
    const bytes = encoder.encode(raw);

    const parser = createSseParser();
    const frames = [];
    // По 1 байту: каждая 2-байтовая кириллица и 4-байтовый эмодзи гарантированно разрезаны.
    for (let i = 0; i < bytes.length; i += 1) {
      frames.push(...parser.push(bytes.slice(i, i + 1)));
    }
    frames.push(...parser.flush());

    assert.equal(frames.length, 1);
    const parsed = JSON.parse(frames[0].data) as { text: string };
    assert.equal(parsed.text, text);
    assert.equal(parsed.text.includes("\uFFFD"), false);
  });

  it("поддерживает многострочный data: и игнорирует SSE-комментарии", () => {
    const raw = [
      ": keepalive comment",
      "event: custom",
      "data: первая строка",
      "data: вторая строка",
      "",
      ": ещё комментарий",
      "data: без event",
      "",
      "",
    ].join("\n");

    const parser = createSseParser();
    const frames = [...parser.push(encoder.encode(raw)), ...parser.flush()];

    assert.equal(frames.length, 2);
    assert.deepEqual(frames[0], {
      event: "custom",
      data: "первая строка\nвторая строка",
    });
    assert.deepEqual(frames[1], { event: "message", data: "без event" });
  });
});

describe("askAiStream", () => {
  it("обрабатывает цикл meta -> delta -> done с правильными заголовками и параметрами", async () => {
    const order: string[] = [];
    let gotMeta: AiStreamMetaEvent | null = null;
    const deltas: string[] = [];
    let gotDone: AiStreamDoneEvent | null = null;
    let capturedUrl = "";
    let capturedInit: RequestInit | undefined;

    const metaPayload = {
      sources: ["Лекция по БД"],
      source_items: [{ id: 55, title: "Лекция по БД", index: 1 }],
      teachers: [{ id: 42, full_name: "Афонин А.А.", aliases: [], department_code: "806" }],
      knowledge_articles: [{ id: 2, title: "Пересдача", url: "https://mai.ru/retake" }],
      applied_context: { institute_id: 3 },
      requested_context: { institute_id: 3 },
      context_fallback: "none",
      cached: false,
    };
    const sseText = [
      `event: meta\ndata: ${JSON.stringify(metaPayload)}\n\n`,
      `event: delta\ndata: ${JSON.stringify({ text: "Факт [1] " })}\n\n`,
      `event: delta\ndata: ${JSON.stringify({ text: "и фейк [99]." })}\n\n`,
      `event: done\ndata: ${JSON.stringify({
        answer: "Факт [1].",
        llm_provider: "deepseek",
        citations_valid: [1],
        citations_stripped: [99],
      })}\n\n`,
    ].join("");

    const mockFetch: typeof fetch = async (input, init) => {
      capturedUrl = String(input);
      capturedInit = init;
      return makeSseResponse(splitBytesBySizes(encoder.encode(sseText), [17, 23, 11]));
    };

    await askAiStream(
      { q: "Что такое 3НФ?", institute_id: 3 },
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
        },
      },
      undefined,
      { fetchFn: mockFetch },
    );

    assert.equal(capturedUrl, "/api/search/ai/stream?q=%D0%A7%D1%82%D0%BE+%D1%82%D0%B0%D0%BA%D0%BE%D0%B5+3%D0%9D%D0%A4%3F&institute_id=3");
    assert.equal(capturedInit?.credentials, "include");
    assert.equal(capturedInit?.method, "GET");
    assert.equal((capturedInit?.headers as Record<string, string>)?.Accept, "text/event-stream");
    assert.deepEqual(order, ["meta", "delta", "delta", "done"]);
    assert.deepEqual(gotMeta?.source_items, [{ id: 55, title: "Лекция по БД", index: 1 }]);
    assert.equal(deltas.join(""), "Факт [1] и фейк [99].");
    assert.equal(gotDone?.answer, "Факт [1].");
    assert.deepEqual(gotDone?.citations_valid, [1]);
    assert.deepEqual(gotDone?.citations_stripped, [99]);
  });

  it("передаёт серверное событие error в onError после частичного ответа", async () => {
    const deltas: string[] = [];
    let gotError: Error | null = null;
    const sseText = [
      'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
      'event: delta\ndata: {"text":"Частичный ответ"}\n\n',
      'event: error\ndata: {"message":"Сбой генерации на сервере"}\n\n',
    ].join("");

    const mockFetch: typeof fetch = async () => makeSseResponse([encoder.encode(sseText)]);

    await askAiStream(
      { q: "тест ошибки" },
      {
        onDelta: (d) => deltas.push(d.text),
        onError: (err) => {
          gotError = err;
        },
      },
      undefined,
      { fetchFn: mockFetch },
    );

    assert.deepEqual(deltas, ["Частичный ответ"]);
    assert.ok(gotError instanceof ApiError);
    assert.equal(gotError.message, "Сбой генерации на сервере");
  });

  it("вызывает onError при неожиданном обрыве стрима без done", async () => {
    const deltas: string[] = [];
    let gotError: Error | null = null;
    const sseText = [
      'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
      'event: delta\ndata: {"text":"Обрыв посреди"}\n\n',
    ].join("");

    const mockFetch: typeof fetch = async () => makeSseResponse([encoder.encode(sseText)]);

    await askAiStream(
      { q: "тест обрыва" },
      {
        onDelta: (d) => deltas.push(d.text),
        onError: (err) => {
          gotError = err;
        },
      },
      undefined,
      { fetchFn: mockFetch },
    );

    assert.deepEqual(deltas, ["Обрыв посреди"]);
    assert.ok(gotError instanceof ApiError);
    assert.match(gotError.message, /прервано/i);
  });

  it("обрабатывает 429 Retry-After, 422 и 500 до чтения стрима", async () => {
    const fetch429: typeof fetch = async () =>
      new Response(JSON.stringify({ detail: "rate limit" }), {
        status: 429,
        headers: { "Retry-After": "47" },
      });

    await assert.rejects(
      () => askAiStream({ q: "лимит" }, {}, undefined, { fetchFn: fetch429 }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 429);
        assert.equal(err.message, "Слишком много запросов, повторите через 47 сек.");
        return true;
      },
    );

    const fetch422: typeof fetch = async () =>
      new Response(JSON.stringify({ detail: [{ msg: "String should have at least 2 characters" }] }), {
        status: 422,
      });
    await assert.rejects(
      () => askAiStream({ q: "a" }, {}, undefined, { fetchFn: fetch422 }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 422);
        assert.match(err.message, /at least 2 characters/);
        return true;
      },
    );

    const fetch500: typeof fetch = async () =>
      new Response(JSON.stringify({ detail: "Внутренняя ошибка" }), { status: 500 });
    await assert.rejects(
      () => askAiStream({ q: "сбой" }, {}, undefined, { fetchFn: fetch500 }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 500);
        assert.equal(err.message, "Внутренняя ошибка");
        return true;
      },
    );
  });

  it("корректно отрабатывает пред-отменённый AbortSignal и отмену посередине стрима", async () => {
    let fetchCalled = false;
    const preAborted = new AbortController();
    preAborted.abort();

    await assert.rejects(
      () =>
        askAiStream(
          { q: "отмена заранее" },
          {},
          preAborted.signal,
          {
            fetchFn: async () => {
              fetchCalled = true;
              return makeSseResponse([]);
            },
          },
        ),
      (err: unknown) => isAbortError(err),
    );
    assert.equal(fetchCalled, false);

    const midController = new AbortController();
    const deltas: string[] = [];
    let errorCalled = false;
    const mockFetch: typeof fetch = async () => {
      const stream = new ReadableStream<Uint8Array>({
        start(ctrl) {
          ctrl.enqueue(
            encoder.encode(
              'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
            ),
          );
          ctrl.enqueue(encoder.encode('event: delta\ndata: {"text":"Начало"}\n\n'));
          // Оставляем поток открытым до отмены пользователем.
        },
      });
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    };

    await assert.rejects(
      () =>
        askAiStream(
          { q: "отмена в процессе" },
          {
            onDelta: (d) => {
              deltas.push(d.text);
              midController.abort();
            },
            onError: () => {
              errorCalled = true;
            },
          },
          midController.signal,
          { fetchFn: mockFetch },
        ),
      (err: unknown) => isAbortError(err),
    );

    assert.deepEqual(deltas, ["Начало"]);
    assert.equal(errorCalled, false);
  });

  it("вызывает reader.cancel() и передаёт ApiError(502) при битом JSON в meta / delta / done", async () => {
    const cases: Array<{ name: string; sse: string }> = [
      { name: "meta", sse: "event: meta\ndata: {broken-meta\n\n" },
      {
        name: "delta",
        sse: [
          'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
          "event: delta\ndata: {broken-delta\n\n",
        ].join(""),
      },
      {
        name: "done",
        sse: [
          'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
          'event: delta\ndata: {"text":"ok"}\n\n',
          "event: done\ndata: {broken-done\n\n",
        ].join(""),
      },
    ];

    for (const testCase of cases) {
      let cancelCalls = 0;
      let gotError: Error | null = null;
      const mockFetch: typeof fetch = async () => {
        const bytes = encoder.encode(testCase.sse);
        let readDone = false;
        const fakeBody = {
          getReader() {
            return {
              async read() {
                if (readDone) return { value: undefined, done: true as const };
                readDone = true;
                return { value: bytes, done: false as const };
              },
              async cancel() {
                cancelCalls += 1;
              },
              releaseLock() {},
            };
          },
        };
        return {
          ok: true,
          status: 200,
          statusText: "OK",
          headers: new Headers({ "Content-Type": "text/event-stream" }),
          body: fakeBody,
        } as unknown as Response;
      };

      await askAiStream(
        { q: `broken-${testCase.name}` },
        {
          onError: (err) => {
            gotError = err;
          },
        },
        undefined,
        { fetchFn: mockFetch },
      );

      assert.equal(cancelCalls, 1, `${testCase.name}: reader.cancel() должен быть вызван`);
      assert.ok(gotError instanceof ApiError, `${testCase.name}: ожидался ApiError`);
      assert.equal(gotError.status, 502, `${testCase.name}: ожидался статус 502`);
    }
  });

  it("вызывает reader.cancel() до throw при отсутствии onError", async () => {
    const events: string[] = [];
    const sse = 'event: error\ndata: {"message":"Сбой без onError"}\n\n';
    const bytes = encoder.encode(sse);

    const mockFetch: typeof fetch = async () => {
      let readDone = false;
      const fakeBody = {
        getReader() {
          return {
            async read() {
              if (readDone) return { value: undefined, done: true as const };
              readDone = true;
              return { value: bytes, done: false as const };
            },
            async cancel() {
              events.push("cancel");
            },
            releaseLock() {},
          };
        },
      };
      return {
        ok: true,
        status: 200,
        statusText: "OK",
        headers: new Headers({ "Content-Type": "text/event-stream" }),
        body: fakeBody,
      } as unknown as Response;
    };

    await assert.rejects(
      () => askAiStream({ q: "no-on-error" }, {}, undefined, { fetchFn: mockFetch }),
      (err: unknown) => {
        events.push("throw");
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 502);
        assert.equal(err.message, "Сбой без onError");
        return true;
      },
    );

    assert.deepEqual(events, ["cancel", "throw"]);
  });

  it("обрывает зависший res.text() при 502 по timeoutMs и бросает ApiError(408)", async () => {
    const mockFetch: typeof fetch = async (_input, init) => {
      return {
        ok: false,
        status: 502,
        statusText: "Bad Gateway",
        headers: new Headers(),
        text: () =>
          new Promise<string>((_resolve, reject) => {
            if (init?.signal?.aborted) {
              reject(new DOMException("Aborted", "AbortError"));
              return;
            }
            init?.signal?.addEventListener(
              "abort",
              () => reject(new DOMException("Aborted", "AbortError")),
              { once: true },
            );
          }),
      } as unknown as Response;
    };

    await assert.rejects(
      () => askAiStream({ q: "hanging-502" }, {}, undefined, { fetchFn: mockFetch, timeoutMs: 30 }),
      (err: unknown) => {
        assert.ok(err instanceof ApiError);
        assert.equal(err.status, 408);
        return true;
      },
    );
  });
});
