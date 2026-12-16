import { useEffect } from "react";

/** Заголовок вкладки по умолчанию (как `<title>` в `index.html`). */
export const SITE_TITLE = "STUDENT DUMP — База знаний студентов МАИ";

/**
 * Пакет G: `document.title` для страницы — `<название> · STUDENT DUMP`.
 *
 * `null`/пусто → общий заголовок сайта. При размонтировании возвращаем дефолт,
 * чтобы заголовок не «залипал» при переходе на страницу без своего хука.
 */
export function usePageTitle(title?: string | null): void {
  useEffect(() => {
    const clean = (title ?? "").trim();
    document.title = clean ? `${clean} · STUDENT DUMP` : SITE_TITLE;
    return () => {
      document.title = SITE_TITLE;
    };
  }, [title]);
}
