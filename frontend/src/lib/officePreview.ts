/**
 * Клиентский OOXML-парсер для .docx и .pptx поверх fflate (линейный O(N), 0 DOMParser, 0 HTML).
 */
import { unzipSync } from "fflate";
import { MAX_OFFICE_PREVIEW_BYTES } from "./previewDetect";

const MAX_XML_ENTRY_BYTES = 12 * 1024 * 1024;
const MAX_SLIDE_XML_BYTES = 4 * 1024 * 1024;
const MAX_TOTAL_SLIDES_XML_BYTES = 24 * 1024 * 1024;
const MAX_DOCX_BLOCKS = 400;
const MAX_TABLE_ROWS = 80;
const MAX_TABLE_COLS = 16;
const MAX_PPTX_SLIDES = 80;

export interface OfficePreviewError {
  ok: false;
  reason: "too_large" | "corrupt" | "empty";
  message: string;
}

export type DocxBlock =
  | { kind: "heading"; level: 1 | 2 | 3; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "table"; rows: string[][] };

export interface DocxPreviewData {
  ok: true;
  kind: "docx";
  blocks: DocxBlock[];
  totalBlocks: number;
  truncated: boolean;
}

export interface PptxSlide {
  number: number;
  title: string | null;
  paragraphs: string[];
}

export interface PptxPreviewData {
  ok: true;
  kind: "pptx";
  slides: PptxSlide[];
  totalSlides: number;
  truncated: boolean;
}

function toBytes(input: ArrayBuffer | Uint8Array): Uint8Array {
  return input instanceof Uint8Array ? input : new Uint8Array(input);
}

function hasZipSignature(bytes: Uint8Array): boolean {
  return (
    bytes.byteLength >= 4 &&
    bytes[0] === 0x50 &&
    bytes[1] === 0x4b &&
    ((bytes[2] === 0x03 && bytes[3] === 0x04) ||
      (bytes[2] === 0x05 && bytes[3] === 0x06) ||
      (bytes[2] === 0x07 && bytes[3] === 0x08))
  );
}

function isTagBoundary(ch: string | undefined): boolean {
  return ch === ">" || ch === " " || ch === "/" || ch === "\t" || ch === "\n" || ch === "\r";
}

function decodeXmlEntities(raw: string): string {
  return raw.replace(/&(#x[0-9a-fA-F]+|#\d+|amp|lt|gt|quot|apos);/g, (full, entity: string) => {
    switch (entity) {
      case "amp":
        return "&";
      case "lt":
        return "<";
      case "gt":
        return ">";
      case "quot":
        return '"';
      case "apos":
        return "'";
      default: {
        const isHex = entity.startsWith("#x") || entity.startsWith("#X");
        const cp = Number.parseInt(isHex ? entity.slice(2) : entity.slice(1), isHex ? 16 : 10);
        if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) {
          return full;
        }
        return String.fromCodePoint(cp);
      }
    }
  });
}

/** Находит границы одного сбалансированного тега `<tagName ...>...</tagName>` начиная с `start`. */
function findBalancedTagEnd(xml: string, start: number, tagName: string): number {
  const openToken = `<${tagName}`;
  const closeToken = `</${tagName}>`;
  const openEnd = xml.indexOf(">", start);
  if (openEnd === -1) return -1;
  if (xml[openEnd - 1] === "/") return openEnd + 1;

  let depth = 1;
  let scan = openEnd + 1;
  while (scan < xml.length && depth > 0) {
    const nextOpen = xml.indexOf(openToken, scan);
    const nextClose = xml.indexOf(closeToken, scan);
    if (nextClose === -1) return -1;
    if (nextOpen !== -1 && nextOpen < nextClose) {
      const tagEnd = xml.indexOf(">", nextOpen);
      if (isTagBoundary(xml[nextOpen + openToken.length]) && tagEnd !== -1 && xml[tagEnd - 1] !== "/") {
        depth += 1;
      }
      scan = tagEnd !== -1 ? tagEnd + 1 : nextOpen + openToken.length;
    } else {
      depth -= 1;
      if (depth === 0) return nextClose + closeToken.length;
      scan = nextClose + closeToken.length;
    }
  }
  return -1;
}

/** Линейно извлекает все непересекающиеся теги `<tagName>` верхнего уровня. */
function extractTopLevelTags(xml: string, tagName: string): string[] {
  const chunks: string[] = [];
  const openToken = `<${tagName}`;
  let cursor = 0;

  while (cursor < xml.length) {
    const start = xml.indexOf(openToken, cursor);
    if (start === -1) break;
    if (!isTagBoundary(xml[start + openToken.length])) {
      cursor = start + openToken.length;
      continue;
    }
    const end = findBalancedTagEnd(xml, start, tagName);
    if (end === -1) break;
    chunks.push(xml.slice(start, end));
    cursor = end;
  }

  return chunks;
}

