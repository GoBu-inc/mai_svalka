/**
 * Единая локализация ошибок API и предпросмотра на русский язык.
 */

export type ErrorContext = "material" | "teacher" | "forum" | "upload" | "ai" | "preview" | "generic";

const NOT_FOUND_BY_CONTEXT: Record<ErrorContext, string> = {
  material: "Материал не найден",
  teacher: "Преподаватель не найден",
  forum: "Тема не найдена",
  upload: "Материал или раздел не найден",
  ai: "Искомая запись не найдена",
  preview: "Файл не найден",
  generic: "Страница или запись не найдена",
};

const NETWORK_MESSAGE_RE = /failed to fetch|networkerror|network request failed|load failed|err_failed|fetch failed/i;
const SERVER_ERROR_RE = /internal server error|bad gateway|service unavailable|gateway timeout|ошибка 5\d{2}/i;
const NOT_FOUND_EN_RE = /^(not found|material not found|teacher not found|thread not found|file not found)$/i;
const CYRILLIC_RE = /[а-яё]/i;

function extractStatusAndMessage(err: unknown): { status: number | null; message: string } {
  if (typeof err === "string") return { status: null, message: err.trim() };
  if (err && typeof err === "object") {
    const rec = err as { status?: unknown; message?: unknown };
    const status = typeof rec.status === "number" && Number.isFinite(rec.status) ? rec.status : null;
    const message = typeof rec.message === "string" ? rec.message.trim() : "";
    return { status, message };
  }
  return { status: null, message: "" };
}

/** Преобразует ошибку сети/HTTP/SDK в понятное русское сообщение для студента. */
export function toRussianErrorMessage(err: unknown, context: ErrorContext = "generic"): string {
  const { status, message } = extractStatusAndMessage(err);
  if (status === 429) {
    return message && CYRILLIC_RE.test(message) && /слишком много/i.test(message)
      ? message
      : "Слишком много запросов, повторите чуть позже.";
  }
  if (status === 428) return "Требуется подтверждение защиты от спама. Повторите отправку.";
  if (status === 451) {
    return message && CYRILLIC_RE.test(message)
      ? message
      : "Материал недоступен по обращению правообладателя.";
  }
  if (status === 404 || NOT_FOUND_EN_RE.test(message)) return NOT_FOUND_BY_CONTEXT[context];
  if (status === 408) return "Превышено время ожидания ответа сервера. Попробуйте ещё раз.";
  if ((status !== null && status >= 500) || SERVER_ERROR_RE.test(message)) {
    return "Сервер временно недоступен. Попробуйте обновить или повторить запрос.";
  }
  if (status === 0 || NETWORK_MESSAGE_RE.test(message)) {
    return "Нет соединения с сервером. Проверьте сеть и попробуйте снова.";
  }
  if (message && CYRILLIC_RE.test(message)) return message;
  if (status === 401 || status === 403) return "Недостаточно прав или требуется повторный вход.";
  if (status === 413) return "Размер файла превышает допустимый лимит.";
  return "Не удалось выполнить запрос. Попробуйте ещё раз.";
}

/** Форматирует сообщение о rate limit с учётом заголовка `Retry-After`. */
export function formatRateLimitFromHeaders(retryAfterHeader: string | null, detail?: string): string {
  if (retryAfterHeader) {
    const seconds = Number.parseInt(retryAfterHeader.trim(), 10);
    if (Number.isFinite(seconds) && seconds > 0) {
      return `Слишком много запросов, повторите через ${seconds} сек.`;
    }
  }
  if (detail && CYRILLIC_RE.test(detail)) return detail.trim();
  return "Слишком много запросов, повторите чуть позже.";
}

/** Извлекает detail из тела ответа предпросмотра (в т.ч. 451) и переводит на русский. */
export function parsePreviewHttpError(status: number, rawBody: string): string {
  let detail = "";
  const trimmed = rawBody.trim();
  if (trimmed) {
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const rawDetail = (parsed as { detail: unknown }).detail;
        if (typeof rawDetail === "string") detail = rawDetail.trim();
        else if (rawDetail && typeof rawDetail === "object" && !Array.isArray(rawDetail)) {
          const nested = rawDetail as { detail?: unknown; message?: unknown };
          if (typeof nested.detail === "string") detail = nested.detail.trim();
          else if (typeof nested.message === "string") detail = nested.message.trim();
        }
      }
    } catch {
      detail = trimmed;
    }
  }
  return toRussianErrorMessage({ status, message: detail }, "preview");
}
