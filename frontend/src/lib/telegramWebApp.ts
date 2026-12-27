/**
 * Адаптер Telegram Mini App (TMA): безопасное извлечение `initData`,
 * синхронная очистка `tgWebApp*` из URL hash, `startapp`-роутинг и viewport.
 */
import { stripTmaHashFromUrl } from "./urlSafety";

export const TMA_STORAGE_KEY = "mai_tma_init_data";
export const TMA_START_PARAM_KEY = "mai_tma_start_param";
export const TMA_HASH_KEYS = [
  "tgWebAppData", "tgWebAppVersion", "tgWebAppPlatform",
  "tgWebAppThemeParams", "tgWebAppStartParam",
] as const;

const ALLOWED_TELEGRAM_ORIGINS = new Set([
  "https://web.telegram.org",
  "https://webk.telegram.org",
  "https://webz.telegram.org",
]);

interface TelegramWebAppApi {
  initData?: string;
  initDataUnsafe?: { start_param?: string };
  viewportStableHeight?: number;
  ready?: () => void;
  expand?: () => void;
  setHeaderColor?: (color: string) => void;
  setBackgroundColor?: (color: string) => void;
  onEvent?: (eventType: string, callback: () => void) => void;
  offEvent?: (eventType: string, callback: () => void) => void;
}

interface TelegramWindowGlobal {
  Telegram?: { WebApp?: TelegramWebAppApi };
  TelegramWebviewProxy?: { postEvent?: (eventType: string, eventData: string) => void };
}

function tgWindow(): TelegramWindowGlobal | null {
  return typeof window === "undefined" ? null : (window as unknown as TelegramWindowGlobal);
}

function sessionOp(action: "get" | "set" | "remove", key: string, value = ""): string {
  try {
    if (action === "get") return (window.sessionStorage.getItem(key) ?? "").trim();
    if (action === "set") window.sessionStorage.setItem(key, value);
    else window.sessionStorage.removeItem(key);
  } catch {
    // Ограниченный контекст браузера.
  }
  return "";
}

/** Проверяет свежесть `initData` по полю `auth_date` (если оно присутствует). */
export function isTmaInitDataFresh(initData: string, maxAgeSec = 86_400): boolean {
  const trimmed = initData.trim();
  if (!trimmed) return false;
  const rawAuthDate = new URLSearchParams(trimmed).get("auth_date");
  if (rawAuthDate === null || rawAuthDate.trim() === "") return true;
  const authDate = Number(rawAuthDate);
  if (!Number.isFinite(authDate) || authDate <= 0) return false;
  const nowSec = Math.floor(Date.now() / 1000);
  return authDate - nowSec <= 300 && nowSec - authDate <= maxAgeSec;
}

/** Удаляет кэшированный `initData` из `sessionStorage`. */
export function clearTmaInitData(): void {
  if (typeof window !== "undefined") sessionOp("remove", TMA_STORAGE_KEY);
}