function extractWordParagraphText(pXml: string): string {
  const parts: string[] = [];
  // Извлекаем как обычный текст `<w:t>`, так и текст формул Word OMML `<m:t>`.
  const tokenRe =
    /<(?:w|m):t(?:\s[^>]*)?>([\s\S]*?)<\/(?:w|m):t>|<w:tab(?:\s[^>]*)?\/>|<w:(?:br|cr)(?:\s[^>]*)?\/>/g;
  let match: RegExpExecArray | null = tokenRe.exec(pXml);
  while (match !== null) {
    if (match[1] !== undefined) {
      parts.push(decodeXmlEntities(match[1]));
    } else if (match[0].startsWith("<w:tab")) {
      parts.push("\t");
    } else {
      parts.push("\n");
    }
    match = tokenRe.exec(pXml);
  }
  return parts.join("").trim();
}

function detectWordHeadingLevel(pXml: string): 1 | 2 | 3 | null {
  const styleMatch = /<w:pStyle\b[^>]*\bw:val=["']([^"']+)["']/i.exec(pXml);
  if (!styleMatch) return null;
  const val = styleMatch[1].trim().toLowerCase();
  if (val === "title" || val === "heading1" || val === "heading 1" || val === "1") return 1;
  if (val === "heading2" || val === "heading 2" || val === "subtitle" || val === "2") return 2;
  if (val === "heading3" || val === "heading 3" || val === "3") return 3;
  if (/^(?:heading|заголовок)\s*([1-6])$/i.test(val)) {
    const num = Number(val.replace(/[^\d]/g, ""));
    return num <= 1 ? 1 : num === 2 ? 2 : 3;
  }
  return null;
}

export function parseDocxPreview(
  input: ArrayBuffer | Uint8Array,
  options?: { maxBytes?: number; maxBlocks?: number },
): DocxPreviewData | OfficePreviewError {
  const bytes = toBytes(input);
  const maxBytes = options?.maxBytes ?? MAX_OFFICE_PREVIEW_BYTES;
  const maxBlocks = options?.maxBlocks ?? MAX_DOCX_BLOCKS;

  if (bytes.byteLength > maxBytes) {
    return {
      ok: false,
      reason: "too_large",
      message: "Документ DOCX превышает лимит быстрого просмотра (8 МБ) — скачайте оригинал.",
    };
  }
  if (!hasZipSignature(bytes)) {
    return {
      ok: false,
      reason: "corrupt",
      message: "Не удалось прочитать DOCX (файл не является корректным архивом OOXML).",
    };
  }

  let docBytes: Uint8Array | undefined;
  try {
    const unzipped = unzipSync(bytes, {
      filter: (entry) =>
        entry.name.toLowerCase() === "word/document.xml" &&
        entry.originalSize <= MAX_XML_ENTRY_BYTES,
    });
    const matchedKey = Object.keys(unzipped).find((k) => k.toLowerCase() === "word/document.xml");
    docBytes = matchedKey ? unzipped[matchedKey] : undefined;
  } catch {
    return {
      ok: false,
      reason: "corrupt",
      message: "Архив DOCX повреждён — скачайте оригинал.",
    };
  }

  if (!docBytes || docBytes.byteLength === 0 || docBytes.byteLength > MAX_XML_ENTRY_BYTES) {
    return {
      ok: false,
      reason: "corrupt",
      message: "В DOCX не найден поддерживаемый текст (word/document.xml).",
    };
  }

  const xml = new TextDecoder("utf-8").decode(docBytes);
  const bodyMatch = /<w:body\b[^>]*>([\s\S]*)<\/w:body>/.exec(xml);
  const body = bodyMatch ? bodyMatch[1] : xml;

  const blocks: DocxBlock[] = [];
  let totalBlocks = 0;
  let cursor = 0;

  while (cursor < body.length) {
    const nextP = body.indexOf("<w:p", cursor);
    const nextTbl = body.indexOf("<w:tbl", cursor);
    if (nextP === -1 && nextTbl === -1) break;

    if (nextTbl !== -1 && (nextP === -1 || nextTbl < nextP)) {
      if (!isTagBoundary(body[nextTbl + 6])) {
        cursor = nextTbl + 6;
        continue;
      }
      const end = findBalancedTagEnd(body, nextTbl, "w:tbl");
      if (end === -1) break;
      const tblSlice = body.slice(nextTbl, end);
      cursor = end;

      const rows: string[][] = [];
      for (const rowXml of extractTopLevelTags(tblSlice, "w:tr").slice(0, MAX_TABLE_ROWS)) {
        const cells = extractTopLevelTags(rowXml, "w:tc")
          .slice(0, MAX_TABLE_COLS)
          .map((cellXml) =>
            extractTopLevelTags(cellXml, "w:p")
              .map(extractWordParagraphText)
              .filter(Boolean)
              .join("\n"),
          );
        if (cells.some((c) => c.length > 0)) rows.push(cells);
      }
      if (rows.length > 0) {
        totalBlocks += 1;
        if (blocks.length < maxBlocks) blocks.push({ kind: "table", rows });
      }
      continue;
    }

    if (!isTagBoundary(body[nextP + 4])) {
      cursor = nextP + 4;
      continue;
    }
    const end = findBalancedTagEnd(body, nextP, "w:p");
    if (end === -1) {
      cursor = nextP + 4;
      continue;
    }
    const pSlice = body.slice(nextP, end);
    cursor = end;

    const text = extractWordParagraphText(pSlice);
    if (!text) continue;
    totalBlocks += 1;
    if (blocks.length < maxBlocks) {
      const level = detectWordHeadingLevel(pSlice);
      blocks.push(level ? { kind: "heading", level, text } : { kind: "paragraph", text });
    }
  }

  if (blocks.length === 0) {
    return {
      ok: false,
      reason: "empty",
      message: "В документе DOCX не найдено текста (возможно, только изображения).",
    };
  }

  return {
    ok: true,
    kind: "docx",
    blocks,
    totalBlocks,
    truncated: totalBlocks > maxBlocks,
  };
}

