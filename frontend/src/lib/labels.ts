import { MessageSquare, UserSearch, Users, Workflow, type LucideIcon } from "lucide-react";

/** Единый словарь русских меток: никаких `other`/`new_subject` в интерфейсе. */

export interface BadgeMeta {
  label: string;
  /** Классы цветного бейджа (граница + фон + текст). */
  badge: string;
}

/** Порядок совпадает с `MATERIAL_TYPE_LABELS` в backend/app/services/material_types.py. */
const MATERIAL_TYPE_ORDER = [
  "lecture",
  "lab",
  "homework",
  "coursework",
  "exam",
  "test",
  "report",
  "other",
] as const;

export type MaterialTypeCode = (typeof MATERIAL_TYPE_ORDER)[number];

export const MATERIAL_TYPE_META: Record<MaterialTypeCode, BadgeMeta> = {
  lecture: { label: "Лекции", badge: "border-sky-400/30 bg-sky-400/10 text-sky-300" },
  lab: { label: "Лабы", badge: "border-emerald-400/30 bg-emerald-400/10 text-emerald-300" },
  homework: { label: "ДЗ", badge: "border-amber-400/30 bg-amber-400/10 text-amber-300" },
  coursework: { label: "Курсовая", badge: "border-violet-400/30 bg-violet-400/10 text-violet-300" },
  exam: { label: "Билеты", badge: "border-rose-400/30 bg-rose-400/10 text-rose-300" },
  test: { label: "РК / КР", badge: "border-orange-400/30 bg-orange-400/10 text-orange-300" },
  report: { label: "Отчёт", badge: "border-teal-400/30 bg-teal-400/10 text-teal-300" },
  other: { label: "Другое", badge: "border-slate-400/30 bg-slate-400/10 text-slate-300" },
};

export interface MaterialTypeOption {
  value: MaterialTypeCode;
  label: string;
}

export const MATERIAL_TYPE_OPTIONS: MaterialTypeOption[] = MATERIAL_TYPE_ORDER.map((value) => ({
  value,
  label: MATERIAL_TYPE_META[value].label,
}));

/** Мета типа материала; неизвестное значение не протекает в UI сырым ключом. */
export function materialTypeMeta(type?: string | null): BadgeMeta {
  const key = (type ?? "").trim().toLowerCase() as MaterialTypeCode;
  return MATERIAL_TYPE_META[key] ?? { label: "Другое", badge: MATERIAL_TYPE_META.other.badge };
}

export type MaterialStatusCode = "ready" | "processing" | "failed";

export const MATERIAL_STATUS_META: Record<MaterialStatusCode, BadgeMeta> = {
  ready: { label: "Готов", badge: "border-emerald-400/30 bg-emerald-400/10 text-emerald-300" },
  processing: { label: "Индексация…", badge: "border-amber-400/30 bg-amber-400/10 text-amber-300" },
  failed: { label: "Ошибка", badge: "border-signal-red/40 bg-signal-red/10 text-signal-red" },
};

export function materialStatusMeta(status?: string | null): BadgeMeta | null {
  const key = (status ?? "").trim().toLowerCase() as MaterialStatusCode;
  return MATERIAL_STATUS_META[key] ?? null;
}

const TECHNICAL_DISCIPLINES = new Set(["new_subject", "new subject", "new-subject", "none", "null"]);
const PLACEHOLDER_VALUES = new Set([
  "", "-", "—", "–", "пусто", "[пусто]", "(пусто)", "none", "null",
  "n/a", "undefined", "не указан", "не указано", "неизвестно",
]);

/** Текст метаданных для UI: плейсхолдеры (`[пусто]`, `[не указано]`, `-`, `N/A`) → `null`. */
export function cleanMetaText(value?: string | null): string | null {
  const text = (value ?? "").trim();
  if (!text) return null;
  if (PLACEHOLDER_VALUES.has(text.toLowerCase())) return null;
  const unwrapped = text.replace(/^[[(]\s*|\s*[\])]$/g, "").trim().toLowerCase();
  if (unwrapped && PLACEHOLDER_VALUES.has(unwrapped)) return null;
  return text;
}

