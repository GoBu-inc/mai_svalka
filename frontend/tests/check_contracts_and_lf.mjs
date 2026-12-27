import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { extname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const TESTS_DIR = fileURLToPath(new URL(".", import.meta.url));
const FRONTEND_DIR = resolve(TESTS_DIR, "..");
const REPO_ROOT = resolve(FRONTEND_DIR, "..");
const SRC_DIR = join(FRONTEND_DIR, "src");

const SKIP_DIRS = new Set(["node_modules", "dist", ".git", ".vite"]);
const BINARY_EXTS = new Set([
  ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".bmp",
  ".woff", ".woff2", ".ttf", ".eot", ".otf", ".pdf", ".zip", ".gz",
]);
const TEXT_EXTS = new Set([
  ".ts", ".tsx", ".js", ".mjs", ".cjs", ".css", ".scss",
  ".html", ".json", ".md", ".yml", ".yaml", ".txt", ".svg",
]);
const TEXT_BASENAMES = new Set([".gitignore", ".npmrc", ".prettierrc", ".eslintrc"]);

const CDN_PATTERNS = [
  /fonts\.googleapis\.com/i,
  /fonts\.gstatic\.com/i,
  /cdn\.jsdelivr\.net/i,
  /unpkg\.com/i,
  /cdnjs\.cloudflare\.com/i,
  /ajax\.googleapis\.com/i,
  /<script[^>]+src=["']https?:\/\//i,
  /<link[^>]+href=["']https?:\/\//i,
  /@import\s+url\(["']?https?:\/\//i,
];

const F3_ADMIN_350_LIMIT_RE = /^(?:SourceCenter.*\.tsx|ScraperSourcesTable\.tsx|ScraperQuotasTab\.tsx)$/;

function walkFiles(dir, out = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (SKIP_DIRS.has(entry.name)) continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      walkFiles(full, out);
    } else if (entry.isFile()) {
      out.push(full);
    }
  }
  return out;
}

function isTextFile(filePath, name) {
  const ext = extname(name).toLowerCase();
  if (BINARY_EXTS.has(ext)) return false;
  return TEXT_EXTS.has(ext) || TEXT_BASENAMES.has(name);
}

function checkLfBomAndHygiene() {
  const errors = [];
  if (existsSync(join(FRONTEND_DIR, "tmp"))) {
    errors.push("Каталог frontend/tmp/ должен быть удалён.");
  }

  const allFiles = walkFiles(FRONTEND_DIR);
  let checkedText = 0;

  for (const filePath of allFiles) {
    const rel = relative(FRONTEND_DIR, filePath).replace(/\\/g, "/");
    const name = rel.split("/").pop() ?? "";
    if (!isTextFile(filePath, name)) continue;

    checkedText += 1;
    const buf = readFileSync(filePath);
    if (buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf) {
      errors.push(`BOM запрещён: ${rel}`);
    }
    if (buf.includes(0x0d)) {
      errors.push(`CRLF (CR != 0) запрещён: ${rel}`);
    }

    const ext = extname(name).toLowerCase();
    if (
      (rel.startsWith("src/") || rel.startsWith("tests/")) &&
      [".ts", ".tsx", ".css", ".mjs"].includes(ext)
    ) {
      const lineCount = buf.toString("utf8").split("\n").length;
      const maxLines = F3_ADMIN_350_LIMIT_RE.test(name) ? 350 : 650;
      if (lineCount > maxLines) {
        errors.push(`Превышен лимит строк (${lineCount} > ${maxLines}): ${rel}`);
      }
    }
  }

  // Проверка исходников src/** на : any / as any, console.*, dangerouslySetInnerHTML, CDN.
  const srcFiles = walkFiles(SRC_DIR);
  for (const filePath of srcFiles) {
    const rel = relative(FRONTEND_DIR, filePath).replace(/\\/g, "/");
    const ext = extname(filePath).toLowerCase();
    const content = readFileSync(filePath, "utf8");

    if (ext === ".ts" || ext === ".tsx") {
      const kind = ext === ".tsx" ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
      const sf = ts.createSourceFile(filePath, content, ts.ScriptTarget.ES2020, true, kind);

      const visit = (node) => {
        if (node.kind === ts.SyntaxKind.AnyKeyword) {
          const pos = sf.getLineAndCharacterOfPosition(node.getStart(sf));
          errors.push(`Запрещён тип any: ${rel}:${pos.line + 1}`);
        }
        if (
          ts.isPropertyAccessExpression(node) &&
          ts.isIdentifier(node.expression) &&
          node.expression.text === "console"
        ) {
          const pos = sf.getLineAndCharacterOfPosition(node.getStart(sf));
          errors.push(`Запрещён console.${node.name.text}: ${rel}:${pos.line + 1}`);
        }
        if (ts.isJsxAttribute(node) && node.name.getText(sf) === "dangerouslySetInnerHTML") {
          const pos = sf.getLineAndCharacterOfPosition(node.getStart(sf));
          errors.push(`Запрещён dangerouslySetInnerHTML: ${rel}:${pos.line + 1}`);
        }
        if (
          ts.isPropertyAssignment(node) &&
          node.name.getText(sf).replace(/['"]/g, "") === "dangerouslySetInnerHTML"
        ) {
          const pos = sf.getLineAndCharacterOfPosition(node.getStart(sf));
          errors.push(`Запрещён dangerouslySetInnerHTML: ${rel}:${pos.line + 1}`);
        }
        ts.forEachChild(node, visit);
      };
      visit(sf);
    }

    for (const cdnRe of CDN_PATTERNS) {
      if (cdnRe.test(content)) {
        errors.push(`Внешний CDN запрещён (${cdnRe}): ${rel}`);
      }
    }
  }

  const indexHtml = join(FRONTEND_DIR, "index.html");
  if (existsSync(indexHtml)) {
    const html = readFileSync(indexHtml, "utf8");
    for (const cdnRe of CDN_PATTERNS) {
      if (cdnRe.test(html)) {
        errors.push(`Внешний CDN в index.html запрещён (${cdnRe})`);
      }
    }
  }

  return { errors, checkedText, checkedSrc: srcFiles.length };
}

async function loadOpenApiSchema() {
  const envPath = process.env.OPENAPI_JSON_PATH;
  if (envPath && existsSync(envPath)) {
    return { source: `file:${envPath}`, data: JSON.parse(readFileSync(envPath, "utf8")) };
  }

  const urls = [process.env.OPENAPI_URL, "http://127.0.0.1:8000/openapi.json"].filter(Boolean);
  for (const url of urls) {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 2000);
      const res = await fetch(url, { signal: ctrl.signal });
      clearTimeout(timer);
      if (res.ok) {
        return { source: `http:${url}`, data: await res.json() };
      }
    } catch {
      // Пробуем следующий источник.
    }
  }

  // Fallback: оффлайн-генерация OpenAPI через backend/app/main.py без подключения к БД.
  const backendDir = join(REPO_ROOT, "backend");
  const sharedDir = join(REPO_ROOT, "shared");
  if (existsSync(join(backendDir, "app", "main.py"))) {
    const pyScript = [
      "import json, os, sys",
      "from app.main import app",
      "print(json.dumps(app.openapi(), ensure_ascii=False))",
    ].join("; ");
    for (const pyBin of ["python", "python3"]) {
      const res = spawnSync(pyBin, ["-c", pyScript], {
        cwd: backendDir,
        encoding: "utf8",
        timeout: 15000,
        env: {
          ...process.env,
          PYTHONPATH: `${backendDir}${process.platform === "win32" ? ";" : ":"}${sharedDir}`,
          DATABASE_URL: process.env.DATABASE_URL ?? "postgresql+asyncpg://forum:forum@localhost:5432/forum",
          REDIS_URL: process.env.REDIS_URL ?? "redis://localhost:6379/0",
          MINIO_ENDPOINT: process.env.MINIO_ENDPOINT ?? "localhost:9000",
          MINIO_ACCESS_KEY: process.env.MINIO_ACCESS_KEY ?? "test",
          MINIO_SECRET_KEY: process.env.MINIO_SECRET_KEY ?? "test",
          MINIO_BUCKET: process.env.MINIO_BUCKET ?? "materials",
          ADMIN_API_TOKEN: process.env.ADMIN_API_TOKEN ?? "ci-admin-token",
          SCRAPER_INGEST_TOKEN: process.env.SCRAPER_INGEST_TOKEN ?? "ci-ingest-token",
          BOT_INGEST_TOKEN: process.env.BOT_INGEST_TOKEN ?? "ci-bot-token",
          ANON_TOKEN_HMAC_SECRET: process.env.ANON_TOKEN_HMAC_SECRET ?? "ci-hmac-secret-0123456789",
          ML_SERVICE_URL: "",
        },
      });
      if (res.status === 0 && res.stdout.trim().startsWith("{")) {
        return { source: `python:${pyBin}`, data: JSON.parse(res.stdout) };
      }
    }
  }

  return null;
}

function parseTsInterfaces(filePaths) {
  const interfaces = new Map();
  for (const filePath of filePaths) {
    const content = readFileSync(filePath, "utf8");
    const sf = ts.createSourceFile(filePath, content, ts.ScriptTarget.ES2020, true, ts.ScriptKind.TS);
    for (const stmt of sf.statements) {
      if (!ts.isInterfaceDeclaration(stmt)) continue;
      const props = new Map();
      for (const member of stmt.members) {
        if (!ts.isPropertySignature(member) || !member.name) continue;
        const propName = member.name.getText(sf).replace(/['"]/g, "");
        const typeText = member.type ? member.type.getText(sf) : "";
        const optional = Boolean(member.questionToken);
        const nullable = /\bnull\b/.test(typeText) || /\bundefined\b/.test(typeText);
        props.set(propName, { optional, nullable, typeText });
      }
      interfaces.set(stmt.name.text, props);
    }
  }
  return interfaces;
}

function isOpenApiPropNullable(propSchema, requiredSet, propName) {
  if (!requiredSet.has(propName)) {
    // Поле может отсутствовать или иметь значение по умолчанию, но если anyOf включает null — оно nullable.
    if (Array.isArray(propSchema.anyOf)) {
      return propSchema.anyOf.some((branch) => branch?.type === "null");
    }
    return Boolean(propSchema.nullable);
  }
  if (Array.isArray(propSchema.anyOf)) {
    return propSchema.anyOf.some((branch) => branch?.type === "null");
  }
  return Boolean(propSchema.nullable);
}

function verifyOpenApiContracts(openapi) {
  const errors = [];
  const schemas = openapi?.components?.schemas ?? {};
  const tsInterfaces = parseTsInterfaces([
    join(SRC_DIR, "api", "types.ts"),
    join(SRC_DIR, "api", "types_knowledge.ts"),
  ]);

  const pairs = [
    ["MaterialListItem", "MaterialListOut"],
    ["Material", "MaterialOut"],
    ["MaterialFile", "MaterialFileOut"],
    ["TeacherReview", "TeacherReviewOut"],
    ["UgcUploadResult", "UgcUploadOut"],
  ];

  for (const [tsName, schemaName] of pairs) {
    const tsProps = tsInterfaces.get(tsName);
    const oaSchema = schemas[schemaName];
    if (!tsProps) {
      errors.push(`TS интерфейс не найден: ${tsName}`);
      continue;
    }
    if (!oaSchema?.properties) {
      errors.push(`OpenAPI схема не найдена: ${schemaName}`);
      continue;
    }

    const oaProps = oaSchema.properties;
    const requiredSet = new Set(oaSchema.required ?? []);

    for (const [propName, propSchema] of Object.entries(oaProps)) {
      const tsProp = tsProps.get(propName);
      if (!tsProp) {
        errors.push(`${tsName}: отсутствует поле "${propName}" из OpenAPI ${schemaName}`);
        continue;
      }
      if (isOpenApiPropNullable(propSchema, requiredSet, propName) && !tsProp.nullable && !tsProp.optional) {
        errors.push(`${tsName}.${propName}: в OpenAPI ${schemaName} допускает null, но в TS не nullable/optional`);
      }
    }

    for (const [propName, tsProp] of tsProps.entries()) {
      if (!tsProp.optional && !(propName in oaProps)) {
        errors.push(`${tsName}.${propName}: обязательное TS-поле отсутствует в OpenAPI ${schemaName}`);
      }
    }
  }

  const ratingProp = tsInterfaces.get("TeacherReview")?.get("rating");
  if (!ratingProp || !/\bstring\b/.test(ratingProp.typeText) || !/\bnumber\b/.test(ratingProp.typeText) || !/\bnull\b/.test(ratingProp.typeText)) {
    errors.push("TeacherReview.rating должен иметь тип string | number | null.");
  }

  return errors;
}

async function main() {
  const hygiene = checkLfBomAndHygiene();
  const openapi = await loadOpenApiSchema();
  let contractErrors = [];
  let openapiNote = "SKIP (нет доступного /openapi.json или python fastapi)";

  if (openapi) {
    contractErrors = verifyOpenApiContracts(openapi.data);
    openapiNote = `OK (${openapi.source})`;
  } else if (process.env.REQUIRE_OPENAPI === "1") {
    contractErrors.push("REQUIRE_OPENAPI=1, но не удалось получить OpenAPI JSON.");
  }

  const allErrors = [...hygiene.errors, ...contractErrors];
  if (allErrors.length > 0) {
    for (const err of allErrors) {
      process.stderr.write(`FAIL: ${err}\n`);
    }
    process.exitCode = 1;
    return;
  }

  const pkgStat = statSync(join(FRONTEND_DIR, "package.json")).size;
  process.stdout.write(
    `OK check_contracts_and_lf: text_files=${hygiene.checkedText}, src_files=${hygiene.checkedSrc}, openapi=${openapiNote}, pkg=${pkgStat}B\n`,
  );
}

await main();
