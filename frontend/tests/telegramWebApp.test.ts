import { afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";
import { Window } from "happy-dom";
import {
  TMA_START_PARAM_KEY,
  TMA_STORAGE_KEY,
  clearTmaInitData,
  consumeTmaStartParam,
  getTmaInitData,
  initTelegramWebApp,
  isTmaInitDataFresh,
  postWebAppEvent,
  resolveTmaStartRoute,
} from "../src/lib/telegramWebApp";
import { sanitizePublicPageUrl } from "../src/lib/urlSafety";

const origWindow = globalThis.window;
const origDocument = globalThis.document;
let activeDom: Window | null = null;

function installDom(url: string, referrer = ""): Window {
  const dom = new Window({ url });
  if (referrer) {
    Object.defineProperty(dom.document, "referrer", {
      value: referrer,
      configurable: true,
    });
  }
  (globalThis as { window?: unknown }).window = dom;
  (globalThis as { document?: unknown }).document = dom.document;
  activeDom = dom;
  return dom;
}

afterEach(async () => {
  if (activeDom) {
    await activeDom.close();
    activeDom = null;
  }
  if (origWindow === undefined) {
    delete (globalThis as { window?: unknown }).window;
  } else {
    (globalThis as { window?: unknown }).window = origWindow;
  }
  if (origDocument === undefined) {
    delete (globalThis as { document?: unknown }).document;
  } else {
    (globalThis as { document?: unknown }).document = origDocument;
  }
});

describe("telegramWebApp и urlSafety", () => {
  it("getTmaInitData() вырезает tgWebApp* через history.replaceState с сохранением path и query", () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const freshInit = `auth_date=${nowSec}&user=%7B%22id%22%3A1%7D&hash=abc`;
    const hash = [
      `tgWebAppData=${encodeURIComponent(freshInit)}`,
      "tgWebAppVersion=7.0",
      "tgWebAppPlatform=weba",
      "tgWebAppStartParam=m_123",
      "section=files",
    ].join("&");

    const dom = installDom(`https://mai.test/m/123?view=preview#${hash}`);
    const replaceCalls: string[] = [];
    const origReplace = dom.history.replaceState.bind(dom.history);
    dom.history.replaceState = ((state: unknown, title: string, nextUrl?: string | URL | null) => {
      replaceCalls.push(String(nextUrl ?? ""));
      return origReplace(state, title, nextUrl);
    }) as typeof dom.history.replaceState;

    const got = getTmaInitData();
    assert.equal(got, freshInit);
    assert.equal(replaceCalls.length, 1);
    assert.equal(replaceCalls[0], "https://mai.test/m/123?view=preview#section=files");
    assert.equal(dom.location.pathname, "/m/123");
    assert.equal(dom.location.search, "?view=preview");
    assert.equal(dom.location.hash, "#section=files");
    assert.equal(dom.sessionStorage.getItem(TMA_STORAGE_KEY), freshInit);
    assert.equal(dom.sessionStorage.getItem(TMA_START_PARAM_KEY), "m_123");
    assert.equal(consumeTmaStartParam(), "m_123");
    assert.equal(consumeTmaStartParam(), null);
  });

  it("sanitizePublicPageUrl вырезает #tgWebAppData= и сохраняет безопасную часть URL", () => {
    assert.equal(
      sanitizePublicPageUrl(
        "https://mai.test/teachers/7?sort=score#tgWebAppData=secret&tgWebAppPlatform=tdesktop",
      ),
      "https://mai.test/teachers/7?sort=score",
    );
    assert.equal(
      sanitizePublicPageUrl("https://mai.test/library?q=physics#tgWebAppData=secret&anchor=top"),
      "https://mai.test/library?q=physics#anchor=top",
    );
  });

  it("clearTmaInitData() очищает sessionStorage и отбрасывает просроченный auth_date", () => {
    const dom = installDom("https://mai.test/");
    dom.sessionStorage.setItem(TMA_STORAGE_KEY, "auth_date=9999999999&hash=1");
    clearTmaInitData();
    assert.equal(dom.sessionStorage.getItem(TMA_STORAGE_KEY), null);

    const oldAuthDate = Math.floor(Date.now() / 1000) - 90_000;
    assert.equal(isTmaInitDataFresh(`auth_date=${oldAuthDate}&hash=1`), false);
  });

  it("initTelegramWebApp выставляет --tg-viewport-stable-height на viewportChanged и не шлёт postMessage(..., '*')", () => {
    const dom = installDom("https://mai.test/", "https://evil.example.com/frame");
    const listeners = new Map<string, Set<() => void>>();
    const webApp = {
      initData: "user=test",
      viewportStableHeight: 612,
      readyCalls: 0,
      expandCalls: 0,
      ready() {
        this.readyCalls += 1;
      },
      expand() {
        this.expandCalls += 1;
      },
      onEvent(eventType: string, cb: () => void) {
        if (!listeners.has(eventType)) listeners.set(eventType, new Set());
        listeners.get(eventType)?.add(cb);
      },
      offEvent(eventType: string, cb: () => void) {
        listeners.get(eventType)?.delete(cb);
      },
    };
    (dom as unknown as { Telegram?: unknown }).Telegram = { WebApp: webApp };

    const postCalls: Array<{ message: unknown; targetOrigin: string }> = [];
    const fakeParent = {
      postMessage(message: unknown, targetOrigin: string) {
        postCalls.push({ message, targetOrigin });
      },
    };
    Object.defineProperty(dom, "parent", { value: fakeParent, configurable: true });

    const cleanup = initTelegramWebApp();
    assert.equal(
      dom.document.documentElement.style.getPropertyValue("--tg-viewport-stable-height"),
      "612px",
    );
    assert.equal(webApp.readyCalls, 1);
    assert.equal(webApp.expandCalls, 1);

    webApp.viewportStableHeight = 740;
    for (const cb of listeners.get("viewportChanged") ?? []) cb();
    assert.equal(
      dom.document.documentElement.style.getPropertyValue("--tg-viewport-stable-height"),
      "740px",
    );

    // Чужой referrer: postMessage не должен вызываться (тем более с "*").
    postWebAppEvent("web_app_ready");
    assert.equal(postCalls.length, 0);

    // Разрешённый Telegram origin: postMessage вызывается со строгим targetOrigin.
    Object.defineProperty(dom.document, "referrer", {
      value: "https://web.telegram.org/k/",
      configurable: true,
    });
    postWebAppEvent("web_app_expand");
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0]?.targetOrigin, "https://web.telegram.org");
    assert.notEqual(postCalls[0]?.targetOrigin, "*");

    cleanup();
    assert.equal(listeners.get("viewportChanged")?.size ?? 0, 0);
  });

  it("resolveTmaStartRoute корректно мапит deep-link параметры TMA", () => {
    assert.equal(resolveTmaStartRoute("m_42"), "/m/42");
    assert.equal(resolveTmaStartRoute("t_17"), "/teachers/17");
    assert.equal(resolveTmaStartRoute("g_808"), "/tree?group_id=808");
    assert.equal(resolveTmaStartRoute("upload"), "/upload");
    assert.equal(resolveTmaStartRoute("lib"), "/library");
    assert.equal(resolveTmaStartRoute("ai"), "/ai");
    assert.equal(
      resolveTmaStartRoute(`ai_${encodeURIComponent("матан 3 курс")}`),
      `/ai?q=${encodeURIComponent("матан 3 курс")}`,
    );
    assert.equal(resolveTmaStartRoute("javascript:alert(1)"), null);
    assert.equal(resolveTmaStartRoute(""), null);
  });
});
