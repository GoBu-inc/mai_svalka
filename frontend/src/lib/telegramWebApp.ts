/**
 * Лёгкий self-contained адаптер Telegram Mini App (W4-05).
 *
 * 0 внешних CDN-скриптов: читает `window.Telegram?.WebApp?.initData` либо
 * `#tgWebAppData=...` из URL hash, сохраняет в `sessionStorage` на время
 * SPA-навигации и безопасно уведомляет контейнер Telegram (`ready`, `expand`).
 */

const TMA_STORAGE_KEY = "mai_tma_init_data";

interface TelegramWebAppApi {
  initData?: string;
  ready?: () => void;
  expand?: () => void;
}

interface TelegramWindowGlobal {
  Telegram?: {
    WebApp?: TelegramWebAppApi;
  };
  TelegramWebviewProxy?: {
    postEvent?: (eventType: string, eventData: string) => void;
  };
}

function tgWindow(): TelegramWindowGlobal | null {
  if (typeof window === "undefined") return null;
  return window as unknown as TelegramWindowGlobal;
}

function readInitDataFromHash(): string {
  if (typeof window === "undefined") return "";
  const rawHash = window.location.hash.replace(/^#/, "");
  if (!rawHash || !rawHash.includes("tgWebAppData=")) return "";
  const params = new URLSearchParams(rawHash);
  return (params.get("tgWebAppData") ?? "").trim();
}

/** Возвращает `initData`, если приложение запущено внутри Telegram Mini App. */
export function getTmaInitData(): string | null {
  const win = tgWindow();
  const fromObject = (win?.Telegram?.WebApp?.initData ?? "").trim();
  if (fromObject) {
    try {
      window.sessionStorage.setItem(TMA_STORAGE_KEY, fromObject);
    } catch {
      // Приватный режим — не критично.
    }
    return fromObject;
  }

  const fromHash = readInitDataFromHash();
  if (fromHash) {
    try {
      window.sessionStorage.setItem(TMA_STORAGE_KEY, fromHash);
    } catch {
      // ignore
    }
    return fromHash;
  }

  try {
    const cached = (window.sessionStorage.getItem(TMA_STORAGE_KEY) ?? "").trim();
    return cached || null;
  } catch {
    return null;
  }
}

/** Истина, если SPA открыто внутри Telegram Mini App. */
export function isTelegramMiniApp(): boolean {
  const win = tgWindow();
  if (getTmaInitData()) return true;
  return Boolean(win?.Telegram?.WebApp);
}

function postWebAppEvent(eventType: string): void {
  const win = tgWindow();
  if (!win) return;
  try {
    win.TelegramWebviewProxy?.postEvent?.(eventType, "");
  } catch {
    // ignore
  }
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(JSON.stringify({ eventType, eventData: "" }), "*");
    }
  } catch {
    // ignore
  }
}

/** Безопасно уведомляет контейнер Telegram о готовности и разворачивает окно. */
export function initTelegramWebApp(): void {
  const webApp = tgWindow()?.Telegram?.WebApp;
  if (webApp) {
    try {
      webApp.ready?.();
      webApp.expand?.();
      return;
    } catch {
      // Fallback ниже.
    }
  }
  if (isTelegramMiniApp()) {
    postWebAppEvent("web_app_ready");
    postWebAppEvent("web_app_expand");
  }
}
