"""Регрессионные тесты Package A.2 (B2.1–B2.6): санитайзер, чертежи ГОСТ, учёные и код.

Автономный сьют без обязательной живой БД, сети, LLM и torch.
Запуск:
  docker compose exec -T backend python -m tests.test_pillars_a2_sanitizer
  docker compose exec -T backend pytest tests/test_pillars_a2_sanitizer.py -v
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import mai_common.privacy_core as privacy_core  # noqa: E402
from app.services import binary_sanitizer, extractors, image_ocr, privacy  # noqa: E402
from app.services.binary_sanitizer import drawing_stamp, models as bs_models, text_shield  # noqa: E402


class _Pt:
    def __init__(self, x: float, y: float) -> None:
        self.x = x
        self.y = y


class _Rect:
    def __init__(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.width = x1 - x0
        self.height = y1 - y0


def _fake_pdf_page(
    *,
    width: float = 595.0,
    height: float = 842.0,
    words: list[tuple[float, float, float, float, str]] = (),
    drawings: list[dict] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        rect=_Rect(0.0, 0.0, width, height),
        get_text=lambda _mode="words": list(words),
        get_drawings=lambda: list(drawings),
    )


def test_b2_1_a4_report_and_slide_not_drawing() -> None:
    # Многословный отчёт А4 с одиночным «проверил» и >40 линиями таблицы — НЕ чертёж
    dense_words = [(50.0 + (i % 8) * 60, 60.0 + (i // 8) * 16, 100.0 + (i % 8) * 60, 72.0 + (i // 8) * 16, f"слово{i}") for i in range(280)]
    dense_words.append((420.0, 780.0, 480.0, 795.0, "проверил"))
    line_drawings = [{"items": [("l", _Pt(40, 50 + i * 10), _Pt(550, 50 + i * 10))]} for i in range(45)]
    cls_report = drawing_stamp.classify_vector_drawing_page(_fake_pdf_page(words=dense_words, drawings=line_drawings))
    assert cls_report.is_drawing is False

    # Слайд с диаграммой (>40 линий) и одним словом «масштаб» без сетки угла — НЕ чертёж
    slide_words = [(400.0, 620.0, 460.0, 635.0, "масштаб"), (100.0, 100.0, 220.0, 120.0, "Диаграмма")]
    cls_slide = drawing_stamp.classify_vector_drawing_page(_fake_pdf_page(width=960, height=540, words=slide_words, drawings=line_drawings))
    assert cls_slide.is_drawing is False

    # Настоящий чертёж с прямоугольной сеткой в правом нижнем углу и >= 2 якорями ГОСТ 2.104
    grid_drawings = [{"items": [("re", _Rect(400.0, 640.0, 820.0, 780.0))]} for _ in range(42)]
    gost_words = [
        (410.0, 720.0, 455.0, 732.0, "Разраб."),
        (410.0, 738.0, 455.0, 750.0, "Пров."),
        (680.0, 738.0, 730.0, 750.0, "Масштаб"),
    ]
    cls_real_a4 = drawing_stamp.classify_vector_drawing_page(_fake_pdf_page(width=842, height=842, words=gost_words, drawings=grid_drawings))
    assert cls_real_a4.is_drawing is True
    assert "разраб" in cls_real_a4.stamp_anchors and "пров" in cls_real_a4.stamp_anchors


def test_b2_2_gost_stamp_konsult_col1_and_allcaps() -> None:
    stamp_bbox = (400.0, 640.0, 820.0, 820.0)
    cls = drawing_stamp.DrawingClassification(
        is_drawing=True,
        rotation=0,
        stamp_bbox=stamp_bbox,
        upright_stamp_bbox=stamp_bbox,
        upright_size=(842.0, 842.0),
        drawings_count=50,
        stamp_anchors=("разраб", "пров", "масштаб"),
    )
    words = [
        drawing_stamp.WordBox(410.0, 660.0, 455.0, 672.0, "Разраб"),
        drawing_stamp.WordBox(465.0, 660.0, 520.0, 672.0, "ИВАНОВ"),
        drawing_stamp.WordBox(660.0, 660.0, 750.0, 672.0, "Кронштейн"),
        drawing_stamp.WordBox(410.0, 680.0, 460.0, 692.0, "Консульт."),
        drawing_stamp.WordBox(465.0, 680.0, 535.0, 692.0, "Петров П.П."),
        drawing_stamp.WordBox(410.0, 700.0, 455.0, 712.0, "Пров."),
        drawing_stamp.WordBox(465.0, 700.0, 535.0, 712.0, "Смирнов А.А."),
    ]
    cats: list[str] = []
    boxes = drawing_stamp.plan_drawing_redactions(words, cls, page_size=(842.0, 842.0), categories_out=cats)
    # ИВАНОВ должен попасть под замазку, а «Кронштейн» (x=660 > stamp_x0 + 0.36*420 = 551), «Петров П.П.» и «Смирнов А.А.» — нет
    assert len(boxes) == 1
    assert boxes[0][0] < 530.0 and boxes[0][2] < 555.0
    issues = drawing_stamp.verify_drawing_words(words, cls, page_size=(842.0, 842.0))
    assert "person" in issues


def test_b2_3_scientists_initials_rulers_and_code_at() -> None:
    preserved = (
        "Циолковского К.Э.",
        "Менделеева Д.И.",
        "Гаусса К.Ф.",
        "Колмогорова А.Н.",
        "Ляпунова А.М.",
        "Глушко В.П.",
        "Ландау Л.Д.",
        "Эйлер Л.",
    )
    for item in preserved:
        cleaned = privacy.sanitize_text(item, strict=True, body_mode=True)
        assert cleaned == item, f"{item!r} -> {cleaned!r}"
        assert privacy.residual_pii(item, body_mode=True) == []

    for bad, token in (("Эйлер И.И.", "Эйлер"), ("Ом А.В.", "Ом"), ("Иванов II курс", "Иванов")):
        cleaned = privacy.sanitize_text(bad, strict=True, body_mode=True)
        assert token not in cleaned, f"{bad!r} -> {cleaned!r}"

    orig = ["@param", "x", "значение", "@dataclass", "класса"]
    assert text_shield._find_changed_token_indices(orig, "@param x значение @dataclass класса") == []


def test_b2_4_code_exts_ipynb_md_blocks_and_nicks() -> None:
    for ext in (".tsx", ".cc", ".hh"):
        assert ext in bs_models._CODE_EXTS
        assert ext in extractors.types._EXT_KINDS
        assert ext.lstrip(".") in bs_models._EXT_TO_MIME

    # .ipynb markdown cell PII редактируется, а code cell с @dataclass сохраняется
    nb = {
        "cells": [
            {"cell_type": "markdown", "source": ["Выполнил: студент Иванов И.И., гр. М8О-307Б-22\n"]},
            {"cell_type": "code", "execution_count": 3, "source": ["@dataclass\nclass Solver:\n    pass\n"], "outputs": []},
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    res_nb = binary_sanitizer.BinarySanitizer.sanitize(
        json.dumps(nb).encode("utf-8"),
        filename="lab1.ipynb",
        anonymous=True,
    )
    assert res_nb.ok and res_nb.clean_bytes is not None
    nb_txt = res_nb.clean_bytes.decode("utf-8")
    assert "Иванов" not in nb_txt and "М8О-307Б-22" not in nb_txt
    assert "@dataclass" in nb_txt

    # .md: fenced code с @dataclass сохраняется, проза с ПДн заменяется
    md_bytes = (
        "# Отчёт\nВыполнил: Петров П.П., гр. М8О-211Б-23\n\n"
        "```python\n@dataclass\nclass Item:\n    pass\n```\n"
    ).encode("utf-8")
    res_md = binary_sanitizer.BinarySanitizer.sanitize(md_bytes, filename="report.md", anonymous=True)
    assert res_md.ok and res_md.clean_bytes is not None
    md_out = res_md.clean_bytes.decode("utf-8")
    assert "Петров" not in md_out and "М8О-211Б-23" not in md_out
    assert "@dataclass" in md_out

    # Блочный комментарий /* Author: Иванов */ сохраняет закрывающий */
    c_clean = privacy_core.sanitize_code_text("/* Author: Иванов И.И. */\nint x = 1;\n")
    assert "*/" in c_clean and "Иванов" not in c_clean

    # @student_nick перед обычным текстом не считается декоратором
    nick_clean = privacy_core.sanitize_code_text("@student_nick\nx = 1\n")
    assert "@student_nick" not in nick_clean

    # Docstring студента вырезается
    py_doc = 'def f():\n    """Автор: Сидоров А.А., гр. М8О-101Б-24"""\n    return 1\n'
    py_clean = privacy_core.sanitize_code_text(py_doc)
    assert "Сидоров" not in py_clean and "М8О-101Б-24" not in py_clean


def test_b2_5_groups_13_30_and_vision_body_mode() -> None:
    assert "group" in privacy.residual_pii("М13О-101Б-24", body_mode=True)
    assert "group" in privacy.residual_pii("гр. 30-109Б", body_mode=True)
    # Инициативный текст Vision проверяется с body_mode=True (не ловит одиночные обычные слова как фамилии)
    vis_text = "Конспект лекций. Теорема Ферма и закон Кирхгофа для электрических цепей."
    assert privacy.residual_pii(vis_text, body_mode=True) == []


def test_b2_6_pdf_is_scan_sampling_and_max_extract_chars() -> None:
    import pymupdf

    # 20-страничный PDF: страницы 0..9 пустые (скан), страница 10 (mid) с текстом -> не скан
    doc = pymupdf.open()
    for i in range(20):
        page = doc.new_page(width=595, height=842)
        if i == 10:
            page.insert_text((72, 72), "Lecture notes physics Moscow Aviation Institute " * 5)
    pdf_bytes = doc.tobytes()
    doc.close()

    assert image_ocr.pdf_is_scan(pdf_bytes, min_chars=50, max_probe_pages=5) is False

    huge_page = "А" * 1000
    with (
        patch.object(extractors, "MAX_EXTRACT_CHARS", 500),
        patch.object(extractors, "extract_pdf_pages", return_value=[huge_page]),
    ):
        extracted, _note = image_ocr.extract_pdf_text(b"%PDF-1.4", min_chars=10)
    assert len(extracted) <= 500


CHECKS = [
    ("b2_1_a4_report_and_slide_not_drawing", test_b2_1_a4_report_and_slide_not_drawing),
    ("b2_2_gost_stamp_konsult_col1_and_allcaps", test_b2_2_gost_stamp_konsult_col1_and_allcaps),
    ("b2_3_scientists_initials_rulers_and_code_at", test_b2_3_scientists_initials_rulers_and_code_at),
    ("b2_4_code_exts_ipynb_md_blocks_and_nicks", test_b2_4_code_exts_ipynb_md_blocks_and_nicks),
    ("b2_5_groups_13_30_and_vision_body_mode", test_b2_5_groups_13_30_and_vision_body_mode),
    ("b2_6_pdf_is_scan_sampling_and_max_extract_chars", test_b2_6_pdf_is_scan_sampling_and_max_extract_chars),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
