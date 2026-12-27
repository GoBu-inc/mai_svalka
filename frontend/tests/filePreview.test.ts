import test from "node:test";
import assert from "node:assert/strict";
import { strToU8, zipSync } from "fflate";
import {
  detectPreviewMode,
  decodeTextBuffer,
  getFormatLabel,
  getPreviewByteLimit,
  MAX_OFFICE_PREVIEW_BYTES,
  MAX_TEXT_PREVIEW_BYTES,
  parseCodeTextPreview,
  parseDocxPreview,
  parseIpynbPreview,
  parsePptxPreview,
  parseSafeMarkdownBlocks,
} from "../src/lib/filePreview";

test("detectPreviewMode распознаёт pdf_webp, pdf_modal, image, code_text, ipynb, docx, pptx и unsupported", () => {
  assert.equal(
    detectPreviewMode({ filename: "lecture.pdf", mimeType: "application/pdf", hasWebpPreview: true }),
    "pdf_webp",
  );
  assert.equal(
    detectPreviewMode({ filename: "lecture.pdf", mimeType: "application/pdf", hasWebpPreview: false }),
    "pdf_modal",
  );
  assert.equal(detectPreviewMode({ filename: "scheme.PNG", mimeType: "image/png" }), "image");
  assert.equal(detectPreviewMode({ filename: "lab1.tex", mimeType: "application/x-tex" }), "code_text");
  assert.equal(detectPreviewMode({ filename: "main.cpp", mimeType: "application/octet-stream" }), "code_text");
  assert.equal(detectPreviewMode({ filename: "README.md", mimeType: "text/markdown" }), "code_text");
  assert.equal(detectPreviewMode({ filename: "script.py" }), "code_text");
  assert.equal(detectPreviewMode({ filename: "calc.m" }), "code_text");
  assert.equal(detectPreviewMode({ filename: "hw.ipynb", mimeType: "application/x-ipynb+json" }), "ipynb");
  assert.equal(
    detectPreviewMode({
      filename: "report.docx",
      mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }),
    "docx",
  );
  assert.equal(
    detectPreviewMode({
      filename: "slides.pptx",
      mimeType: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }),
    "pptx",
  );
  assert.equal(detectPreviewMode({ filename: "archive.zip", mimeType: "application/zip" }), "unsupported");
  assert.equal(detectPreviewMode({ filename: "legacy.doc", mimeType: "application/msword" }), "unsupported");
  assert.equal(detectPreviewMode({ filename: "binary.bin", mimeType: "application/octet-stream" }), "unsupported");

  assert.equal(getPreviewByteLimit("code_text"), MAX_TEXT_PREVIEW_BYTES);
  assert.equal(getPreviewByteLimit("ipynb"), MAX_TEXT_PREVIEW_BYTES);
  assert.equal(getPreviewByteLimit("docx"), MAX_OFFICE_PREVIEW_BYTES);
  assert.equal(getPreviewByteLimit("pptx"), MAX_OFFICE_PREVIEW_BYTES);
  assert.equal(getPreviewByteLimit("unsupported"), 0);
});

test("decodeTextBuffer корректно читает UTF-8 (включая BOM) и переключается на windows-1251", () => {
  const utf8WithBom = new Uint8Array([0xef, 0xbb, 0xbf, ...strToU8("Привет, МАИ!\r\nСтрока 2")]);
  const resUtf8 = decodeTextBuffer(utf8WithBom);
  assert.equal(resUtf8.encoding, "utf-8");
  assert.equal(resUtf8.text, "Привет, МАИ!\nСтрока 2");

  // "МАИ: лаба" в Windows-1251: М=0xCC, А=0xC0, И=0xC8, :=0x3A, ' '=0x20, л=0xEB, а=0xE0, б=0xE1, а=0xE0
  const cp1251Bytes = new Uint8Array([0xcc, 0xc0, 0xc8, 0x3a, 0x20, 0xeb, 0xe0, 0xe1, 0xe0]);
  const resCp = decodeTextBuffer(cp1251Bytes);
  assert.equal(resCp.encoding, "windows-1251");
  assert.equal(resCp.text, "МАИ: лаба");
});

