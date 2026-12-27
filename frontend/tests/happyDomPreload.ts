import { Window } from "happy-dom";

// Позволяем Node.js корректно завершаться, когда scheduler/React держит открытый MessagePort.
if (typeof globalThis.MessageChannel === "function") {
  const NativeMessageChannel = globalThis.MessageChannel;
  globalThis.MessageChannel = class UnreffedMessageChannel extends NativeMessageChannel {
    constructor() {
      super();
      (this.port1 as unknown as { unref?: () => void }).unref?.();
      (this.port2 as unknown as { unref?: () => void }).unref?.();
    }
  };
}

const DOM_GLOBAL_RE =
  /^(?:HTML.*|SVG.*|DOM.*|Document.*|Element|Node.*|Text|Comment|Range|Selection|CharacterData|Attr|NamedNodeMap|Event|EventTarget|CustomEvent|.*Event$|MutationObserver|getComputedStyle|requestAnimationFrame|cancelAnimationFrame|navigator|location|history|document)$/;

const OVERRIDE_EXISTING = new Set([
  "window",
  "document",
  "navigator",
  "location",
  "history",
  "Event",
  "EventTarget",
  "CustomEvent",
  "DOMException",
  "getComputedStyle",
  "requestAnimationFrame",
  "cancelAnimationFrame",
  "MutationObserver",
]);

class NoopObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

const SHARED_DOM_SYM = "__mai_shared_happy_dom__";
const savedGlobals = new Map<string, PropertyDescriptor | undefined>();
const savedResizeObserver = (globalThis as { ResizeObserver?: unknown }).ResizeObserver;
const savedIntersectionObserver = (globalThis as { IntersectionObserver?: unknown }).IntersectionObserver;
const savedActFlag = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;

function setGlobal(key: string, value: unknown): void {
  if (!savedGlobals.has(key)) {
    savedGlobals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  }
  try {
    Object.defineProperty(globalThis, key, {
      value,
      configurable: true,
      writable: true,
    });
  } catch {
    // Игнорируем неконфигурируемые свойства среды Node.
  }
}

export function ensureSharedDom(): Window {
  const existing = (globalThis as Record<string, unknown>)[SHARED_DOM_SYM] as Window | undefined;
  if (existing) return existing;
  const dom = new Window({ url: "https://mai.test/", width: 1280, height: 800 });
  (globalThis as Record<string, unknown>)[SHARED_DOM_SYM] = dom;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

  setGlobal("window", dom);
  for (const key of Object.getOwnPropertyNames(dom)) {
    if (!DOM_GLOBAL_RE.test(key)) continue;
    if (!(key in globalThis) || OVERRIDE_EXISTING.has(key)) {
      setGlobal(key, (dom as unknown as Record<string, unknown>)[key]);
    }
  }

  if (typeof dom.HTMLElement.prototype.scrollIntoView !== "function") {
    dom.HTMLElement.prototype.scrollIntoView = () => undefined;
  }
  if (typeof dom.Element.prototype.scrollIntoView !== "function") {
    dom.Element.prototype.scrollIntoView = () => undefined;
  }
  if (typeof dom.Element.prototype.hasPointerCapture !== "function") {
    dom.Element.prototype.hasPointerCapture = () => false;
    dom.Element.prototype.setPointerCapture = () => undefined;
    dom.Element.prototype.releasePointerCapture = () => undefined;
  }

  (globalThis as { ResizeObserver?: unknown }).ResizeObserver = NoopObserver;
  (globalThis as { IntersectionObserver?: unknown }).IntersectionObserver = NoopObserver;
  (dom as unknown as { ResizeObserver?: unknown }).ResizeObserver = NoopObserver;
  (dom as unknown as { IntersectionObserver?: unknown }).IntersectionObserver = NoopObserver;
  dom.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  })) as typeof dom.matchMedia;

  return dom;
}

export async function closeSharedDom(): Promise<void> {
  const dom = (globalThis as Record<string, unknown>)[SHARED_DOM_SYM] as Window | undefined;
  if (!dom) return;
  delete (globalThis as Record<string, unknown>)[SHARED_DOM_SYM];
  await dom.happyDOM.abort();
  await dom.happyDOM.close();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = savedActFlag;
  if (savedResizeObserver === undefined) {
    delete (globalThis as { ResizeObserver?: unknown }).ResizeObserver;
  } else {
    (globalThis as { ResizeObserver?: unknown }).ResizeObserver = savedResizeObserver;
  }
  if (savedIntersectionObserver === undefined) {
    delete (globalThis as { IntersectionObserver?: unknown }).IntersectionObserver;
  } else {
    (globalThis as { IntersectionObserver?: unknown }).IntersectionObserver = savedIntersectionObserver;
  }
  for (const [key, desc] of savedGlobals.entries()) {
    try {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete (globalThis as Record<string, unknown>)[key];
    } catch {
      // Игнорируем неконфигурируемые свойства.
    }
  }
  savedGlobals.clear();
}

// Выполняется немедленно при импорте до загрузки React / Radix UI.
ensureSharedDom();
