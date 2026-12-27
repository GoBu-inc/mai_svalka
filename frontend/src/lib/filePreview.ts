/**
 * Единая точка входа клиентских парсеров предпросмотра (текст/код, .ipynb, .docx, .pptx).
 * Работает без DOMParser и без инъекции сырого HTML (100% XSS-безопасно).
 * Грузится ТОЛЬКО из lazy-чанка DocumentPreviewLazy и unit-тестов preview.
 */
import {
  MAX_PREVIEW_CHARS,
  MAX_PREVIEW_LINES,
  MAX_TEXT_PREVIEW_BYTES,
} from "./previewDetect";
import type { DocxPreviewData, PptxPreviewData } from "./officePreview";

export {
  AUTO_PREVIEW_MAX_BYTES,
  MAX_OFFICE_PREVIEW_BYTES,
  MAX_PREVIEW_CHARS,
  MAX_PREVIEW_LINES,
  MAX_TEXT_PREVIEW_BYTES,
  detectPreviewMode,
  extractFileExt,
  getFormatLabel,
  getPreviewByteLimit,
  isInlineDocumentMode,
  type DetectPreviewInput,
  type InlineDocumentMode,
  type PreviewMode,
} from "./previewDetect";

export {
  parseDocxPreview,
  parsePptxPreview,
  type DocxBlock,
  type DocxPreviewData,
  type PptxPreviewData,
  type PptxSlide,
} from "./officePreview";

const MAX_IPYNB_CELLS = 120;
const MAX_OUTPUT_CHARS = 8_000;

export type TextEncodingLabel = "utf-8" | "windows-1251";

export interface PreviewErrorResult {
  ok: false;
  reason: "too_large" | "corrupt" | "empty";
  message: string;
}

export interface CodeTextPreviewData {
  ok: true;
  kind: "code_text";
  encoding: TextEncodingLabel;
  lines: string[];
  totalLines: number;
  truncated: boolean;
  fullText: string;
}

export type MarkdownBlock =
  | { kind: "heading"; level: 1 | 2 | 3 | 4; text: string }
  | { kind: "code"; lang: string; code: string }
  | { kind: "list"; ordered?: boolean; items: string[] }
  | { kind: "quote"; text: string }
  | { kind: "hr" }
  | { kind: "table"; headers: string[]; rows: string[][] }
  | { kind: "paragraph"; text: string };

export type IpynbOutput =
  | { kind: "stream"; name: "stdout" | "stderr"; text: string }
  | { kind: "text"; text: string }
  | { kind: "error"; ename: string; evalue: string; traceback: string[] }
  | { kind: "omitted"; label: string };

export interface IpynbCell {
  index: number;
  cellType: "markdown" | "code" | "raw";
  executionCount: number | null;
  source: string;
  markdownBlocks: MarkdownBlock[];
  outputs: IpynbOutput[];
}

export interface IpynbPreviewData {
  ok: true;
  kind: "ipynb";
  encoding: TextEncodingLabel;
  cells: IpynbCell[];
  totalCells: number;
  truncated: boolean;
}

export type ParsedPreviewResult =
  | CodeTextPreviewData
  | IpynbPreviewData
  | DocxPreviewData
  | PptxPreviewData
  | PreviewErrorResult;

function toBytes(input: ArrayBuffer | Uint8Array): Uint8Array {
  return input instanceof Uint8Array ? input : new Uint8Array(input);
}

/** Декодирует UTF-8 (strict); при невалидных байтах автоматически переключается на Windows-1251. */
export function decodeTextBuffer(input: ArrayBuffer | Uint8Array): {
  text: string;
  encoding: TextEncodingLabel;
} {
  const bytes = toBytes(input);
  let text: string;
  let encoding: TextEncodingLabel = "utf-8";

  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    if (text.charCodeAt(0) === 0xfeff) {
      text = text.slice(1);
    }
  } catch {
    encoding = "windows-1251";
    text = new TextDecoder("windows-1251").decode(bytes);
  }

  const normalized = text.replace(/\u0000/g, "").replace(/\r\n?/g, "\n");
  return { text: normalized, encoding };
}

export function parseCodeTextPreview(
  input: ArrayBuffer | Uint8Array,
  options?: { maxBytes?: number; maxLines?: number; maxChars?: number },
): CodeTextPreviewData | PreviewErrorResult {
  const bytes = toBytes(input);
  const maxBytes = options?.maxBytes ?? MAX_TEXT_PREVIEW_BYTES;
  const maxLines = options?.maxLines ?? MAX_PREVIEW_LINES;
  const maxChars = options?.maxChars ?? MAX_PREVIEW_CHARS;

  if (bytes.byteLength > maxBytes) {
    return {
      ok: false,
      reason: "too_large",
      message: "Файл превышает лимит быстрого просмотра (2 МБ) — скачайте оригинал.",
    };
  }

  const { text, encoding } = decodeTextBuffer(bytes);
  if (!text.trim()) {
    return {
      ok: false,
      reason: "empty",
      message: "Файл пустой или не содержит отображаемого текста.",
    };
  }

  const allLines = text.split("\n");
  const totalLines = allLines.length;
  let truncated = false;
  const lines: string[] = [];
  let charCount = 0;

  for (let i = 0; i < allLines.length; i += 1) {
    if (lines.length >= maxLines) {
      truncated = true;
      break;
    }
    const line = allLines[i];
    if (charCount + line.length > maxChars && lines.length > 0) {
      truncated = true;
      break;
    }
    lines.push(line.length > maxChars ? `${line.slice(0, maxChars)}…` : line);
    charCount += line.length + 1;
    if (line.length > maxChars) {
      truncated = true;
      break;
    }
  }

  return {
    ok: true,
    kind: "code_text",
    encoding,
    lines,
    totalLines,
    truncated,
    fullText: lines.join("\n"),
  };
}

