/**
 * Утилиты проверки безопасности URL и очистки служебных параметров TMA.
 */

const TMA_HASH_KEYS = new Set([
  "tgWebAppData", "tgWebAppVersion", "tgWebAppPlatform",
  "tgWebAppThemeParams", "tgWebAppStartParam",
]);
const TMA_HASH_PATTERN = /tgWebApp(?:Data|Version|Platform|ThemeParams|StartParam)(?:=|$)/i;

/** Проверяет, что строка является корректным URL со схемой `http:` или `https:`. */
export function isSafeHttpUrl(rawUrl?: string | null): boolean {
  const trimmed = (rawUrl ?? "").trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

/**
 * Проверяет безопасность публичной ссылки: относительный `/...` (не `//...` и не `/\...`)
 * либо корректный `http:`/`https:`. Блокирует `javascript:`, `vbscript:`, `data:`, `file:`.
 */
export function isSafePublicUrl(rawUrl?: string | null): boolean {
  const trimmed = (rawUrl ?? "").trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return false;
  if (trimmed.startsWith("/")) {
    return !trimmed.startsWith("//") && !trimmed.startsWith("/\\");
  }
  return isSafeHttpUrl(trimmed);
}

/** Удаляет параметры `tgWebApp*` из URL hash, сохраняя pathname, query и прочие hash-параметры. */
export function stripTmaHashFromUrl(rawUrl: string): string {
  const hashIndex = rawUrl.indexOf("#");
  if (hashIndex === -1) return rawUrl;
  const base = rawUrl.slice(0, hashIndex);
  const rawHash = rawUrl.slice(hashIndex + 1);
  if (!rawHash) return base;
  if (!TMA_HASH_PATTERN.test(rawHash)) return rawUrl;

  const params = new URLSearchParams(rawHash);
  let removed = false;
  for (const key of TMA_HASH_KEYS) {
    if (params.has(key)) {
      params.delete(key);
      removed = true;
    }
  }
  if (!removed) return rawUrl;
  const nextHash = params.toString();
  return nextHash ? `${base}#${nextHash}` : base;
}

/** Возвращает публичный URL страницы без чувствительных `tgWebApp*` параметров. */
export function sanitizePublicPageUrl(rawUrl?: string): string {
  const candidate = rawUrl ?? (typeof window !== "undefined" ? window.location.href : "");
  return candidate ? stripTmaHashFromUrl(candidate) : "";
}
