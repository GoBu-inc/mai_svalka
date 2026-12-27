import { closeSharedDom, ensureSharedDom } from "./happyDomPreload";
import type { Window } from "happy-dom";
import * as React from "react";
import type { ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

const reactAct = (React as unknown as { act?: (cb: () => void | Promise<void>) => Promise<void> }).act;
const act =
  reactAct ??
  (async (cb: () => void | Promise<void>) => {
    await cb();
  });

export interface DomEnv {
  dom: Window;
  container: HTMLDivElement;
  scrollCalls: Array<{ top: number; behavior?: string }>;
  mount: (node: ReactNode) => Promise<void>;
  rerender: (node: ReactNode) => Promise<void>;
  cleanup: () => Promise<void>;
}

const savedFetch = globalThis.fetch;

export function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function sseResponse(frames: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(encoder.encode(frame));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: { "Content-Type": "text/event-stream; charset=utf-8" },
  });
}

export async function flushAct(ms = 0): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

export async function runInAct(fn: () => void | Promise<void>): Promise<void> {
  await act(async () => {
    await fn();
  });
}

export async function clickEl(el: HTMLElement): Promise<void> {
  await act(async () => {
    el.click();
  });
}

export async function typeInput(el: HTMLInputElement, value: string): Promise<void> {
  const dom = ensureSharedDom();
  const setter = Object.getOwnPropertyDescriptor(
    dom.HTMLInputElement.prototype,
    "value",
  )?.set;
  await act(async () => {
    setter?.call(el, value);
    el.dispatchEvent(new dom.Event("input", { bubbles: true }));
    el.dispatchEvent(new dom.Event("change", { bubbles: true }));
  });
}

export async function waitForCondition(
  predicate: () => boolean,
  timeoutMs = 1500,
): Promise<void> {
  const started = Date.now();
  while (!predicate()) {
    if (Date.now() - started > timeoutMs) {
      throw new Error(`waitForCondition timed out after ${timeoutMs}ms`);
    }
    await flushAct(15);
  }
}

export function installDomEnv(url = "https://mai.test/"): DomEnv {
  const dom = ensureSharedDom();
  dom.happyDOM.setURL(url);
  dom.sessionStorage.clear();
  dom.localStorage.clear();
  dom.document.body.innerHTML = "";
  dom.document.documentElement.removeAttribute("style");

  const scrollCalls: Array<{ top: number; behavior?: string }> = [];
  dom.scrollTo = ((optsOrX: number | ScrollToOptions, y?: number) => {
    if (typeof optsOrX === "object" && optsOrX !== null) {
      scrollCalls.push({ top: optsOrX.top ?? 0, behavior: optsOrX.behavior });
    } else {
      scrollCalls.push({ top: y ?? 0 });
    }
  }) as typeof dom.scrollTo;

  const container = dom.document.createElement("div") as unknown as HTMLDivElement;
  container.id = "root";
  dom.document.body.appendChild(container as unknown as Node);

  let root: Root | null = null;

  const mount = async (node: ReactNode): Promise<void> => {
    await act(async () => {
      if (!root) root = createRoot(container);
      root.render(node);
    });
  };

  const cleanup = async (): Promise<void> => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    dom.document.body.innerHTML = "";
    globalThis.fetch = savedFetch;
  };

  return { dom, container, scrollCalls, mount, rerender: mount, cleanup };
}

export async function teardownDomEnv(): Promise<void> {
  globalThis.fetch = savedFetch;
  await closeSharedDom();
}