function extractDrawingParagraphText(pXml: string): string {
  const parts: string[] = [];
  const tokenRe = /<a:t(?:\s[^>]*)?>([\s\S]*?)<\/a:t>|<a:br(?:\s[^>]*)?\/>/g;
  let match: RegExpExecArray | null = tokenRe.exec(pXml);
  while (match !== null) {
    parts.push(match[1] !== undefined ? decodeXmlEntities(match[1]) : "\n");
    match = tokenRe.exec(pXml);
  }
  return parts.join("").trim();
}

export function parsePptxPreview(
  input: ArrayBuffer | Uint8Array,
  options?: { maxBytes?: number; maxSlides?: number },
): PptxPreviewData | OfficePreviewError {
  const bytes = toBytes(input);
  const maxBytes = options?.maxBytes ?? MAX_OFFICE_PREVIEW_BYTES;
  const maxSlides = options?.maxSlides ?? MAX_PPTX_SLIDES;

  if (bytes.byteLength > maxBytes) {
    return {
      ok: false,
      reason: "too_large",
      message: "Презентация PPTX превышает лимит быстрого просмотра (8 МБ) — скачайте оригинал.",
    };
  }
  if (!hasZipSignature(bytes)) {
    return {
      ok: false,
      reason: "corrupt",
      message: "Не удалось прочитать PPTX (файл не является корректным архивом OOXML).",
    };
  }

  let unzipped: Record<string, Uint8Array>;
  let plannedXmlBytes = 0;
  let xmlBudgetExceeded = false;
  try {
    unzipped = unzipSync(bytes, {
      filter: (entry) => {
        if (!/^ppt\/slides\/slide\d+\.xml$/i.test(entry.name)) return false;
        if (entry.originalSize > MAX_SLIDE_XML_BYTES) {
          xmlBudgetExceeded = true;
          return false;
        }
        if (plannedXmlBytes + entry.originalSize > MAX_TOTAL_SLIDES_XML_BYTES) {
          xmlBudgetExceeded = true;
          return false;
        }
        plannedXmlBytes += entry.originalSize;
        return true;
      },
    });
  } catch {
    return {
      ok: false,
      reason: "corrupt",
      message: "Архив PPTX повреждён — скачайте оригинал.",
    };
  }

  let actualXmlBytes = 0;
  const entries = Object.entries(unzipped)
    .map(([name, data]) => {
      const m = /slide(\d+)\.xml$/i.exec(name);
      return { num: m ? Number(m[1]) : 0, data };
    })
    .filter((item) => {
      if (item.num <= 0 || item.data.byteLength > MAX_SLIDE_XML_BYTES) return false;
      actualXmlBytes += item.data.byteLength;
      return actualXmlBytes <= MAX_TOTAL_SLIDES_XML_BYTES;
    })
    .sort((a, b) => a.num - b.num);

  if (entries.length === 0) {
    if (xmlBudgetExceeded) {
      return {
        ok: false,
        reason: "too_large",
        message: "Презентация PPTX слишком сложна для быстрого просмотра — скачайте оригинал.",
      };
    }
    return {
      ok: false,
      reason: "empty",
      message: "В презентации PPTX не найдено слайдов для просмотра.",
    };
  }

  const decoder = new TextDecoder("utf-8");
  const slides: PptxSlide[] = [];
  const limit = Math.min(entries.length, maxSlides);

  for (let i = 0; i < limit; i += 1) {
    const entry = entries[i];
    const xml = decoder.decode(entry.data);
    const paraTexts = extractTopLevelTags(xml, "a:p")
      .map(extractDrawingParagraphText)
      .filter(Boolean);

    const hasShortTitle = paraTexts.length > 0 && paraTexts[0].length <= 140;
    slides.push({
      number: entry.num,
      title: hasShortTitle ? paraTexts[0] : null,
      paragraphs: hasShortTitle ? paraTexts.slice(1) : paraTexts,
    });
  }

  return {
    ok: true,
    kind: "pptx",
    slides,
    totalSlides: entries.length,
    truncated: entries.length > maxSlides,
  };
}
