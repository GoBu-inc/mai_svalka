/**
 * Лёгкий модуль определения режима предпросмотра и лимитов (без тяжёлых импортов).
 * Импортируется на MaterialPage, не затягивая fflate и парсеры в основной чанк.
 */

export type PreviewMode =
  | "pdf_webp"
  | "pdf_modal"
  | "image"
  | "code_text"
  | "ipynb"
  | "docx"
  | "pptx"
  | "unsupported";

export type InlineDocumentMode = "code_text" | "ipynb" | "docx" | "pptx";

export const MAX_TEXT_PREVIEW_BYTES = 2 * 1024 * 1024; // 2 МБ
export const MAX_OFFICE_PREVIEW_BYTES = 8 * 1024 * 1024; // 8 МБ
export const AUTO_PREVIEW_MAX_BYTES = 512 * 1024; // 512 КБ для автозагрузки

export const MAX_PREVIEW_LINES = 800;
export const MAX_PREVIEW_CHARS = 120_000;

const IMAGE_EXTS = new Set(["png", "jpg", "jpeg", "webp", "gif", "bmp"]);

const CODE_TEXT_EXTS = new Set([
  "txt",
  "md",
  "markdown",
  "tex",
  "latex",
  "sty",
  "bib",
  "py",
  "pyw",
  "c",
  "cpp",
  "cc",
  "cxx",
  "h",
  "hpp",
  "hh",
  "js",
  "jsx",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "css",
  "scss",
  "less",
  "sql",
  "json",
  "yaml",
  "yml",
  "xml",
  "csv",
  "tsv",
  "sh",
  "bash",
  "zsh",
  "bat",
  "ps1",
  "m",
  "r",
  "java",
  "kt",
  "go",
  "rs",
  "cs",
  "php",
  "rb",
  "html",
  "htm",
  "ini",
  "toml",
  "cfg",
  "conf",
  "log",
  "asm",
  "s",
  "vhd",
  "vhdl",
  "v",
  "sv",
  "cmake",
  "makefile",
  "dockerfile",
]);

const FORMAT_LABELS: Record<string, string> = {
  pdf: "PDF",
  docx: "DOCX",
  doc: "DOC",
  xlsx: "XLSX",
  xls: "XLS",
  pptx: "PPTX",
  ppt: "PPT",
  ipynb: "IPYNB",
  tex: "LaTeX",
  md: "MD",
  markdown: "MD",
  txt: "TXT",
  csv: "CSV",
  json: "JSON",
  yaml: "YAML",
  yml: "YAML",
  xml: "XML",
  py: "Python",
  c: "C",
  cpp: "C++",
  h: "C/C++",
  hpp: "C++",
  js: "JS",
  ts: "TS",
  sql: "SQL",
  sh: "Shell",
  m: "MATLAB",
  zip: "ZIP",
  rar: "RAR",
  "7z": "7Z",
  png: "PNG",
  jpg: "JPG",
  jpeg: "JPG",
  webp: "WEBP",
  gif: "GIF",
};

export function extractFileExt(
  filename?: string | null,
  explicitExt?: string | null,
): string {
  const cleanedExplicit = (explicitExt ?? "").trim().replace(/^\./, "").toLowerCase();
  if (cleanedExplicit) return cleanedExplicit;
  const source = (filename ?? "").trim();
  const match = /\.([a-z0-9]{1,12})$/i.exec(source);
  return match ? match[1].toLowerCase() : "";
}

export interface DetectPreviewInput {
  filename?: string | null;
  mimeType?: string | null;
  ext?: string | null;
  hasWebpPreview?: boolean;
}

export function detectPreviewMode(input: DetectPreviewInput): PreviewMode {
  const ext = extractFileExt(input.filename, input.ext);
  const mime = (input.mimeType ?? "").trim().toLowerCase().split(";")[0].trim();

  if (mime === "application/pdf" || ext === "pdf") {
    return input.hasWebpPreview ? "pdf_webp" : "pdf_modal";
  }

  if (mime.startsWith("image/") || IMAGE_EXTS.has(ext)) {
    return "image";
  }

  if (ext === "ipynb" || mime === "application/x-ipynb+json") {
    return "ipynb";
  }

  if (
    ext === "docx" ||
    mime === "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
  ) {
    return "docx";
  }

  if (
    ext === "pptx" ||
    mime === "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  ) {
    return "pptx";
  }

  if (
    CODE_TEXT_EXTS.has(ext) ||
    mime.startsWith("text/") ||
    mime === "application/x-tex" ||
    mime === "application/json" ||
    mime === "application/xml" ||
    mime === "application/javascript" ||
    mime === "application/x-sh"
  ) {
    return "code_text";
  }

  return "unsupported";
}

export function isInlineDocumentMode(mode: PreviewMode): mode is InlineDocumentMode {
  return mode === "code_text" || mode === "ipynb" || mode === "docx" || mode === "pptx";
}

export function getPreviewByteLimit(mode: PreviewMode): number {
  if (mode === "code_text" || mode === "ipynb") return MAX_TEXT_PREVIEW_BYTES;
  if (mode === "docx" || mode === "pptx") return MAX_OFFICE_PREVIEW_BYTES;
  return 0;
}

export function getFormatLabel(
  filename?: string | null,
  mimeType?: string | null,
  ext?: string | null,
): string {
  const resolved = extractFileExt(filename, ext);
  if (resolved && FORMAT_LABELS[resolved]) return FORMAT_LABELS[resolved];
  if (resolved) return resolved.toUpperCase();
  const mime = (mimeType ?? "").toLowerCase();
  if (mime.startsWith("application/pdf")) return "PDF";
  if (mime.startsWith("image/")) return "IMG";
  if (mime.startsWith("text/markdown")) return "MD";
  if (mime.startsWith("text/plain")) return "TXT";
  return "FILE";
}
