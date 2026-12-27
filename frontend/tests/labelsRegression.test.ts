import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  cleanMaterialTitle,
  formatMaterialDescription,
  isDuplicateVisionSummary,
  parseReviewRating,
} from "../src/lib/labels";

describe("labels regression (UX-006 / UX-007 / UX-008)", () => {
  it("UX-007: заменяет 'формат MD' на реальный формат файла (PDF/DOCX), несмотря на кириллицу", () => {
    // Реальный кейс из БД (material id=108)
    assert.equal(
      formatMaterialDescription(
        "Материал по предмету «Дифференциальные уравнения».  : лекции, формат MD.",
        [{ ext: "pdf", filename: "Лекции Дифференциальные уравнения.pdf" }],
      ),
      "Материал по предмету «Дифференциальные уравнения». : лекции, формат PDF.",
    );

    assert.equal(
      formatMaterialDescription(
        "Методические указания по курсу (формат MD)",
        [{ ext: ".docx", filename: "lab1.docx" }],
      ),
      "Методические указания по курсу (формат DOCX)",
    );

    // Если среди файлов реально есть .md — не трогаем метку
    assert.equal(
      formatMaterialDescription(
        "Конспект лекций, формат MD",
        [{ ext: "md", filename: "README.md" }],
      ),
      "Конспект лекций, формат MD",
    );
  });

  it("UX-006 / UX-008 / FE-API-003: cleanMaterialTitle, isDuplicateVisionSummary и parseReviewRating", () => {
    assert.equal(cleanMaterialTitle("new_subject"), "Учебный материал");
    assert.equal(
      cleanMaterialTitle("Описание изображения (DeepSeek Vision): Конспект"),
      "Конспект",
    );
    assert.equal(
      cleanMaterialTitle("\\linebreak \\fancyhead[L]{h} /guillemotleft.cyrМАИ/guillemotright.cyr"),
      "«МАИ»",
    );

    assert.equal(
      isDuplicateVisionSummary(
        "Лаба 1: Численные методы",
        "лаба 1 — численные методы!",
        null,
      ),
      true,
    );
    assert.equal(
      isDuplicateVisionSummary(
        "Схема электрической цепи с резистором",
        "Лабораторная работа 2",
        "Методичка по физике",
      ),
      false,
    );

    assert.equal(parseReviewRating("5.0"), 5);
    assert.equal(parseReviewRating(null), null);
  });
});