test("parseCodeTextPreview соблюдает лимиты размера и усечения строк", () => {
  const lines = Array.from({ length: 15 }, (_, i) => `line_${i + 1}`);
  const parsed = parseCodeTextPreview(strToU8(lines.join("\n")), { maxLines: 5 });
  assert.equal(parsed.ok, true);
  if (parsed.ok) {
    assert.equal(parsed.lines.length, 5);
    assert.equal(parsed.totalLines, 15);
    assert.equal(parsed.truncated, true);
  }

  const tooBig = parseCodeTextPreview(new Uint8Array(100), { maxBytes: 50 });
  assert.equal(tooBig.ok, false);
  if (!tooBig.ok) assert.equal(tooBig.reason, "too_large");

  const empty = parseCodeTextPreview(strToU8("   \n\t  "));
  assert.equal(empty.ok, false);
  if (!empty.ok) assert.equal(empty.reason, "empty");
});

test("parseIpynbPreview безопасно разбирает ячейки и нейтрализует XSS / javascript:", () => {
  const notebook = {
    cells: [
      {
        cell_type: "markdown",
        source: [
          "# Лабораторная 1\n",
          "##### Подзаголовок уровня 5\n",
          "Ссылка: [нажми](javascript:alert(1)) и <javascript:alert(2)>\n",
          "<script>alert(1)</script>\n",
          "```python # пример\n",
          "x = 1\n",
          "```\n",
          "- Пункт А\n",
          "- Пункт Б\n",
        ],
      },
      {
        cell_type: "code",
        execution_count: 3,
        source: ["print('hello')\n", "x = 42"],
        outputs: [
          { output_type: "stream", name: "stdout", text: ["hello\n"] },
          {
            output_type: "display_data",
            data: { "text/html": ["<script>alert('xss')</script><b>evil</b>"] },
          },
          {
            output_type: "error",
            ename: "ValueError",
            evalue: "bad value",
            traceback: ["\u001b[31mTraceback\u001b[0m line 1"],
          },
        ],
      },
    ],
  };

  const res = parseIpynbPreview(strToU8(JSON.stringify(notebook)));
  assert.equal(res.ok, true);
  if (!res.ok) return;

  assert.equal(res.cells.length, 2);
  const md = res.cells[0];
  assert.equal(md.cellType, "markdown");
  assert.equal(md.markdownBlocks[0]?.kind, "heading");
  assert.equal(md.markdownBlocks[1]?.kind, "heading");
  const linkParagraph = md.markdownBlocks.find(
    (b): b is Extract<(typeof md.markdownBlocks)[number], { kind: "paragraph" }> =>
      b.kind === "paragraph",
  );
  assert.ok(linkParagraph);
  assert.equal(linkParagraph.text.includes("javascript:"), false);
  assert.equal(linkParagraph.text.includes("нажми)"), false);
  assert.equal(linkParagraph.text.includes("Ссылка: нажми и "), true);
  const fencedCode = md.markdownBlocks.find((b) => b.kind === "code");
  assert.deepEqual(fencedCode, { kind: "code", lang: "python", code: "x = 1" });
  const allMdText = md.markdownBlocks
    .map((b) => (b.kind === "list" ? b.items.join(" ") : b.kind === "code" ? b.code : b.text))
    .join("\n");
  assert.equal(allMdText.includes("javascript:"), false);
  assert.equal(allMdText.includes("нажми"), true);

  const code = res.cells[1];
  assert.equal(code.executionCount, 3);
  assert.equal(code.outputs.length, 3);
  assert.deepEqual(code.outputs[0], { kind: "stream", name: "stdout", text: "hello\n" });
  assert.equal(code.outputs[1]?.kind, "omitted");
  assert.equal(code.outputs[2]?.kind, "error");
  if (code.outputs[2]?.kind === "error") {
    assert.equal(code.outputs[2].traceback[0], "Traceback line 1");
  }

  // Битый JSON и превышение лимита
  const corrupt = parseIpynbPreview(strToU8("{broken json"));
  assert.equal(corrupt.ok, false);
  if (!corrupt.ok) assert.equal(corrupt.reason, "corrupt");

  const oversized = parseIpynbPreview(new Uint8Array(64), { maxBytes: 16 });
  assert.equal(oversized.ok, false);
  if (!oversized.ok) assert.equal(oversized.reason, "too_large");
});

