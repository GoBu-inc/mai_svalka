/// <reference types="vite/client" />

/** Пакет G: опциональные переменные сборки (`VITE_*`). Пусто — блок не рендерим. */
interface ImportMetaEnv {
  /** Ссылка на Telegram-бота (например `https://t.me/mai_dump_bot`). */
  readonly VITE_TG_BOT_URL?: string;
  /** Контакт администратора для обращений правообладателей/ПДн (URL или t.me). */
  readonly VITE_CONTACT_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}