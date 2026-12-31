"""Тесты Milestone 2B: точечная санитизация чертежей ГОСТ 2.104, `text_shield` и `code_notebook_sanitizer`.

Автономный сьют (без сети, БД, LLM и torch):
  docker compose exec -T backend python -m tests.test_drawing_stamp_gost
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

from app.services import binary_sanitizer  # noqa: E402
from app.services.binary_sanitizer import drawing_stamp, text_shield  # noqa: E402
from app.services.teacher_name_index import TeacherNameIndex  # noqa: E402

_DEJAVU_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _has_fitz() -> bool:
    try:
        binary_sanitizer._import_pymupdf()
        return True
    except ImportError:
        return False


def _make_vector_gost_drawing_pdf() -> bytes:
    fitz = binary_sanitizer._import_pymupdf()
    doc = fitz.open()
    # Альбомный лист A3-подобный (842 x 595)
    page = doc.new_page(width=842, height=595)
    fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}

    # >= 40 векторных примитивов (отдельные paths, чтобы len(page.get_drawings()) >= 40)
    page.draw_rect(fitz.Rect(20, 15, 822, 580), color=(0, 0, 0), width=0.8)
    for i in range(25):
        y = 80 + i * 12
        page.draw_line(fitz.Point(60, y), fitz.Point(340, y), color=(0, 0, 0), width=0.8)
    for i in range(15):
        x = 60 + i * 20
        page.draw_line(fitz.Point(x, 80), fitz.Point(x, 368), color=(0, 0, 0), width=0.8)
    page.draw_circle(fitz.Point(200, 220), 65, color=(0, 0, 0), width=0.8)
    # Сетка штампа в правом нижнем углу (x: 420..822, y: 420..580)
    page.draw_rect(fitz.Rect(420, 420, 822, 580), color=(0, 0, 0), width=0.8)
    for row_y in (452, 484, 516, 548):
        page.draw_line(fitz.Point(420, row_y), fitz.Point(822, row_y), color=(0, 0, 0), width=0.8)
    for col_x in (495, 620, 680):
        page.draw_line(fitz.Point(col_x, 420), fitz.Point(col_x, 580), color=(0, 0, 0), width=0.8)

    # Поле чертежа (вне штампа)
    page.insert_text((70, 60), "Ось 42", fontsize=11, **fkw)
    page.insert_text((180, 60), "Сталь 45", fontsize=11, **fkw)
    page.insert_text((300, 60), "Вариант 7", fontsize=11, **fkw)
    page.insert_text((70, 410), "Двигатель Кузнецова Н.Д.", fontsize=10, **fkw)
    page.insert_text((70, 440), "student.leak@gmail.com", fontsize=10, **fkw)

    # Основная надпись (ГОСТ 2.104)
    page.insert_text((430, 440), "Разраб.", fontsize=10, **fkw)
    page.insert_text((505, 440), "Иванов И.И.", fontsize=10, **fkw)
    page.insert_text((700, 440), "Лит.", fontsize=10, **fkw)

    page.insert_text((430, 472), "Пров.", fontsize=10, **fkw)
    page.insert_text((505, 472), "Петров П.П.", fontsize=10, **fkw)
    page.insert_text((700, 472), "Масса 1.2", fontsize=10, **fkw)

    page.insert_text((430, 504), "Н. контр.", fontsize=10, **fkw)
    page.insert_text((505, 504), "Сидоров С.С.", fontsize=10, **fkw)
    page.insert_text((700, 504), "Масштаб 1:1", fontsize=10, **fkw)

    page.insert_text((430, 536), "Утв.", fontsize=10, **fkw)
    page.insert_text((505, 536), "Козлова А.А.", fontsize=10, **fkw)
    page.insert_text((700, 536), "Лист 1", fontsize=10, **fkw)

    page.insert_text((430, 568), "МАИ, гр.", fontsize=10, **fkw)
    page.insert_text((505, 568), "М8О-101Б-24", fontsize=10, **fkw)
    page.insert_text((700, 568), "Сталь 45", fontsize=10, **fkw)

    raw = doc.tobytes()
    doc.close()
    return raw


def test_vector_pdf_gost_drawing() -> None:
    if not _has_fitz():
        print("SKIP test_vector_pdf_gost_drawing: PyMuPDF недоступен")
        return

    fitz = binary_sanitizer._import_pymupdf()
    raw = _make_vector_gost_drawing_pdf()

    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        cls = drawing_stamp.classify_drawing_page(doc[0])
        assert cls.is_drawing is True, cls
        assert cls.drawings_count >= 40
        assert cls.stamp_bbox is not None
        sx0, sy0, sx1, sy1 = cls.stamp_bbox
        assert sx0 <= 430.0 and sx1 == 842.0 and sy1 == 595.0, cls.stamp_bbox
        assert sy0 < 440.0, cls.stamp_bbox
    finally:
        doc.close()

    res = binary_sanitizer.sanitize_binary(raw, filename="gost_drawing.pdf", anonymous=True)
    assert res.ok is True and res.status == "clean", res
    assert res.residual_pii == [], res.residual_pii
    assert res.clean_bytes is not None

    clean_doc = fitz.open(stream=res.clean_bytes, filetype="pdf")
    try:
        txt = clean_doc[0].get_text("text")
    finally:
        clean_doc.close()

    for forbidden in ("Иванов", "М8О-101Б-24", "student.leak@gmail.com"):
        assert forbidden not in txt, f"утечка {forbidden!r} в чертеже:\n{txt}"

    for expected in (
        "Разраб.",
        "Пров.",
        "Петров П.П.",
        "Н. контр.",
        "Сидоров С.С.",
        "Утв.",
        "Козлова А.А.",
        "Ось 42",
        "Сталь 45",
        "Вариант 7",
        "Кузнецова Н.Д.",
    ):
        assert expected in txt, f"потеряно {expected!r} в чертеже:\n{txt}"

    # BUG-P2-01: плотная 45-линейная векторная таблица БЕЗ штампа ГОСТ -> НЕ классифицируется как чертёж и полностью чистится от ПДн
    tbl_doc = fitz.open()
    tbl_page = tbl_doc.new_page(width=800, height=600)
    for i in range(45):
        tbl_page.draw_line(fitz.Point(40, 40 + i * 8), fitz.Point(500, 40 + i * 8), color=(0, 0, 0), width=1.0)
    tbl_fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}
    tbl_page.insert_text((60, 60), "Отчёт по лабораторной работе", fontsize=11, **tbl_fkw)
    tbl_page.insert_text((60, 90), "Студент Иванов И.И., гр. М8О-101Б-24", fontsize=11, **tbl_fkw)
    tbl_cls = drawing_stamp.classify_drawing_page(tbl_page)
    tbl_bytes = tbl_doc.tobytes()
    tbl_doc.close()
    assert tbl_cls.is_drawing is False, tbl_cls

    tbl_res = binary_sanitizer.sanitize_binary(tbl_bytes, filename="table_report.pdf", anonymous=True)
    assert tbl_res.ok is True and tbl_res.status == "clean" and tbl_res.clean_bytes is not None, tbl_res
    tbl_clean = fitz.open(stream=tbl_res.clean_bytes, filetype="pdf")
    try:
        tbl_txt = tbl_clean[0].get_text("text")
    finally:
        tbl_clean.close()
    leaked = [tok for tok in ("Иванов", "М8О-101Б-24") if tok in tbl_txt]
    assert leaked == [], f"Утечка ПДн в плотной таблице без ГОСТ-штампа: {leaked}\n{tbl_txt}"


def _build_multirow_stamp_pdf(rows: list[list[tuple[float, float, str]]]) -> bytes:
    fitz = binary_sanitizer._import_pymupdf()
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)
    fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}
    for i in range(42):
        page.draw_line(fitz.Point(40, 40 + i * 8), fitz.Point(340, 40 + i * 8), color=(0, 0, 0), width=0.8)
    page.draw_rect(fitz.Rect(420, 420, 822, 580), color=(0, 0, 0), width=0.8)
    for row in rows:
        for x, y, text_val in row:
            page.insert_text((x, y), text_val, fontsize=10, **fkw)
    data = doc.tobytes()
    doc.close()
    return data


def test_multirow_gost_stamp_edge_cases() -> None:
    if not _has_fitz():
        print("SKIP test_multirow_gost_stamp_edge_cases: PyMuPDF недоступен")
        return
    fitz = binary_sanitizer._import_pymupdf()

    cases: list[tuple[str, list[list[tuple[float, float, str]]], tuple[str, ...]]] = [
        (
            "second_line_under_razrab_with_prov_right",
            [
                [(430, 445, "Разраб."), (720, 445, "Лит.")],
                [(505, 475, "Иванов И.И."), (640, 475, "Пров."), (710, 475, "Петров П.П.")],
                [(430, 510, "Масштаб 1:1")],
            ],
            ("Иванов",),
        ),
        (
            "two_students_under_razrab",
            [
                [(430, 445, "Разраб."), (505, 445, "Иванов И.И."), (720, 445, "Лит.")],
                [(505, 475, "Сидоров П.П.")],
                [(430, 505, "Пров."), (505, 505, "Петров П.П.")],
            ],
            ("Иванов", "Сидоров"),
        ),
        (
            "razrab_date_then_student_next_line",
            [
                [(430, 445, "Разраб."), (505, 445, "12.05"), (720, 445, "Масштаб 1:1")],
                [(505, 475, "Иванов И.И.")],
                [(430, 505, "Пров."), (505, 505, "Петров П.П.")],
            ],
            ("Иванов",),
        ),
        (
            "two_line_split_fio",
            [
                [(430, 445, "Разраб."), (505, 445, "Иванов"), (720, 445, "Лит.")],
                [(505, 475, "И.И.")],
                [(430, 505, "Пров."), (505, 505, "Петров П.П.")],
            ],
            ("Иванов", "И.И."),
        ),
    ]

    for case_name, rows, forbidden in cases:
        pdf_bytes = _build_multirow_stamp_pdf(rows)
        res = binary_sanitizer.sanitize_binary(pdf_bytes, filename=f"{case_name}.pdf", anonymous=True)
        assert res.ok is True and res.status == "clean", (case_name, res)
        assert res.note != "ocr_fallback_clean", (case_name, res.note)
        assert res.clean_bytes is not None
        cdoc = fitz.open(stream=res.clean_bytes, filetype="pdf")
        try:
            txt = cdoc[0].get_text("text")
        finally:
            cdoc.close()
        for bad in forbidden:
            assert bad not in txt, f"[{case_name}] утечка {bad!r}:\n{txt}"
        assert "Разраб." in txt and "Пров." in txt and "Петров П.П." in txt, (case_name, txt)


def _make_synthetic_gost_png_with_tokens() -> tuple[bytes, list[dict]]:
    w, h = 1600, 1100
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Контур рамки, чертёжные линии и сетка штампа (высокая плотность FIND_EDGES)
    draw.rectangle((40, 30, 1560, 1070), outline=(0, 0, 0), width=4)
    for i in range(30):
        y = 120 + i * 20
        draw.line((100, y, 700, y), fill=(0, 0, 0), width=3)
    for i in range(20):
        x = 100 + i * 30
        draw.line((x, 120, x, 700), fill=(0, 0, 0), width=3)
    draw.ellipse((240, 220, 560, 540), outline=(0, 0, 0), width=4)

    # Сетка штампа в правом нижнем углу (x: 820..1560, y: 780..1070)
    draw.rectangle((820, 780, 1560, 1070), outline=(0, 0, 0), width=4)
    for ry in (838, 896, 954, 1012):
        draw.line((820, ry, 1560, ry), fill=(0, 0, 0), width=3)
    for cx in (980, 1240, 1360):
        draw.line((cx, 780, cx, 1070), fill=(0, 0, 0), width=3)

    # Вспомогательные тёмные маркеры в точках слов (для реалистичной проверки закраски)
    tokens = [
        # Поле чертежа
        {"text": "Ось", "left": 120, "top": 70, "width": 55, "height": 22, "block": 1, "line": 1},
        {"text": "42", "left": 185, "top": 70, "width": 35, "height": 22, "block": 1, "line": 1},
        {"text": "Сталь", "left": 280, "top": 70, "width": 80, "height": 22, "block": 1, "line": 2},
        {"text": "45", "left": 370, "top": 70, "width": 35, "height": 22, "block": 1, "line": 2},
        {"text": "Вариант", "left": 460, "top": 70, "width": 110, "height": 22, "block": 1, "line": 3},
        {"text": "7", "left": 580, "top": 70, "width": 20, "height": 22, "block": 1, "line": 3},
        {"text": "leak@gmail.com", "left": 120, "top": 780, "width": 210, "height": 24, "block": 2, "line": 1},
        # Штамп ГОСТ
        {"text": "Разраб.", "left": 835, "top": 798, "width": 110, "height": 24, "block": 3, "line": 1},
        {"text": "Иванов", "left": 1000, "top": 798, "width": 110, "height": 24, "block": 3, "line": 1},
        {"text": "И.И.", "left": 1120, "top": 798, "width": 60, "height": 24, "block": 3, "line": 1},
        {"text": "Лит.", "left": 1380, "top": 798, "width": 60, "height": 24, "block": 3, "line": 1},
        {"text": "Пров.", "left": 835, "top": 856, "width": 90, "height": 24, "block": 3, "line": 2},
        {"text": "Петров", "left": 1000, "top": 856, "width": 110, "height": 24, "block": 3, "line": 2},
        {"text": "П.П.", "left": 1120, "top": 856, "width": 60, "height": 24, "block": 3, "line": 2},
        {"text": "Н.", "left": 835, "top": 914, "width": 32, "height": 24, "block": 3, "line": 3},
        {"text": "контр.", "left": 872, "top": 914, "width": 90, "height": 24, "block": 3, "line": 3},
        {"text": "Сидоров", "left": 1000, "top": 914, "width": 120, "height": 24, "block": 3, "line": 3},
        {"text": "С.С.", "left": 1130, "top": 914, "width": 60, "height": 24, "block": 3, "line": 3},
        {"text": "Масштаб", "left": 1380, "top": 914, "width": 120, "height": 24, "block": 3, "line": 3},
        {"text": "Утв.", "left": 835, "top": 972, "width": 70, "height": 24, "block": 3, "line": 4},
        {"text": "Козлова", "left": 1000, "top": 972, "width": 120, "height": 24, "block": 3, "line": 4},
        {"text": "А.А.", "left": 1130, "top": 972, "width": 60, "height": 24, "block": 3, "line": 4},
        {"text": "МАИ", "left": 835, "top": 1030, "width": 65, "height": 24, "block": 3, "line": 5},
        {"text": "М8О-101Б-24", "left": 1000, "top": 1030, "width": 190, "height": 24, "block": 3, "line": 5},
    ]

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), tokens


def test_raster_png_gost_drawing_and_rotation() -> None:
    png_bytes, tokens = _make_synthetic_gost_png_with_tokens()

    def _pixel_aware_image_to_data(ocr_img: Image.Image, **_kw):  # noqa: ANN001
        visible = []
        for t in tokens:
            crop = ocr_img.crop((t["left"], t["top"], t["left"] + t["width"], t["top"] + t["height"]))
            pixels = crop.tobytes()
            mean_val = sum(pixels) / max(1, len(pixels))
            if mean_val > 100:
                visible.append(t)
        return {
            "text": [t["text"] for t in visible],
            "left": [t["left"] for t in visible],
            "top": [t["top"] for t in visible],
            "width": [t["width"] for t in visible],
            "height": [t["height"] for t in visible],
            "conf": [95 for _ in visible],
            "block_num": [t["block"] for t in visible],
            "par_num": [1 for _ in visible],
            "line_num": [t["line"] for t in visible],
        }

    fake_tess = SimpleNamespace(
        Output=SimpleNamespace(DICT="dict"),
        image_to_data=_pixel_aware_image_to_data,
        image_to_string=lambda *_a, **_k: "",
    )

    with patch.object(binary_sanitizer, "_import_pytesseract", return_value=fake_tess):
        res = binary_sanitizer.sanitize_binary(png_bytes, filename="drawing.png", anonymous=True)

    assert res.ok is True and res.status == "clean", res
    assert res.residual_pii == [], res.residual_pii
    assert res.clean_bytes is not None
    assert res.redactions_count >= 3

    with Image.open(io.BytesIO(res.clean_bytes)) as clean_img:
        gray = clean_img.convert("L")

        def _box_mean(tok_text: str) -> float:
            tok = next(t for t in tokens if t["text"] == tok_text)
            crop = gray.crop((tok["left"], tok["top"], tok["left"] + tok["width"], tok["top"] + tok["height"]))
            px = crop.tobytes()
            return sum(px) / max(1, len(px))

        # Должны быть физически замазаны (тёмные пиксели)
        for redacted_tok in ("Иванов", "И.И.", "М8О-101Б-24", "leak@gmail.com"):
            assert _box_mean(redacted_tok) < 50, f"{redacted_tok} не замазан!"

        # Должны быть полностью сохранены (белый фон без чёрной плашки)
        for kept_tok in ("Разраб.", "Пров.", "Петров", "Сидоров", "Козлова", "Ось", "Сталь", "Вариант"):
            assert _box_mean(kept_tok) > 200, f"{kept_tok} ошибочно замазан!"

        # Проверка классификации повёрнутого чертежа (180° и 90°)
        w, h = 1600, 1100
        rot180_img = clean_img.rotate(180)
        rot180_words = [
            drawing_stamp.WordBox(
                w - (t["left"] + t["width"]),
                h - (t["top"] + t["height"]),
                w - t["left"],
                h - t["top"],
                t["text"],
            )
            for t in tokens
        ]
        cls180 = drawing_stamp.classify_raster_drawing_page(rot180_img, ocr_words=rot180_words)
        assert cls180.is_drawing is True and cls180.rotation == 180, cls180
        boxes180 = drawing_stamp.plan_drawing_redactions(rot180_words, cls180, page_size=(w, h))
        assert len(boxes180) >= 3, boxes180

        rot90_img = clean_img.transpose(Image.ROTATE_270)  # 90° CW -> размер (1100, 1600)
        rot90_words = [
            drawing_stamp.WordBox(
                h - (t["top"] + t["height"]),
                t["left"],
                h - t["top"],
                t["left"] + t["width"],
                t["text"],
            )
            for t in tokens
        ]
        cls90 = drawing_stamp.classify_raster_drawing_page(rot90_img, ocr_words=rot90_words)
        assert cls90.is_drawing is True and cls90.rotation == 90, cls90


def test_text_shield_scientists_and_teachers() -> None:
    preserved = (
        "Формула Циолковского К.Э.",
        "Кривые Жуковского Н.Е.",
        "Формула Циолковского K.Э.",
        "Кривые Жуковского H.E.",
        "Двигатель Кузнецова Н.Д.",
    )
    for sample in preserved:
        out = text_shield._mask_ocr_latin_initials_if_needed(sample, context=None)
        assert out == sample, f"испорчен учёный: {sample!r} -> {out!r}"
        strict_out = text_shield._sanitize_text_strict(sample, body_mode=True)
        assert strict_out == sample, f"strict испортил: {sample!r} -> {strict_out!r}"
        assert text_shield._detect_residual_pii(sample, body_mode=True) == [], sample

    # Студенческие OCR-инициалы по-прежнему замазываются
    for bad in ("Иванов A.A.", "H. П. Сидоров", "Студент: Циолковский К.Э."):
        out_bad = text_shield._mask_ocr_latin_initials_if_needed(bad, context=None)
        assert out_bad != bad and "[скрыто]" in out_bad, (bad, out_bad)

    # TeacherNameIndex через SanitizeContext защищает преподавателя в OCR-инициалах (и без метки в начале строки)
    idx = TeacherNameIndex.from_names(["Волков Сергей Николаевич"])
    ctx = text_shield.SanitizeContext(body_mode=True, protected_teachers=idx)
    t_out = text_shield._mask_ocr_latin_initials_if_needed("Курс физики, читает Волков С.Н.", context=ctx)
    assert "Волков С.Н." in t_out, t_out
    assert text_shield._detect_residual_pii("Курс физики, читает Волков С.Н.", context=ctx, protected_teachers=idx) == []

    # BUG-P2-03: trailing boundary в _PERSON_INITIALS_OCR_RE не повреждает «Класс A. Конструктор», «Блок B. Схема», «Пункт C. Анализ»
    for phrase in ("Класс A. Конструктор", "Блок B. Схема", "Пункт C. Анализ"):
        strict_res = text_shield._sanitize_text_strict(phrase, body_mode=True)
        assert strict_res == phrase, (phrase, strict_res)
        md_res = binary_sanitizer.sanitize_binary(phrase.encode("utf-8"), filename="notes.md", anonymous=True)
        assert md_res.ok is True and md_res.status == "clean" and md_res.clean_bytes is not None, (phrase, md_res)
        assert md_res.clean_bytes.decode("utf-8") == phrase, (phrase, md_res.clean_bytes)


def test_code_notebook_sanitizer_preserves_cpp_and_ipynb() -> None:
    cpp_src = (
        "// Выполнил: Иванов И.И., гр. М8О-211Б-23\n"
        "/// @tparam T элемент Конструкторов и Параметров\n"
        "struct Node {\n"
        "    int val;\n"
        "};\n"
        "class Solver {\n"
        "public:\n"
        "    int run() { return 42; }\n"
        "};\n"
        '// path = "C:\\\\Users\\\\ivanov\\\\lab.cpp"\n'
        '// mail = "ivanov@gmail.com"\n'
    ).encode("utf-8")
    cpp_res = binary_sanitizer.sanitize_binary(cpp_src, filename="solver.cpp", anonymous=True)
    assert cpp_res.ok is True and cpp_res.status == "clean", cpp_res
    cpp_out = (cpp_res.clean_bytes or b"").decode("utf-8")
    for keep in ("struct Node", "class Solver", "@tparam", "Конструкторов", "Параметров"):
        assert keep in cpp_out, f"потеряно {keep!r} в cpp:\n{cpp_out}"
    for leak in ("Иванов", "М8О-211Б-23", "Users\\ivanov", "ivanov@gmail.com"):
        assert leak not in cpp_out, f"утечка {leak!r} в cpp:\n{cpp_out}"

    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "### Реализация `struct Node` и `class Solver`\n",
                    "Параметр `@tparam` и список Конструкторов без замазки.\n",
                    "Контакт: student@gmail.com\n",
                ],
            },
            {
                "cell_type": "code",
                "execution_count": 1,
                "metadata": {},
                "source": [
                    "# @tparam T тип\n",
                    "# Студент: Иванов И.И.\n",
                    "class Конструкторов:\n",
                    "    pass\n",
                    "p = '/home/ivanov/work.py'\n",
                ],
                "outputs": [],
            },
        ],
    }
    nb_res = binary_sanitizer.sanitize_binary(json.dumps(nb).encode("utf-8"), filename="lab.ipynb", anonymous=True)
    assert nb_res.ok is True and nb_res.status == "clean", nb_res
    parsed = json.loads((nb_res.clean_bytes or b"").decode("utf-8"))
    md_out = "".join(parsed["cells"][0]["source"])
    code_out = "".join(parsed["cells"][1]["source"])
    assert "struct Node" in md_out and "class Solver" in md_out and "@tparam" in md_out and "Конструкторов" in md_out
    assert "student@gmail.com" not in md_out
    assert "@tparam" in code_out and "class Конструкторов:" in code_out
    assert "Иванов" not in code_out and "/home/ivanov" not in code_out

    # BUG-P2-05: markdown вне ``` не портит @tparam и «Параметров»
    md_at = binary_sanitizer.sanitize_binary("@tparam x Параметров".encode("utf-8"), filename="notes.md", anonymous=True)
    assert md_at.ok is True and md_at.status == "clean" and md_at.clean_bytes is not None, md_at
    assert md_at.clean_bytes.decode("utf-8") == "@tparam x Параметров", md_at.clean_bytes


CHECKS = [
    ("vector_pdf_gost_drawing", test_vector_pdf_gost_drawing),
    ("multirow_gost_stamp_edge_cases", test_multirow_gost_stamp_edge_cases),
    ("raster_png_gost_drawing_and_rotation", test_raster_png_gost_drawing_and_rotation),
    ("text_shield_scientists_and_teachers", test_text_shield_scientists_and_teachers),
    ("code_notebook_sanitizer_preserves_cpp_and_ipynb", test_code_notebook_sanitizer_preserves_cpp_and_ipynb),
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
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
