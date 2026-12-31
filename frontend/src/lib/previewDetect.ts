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
  odt: "ODT",
  rtf: "RTF",
  xlsx: "XLSX",
  xls: "XLS",
  ods: "ODS",
  pptx: "PPTX",
  ppt: "PPT",
  odp: "ODP",
  ipynb: "IPYNB",
  tex: "LaTeX",
  latex: "LaTeX",
  md: "MD",
  markdown: "MD",
  rst: "RST",
  txt: "TXT",
  makefile: "Makefile",
  dockerfile: "Dockerfile",
  csv: "CSV",
  tsv: "TSV",
  json: "JSON",
  yaml: "YAML",
  yml: "YAML",
  xml: "XML",
  toml: "TOML",
  ini: "INI",
  py: "Python",
  pyw: "Python",
  c: "C",
  cpp: "C++",
  cc: "C++",
  cxx: "C++",
  h: "C/C++",
  hpp: "C++",
  hh: "C++",
  hxx: "C++",
  java: "Java",
  rs: "Rust",
  go: "Go",
  kt: "Kotlin",
  cs: "C#",
  js: "JS",
  jsx: "JSX",
  mjs: "JS",
  cjs: "JS",
  ts: "TS",
  tsx: "TSX",
  sql: "SQL",
  sh: "Shell",
  bash: "Shell",
  zsh: "Shell",
  ps1: "PowerShell",
  bat: "BAT",
  m: "MATLAB",
  r: "R",
  php: "PHP",
  rb: "Ruby",
  html: "HTML",
  htm: "HTML",
  css: "CSS",
  scss: "SCSS",
  less: "LESS",
  zip: "ZIP",
  rar: "RAR",
  "7z": "7Z",
  tar: "TAR",
  gz: "GZ",
  tgz: "TGZ",
  bz2: "BZ2",
  xz: "XZ",
  djvu: "DJVU",
  png: "PNG",
  jpg: "JPG",
  jpeg: "JPG",
  webp: "WEBP",
  gif: "GIF",
  bmp: "BMP",
  tif: "TIFF",
  tiff: "TIFF",
  bin: "ФАЙЛ",
  "octet-stream": "ФАЙЛ",
};

export const MIME_TO_EXT: Record<string, string> = {
  "application/pdf": "pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
  "application/msword": "doc",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
  "application/vnd.ms-excel": "xls",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
  "application/vnd.ms-powerpoint": "ppt",
  "application/x-ipynb+json": "ipynb",
  "application/x-tex": "tex",
  "text/x-tex": "tex",
  "text/markdown": "md",
  "text/plain": "txt",
  "image/jpeg": "jpg",
  "image/png": "png",
  "image/webp": "webp",
  "image/gif": "gif",
  "image/bmp": "bmp",
  "image/tiff": "tiff",
  "application/zip": "zip",
  "application/x-rar-compressed": "rar",
  "application/vnd.rar": "rar",
  "application/x-7z-compressed": "7z",
  "text/x-python": "py",
  "text/x-c": "c",
  "text/x-chdr": "h",
  "text/x-csrc": "c",
  "text/x-c++": "cpp",
  "text/x-c++hdr": "hpp",
  "text/x-c++src": "cpp",
  "text/x-java-source": "java",
  "text/javascript": "js",
  "application/javascript": "js",
  "text/jsx": "jsx",
  "text/typescript": "ts",
  "application/typescript": "ts",
  "text/tsx": "tsx",
  "text/x-go": "go",
  "text/x-rust": "rs",
  "text/rust": "rs",
  "application/x-rust": "rs",
  "text/x-kotlin": "kt",
  "text/x-csharp": "cs",
  "text/x-matlab": "m",
  "text/x-sql": "sql",
  "application/sql": "sql",
  "text/x-shellscript": "sh",
  "application/x-sh": "sh",
};

const CODE_LANG_BADGE_EXTS = new Set([
  "py",
  "pyw",
  "c",
  "cpp",
  "cc",
  "cxx",
  "h",
  "hpp",
  "hh",
  "hxx",
  "java",
  "rs",
  "go",
  "kt",
  "cs",
  "js",
  "jsx",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "sql",
  "m",
  "sh",
  "bash",
  "zsh",
  "ps1",
  "bat",
  "r",
  "php",
  "rb",
  "asm",
  "s",
  "vhd",
  "vhdl",
  "v",
  "sv",
  "ipynb",
  "tex",
  "latex",
]);

const CODE_LANG_LABELS: Record<string, string> = {
  py: "Python",
  python: "Python",
  c: "C",
  cpp: "C++",
  "c++": "C++",
  java: "Java",
  rs: "Rust",
  rust: "Rust",
  go: "Go",
  golang: "Go",
  kt: "Kotlin",
  kotlin: "Kotlin",
  cs: "C#",
  "c#": "C#",
  csharp: "C#",
  ts: "TypeScript",
  tsx: "TypeScript",
  typescript: "TypeScript",
  js: "JavaScript",
  jsx: "JavaScript",
  javascript: "JavaScript",
  sql: "SQL",
  m: "MATLAB",
  matlab: "MATLAB",
  sh: "Shell",
  bash: "Shell",
  shell: "Shell",
};

export function isCodeExtension(ext?: string | null): boolean {
  const cleaned = (ext ?? "").trim().replace(/^\./, "").toLowerCase();
  return Boolean(cleaned && CODE_LANG_BADGE_EXTS.has(cleaned));
}

export function getCodeLanguageLabel(
  codeLanguage?: string | null,
  filenameOrExt?: string | null,
): string | null {
  const rawLang = (codeLanguage ?? "").trim().toLowerCase();
  if (rawLang && rawLang !== "other") {
    if (CODE_LANG_LABELS[rawLang]) return CODE_LANG_LABELS[rawLang];
    if (FORMAT_LABELS[rawLang]) return FORMAT_LABELS[rawLang];
    return rawLang.toUpperCase();
  }
  const rawHint = (filenameOrExt ?? "").trim();
  const ext = rawHint
    ? rawHint.includes(".")
      ? extractFileExt(rawHint, null)
      : extractFileExt(null, rawHint)
    : "";
  if (ext && CODE_LANG_BADGE_EXTS.has(ext)) {
    return CODE_LANG_LABELS[ext] ?? FORMAT_LABELS[ext] ?? ext.toUpperCase();
  }
  return null;
}

export function extractFileExt(
  filename?: string | null,
  explicitExt?: string | null,
): string {
  const cleanedExplicit = (explicitExt ?? "").trim().replace(/^\./, "").toLowerCase();
  if (cleanedExplicit) return cleanedExplicit;
  const source = (filename ?? "").trim();
  const match = /\.([a-z0-9]{1,12})$/i.exec(source);
  if (match) return match[1].toLowerCase();
  const base = source.split(/[\\/]/).pop()?.toLowerCase() ?? "";
  if (base === "makefile" || base === "dockerfile") return base;
  return "";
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
  const mime = (mimeType ?? "").trim().toLowerCase().split(";")[0].trim();
  const mappedExt = mime ? MIME_TO_EXT[mime] : undefined;
  if (mappedExt && FORMAT_LABELS[mappedExt]) return FORMAT_LABELS[mappedExt];
  if (mime.startsWith("application/pdf")) return "PDF";
  if (mime.startsWith("image/")) return "IMG";
  if (mime.startsWith("text/markdown")) return "MD";
  if (mime.startsWith("text/plain")) return "TXT";
  return "ФАЙЛ";
}