function extractAndStripHash(): { initData: string; startParam: string } {
  if (typeof window === "undefined") return { initData: "", startParam: "" };
  const rawHash = window.location.hash.replace(/^#/, "");
  if (!rawHash) return { initData: "", startParam: "" };
  const params = new URLSearchParams(rawHash);
  const initData = (params.get("tgWebAppData") ?? "").trim();
  const startParam = (params.get("tgWebAppStartParam") ?? "").trim();

  const currentHref = window.location.href;
  const cleanedHref = stripTmaHashFromUrl(currentHref);
  if (cleanedHref !== currentHref) {
    try { window.history.replaceState(null, "", cleanedHref); } catch { /* ignore */ }
  }
  return { initData, startParam };
}

/** Возвращает свежий `initData`, извлекает `start_param` и вырезает `tgWebApp*` из URL hash. */
export function getTmaInitData(): string | null {
  const win = tgWindow();
  if (!win) return null;

  const { initData: hashInitData, startParam: hashStartParam } = extractAndStripHash();
  const sdkStartParam = (win.Telegram?.WebApp?.initDataUnsafe?.start_param ?? "").trim();
  const startParam = hashStartParam || sdkStartParam;
  if (startParam) sessionOp("set", TMA_START_PARAM_KEY, startParam);

  const freshCandidate = (win.Telegram?.WebApp?.initData ?? "").trim() || hashInitData;
  if (freshCandidate) {
    if (!isTmaInitDataFresh(freshCandidate)) {
      clearTmaInitData();
      return null;
    }
    sessionOp("set", TMA_STORAGE_KEY, freshCandidate);
    return freshCandidate;
  }

  const cached = sessionOp("get", TMA_STORAGE_KEY);
  if (!cached || !isTmaInitDataFresh(cached)) {
    if (cached) clearTmaInitData();
    return null;
  }
  return cached;
}

/** Забирает и очищает сохранённый `startapp` параметр TMA. */
export function consumeTmaStartParam(): string | null {
  if (typeof window === "undefined") return null;
  const value = sessionOp("get", TMA_START_PARAM_KEY);
  sessionOp("remove", TMA_START_PARAM_KEY);
  return value || null;
}

/** Преобразует `startapp` параметр Telegram Mini App в безопасный внутренний маршрут SPA. */
export function resolveTmaStartRoute(param: string): string | null {
  const trimmed = param.trim();
  if (!trimmed) return null;
  const matMatch = /^m_(\d+)$/.exec(trimmed);
  if (matMatch) return `/m/${matMatch[1]}`;
  const teacherMatch = /^t_(\d+)$/.exec(trimmed);
  if (teacherMatch) return `/teachers/${teacherMatch[1]}`;
  const groupMatch = /^g_(\d+)$/.exec(trimmed);
  if (groupMatch) return `/tree?group_id=${groupMatch[1]}`;
  if (trimmed === "upload") return "/upload";
  if (trimmed === "lib") return "/library";
  if (trimmed === "ai") return "/ai";
  if (trimmed.startsWith("ai_") && trimmed.length > 3) {
    const rawQuery = trimmed.slice(3);
    let decoded = rawQuery;
    try { decoded = decodeURIComponent(rawQuery); } catch { decoded = rawQuery; }
    const cleanQuery = decoded.trim();
    return cleanQuery ? `/ai?q=${encodeURIComponent(cleanQuery)}` : "/ai";
  }
  return null;
}

/** Истина, если SPA открыто внутри Telegram Mini App. */
export function isTelegramMiniApp(): boolean {
  const win = tgWindow();
  return Boolean(getTmaInitData() || win?.Telegram?.WebApp);
}

function resolveAllowedParentOrigin(): string | null {
  if (typeof window === "undefined" || typeof document === "undefined") return null;
  const referrer = (document.referrer ?? "").trim();
  if (!referrer) return null;
  try {
    const origin = new URL(referrer).origin;
    if (ALLOWED_TELEGRAM_ORIGINS.has(origin) || origin === window.location.origin) return origin;
  } catch {
    return null;
  }
  return null;
}

export function postWebAppEvent(eventType: string): void {
  const win = tgWindow();
  if (!win) return;
  try { win.TelegramWebviewProxy?.postEvent?.(eventType, ""); } catch { /* ignore */ }
  try {
    if (window.parent && window.parent !== window) {
      const targetOrigin = resolveAllowedParentOrigin();
      if (targetOrigin) {
        window.parent.postMessage(JSON.stringify({ eventType, eventData: "" }), targetOrigin);
      }
    }
  } catch { /* ignore */ }
}

/** Безопасно инициализирует TMA-контейнер и возвращает функцию отписки от `viewportChanged`. */
export function initTelegramWebApp(): () => void {
  const webApp = tgWindow()?.Telegram?.WebApp;
  const applyViewportHeight = () => {
    if (typeof document === "undefined") return;
    const h = webApp?.viewportStableHeight;
    if (typeof h === "number" && Number.isFinite(h) && h > 0) {
      document.documentElement.style.setProperty("--tg-viewport-stable-height", `${Math.round(h)}px`);
    }
  };
  if (webApp) {
    applyViewportHeight();
    try { webApp.onEvent?.("viewportChanged", applyViewportHeight); } catch { /* ignore */ }
    try {
      webApp.ready?.();
      webApp.expand?.();
      webApp.setHeaderColor?.("#05080e");
      webApp.setBackgroundColor?.("#05080e");
    } catch { /* ignore */ }
    return () => {
      try { webApp.offEvent?.("viewportChanged", applyViewportHeight); } catch { /* ignore */ }
    };
  }
  if (isTelegramMiniApp()) {
    postWebAppEvent("web_app_ready");
    postWebAppEvent("web_app_expand");
  }
  return () => undefined;
}