test("parseDocxPreview извлекает заголовки, параграфы и таблицы из синтетического .docx", () => {
  const docXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
  <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
    <w:body>
      <w:p>
        <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
        <w:r><w:t>Отчёт по лабораторной &amp; практике</w:t></w:r>
      </w:p>
      <w:p>
        <w:r><w:t>Проверка тега &lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r>
      </w:p>
      <w:p>
        <w:pPr><w:pStyle w:val='3'/></w:pPr>
        <w:r><w:t>Формула: </w:t></w:r>
        <m:oMath><m:r><m:t>f(x) = x^2</m:t></m:r></m:oMath>
      </w:p>
      <w:tbl>
        <w:tr>
          <w:tc><w:p><w:r><w:t>Параметр</w:t></w:r></w:p></w:tc>
          <w:tc><w:p><w:r><w:t>Значение</w:t></w:r></w:p></w:tc>
        </w:tr>
        <w:tr>
          <w:tc><w:p><w:r><w:t>Тяга</w:t></w:r></w:p></w:tc>
          <w:tc><w:p><w:r><w:t>120 кН</w:t></w:r></w:p></w:tc>
        </w:tr>
      </w:tbl>
    </w:body>
  </w:document>`;

  const docxZip = zipSync({ "word/document.xml": strToU8(docXml) });
  const parsed = parseDocxPreview(docxZip);
  assert.equal(parsed.ok, true);
  if (!parsed.ok) return;

  assert.equal(parsed.blocks.length, 4);
  assert.deepEqual(parsed.blocks[0], {
    kind: "heading",
    level: 1,
    text: "Отчёт по лабораторной & практике",
  });
  assert.deepEqual(parsed.blocks[1], {
    kind: "paragraph",
    text: "Проверка тега <script>alert(1)</script>",
  });
  assert.deepEqual(parsed.blocks[2], {
    kind: "heading",
    level: 3,
    text: "Формула: f(x) = x^2",
  });
  assert.deepEqual(parsed.blocks[3], {
    kind: "table",
    rows: [
      ["Параметр", "Значение"],
      ["Тяга", "120 кН"],
    ],
  });

  // Битый буфер и превышение лимита
  const corrupt = parseDocxPreview(strToU8("not-a-zip"));
  assert.equal(corrupt.ok, false);
  if (!corrupt.ok) assert.equal(corrupt.reason, "corrupt");

  const truncatedZip = parseDocxPreview(docxZip.slice(0, 20));
  assert.equal(truncatedZip.ok, false);
  if (!truncatedZip.ok) assert.equal(truncatedZip.reason, "corrupt");

  const tooBig = parseDocxPreview(docxZip, { maxBytes: 10 });
  assert.equal(tooBig.ok, false);
  if (!tooBig.ok) assert.equal(tooBig.reason, "too_large");
});

test("parsePptxPreview сортирует слайды по номеру и извлекает заголовки/текст", () => {
  const slide1 = `<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Аэродинамика крыла</a:t></a:r></a:p><a:p><a:r><a:t>Угол атаки &amp; подъёмная сила</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>`;
  const slide2 = `<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Слайд два</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>`;
  const slide10 = `<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Итоги</a:t></a:r></a:p><a:p><a:r><a:t>Вывод 1</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>`;

  const pptxZip = zipSync({
    "ppt/slides/slide10.xml": strToU8(slide10),
    "ppt/slides/slide1.xml": strToU8(slide1),
    "ppt/slides/slide2.xml": strToU8(slide2),
  });

  const parsed = parsePptxPreview(pptxZip);
  assert.equal(parsed.ok, true);
  if (!parsed.ok) return;

  assert.deepEqual(
    parsed.slides.map((s) => s.number),
    [1, 2, 10],
  );
  assert.equal(parsed.slides[0]?.title, "Аэродинамика крыла");
  assert.deepEqual(parsed.slides[0]?.paragraphs, ["Угол атаки & подъёмная сила"]);
  assert.equal(parsed.slides[2]?.title, "Итоги");
  assert.deepEqual(parsed.slides[2]?.paragraphs, ["Вывод 1"]);

  const emptyZip = parsePptxPreview(zipSync({ "readme.txt": strToU8("hello") }));
  assert.equal(emptyZip.ok, false);
  if (!emptyZip.ok) assert.equal(emptyZip.reason, "empty");

  const corrupt = parsePptxPreview(new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x00, 0xff]));
  assert.equal(corrupt.ok, false);
  if (!corrupt.ok) assert.equal(corrupt.reason, "corrupt");
});

test("parseSafeMarkdownBlocks разбирает таблицы, цитаты, списки, разделители и нейтрализует XSS", () => {
  assert.equal(getFormatLabel("README.markdown"), "MD");
  assert.equal(getFormatLabel("README.md"), "MD");

  const md = [
    "# Заголовок 1",
    "",
    "> Первая строка цитаты",
    "> Вторая строка цитаты",
    "",
    "- Маркированный А",
    "- Маркированный Б",
    "",
    "1. Нумерованный 1",
    "2. Нумерованный 2",
    "",
    "---",
    "",
    "| Модуль | Статус | Ссылка |",
    "| --- | :---: | ---: |",
    "| API | ОК | [доки](https://mai.ru) |",
    "| XSS | Блок | [нажми](javascript:alert(1)) |",
    "",
    "Обычный текст <script>alert('xss')</script> и <javascript:alert(2)> и [bad](vbscript:msgbox(1))",
  ].join("\n");

  const blocks = parseSafeMarkdownBlocks(md);
  assert.equal(blocks.some((b) => b.kind === "heading" && b.level === 1 && b.text === "Заголовок 1"), true);
  assert.deepEqual(
    blocks.find((b) => b.kind === "quote"),
    { kind: "quote", text: "Первая строка цитаты\nВторая строка цитаты" },
  );
  assert.deepEqual(
    blocks.find((b) => b.kind === "list" && !b.ordered),
    { kind: "list", ordered: false, items: ["Маркированный А", "Маркированный Б"] },
  );
  assert.deepEqual(
    blocks.find((b) => b.kind === "list" && b.ordered),
    { kind: "list", ordered: true, items: ["Нумерованный 1", "Нумерованный 2"] },
  );
  assert.equal(blocks.some((b) => b.kind === "hr"), true);

  const table = blocks.find((b) => b.kind === "table");
  assert.deepEqual(table, {
    kind: "table",
    headers: ["Модуль", "Статус", "Ссылка"],
    rows: [
      ["API", "ОК", "[доки](https://mai.ru)"],
      ["XSS", "Блок", "нажми"],
    ],
  });

  const para = blocks.find((b) => b.kind === "paragraph");
  assert.ok(para && para.kind === "paragraph");
  assert.equal(para.text.includes("javascript:"), false);
  assert.equal(para.text.includes("vbscript:"), false);
  // Сырой текст <script> не исполняется: parseSafeMarkdownBlocks возвращает данные для React-текста (без HTML),
  // а опасные URL-схемы вырезаны.
  assert.equal(para.text.includes("<script>"), true);
});
