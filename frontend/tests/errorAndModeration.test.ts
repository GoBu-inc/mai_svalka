import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { isSafeInlineFile } from "../src/components/admin/ModerationTab";
import { toRussianErrorMessage } from "../src/lib/errorMessages";
import {
  getAdminCache,
  invalidateAdminCache,
  setAdminCache,
} from "../src/lib/adminTabCache";

describe("isSafeInlineFile", () => {
  it("разрешает безопасные inline типы (включая text/plain; charset=utf-8)", () => {
    assert.equal(isSafeInlineFile("text/plain; charset=utf-8", "notes.txt"), true);
    assert.equal(isSafeInlineFile("application/pdf", "lecture.pdf"), true);
    assert.equal(isSafeInlineFile("image/png", "diagram.png"), true);
    assert.equal(isSafeInlineFile("image/webp; charset=binary", "page.webp"), true);
  });

  it("блокирует SVG, HTML, XHTML, JS и опасные расширения под application/octet-stream", () => {
    assert.equal(isSafeInlineFile("image/svg+xml", "vector.svg"), false);
    assert.equal(isSafeInlineFile("text/html; charset=utf-8", "page.html"), false);
    assert.equal(isSafeInlineFile("application/xhtml+xml", "doc.xhtml"), false);
    assert.equal(isSafeInlineFile("application/javascript", "script.js"), false);
    assert.equal(isSafeInlineFile("application/octet-stream", "payload.svg"), false);
    assert.equal(isSafeInlineFile("application/octet-stream", "payload.html"), false);
    assert.equal(isSafeInlineFile("application/octet-stream", "payload.js"), false);
    assert.equal(isSafeInlineFile("text/plain", "disguised.html"), false);
  });
});

describe("toRussianErrorMessage", () => {
  it("переводит 500, 429, 451, 404 и 0 на понятный русский язык", () => {
    assert.match(
      toRussianErrorMessage({ status: 500, message: "Internal Server Error" }),
      /Сервер временно недоступен/,
    );
    assert.equal(
      toRussianErrorMessage({ status: 429, message: "Too Many Requests" }),
      "Слишком много запросов, повторите чуть позже.",
    );
    assert.equal(
      toRussianErrorMessage({
        status: 429,
        message: "Слишком много запросов, повторите через 15 сек.",
      }),
      "Слишком много запросов, повторите через 15 сек.",
    );
    assert.equal(
      toRussianErrorMessage({ status: 451, message: "Unavailable For Legal Reasons" }),
      "Материал недоступен по обращению правообладателя.",
    );
    assert.equal(toRussianErrorMessage({ status: 404, message: "Not Found" }, "material"), "Материал не найден");
    assert.equal(toRussianErrorMessage({ status: 404, message: "Not Found" }, "teacher"), "Преподаватель не найден");
    assert.equal(toRussianErrorMessage({ status: 404, message: "Not Found" }, "forum"), "Тема не найдена");
    assert.equal(
      toRussianErrorMessage({ status: 0, message: "Failed to fetch" }),
      "Нет соединения с сервером. Проверьте сеть и попробуйте снова.",
    );
  });
});

describe("adminTabCache", () => {
  it("соблюдает TTL и точечно сбрасывает записи через invalidateAdminCache", () => {
    invalidateAdminCache();
    const realNow = Date.now;
    let fakeNow = 1_700_000_000_000;
    Date.now = () => fakeNow;

    try {
      setAdminCache("moderation:pending:0", { total: 5 }, 5_000);
      setAdminCache("reports:open:0", { total: 2 }, 5_000);

      assert.deepEqual(getAdminCache<{ total: number }>("moderation:pending:0"), { total: 5 });
      assert.deepEqual(getAdminCache<{ total: number }>("reports:open:0"), { total: 2 });

      fakeNow += 4_999;
      assert.deepEqual(getAdminCache<{ total: number }>("moderation:pending:0"), { total: 5 });

      fakeNow += 1;
      assert.equal(getAdminCache<{ total: number }>("moderation:pending:0"), null);

      setAdminCache("moderation:approved:0", { total: 10 }, 30_000);
      setAdminCache("reports:closed:0", { total: 1 }, 30_000);
      invalidateAdminCache("moderation:");
      assert.equal(getAdminCache("moderation:approved:0"), null);
      assert.deepEqual(getAdminCache<{ total: number }>("reports:closed:0"), { total: 1 });

      invalidateAdminCache();
      assert.equal(getAdminCache("reports:closed:0"), null);
    } finally {
      Date.now = realNow;
      invalidateAdminCache();
    }
  });
});