/** Русское склонение числительных: `pluralRu(5, "тема", "темы", "тем") → "тем"`. */
export function pluralRu(count: number, one: string, few: string, many: string): string {
  const abs = Math.abs(Math.trunc(count));
  const mod100 = abs % 100;
  const mod10 = abs % 10;
  if (mod100 >= 11 && mod100 <= 19) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

/** Число со склонением: `formatCount(2, "тема", "темы", "тем") → "2 темы"`. */
export function formatCount(count: number, one: string, few: string, many: string): string {
  return `${count} ${pluralRu(count, one, few, many)}`;
}

/** Название предмета для UI (`null` для `new_subject` и заглушек). */
export function formatDiscipline(name?: string | null): string | null {
  const value = cleanMetaText(name);
  if (!value || TECHNICAL_DISCIPLINES.has(value.toLowerCase())) return null;
  return value;
}

export interface DescriptionFileHint {
  ext?: string | null;
  filename?: string;
  mime_type?: string;
}

const TECHNICAL_DESCRIPTION_PREFIXES = [
  "автоматически собрано",
  "открытый студенческий архив",
  "add your files",
];
const JUNK_DESCRIPTION_SUBSTRINGS = [
  "new_subject",
  "deepseek vision",
  "описание изображения (deepseek",
  "фрагменты неизвестного содержания",
  "обезличенный фрагмент текста",
  "license gplv3+",
];
const LATEX_JUNK_RE = /\\linebreak|\\fancyhead|\\renewcommand|\/guillemot(?:left|right)\.cyr/i;

function resolveFileFormatLabel(files?: DescriptionFileHint[]): string | null {
  if (!files || files.length === 0) return null;
  const exts: string[] = [];
  for (const file of files) {
    const fromExt = (file.ext ?? "").replace(/^\./, "").trim().toLowerCase();
    const fromName = (file.filename ?? "").split(".").pop()?.trim().toLowerCase() ?? "";
    const ext = fromExt || (fromName !== (file.filename ?? "").trim().toLowerCase() ? fromName : "");
    if (ext) exts.push(ext);
    else if (file.mime_type === "application/pdf") exts.push("pdf");
  }
  if (exts.includes("md") || exts.includes("markdown")) return null;
  for (const candidate of ["pdf", "docx", "doc", "pptx", "ppt", "xlsx", "xls"]) {
    if (exts.includes(candidate)) return candidate.toUpperCase();
  }
  return null;
}

function isGarbledOcrText(value: string): boolean {
  const compact = value.replace(/\s+/g, "");
  if (compact.length < 6) return false;
  const alnumCount = (compact.match(/[a-zа-яё0-9]/gi) ?? []).length;
  const nonAlnumRatio = (compact.length - alnumCount) / compact.length;
  const hasRealWord = /[a-zа-яё]{4,}/i.test(value);
  return nonAlnumRatio > 0.4 && !hasRealWord;
}

/** Очищает заголовок материала от технических артефактов (`new_subject`, LaTeX, Vision-меток). */
export function cleanMaterialTitle(rawTitle?: string | null): string {
  let cleaned = (rawTitle ?? "")
    .replace(/\s+/g, " ")
    .replace(/\/guillemotleft\.cyr/gi, "«")
    .replace(/\/guillemotright\.cyr/gi, "»")
    .replace(/описание\s+изображения\s*\(deepseek\s+vision\)\s*[:\-—]*/gi, " ")
    .replace(/\\linebreak/gi, " ")
    .replace(/\\fancyhead(?:\[[^\]]*\])?(?:\{[^}]*\})*[^\s]*/gi, " ")
    .replace(/\\renewcommand(?:\{[^}]*\})*[^\s]*/gi, " ")
    .replace(/\bnew_subject\b/gi, " ")
    .replace(/\*{2,}/g, "")
    .replace(/\s+/g, " ")
    .replace(/^[\s:;\-—|·,]+|[\s:;\-—|·,]+$/g, "")
    .trim();
  if (!cleaned || cleanMetaText(cleaned) === null || TECHNICAL_DISCIPLINES.has(cleaned.toLowerCase())) {
    return "Учебный материал";
  }
  return cleaned;
}

