/**
 * Клиентский TTL-кэш вкладок админ-панели `/admin` (TTL по умолчанию 30 с).
 */

export const ADMIN_TAB_CACHE_TTL_MS = 30_000;

interface AdminCacheEntry {
  data: unknown;
  expiresAt: number;
}

const adminTabStore = new Map<string, AdminCacheEntry>();

/** Возвращает закешированные данные вкладки, если срок жизни не истёк. */
export function getAdminCache<T>(key: string): T | null {
  const entry = adminTabStore.get(key);
  if (!entry) return null;
  if (Date.now() < entry.expiresAt) {
    return entry.data as T;
  }
  adminTabStore.delete(key);
  return null;
}

/** Сохраняет результат запроса вкладки админки с указанным TTL. */
export function setAdminCache<T>(
  key: string,
  data: T,
  ttlMs = ADMIN_TAB_CACHE_TTL_MS,
): void {
  if (ttlMs <= 0) {
    adminTabStore.delete(key);
    return;
  }
  adminTabStore.set(key, {
    data,
    expiresAt: Date.now() + ttlMs,
  });
}

/**
 * Сбрасывает кэш: без аргументов — полностью, с префиксом — только ключи,
 * начинающиеся с `prefix` (например `"moderation:"`, `"scraper:"`).
 */
export function invalidateAdminCache(prefix?: string): void {
  if (!prefix) {
    adminTabStore.clear();
    return;
  }
  for (const key of adminTabStore.keys()) {
    if (key.startsWith(prefix)) {
      adminTabStore.delete(key);
    }
  }
}