/** Очищает опасные схемы ссылок (javascript:, vbscript:, data:) в текстовом markdown. */
function sanitizeMarkdownInlineText(raw: string): string {
  return raw
    .replace(
      /\[([^\]]+)\]\(\s*(?:javascript|vbscript|data)\s*:(?:[^()\n]*|\([^()\n]*\))*\)/gi,
      "$1",
    )
    .replace(/<\s*(?:javascript|vbscript|data)\s*:[^>\n]*>/gi, "");
}

function parseMdTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => sanitizeMarkdownInlineText(cell.trim()));
}

function isMdTableSeparator(line: string): boolean {
  if (!line.includes("|") && !/^:?-{3,}:?$/.test(line.trim())) return false;
  const cells = line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
  return cells.length > 0 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
}

function isMdHr(trimmed: string): boolean {
  return /^(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$/.test(trimmed);
}

/** Разбирает markdown в чистые структуры без HTML-рендера (защита от XSS). */
export function parseSafeMarkdownBlocks(source: string): MarkdownBlock[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    const fenceMatch = /^```([a-z0-9_+-]*)(?:\s.*)?$/i.exec(trimmed);
    if (fenceMatch) {
      const lang = fenceMatch[1] ?? "";
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ kind: "code", lang, code: codeLines.join("\n") });
      continue;
    }

    if (isMdHr(trimmed)) {
      blocks.push({ kind: "hr" });
      i += 1;
      continue;
    }

    const headingMatch = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (headingMatch) {
      const level = Math.min(4, Math.max(1, headingMatch[1].length)) as 1 | 2 | 3 | 4;
      blocks.push({
        kind: "heading",
        level,
        text: sanitizeMarkdownInlineText(headingMatch[2].trim()),
      });
      i += 1;
      continue;
    }

    if (trimmed.includes("|") && i + 1 < lines.length && isMdTableSeparator(lines[i + 1].trim())) {
      const headers = parseMdTableRow(trimmed);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length) {
        const rowTrimmed = lines[i].trim();
        if (!rowTrimmed || !rowTrimmed.includes("|") || /^```/.test(rowTrimmed)) break;
        const cells = parseMdTableRow(rowTrimmed);
        while (cells.length < headers.length) cells.push("");
        rows.push(cells.slice(0, headers.length));
        i += 1;
      }
      blocks.push({ kind: "table", headers, rows });
      continue;
    }

    if (/^>\s?/.test(trimmed)) {
      const quoteLines: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        quoteLines.push(sanitizeMarkdownInlineText(lines[i].trim().replace(/^>\s?/, "")));
        i += 1;
      }
      blocks.push({ kind: "quote", text: quoteLines.join("\n") });
      continue;
    }

    const ulMatch = /^[-*+]\s+/.test(trimmed);
    const olMatch = /^\d+[.)]\s+/.test(trimmed);
    if (ulMatch || olMatch) {
      const ordered = olMatch;
      const itemRe = ordered ? /^\d+[.)]\s+/ : /^[-*+]\s+/;
      const items: string[] = [];
      while (i < lines.length && itemRe.test(lines[i].trim())) {
        items.push(sanitizeMarkdownInlineText(lines[i].trim().replace(itemRe, "")));
        i += 1;
      }
      blocks.push({ kind: "list", ordered, items });
      continue;
    }

    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i].trim();
      if (
        cur === "" ||
        /^```/.test(cur) ||
        isMdHr(cur) ||
        /^#{1,6}\s+/.test(cur) ||
        /^>\s?/.test(cur) ||
        /^(?:[-*+]|\d+[.)])\s+/.test(cur) ||
        (cur.includes("|") && i + 1 < lines.length && isMdTableSeparator(lines[i + 1].trim()))
      ) {
        break;
      }
      paraLines.push(sanitizeMarkdownInlineText(lines[i]));
      i += 1;
    }
    if (paraLines.length > 0) {
      blocks.push({ kind: "paragraph", text: paraLines.join("\n") });
    }
  }

  return blocks;
}

function joinNotebookString(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) {
    return value.filter((item): item is string => typeof item === "string").join("");
  }
  return "";
}

function stripAnsi(text: string): string {
  let out = "";
  let i = 0;
  while (i < text.length) {
    if (text.charCodeAt(i) === 27 && text[i + 1] === "[") {
      i += 2;
      while (i < text.length) {
        const ch = text.charCodeAt(i);
        i += 1;
        if ((ch >= 65 && ch <= 90) || (ch >= 97 && ch <= 122)) break;
      }
      continue;
    }
    out += text[i];
    i += 1;
  }
  return out;
}

function clampOutput(text: string): string {
  if (text.length <= MAX_OUTPUT_CHARS) return text;
  return `${text.slice(0, MAX_OUTPUT_CHARS)}\n… [вывод усечён]`;
}

function parseCellOutputs(rawOutputs: unknown): IpynbOutput[] {
  if (!Array.isArray(rawOutputs)) return [];
  const outputs: IpynbOutput[] = [];

  for (const raw of rawOutputs.slice(0, 12)) {
    if (!raw || typeof raw !== "object") continue;
    const item = raw as Record<string, unknown>;
    const outputType = typeof item.output_type === "string" ? item.output_type : "";

    if (outputType === "stream") {
      const name = item.name === "stderr" ? "stderr" : "stdout";
      const text = clampOutput(stripAnsi(joinNotebookString(item.text)));
      if (text) outputs.push({ kind: "stream", name, text });
      continue;
    }

    if (outputType === "error") {
      const ename = typeof item.ename === "string" ? item.ename : "Error";
      const evalue = typeof item.evalue === "string" ? stripAnsi(item.evalue) : "";
      const tbRaw = Array.isArray(item.traceback) ? item.traceback : [];
      const traceback = tbRaw
        .filter((line): line is string => typeof line === "string")
        .slice(0, 20)
        .map((line) => stripAnsi(line));
      outputs.push({ kind: "error", ename, evalue, traceback });
      continue;
    }

    if (outputType === "execute_result" || outputType === "display_data") {
      const data =
        item.data && typeof item.data === "object"
          ? (item.data as Record<string, unknown>)
          : null;
      if (data && "text/plain" in data) {
        const plain = clampOutput(stripAnsi(joinNotebookString(data["text/plain"])));
        if (plain) {
          outputs.push({ kind: "text", text: plain });
          continue;
        }
      }
      if (data && Object.keys(data).length > 0) {
        outputs.push({
          kind: "omitted",
          label: "Графический или HTML-вывод скрыт в быстром просмотре",
        });
      }
    }
  }

  return outputs;
}

export function parseIpynbPreview(
  input: ArrayBuffer | Uint8Array,
  options?: { maxBytes?: number; maxCells?: number },
): IpynbPreviewData | PreviewErrorResult {
  const bytes = toBytes(input);
  const maxBytes = options?.maxBytes ?? MAX_TEXT_PREVIEW_BYTES;
  const maxCells = options?.maxCells ?? MAX_IPYNB_CELLS;

  if (bytes.byteLength > maxBytes) {
    return {
      ok: false,
      reason: "too_large",
      message: "Ноутбук превышает лимит быстрого просмотра (2 МБ) — скачайте оригинал.",
    };
  }

  const { text, encoding } = decodeTextBuffer(bytes);
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return {
      ok: false,
      reason: "corrupt",
      message: "Файл .ipynb повреждён или не является корректным JSON.",
    };
  }

  if (
    !parsed ||
    typeof parsed !== "object" ||
    !Array.isArray((parsed as { cells?: unknown }).cells)
  ) {
    return {
      ok: false,
      reason: "corrupt",
      message: "Некорректная структура Jupyter Notebook (отсутствует массив cells).",
    };
  }

  const rawCells = (parsed as { cells: unknown[] }).cells;
  if (rawCells.length === 0) {
    return {
      ok: false,
      reason: "empty",
      message: "Ноутбук не содержит ячеек.",
    };
  }

  const cells: IpynbCell[] = [];
  const limit = Math.min(rawCells.length, maxCells);
  for (let i = 0; i < limit; i += 1) {
    const raw = rawCells[i];
    if (!raw || typeof raw !== "object") continue;
    const rec = raw as Record<string, unknown>;
    const rawType = typeof rec.cell_type === "string" ? rec.cell_type : "raw";
    const cellType: IpynbCell["cellType"] =
      rawType === "markdown" || rawType === "code" ? rawType : "raw";
    const source = joinNotebookString(rec.source).replace(/\r\n?/g, "\n");
    const executionCount =
      typeof rec.execution_count === "number" && Number.isFinite(rec.execution_count)
        ? rec.execution_count
        : null;
    cells.push({
      index: i + 1,
      cellType,
      executionCount,
      source,
      markdownBlocks: cellType === "markdown" ? parseSafeMarkdownBlocks(source) : [],
      outputs: cellType === "code" ? parseCellOutputs(rec.outputs) : [],
    });
  }

  return {
    ok: true,
    kind: "ipynb",
    encoding,
    cells,
    totalCells: rawCells.length,
    truncated: rawCells.length > maxCells,
  };
}