const FORMAT_MD_TEST_RE = /(^|[^\p{L}\p{N}_])формат\s+md(?![\p{L}\p{N}_])/iu;
const FORMAT_MD_REPLACE_RE = /(^|[^\p{L}\p{N}_])(формат\s+)md(?![\p{L}\p{N}_])/giu;

/**
 * Описание для карточки/страницы материала: фильтрует заглушки, спам, LaTeX- и OCR-мусор,
 * а также исправляет «формат MD» при наличии `.docx`/`.pdf`/`.pptx`/`.xlsx`.
 */
export function formatMaterialDescription(
  text?: string | null,
  files?: DescriptionFileHint[],
): string | null {
  const value = cleanMetaText((text ?? "").replace(/\s+/g, " "));
  if (!value) return null;
  const lowered = value.toLowerCase();
  if (/^https?:\/\//i.test(value)) return null;
  if (TECHNICAL_DESCRIPTION_PREFIXES.some((prefix) => lowered.startsWith(prefix))) return null;
  if (JUNK_DESCRIPTION_SUBSTRINGS.some((needle) => lowered.includes(needle))) return null;
  if (LATEX_JUNK_RE.test(value)) return null;
  if (isGarbledOcrText(value)) return null;

  const realFormat = resolveFileFormatLabel(files);
  if (realFormat && FORMAT_MD_TEST_RE.test(value)) {
    return value.replace(FORMAT_MD_REPLACE_RE, `$1$2${realFormat}`);
  }
  return value;
}

function normalizeForComparison(raw?: string | null): string {
  return (raw ?? "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
}

/** Проверяет, повторяет ли `vision_summary` заголовок или описание материала. */
export function isDuplicateVisionSummary(
  summary?: string | null,
  title?: string | null,
  description?: string | null,
): boolean {
  const normSummary = normalizeForComparison(summary);
  if (!normSummary) return false;
  const candidates = [normalizeForComparison(title), normalizeForComparison(description)].filter(Boolean);
  for (const candidate of candidates) {
    if (normSummary === candidate || candidate.includes(normSummary)) return true;
    if (candidate.length >= 8 && normSummary.startsWith(candidate)) return true;
    if (normSummary.length >= 8 && candidate.startsWith(normSummary)) return true;
  }
  return false;
}

/** Безопасно парсит рейтинг отзыва (строку `"5.0"` или число `5`) в `number | null`. */
export function parseReviewRating(raw: string | number | null | undefined): number | null {
  if (typeof raw === "number") {
    return Number.isFinite(raw) ? raw : null;
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export interface ForumCategory {
  id: string;
  label: string;
  short: string;
  code: string;
  description: string;
  tile: "tile-cyan" | "tile-violet" | "tile-orange" | "tile-emerald";
  icon: LucideIcon;
}

export const FORUM_CATEGORIES: ForumCategory[] = [
  {
    id: "free",
    label: "Свободное общение",
    short: "ОБЩЕНИЕ",
    code: "01",
    description: "Обсуждения обо всём",
    tile: "tile-cyan",
    icon: MessageSquare,
  },
  {
    id: "teachers",
    label: "Преподаватели",
    short: "ПРЕПОДАВАТЕЛИ",
    code: "02",
    description: "Вопросы и отзывы",
    tile: "tile-violet",
    icon: UserSearch,
  },
  {
    id: "solutions",
    label: "Разбор решений",
    short: "РАЗБОР РЕШЕНИЙ",
    code: "03",
    description: "Задачи вместе",
    tile: "tile-orange",
    icon: Workflow,
  },
  {
    id: "specific_people",
    label: "Конкретные люди",
    short: "ЛЮДИ",
    code: "04",
    description: "Поиск и обсуждения",
    tile: "tile-emerald",
    icon: Users,
  },
];

export function forumCategoryById(id?: string | null): ForumCategory | undefined {
  return FORUM_CATEGORIES.find((category) => category.id === id);
}

/** Человеческий размер файла: байты → КБ → МБ. */
export function formatBytes(bytes?: number | null): string {
  if (!bytes || bytes < 1) return "—";
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
}

/** Дата в формате ru-RU (только дата). */
export function formatDate(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric" });
}

/** Дата и время в формате ru-RU. */
export function formatDateTime(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export interface InstituteLabelSource {
  number: number;
  name?: string | null;
  short_name?: string | null;
}

/** Подпись института в селектах: `№3 · Системы управления, информатика…`. */
export function instituteLabel(institute: InstituteLabelSource, maxLen = 52): string {
  const title = (institute.name || institute.short_name || "").trim();
  const prefix = `№${institute.number}`;
  if (!title) return prefix;
  const text = title.length > maxLen ? `${title.slice(0, maxLen - 1).trimEnd()}…` : title;
  return `${prefix} · ${text}`;
}

/** Инициалы квадратного аватара: «Афонин Александр Анатольевич» → «АА». */
export function initials(fullName?: string | null): string {
  const parts = (fullName ?? "").trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "??";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
}

export interface ReviewSourceMeta {
  label: string;
  badge: string;
}

const REVIEW_SOURCES: { match: string; meta: ReviewSourceMeta }[] = [
  {
    match: "bot:review",
    meta: {
      label: "сайт / бот",
      badge: "border-emerald-400/30 bg-emerald-400/10 text-emerald-300",
    },
  },
  {
    match: "mai-sten",
    meta: { label: "mai-sten", badge: "border-violet-400/30 bg-violet-400/10 text-violet-300" },
  },
  {
    match: "studzona",
    meta: { label: "studzona", badge: "border-sky-400/30 bg-sky-400/10 text-sky-300" },
  },
];

/** Бейдж источника отзыва по URL (`mai-sten` / `studzona` / домен). */
export function reviewSourceMeta(url?: string | null): ReviewSourceMeta {
  const value = (url ?? "").toLowerCase();
  for (const item of REVIEW_SOURCES) {
    if (value.includes(item.match)) return item.meta;
  }
  let host = "источник";
  try {
    host = new URL(url ?? "").hostname.replace(/^www\./, "");
  } catch {
    // Относительный или пустой URL.
  }
  return { label: host, badge: "border-line bg-surface-2 text-ink-muted" };
}

export interface StrictnessMeta {
  label: string;
  bar: string;
  text: string;
  percent: number;
}

/** Строгость из БД (`strictness_score` 1…5) → шкала 1…10 и цвет. */
export function strictnessMeta(score?: number | null): StrictnessMeta | null {
  if (score === null || score === undefined || Number.isNaN(score)) return null;
  const points = Math.max(1, Math.min(10, Math.round(score * 2)));
  const tone =
    points <= 4
      ? { bar: "bg-signal-emerald", text: "text-signal-emerald" }
      : points <= 7
        ? { bar: "bg-signal-amber", text: "text-signal-amber" }
        : { bar: "bg-signal-red", text: "text-signal-red" };
  return { label: `${points}/10`, percent: points * 10, ...tone };
}

/** Текст из БД в абзацы (досье): пустые строки — разделители. */
export function textParagraphs(text?: string | null): string[] {
  return (text ?? "")
    .split(/\n{2,}/)
    .map((block) => block.replace(/\s+/g, " ").trim())
    .filter(Boolean);
}
