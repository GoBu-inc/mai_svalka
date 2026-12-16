/**
 * Пакет G: опциональные внешние ссылки из переменных сборки (`VITE_*`).
 *
 * Пустое/некорректное значение → пустая строка: соответствующий блок интерфейса
 * просто не рендерится (сборка и сайт не ломаются без настройки).
 */
function normalizeExternalUrl(value: string | undefined): string {
  const raw = (value ?? "").trim();
  if (!raw) return "";
  if (/^https?:\/\//i.test(raw)) return raw;
  // Короткая запись `t.me/name` (частый формат у Telegram-ботов).
  if (/^t\.me\//i.test(raw)) return `https://${raw}`;
  return "";
}

/** Ссылка на Telegram-бота (кнопка на главной, в футере и в «Правилах»). */
export const TG_BOT_URL = normalizeExternalUrl(import.meta.env.VITE_TG_BOT_URL);

/** Контакт администратора для обращений правообладателей и по ПДн. */
export const CONTACT_URL = normalizeExternalUrl(import.meta.env.VITE_CONTACT_URL);
