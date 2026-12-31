import "./happyDomPreload";
import {
  clickEl,
  flushAct,
  installDomEnv,
  jsonResponse,
  teardownDomEnv,
  waitForCondition,
  type DomEnv,
} from "./domTestUtils";
import { after, afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { MemoryRouter } from "react-router-dom";
import type { MaterialFile, MaterialListItem } from "../src/api";
import MaterialCard from "../src/components/MaterialCard";
import ToastProvider from "../src/components/ToastProvider";
import MaterialFilesSection from "../src/components/preview/MaterialFilesSection";
import ProfileProvider from "../src/context/ProfileContext";
import { detectPreviewMode, getCodeLanguageLabel, getFormatLabel } from "../src/lib/previewDetect";

let env: DomEnv | null = null;

afterEach(async () => {
  if (env) {
    await env.cleanup();
    env = null;
  }
});

after(async () => {
  await teardownDomEnv();
});

function withProviders(node: ReturnType<typeof createElement>) {
  return createElement(
    MemoryRouter,
    { initialEntries: ["/"] },
    createElement(
      ToastProvider,
      null,
      createElement(ProfileProvider, null, node),
    ),
  );
}

describe("materialVariantsAndBadges", () => {
  it("getFormatLabel: заменяет OCTET-STREAM/FILE на «ФАЙЛ» и знает все языки кода, архивы и .doc", () => {
    assert.equal(getFormatLabel("unknown.bin", "application/octet-stream"), "ФАЙЛ");
    assert.equal(getFormatLabel(null, "application/octet-stream", null), "ФАЙЛ");
    assert.equal(getFormatLabel("noext", ""), "ФАЙЛ");
    assert.equal(getFormatLabel("archive.bin", null, "octet-stream"), "ФАЙЛ");

    const cases: Array<[string, string | null, string]> = [
      ["Main.java", null, "Java"],
      ["lib.rs", null, "Rust"],
      ["main.go", null, "Go"],
      ["Solver.kt", null, "Kotlin"],
      ["Program.cs", null, "C#"],
      ["dijkstra.cpp", null, "C++"],
      ["main.c", null, "C"],
      ["graph.h", null, "C/C++"],
      ["graph.hpp", null, "C++"],
      ["index.ts", null, "TS"],
      ["App.tsx", null, "TSX"],
      ["script.js", null, "JS"],
      ["Panel.jsx", null, "JSX"],
      ["schema.sql", null, "SQL"],
      ["calc.m", null, "MATLAB"],
      ["build.sh", null, "Shell"],
      ["bundle.zip", "application/zip", "ZIP"],
      ["bundle.rar", "application/x-rar-compressed", "RAR"],
      ["bundle.7z", "application/x-7z-compressed", "7Z"],
      ["legacy.doc", "application/msword", "DOC"],
      ["", "text/x-rust", "Rust"],
      ["", "text/x-python", "Python"],
    ];
    for (const [filename, mimeType, expected] of cases) {
      const actual = getFormatLabel(filename, mimeType);
      assert.equal(actual, expected, `${filename} (${mimeType}) -> ${actual}`);
      assert.equal(actual.includes("OCTET-STREAM"), false);
    }

    assert.equal(getCodeLanguageLabel("cpp", "main.cpp"), "C++");
    assert.equal(getCodeLanguageLabel(null, "solver.rs"), "Rust");
    assert.equal(getCodeLanguageLabel("typescript", "App.tsx"), "TypeScript");
    assert.equal(getCodeLanguageLabel(null, "lecture.pdf"), null);
    assert.equal(getFormatLabel("Makefile"), "Makefile");
    assert.equal(getFormatLabel("deploy/Dockerfile"), "Dockerfile");
    assert.equal(detectPreviewMode({ filename: "Makefile" }), "code_text");
    assert.equal(detectPreviewMode({ filename: "deploy/Dockerfile" }), "code_text");
  });

  it("MaterialCard: отображает иконку папки/кода/скана/документа, бейдж языка кода, семестр и счётчик вариантов", async () => {
    env = installDomEnv();
    globalThis.fetch = async (input) => {
      if (String(input).endsWith("/me/profile")) {
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      return jsonResponse({});
    };

    const items: MaterialListItem[] = [
      {
        id: 101,
        title: "Инженерная графика: Деталь Е",
        teacher: "",
        discipline: "Инженерная графика",
        type: "homework",
        tags: [],
        score: 4,
        created_at: "2026-02-01T00:00:00Z",
        institute: "И1",
        course: 1,
        semester: 1,
        downloads: 12,
        status: "ready",
        is_folder: true,
        files_count: 5,
        primary_ext: "pdf",
      },
      {
        id: 102,
        title: "Лабораторная №3: Алгоритм Дейкстры",
        teacher: "",
        discipline: "АиСД",
        type: "lab",
        tags: [],
        score: 8,
        created_at: "2026-02-02T00:00:00Z",
        institute: "И8",
        course: 2,
        semester: 3,
        downloads: 20,
        status: "ready",
        is_folder: true,
        files_count: 2,
        primary_ext: "hpp",
        code_language: "cpp",
      },
      {
        id: 103,
        title: "Реализация на Rust",
        teacher: "",
        discipline: "Программирование",
        type: "lab",
        tags: [],
        score: 2,
        created_at: "2026-02-03T00:00:00Z",
        institute: "И8",
        course: 2,
        semester: 4,
        downloads: 3,
        status: "ready",
        is_folder: false,
        files_count: 1,
        primary_ext: "rs",
        code_language: "rust",
      },
      {
        id: 104,
        title: "Конспект лекции (фото)",
        teacher: "",
        discipline: "Физика",
        type: "lecture",
        tags: ["photo-material"],
        score: 1,
        created_at: "2026-02-04T00:00:00Z",
        institute: "И2",
        course: 1,
        semester: 2,
        downloads: 5,
        status: "ready",
        source_kind: "photo",
        is_folder: false,
        files_count: 1,
        primary_ext: "jpg",
      },
    ];

    await env.mount(
      withProviders(
        createElement(
          "div",
          null,
          ...items.map((item) => createElement(MaterialCard, { key: item.id, item })),
        ),
      ),
    );
    await flushAct(25);

    const iconKinds = Array.from(
      env.container.querySelectorAll("[data-icon-kind]"),
    ).map((el) => el.getAttribute("data-icon-kind"));
    assert.deepEqual(iconKinds, ["folder", "folder", "code", "image"]);

    const text = env.container.textContent ?? "";
    assert.equal(text.includes("5 вариантов"), true, text);
    assert.equal(text.includes("2 файла"), true, text);
    assert.equal(text.includes("C++"), true, text);
    assert.equal(text.includes("Rust"), true, text);
    assert.equal(text.includes("1 сем."), true, text);
    assert.equal(text.includes("3 сем."), true, text);
    assert.equal(text.includes("4 сем."), true, text);
    assert.equal(text.includes("2 сем."), true, text);
  });

  it("MaterialFilesSection + MaterialVariantsList: сортировка по sort_order, variant_label и переключение вариантов", async () => {
    env = installDomEnv();
    globalThis.fetch = async () => jsonResponse({});

    const files: MaterialFile[] = [
      {
        id: 202,
        filename: "detail_v4.pdf",
        download_filename: "Деталь Е — Вариант 4.pdf",
        ext: "pdf",
        size: 2048,
        mime_type: "application/pdf",
        url: "/api/materials/files/202/download",
        preview_status: "ready",
        preview_pages: 1,
        sanitization_status: "clean",
        variant_label: "Вариант 4",
        sort_order: 4,
      },
      {
        id: 201,
        filename: "detail_v1.pdf",
        download_filename: "Деталь Е — Вариант 1.pdf",
        ext: "pdf",
        size: 1024,
        mime_type: "application/pdf",
        url: "/api/materials/files/201/download",
        preview_status: "ready",
        preview_pages: 1,
        sanitization_status: "clean",
        variant_label: "Вариант 1",
        sort_order: 1,
      },
      {
        id: 203,
        filename: "dijkstra.h",
        download_filename: "dijkstra.h",
        ext: "h",
        size: 512,
        mime_type: "text/x-c",
        url: "/api/materials/files/203/download",
        preview_status: "none",
        preview_pages: 0,
        sanitization_status: "skipped_official",
        variant_label: "dijkstra.h",
        sort_order: 10,
        code_language: "c",
      },
    ];

    const modalOpened: number[] = [];
    await env.mount(
      withProviders(
        createElement(MaterialFilesSection, {
          materialId: 900,
          materialTitle: "Деталь Е и код",
          materialPageCount: 1,
          files,
          onOpenPdfModal: (f) => modalOpened.push(f.id),
        }),
      ),
    );
    await waitForCondition(
      () => env!.container.querySelectorAll("[data-variant-id]").length === 3,
    );
    await flushAct(20);

    const rows = Array.from(env.container.querySelectorAll("[data-variant-id]"));
    assert.deepEqual(
      rows.map((r) => r.getAttribute("data-variant-id")),
      ["201", "202", "203"],
    );
    assert.deepEqual(
      rows.map((r) => r.getAttribute("data-sort-order")),
      ["1", "4", "10"],
    );

    const text = env.container.textContent ?? "";
    assert.equal(text.includes("Варианты и файлы"), true);
    assert.equal(text.includes("Варианты / файлы (3):"), true);
    assert.equal(text.includes("Вариант 1"), true);
    assert.equal(text.includes("Вариант 4"), true);
    assert.equal(text.includes("dijkstra.h"), true);
    assert.equal(text.includes("OCTET-STREAM"), false);

    // Проверка ссылок скачивания каждого варианта
    const dlLinks = Array.from(env.container.querySelectorAll("a[href*='download=true']")).map(
      (a) => a.getAttribute("href"),
    );
    assert.equal(dlLinks.some((h) => h?.includes("/files/201/download")), true);
    assert.equal(dlLinks.some((h) => h?.includes("/files/202/download")), true);
    assert.equal(dlLinks.some((h) => h?.includes("/files/203/download")), true);

    // Переключение на Вариант 4 и открытие PDF модалки
    const openBtns = Array.from(env.container.querySelectorAll("button")).filter((b) =>
      (b.textContent ?? "").includes("Открыть (PDF)"),
    );
    assert.equal(openBtns.length, 2);
    await clickEl(openBtns[1]);
    await flushAct(10);
    assert.deepEqual(modalOpened, [202]);
  });
});
